from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Локально читаем .env из корня репозитория, в контейнере всё приходит переменными окружения.
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    database_url: str
    operator_url: str
    webhook_callback_url: str
    webhook_secret: str = Field(min_length=1)
    reconcile_interval_seconds: int = 60
    # Сумма pool_size + max_overflow по всем процессам должна быть меньше max_connections PostgreSQL.
    db_pool_size: int = 5
    db_max_overflow: int = 5


settings = Settings()
