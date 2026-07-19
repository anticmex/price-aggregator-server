from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # База данных
    database_url: str = "postgresql+asyncpg://postgres:dev_password@localhost:5432/price_aggregator"
    redis_url: str = "redis://localhost:6379/0"
    secret_key: str = "dev_dev_secret_key_123"
    dadata_api_key: str = "f0fd534ac7d6c91fdbb16d4e14208b81ae95994c"   # API-ключ DaData (https://dadata.ru)


    # Парсеры
    parser_requests_per_second: float = 2.0
    parser_max_retries: int = 3
    parser_retry_base_delay: float = 1.0
    parser_fallback_threshold: int = 0
    parser_httpx_timeout: float = 30.0
    parser_playwright_timeout: float = 60000  # миллисекунд
    parser_playwright_headless: bool = True

    # Парсинг магазинов (временное отключение)
    enable_store_parsing: bool = False

    # Auchan API-first парсер
    auchan_api_base_url: str = "https://www.auchan.ru"
    auchan_api_concurrency: int = 5
    auchan_api_per_page: int = 100
    auchan_api_page_delay: float = 0.3
    auchan_api_page_jitter: float = 0.3
    auchan_api_category_delay: float = 1.0
    auchan_api_category_jitter: float = 0.5
    auchan_api_region_delay: float = 5.0
    auchan_api_region_jitter: float = 2.0
    auchan_api_health_check_interval: int = 1800  # 30 мин
    auchan_api_lock_ttl: int = 60
    auchan_api_lock_extend_interval: int = 30
    auchan_api_max_failures: int = 3
    auchan_api_data_ttl_hours: int = 6
    auchan_default_merchant_id: str = "1"

    # Прокси (через запятую, например: "http://user:pass@host:port,http://host2:port")
    proxy_urls: str = ""
    proxy_rotation_strategy: str = "round_robin"  # round_robin | random

    # Ротация User-Agent
    user_agents: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36,"
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36,"
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:126.0) Gecko/20100101 Firefox/126.0,"
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15,"
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
    )

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"

    @property
    def proxy_list(self) -> list[str]:
        if not self.proxy_urls:
            return []
        return [p.strip() for p in self.proxy_urls.split(",") if p.strip()]

    @property
    def user_agent_list(self) -> list[str]:
        return [ua.strip() for ua in self.user_agents.split(",") if ua.strip()]


settings = Settings()