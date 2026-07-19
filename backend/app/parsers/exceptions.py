class ParserError(Exception):
    """Базовое исключение парсера."""
    error_type: str = "unknown"

class DeliveryNotAvailableError(ParserError):
    """Доставка на выбранный адрес недоступна."""
    error_type = "delivery_not_available"

class CaptchaDetectedError(ParserError):
    """Обнаружена капча."""
    error_type = "captcha"

class StoreNotFoundError(ParserError):
    """Магазин не найден."""
    error_type = "store_not_found"

class NetworkError(ParserError):
    """Сетевая ошибка."""
    error_type = "network"