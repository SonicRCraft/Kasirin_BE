from pathlib import Path
from typing import List
from urllib.parse import quote_plus

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Application settings loaded from environment variables or backend/.env."""

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    APP_NAME: str = "KiosHub API"
    APP_ENV: str = "development"
    API_V1_PREFIX: str = "/api/v1"

    DATABASE_HOST: str = "localhost"
    DATABASE_PORT: int = 5432
    DATABASE_NAME: str = "kasir"
    DATABASE_USER: str = "postgres"
    DATABASE_PASS: str = ""

    MINIO_URL: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = ""
    MINIO_SECRET_KEY: str = Field(
        default="",
        validation_alias=AliasChoices("MINIO_SECRET_KEY", "MINIO_SECCRET_KEY"),
    )
    MINIO_BUCKET_NAME: str = "kasir"
    MINIO_SECURE: bool = False

    JWT_SECRET_KEY: str = "change-this-secret-key"
    MEDIA_SIGNING_SECRET: str = ""
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    SUPERADMIN_EMAIL: str = "admin@kioshub.id"
    SUPERADMIN_USERNAME: str = "superadmin"
    SUPERADMIN_PASSWORD: str = ""

    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000"
    CORS_ORIGIN_REGEX: str | None = None

    @property
    def database_url(self) -> str:
        user = quote_plus(self.DATABASE_USER)
        password = quote_plus(self.DATABASE_PASS)
        return (
            f"postgresql+pg8000://{user}:{password}"
            f"@{self.DATABASE_HOST}:{self.DATABASE_PORT}/{self.DATABASE_NAME}"
        )

    @property
    def cors_origins_list(self) -> List[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def effective_media_secret(self) -> str:
        return self.MEDIA_SIGNING_SECRET or self.JWT_SECRET_KEY

    def validate_production_security(self) -> None:
        if self.APP_ENV.lower() not in ("production", "staging"):
            return
        if not self.JWT_SECRET_KEY or self.JWT_SECRET_KEY == "change-this-secret-key" or len(self.JWT_SECRET_KEY) < 32:
            raise RuntimeError("SECURITY ERROR: JWT_SECRET_KEY must be set to >= 32 chars in production/staging.")
        if not self.DATABASE_PASS or self.DATABASE_PASS == "changeme":
            raise RuntimeError("SECURITY ERROR: DATABASE_PASS must be configured in production/staging.")
        if not self.MINIO_SECRET_KEY or self.MINIO_SECRET_KEY == "changeme":
            raise RuntimeError("SECURITY ERROR: MINIO_SECRET_KEY must be configured in production/staging.")


settings = Settings()
