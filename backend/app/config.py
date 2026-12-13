from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Киберспортивный портал API"
    app_version: str = "1.0.0"
    environment: str = "development"
    debug: bool = True

    database_url: str = "postgresql://db_user:1111@localhost:5432/esports"
    db_pool_min_size: int = 1
    db_pool_max_size: int = 10

    jwt_secret: str = "change-me-in-production-please"
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 60 * 24
    email_token_ttl_minutes: int = 60 * 24
    reset_token_ttl_minutes: int = 30

    # Anti-bruteforce: N failed attempts inside the window -> 429.
    login_rate_limit: int = 5
    login_rate_window_minutes: int = 15

    cors_origins: str = "*"

    # In development we return verification / reset tokens in the API response
    # instead of sending real emails. Disable in production.
    expose_tokens: bool = True
    require_email_verification: bool = True

    # Optional SMTP. If smtp_host is empty, emails are only logged.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "noreply@esports.local"
    smtp_starttls: bool = True

    @property
    def cors_origins_list(self) -> list[str]:
        if self.cors_origins.strip() == "*":
            return ["*"]
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
