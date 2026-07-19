from __future__ import annotations

import asyncio
import logging
import subprocess
import tempfile
import shutil
import socket
import time
from pathlib import Path
from typing import Optional

from playwright.async_api import async_playwright, Page

logger = logging.getLogger(__name__)


class BrowserManager:
    """Управляет Chrome с DevTools Protocol.
    Гарантирует изоляцию режимов: инкогнито и обычный профиль не смешиваются.
    """

    PORT_RANGE_START = 9222
    PORT_RANGE_END = 9271

    # --- Глобальные блокировки для предотвращения гонки портов ---
    _port_lock = asyncio.Lock()
    _reserved_ports: set[int] = set()

    def __init__(
        self,
        port: Optional[int] = None,
        profile_dir: Optional[str] = None,
        base_url: str = "",
        blocked_resources: Optional[list[str]] = None,
        incognito: bool = False,
    ):
        self.port = port
        self.profile_dir = profile_dir
        self.base_url = base_url
        self.blocked_resources = blocked_resources or []
        self.incognito = incognito

        self._temp_dir: Optional[str] = None
        self.process: Optional[subprocess.Popen] = None
        self.page: Optional[Page] = None
        self._playwright = None
        self._browser = None
        self._assigned_port: Optional[int] = None
        self._actual_incognito: Optional[bool] = None  # фактический режим запущенного Chrome

    # -----------------------------------------------------------------
    # Вспомогательные методы для работы с портами
    # -----------------------------------------------------------------
    @staticmethod
    def _is_port_free(port: int) -> bool:
        """True, если порт свободен (никто не слушает)."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.1)
            try:
                sock.connect(("127.0.0.1", port))
                return False
            except (ConnectionRefusedError, OSError):
                return True

    @classmethod
    def _find_free_port(cls, start: int = None, end: int = None) -> int:
        """Ищет первый свободный порт в диапазоне, исключая зарезервированные."""
        start = start or cls.PORT_RANGE_START
        end = end or cls.PORT_RANGE_END
        for port in range(start, end + 1):
            if port not in cls._reserved_ports and cls._is_port_free(port):
                return port
        raise RuntimeError(f"Нет свободных портов в диапазоне {start}-{end}")

    @staticmethod
    def _kill_process_on_port(port: int):
        """Принудительно завершает процесс, который слушает указанный порт (Windows)."""
        try:
            result = subprocess.run(
                f"netstat -ano | findstr :{port}",
                capture_output=True,
                text=True,
                shell=True,
            )
            pid_found = False
            for line in result.stdout.splitlines():
                if f":{port}" in line:
                    pid = line.strip().split()[-1]
                    subprocess.run(f"taskkill /F /PID {pid}", shell=True)
                    logger.info("Процесс с PID %s на порту %s завершён", pid, port)
                    pid_found = True
                    time.sleep(0.5)
                    break

            # === ФИКС: если PID не нашли — убиваем все chrome.exe на всякий случай ===
            if not pid_found:
                subprocess.run("taskkill /F /IM chrome.exe", shell=True, capture_output=True)
                logger.warning("Не найден PID на порту %s, убиты все chrome.exe", port)
                time.sleep(1)

        except Exception as e:
            logger.warning("Не удалось принудительно освободить порт %s: %s", port, e)

    # -----------------------------------------------------------------
    # Основные методы
    # -----------------------------------------------------------------
    async def start(self) -> Page:
        # 1. Если уже есть живой процесс — проверяем совместимость режима
        if self.process is not None and self.process.poll() is None:
            if self.page and not self.page.is_closed():
                if self._actual_incognito == self.incognito:
                    logger.info(
                        "BrowserManager: повторно используем браузер на порту %s (incognito=%s)",
                        self._assigned_port,
                        self.incognito,
                    )
                    return self.page
                else:
                    logger.warning(
                        "Режим браузера не совпадает (ожидалось incognito=%s, фактически %s). Пересоздаём.",
                        self.incognito,
                        self._actual_incognito,
                    )
                    await self.stop()

        # 2. Сбрасываем предыдущее состояние (процесс мог умереть)
        if self.process is not None:
            logger.info("Предыдущий процесс Chrome завершился, сбрасываем состояние")
            await self.stop()

        # 3. Атомарный выбор и резервирование порта
        async with self._port_lock:
            if self.port is not None:
                if not self._is_port_free(self.port) or self.port in self._reserved_ports:
                    logger.warning(
                        "Заданный порт %s занят или зарезервирован, пробуем освободить",
                        self.port,
                    )
                    self._kill_process_on_port(self.port)
                    await asyncio.sleep(0.5)
                    if (
                            not self._is_port_free(self.port)
                            or self.port in self._reserved_ports
                    ):
                        logger.warning(
                            "Не удалось освободить порт %s, переходим на автоматический выбор",
                            self.port,
                        )
                        self.port = None

            if self.port is None:
                self.port = self._find_free_port()
                logger.info("Динамически выбран свободный порт %s", self.port)
            else:
                if not self._is_port_free(self.port) or self.port in self._reserved_ports:
                    self.port = self._find_free_port()
                    logger.info("Порт был занят, переключились на %s", self.port)

            self._reserved_ports.add(self.port)
            self._assigned_port = self.port

        # 4. Определяем папку профиля
        if self.incognito:
            self._temp_dir = tempfile.mkdtemp(prefix="chrome_incognito_")
            user_data_dir = self._temp_dir
            logger.info("Запуск Chrome в режиме инкогнито, временный профиль: %s", user_data_dir)
        else:
            if self.profile_dir and self.profile_dir.strip():
                user_data_dir = self.profile_dir
                self._temp_dir = None
                logger.info("Используем профиль: %s", user_data_dir)
            else:
                self._temp_dir = tempfile.mkdtemp(prefix="chrome_temp_")
                user_data_dir = self._temp_dir
                logger.info("Временный профиль (не инкогнито): %s", user_data_dir)

        chrome_args = [
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-translate",
            "--disable-features=TranslateUI,IsolateOrigins,site-per-process,InterestFeedContentSuggestions",
            "--disable-site-isolation-trials",
            "--disable-component-update",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-software-rasterizer",
            "--disable-blink-features=AutomationControlled",
            "--disable-infobars",
            "--disable-notifications",
            "--disable-permissions-api",
            "--force-color-profile=srgb",
            "--metrics-recording-only",
            "--no-service-autorun",
            "--no-sandbox",
            "--password-store=basic",
            "--use-mock-keychain",
            "--window-size=1920,1080",
            "--start-maximized",
        ]
        if self.incognito:
            chrome_args.append("--incognito")

        chrome_path = self._find_chrome_executable()
        logger.info("Запуск Chrome на порту %s (incognito=%s)...", self.port, self.incognito)
        self.process = subprocess.Popen(
            [chrome_path] + chrome_args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )

        # 5. Подключаемся к Chrome через CDP с несколькими попытками
        self._playwright = await async_playwright().start()
        max_retries = 15
        connect_error = None
        for attempt in range(1, max_retries + 1):
            try:
                self._browser = await self._playwright.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{self.port}"
                )
                break
            except Exception as e:
                connect_error = e
                if attempt == max_retries:
                    logger.error(
                        "Не удалось подключиться к Chrome после %d попыток", max_retries
                    )
                    # === ФИКС: принудительная очистка перед raise ===
                    # Сбрасываем process, чтобы следующий start() не думал, что Chrome жив
                    await self.stop()
                    raise RuntimeError(f"Chrome не отвечает на порту {self.port}: {connect_error}")
                logger.info(
                    "Ожидание готовности Chrome (попытка %d/%d)...", attempt, max_retries
                )
                await asyncio.sleep(1)

        # 6. Получаем страницу
        context = (
            self._browser.contexts[0]
            if self._browser.contexts
            else await self._browser.new_context()
        )
        self.page = context.pages[0] if context.pages else await context.new_page()

        if self.blocked_resources:
            await self.page.route("**/*", self._block_resources)

        # Фиксируем фактический режим для последующих проверок
        self._actual_incognito = self.incognito

        logger.info(
            "BrowserManager: браузер на порту %s готов (incognito=%s)",
            self._assigned_port,
            self.incognito,
        )
        return self.page

    async def _block_resources(self, route):
        if any(
            route.request.url.lower().endswith(ext) for ext in self.blocked_resources
        ):
            await route.abort()
        else:
            await route.continue_()

    async def stop(self):
        if self.page:
            try:
                await self.page.close()
            except Exception:
                pass
            self.page = None
        if self._browser:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None
        if self.process:
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except Exception:
                pass
            self.process = None

        # Освобождаем порт из глобального резерва
        if self._assigned_port is not None:
            self._reserved_ports.discard(self._assigned_port)
            logger.info("Порт %s освобождён из резерва", self._assigned_port)

        if self._temp_dir:
            try:
                shutil.rmtree(self._temp_dir, ignore_errors=True)
                logger.info("Временный профиль удалён: %s", self._temp_dir)
            except Exception as e:
                logger.warning("Ошибка удаления временного профиля: %s", e)
            finally:
                self._temp_dir = None

        self._assigned_port = None
        self._actual_incognito = None
        logger.info("BrowserManager: остановлен")

    @staticmethod
    def _find_chrome_executable() -> str:
        paths = [
            "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
            "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
            "C:\\Program Files\\Google\\Chrome Beta\\Application\\chrome.exe",
            "C:\\Program Files\\Chromium\\Application\\chrome.exe",
        ]
        for p in paths:
            if Path(p).exists():
                return p
        result = subprocess.run(
            ["where", "chrome"], capture_output=True, text=True, shell=True
        )
        if result.returncode == 0:
            return result.stdout.strip().splitlines()[0]
        raise FileNotFoundError("Chrome не найден. Укажите путь к chrome.exe.")