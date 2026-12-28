from functools import lru_cache
from typing import Literal
from urllib.parse import quote

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Postgres (platform DB)
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "platform"
    postgres_user: str = "platform"
    postgres_password: str = "change-me"

    # Redis (bot state, arq queue)
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_password: str = ""

    # Sales bot
    telegram_bot_token: str = ""
    telegram_owner_ids: str = ""
    support_username: str = "@Netamoz_bot"
    channel_url: str = "https://github.com/mahdikarimi7513k/botsaz"
    miniapp_url: str = ""  # default: https://panel.<base_domain>

    # Provisioner internal API
    provisioner_api_key: str = "change-me"
    provisioner_url: str = "http://provisioner:8000"

    # Field encryption (Fernet key)
    field_encryption_key: str = ""

    # MariaDB node admin (provisioner only)
    mariadb_host: str = "mariadb"
    mariadb_port: int = 3306
    mariadb_provisioner_user: str = "provisioner"
    mariadb_provisioner_password: str = ""

    # Instances
    instance_mode: Literal["polling", "webhook", "tunnel"] = "webhook"  # polling | webhook
    product_image: str = "botsaz/faoxima:1.4.1-0112fa6"
    pasargad_image: str = "botsaz/pasargad:b0c20e6"
    mirza_image: str = "botsaz/mirza:0.9.5-212cad3"
    customerdata_network: str = "botsaz_customerdata"
    base_domain: str = "example.com"
    panel_domain: str = "panel.example.com"

    # Manual top-up instructions shown to users
    manual_card_number: str = ""

    @property
    def owner_ids(self) -> set[int]:
        return {int(x) for x in self.telegram_owner_ids.replace(" ", "").split(",") if x.isdigit()}

    @property
    def database_url(self) -> str:
        pw = quote(self.postgres_password, safe="")
        return f"postgresql+asyncpg://{self.postgres_user}:{pw}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"

    @property
    def redis_url(self) -> str:
        auth = f":{quote(self.redis_password, safe='')}@" if self.redis_password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/0"


@lru_cache
def get_settings() -> Settings:
    return Settings()
