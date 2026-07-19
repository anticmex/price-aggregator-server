"""
Детектор капчи — определяет, заблокирована страница или отдала товары.
Работает на сыром HTML/заголовках, без парсинга DOM.
"""
import re
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class CaptchaDetection:
    captcha_detected: bool
    captcha_type: str = ""  # cloudflare, servicepipe, recaptcha, unknown
    evidence: str = ""  # что именно сработало (для логов)


class CaptchaDetector:
    """
    Сигнатуры капч для российских ритейлеров.
    Расширяется по мере добавления новых сетей.
    """

    # Паттерны в HTML, которые выдают капчу
    HTML_SIGNATURES: list[tuple[str, str]] = [
        # Cloudflare
        ("cloudflare", r"cf-browser-verification"),
        ("cloudflare", r"challenge-platform"),
        ("cloudflare", r"/cdn-cgi/challenge-platform"),
        # Servicepipe (X5 Group)
        ("servicepipe", r"servicepipe"),
        ("servicepipe", r"spipe"),
        ("servicepipe", r"Доступ к сайту временно ограничен"),
        # Google reCAPTCHA
        ("recaptcha", r"g-recaptcha"),
        ("recaptcha", r"recaptcha/api"),
        # Общие
        ("captcha", r"капч"),
        ("captcha", r"captcha"),
        ("captcha", r"проверк[аи] безопасности"),
    ]

    # Заголовки ответа, указывающие на блокировку
    HEADER_SIGNATURES: list[tuple[str, str, str]] = [
        # (ключ_заголовка, значение_или_подстрока, тип_капчи)
        ("server", "cloudflare", "cloudflare"),
        ("cf-ray", "", "cloudflare"),  # любой cf-ray — Cloudflare
        ("x-servicepipe", "", "servicepipe"),
    ]

    # HTTP-статусы, которые почти всегда означают блокировку
    BLOCKED_STATUS_CODES: set[int] = {403, 429, 503}

    @classmethod
    def detect(
        cls,
        html: str,
        status_code: int,
        headers: dict[str, str],
        expected_content_indicator: Optional[str] = None,
    ) -> CaptchaDetection:
        """
        Проверить ответ на наличие капчи.

        html — сырой HTML страницы
        status_code — HTTP-статус ответа
        headers — заголовки ответа (dict)
        expected_content_indicator — подстрока, которая ДОЛЖНА быть на странице
                                     с товарами (например, class="product-card").
                                     Если её нет — это косвенный признак капчи.
        """
        # Уровень 1: HTTP-статус
        if status_code in cls.BLOCKED_STATUS_CODES:
            captcha_type = cls._guess_type_from_status(status_code, headers)
            return CaptchaDetection(
                captcha_detected=True,
                captcha_type=captcha_type,
                evidence=f"HTTP {status_code}",
            )

        # Уровень 2: Заголовки
        for header_key, header_value_substring, captcha_type in cls.HEADER_SIGNATURES:
            header_val = headers.get(header_key, "")
            if header_value_substring:
                if header_value_substring.lower() in header_val.lower():
                    return CaptchaDetection(
                        captcha_detected=True,
                        captcha_type=captcha_type,
                        evidence=f"Заголовок {header_key}: {header_val[:100]}",
                    )
            else:
                # Достаточно наличия заголовка (например, cf-ray)
                if header_val:
                    return CaptchaDetection(
                        captcha_detected=True,
                        captcha_type=captcha_type,
                        evidence=f"Заголовок {header_key} присутствует",
                    )

        # Уровень 3: Сигнатуры в HTML
        html_lower = html.lower()
        for captcha_type, pattern in cls.HTML_SIGNATURES:
            if re.search(pattern, html_lower):
                return CaptchaDetection(
                    captcha_detected=True,
                    captcha_type=captcha_type,
                    evidence=f"Паттерн '{pattern}' найден в HTML",
                )

        # Уровень 4: Отсутствие ожидаемого контента
        if expected_content_indicator:
            if expected_content_indicator.lower() not in html_lower:
                return CaptchaDetection(
                    captcha_detected=True,
                    captcha_type="unknown",
                    evidence=(
                        f"Индикатор контента '{expected_content_indicator}' "
                        f"не найден (статус {status_code}, размер {len(html)} байт)"
                    ),
                )

        return CaptchaDetection(captcha_detected=False)

    @classmethod
    def _guess_type_from_status(
        cls,
        status_code: int,
        headers: dict[str, str],
    ) -> str:
        """Предположить тип капчи по статусу и заголовкам."""
        server = headers.get("server", "").lower()
        if "cloudflare" in server:
            return "cloudflare"
        if status_code == 429:
            return "rate_limit"
        if status_code == 503:
            return "service_unavailable"
        return "unknown"