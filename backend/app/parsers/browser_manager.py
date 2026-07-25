from __future__ import annotations

import asyncio
import glob
import logging
import os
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
    PORT_RANGE_START = 9222
    PORT_RANGE_END = 9271

    _port_lock = asyncio.Lock()
    _reserved_ports: set[int] = set()

    def __init__(
        self,
        port: Optional[int] = None,
        profile_dir: Optional[str] = None,
        base_url: str = "",
        blocked_resources: Optional[list[str]] = None,
        incognito: bool = False,
        proxy: Optional[str] = None,
    ):
        self.port = port
        self.profile_dir = profile_dir
        self.base_url = base_url
        self.blocked_resources = blocked_resources or []
        self.incognito = incognito
        self.proxy = proxy or os.getenv("PROXY_URLS")

        self._temp_dir: Optional[str] = None
        self.process: Optional[subprocess.Popen] = None
        self.page: Optional[Page] = None
        self._playwright = None
        self._browser = None
        self._assigned_port: Optional[int] = None
        self._actual_incognito: Optional[bool] = None

    @staticmethod
    def _is_port_free(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.1)
            try:
                sock.connect(("127.0.0.1", port))
                return False
            except (ConnectionRefusedError, OSError):
                return True

    @classmethod
    def _find_free_port(cls, start: int = None, end: int = None) -> int:
        start = start or cls.PORT_RANGE_START
        end = end or cls.PORT_RANGE_END
        for port in range(start, end + 1):
            if port not in cls._reserved_ports and cls._is_port_free(port):
                return port
        raise RuntimeError(f"Нет свободного порта в диапазоне {start}-{end}")

    @staticmethod
    def _kill_process_on_port(port: int):
        try:
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                result = subprocess.run(
                    f"netstat -ano | findstr :{port}",
                    capture_output=True, text=True, shell=True,
                )
                for line in result.stdout.splitlines():
                    if f":{port}" in line:
                        pid = line.strip().split()[-1]
                        subprocess.run(f"taskkill /F /PID {pid}", shell=True)
                        logger.info("Убит процесс %s на порту %s", pid, port)
                        time.sleep(0.5)
                        break
            else:
                result = subprocess.run(
                    ["lsof", "-t", f"-i:{port}"],
                    capture_output=True, text=True
                )
                if result.returncode == 0:
                    for pid in result.stdout.strip().split():
                        subprocess.run(["kill", "-9", pid], capture_output=True)
                        logger.info("Убит процесс %s на порту %s", pid, port)
                        time.sleep(0.5)
        except Exception as e:
            logger.warning("Ошибка при освобождении порта %s: %s", port, e)

    @staticmethod
    def _clear_singleton_locks(profile_dir: str) -> None:
        if not profile_dir or not os.path.isdir(profile_dir):
            return
        for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            lock_path = os.path.join(profile_dir, lock_name)
            try:
                if os.path.exists(lock_path):
                    os.remove(lock_path)
                    logger.info("Удалён lock-файл: %s", lock_path)
            except Exception as e:
                logger.warning("Не удалось удалить %s: %s", lock_path, e)

    async def start(self) -> Page:
        if self.process is not None and self.process.poll() is None:
            if self.page and not self.page.is_closed():
                if self._actual_incognito == self.incognito:
                    logger.info("BrowserManager: повторное использование порта %s", self._assigned_port)
                    return self.page
                else:
                    logger.warning("Режим инкогнито изменился, перезапуск браузера")
                    await self.stop()

        if self.process is not None:
            await self.stop()

        async with self._port_lock:
            if self.port is not None:
                if not self._is_port_free(self.port) or self.port in self._reserved_ports:
                    self._kill_process_on_port(self.port)
                    await asyncio.sleep(0.5)
                    if not self._is_port_free(self.port) or self.port in self._reserved_ports:
                        self.port = None

            if self.port is None:
                self.port = self._find_free_port()
                logger.info("Назначен порт %s", self.port)
            else:
                if not self._is_port_free(self.port) or self.port in self._reserved_ports:
                    self.port = self._find_free_port()

            self._reserved_ports.add(self.port)
            self._assigned_port = self.port

        if self.incognito:
            self._temp_dir = tempfile.mkdtemp(prefix="chrome_incognito_")
            user_data_dir = self._temp_dir
            logger.info("Инкогнито-режим, временный профиль: %s", user_data_dir)
        else:
            if self.profile_dir and self.profile_dir.strip():
                user_data_dir = self.profile_dir
                self._temp_dir = None
                logger.info("Используется постоянный профиль: %s", user_data_dir)
            else:
                self._temp_dir = tempfile.mkdtemp(prefix="chrome_temp_")
                user_data_dir = self._temp_dir
                logger.info("Временный профиль: %s", user_data_dir)

        if not self.incognito and user_data_dir:
            self._clear_singleton_locks(user_data_dir)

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
            "--disable-dbus",
            "--password-store=basic",
            "--use-mock-keychain",
            "--window-size=1920,1080",
            "--start-maximized",
            "--headless",
            "--disable-setuid-sandbox",
            "--disable-gpu-sandbox",
            "--no-zygote",
            "--user-agent=Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        ]
        if self.proxy:
            chrome_args.append(f"--proxy-server={self.proxy}")
            chrome_args.append("--proxy-bypass-list=<-loopback>")
        if self.incognito:
            chrome_args.append("--incognito")

        chrome_path = self._find_chrome_executable()
        logger.info("Запуск Chrome на порту %s ...", self.port)
        self.process = subprocess.Popen(
            [chrome_path] + chrome_args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )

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
                    logger.error("Не удалось подключиться к Chrome после %d попыток", max_retries)
                    await self.stop()
                    raise RuntimeError(f"Chrome не ответил на порту {self.port}: {connect_error}")
                logger.info("Ожидание запуска Chrome (попытка %d/%d)...", attempt, max_retries)
                await asyncio.sleep(1)

        context = (
            self._browser.contexts[0]
            if self._browser.contexts
            else await self._browser.new_context()
        )
        self.page = context.pages[0] if context.pages else await context.new_page()

        if self.blocked_resources:
            await self.page.route("**/*", self._block_resources)

        self._actual_incognito = self.incognito

        logger.info("BrowserManager: браузер готов на порту %s", self._assigned_port)
        return self.page

    async def _block_resources(self, route):
        if any(route.request.url.lower().endswith(ext) for ext in self.blocked_resources):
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

        if self._assigned_port is not None:
            self._reserved_ports.discard(self._assigned_port)
            logger.info("Порт %s освобождён", self._assigned_port)

        if self._temp_dir:
            try:
                shutil.rmtree(self._temp_dir, ignore_errors=True)
            except Exception as e:
                logger.warning("Ошибка при удалении временного профиля: %s", e)
            finally:
                self._temp_dir = None

        self._assigned_port = None
        self._actual_incognito = None
        logger.info("BrowserManager: остановлен")

    @staticmethod
    def _find_chrome_executable() -> str:
        linux_paths = [
            "/app/ms-playwright/chromium-*/chrome-linux64/chrome",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
        ]
        for p in linux_paths:
            matches = glob.glob(p)
            if matches:
                return matches[0]

        win_paths = [
            r"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
            r"C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
            r"C:\\Program Files\\Chromium\\Application\\chrome.exe",
        ]
        for p in win_paths:
            if Path(p).exists():
                return p

        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            result = subprocess.run(
                ["where", "chrome"], capture_output=True, text=True, shell=True
            )
            if result.returncode == 0:
                return result.stdout.strip().splitlines()[0]

        raise FileNotFoundError("Chrome не найден. Установите Chromium или Google Chrome.")
