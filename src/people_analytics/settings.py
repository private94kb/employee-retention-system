"""Application settings loaded from environment variables / `.env` (prefix ``PA_``)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PA_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    pseudonym_secret: SecretStr = SecretStr("change-me")
    backup_key: SecretStr | None = None

    data_dir: Path = Path("data")
    config_dir: Path = PROJECT_ROOT / "config"
    methodology_version: str = "v1"

    min_group_size: int = Field(default=5, ge=2)
    max_upload_mb: int = Field(default=20, ge=1)

    llm_provider: str = "none"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = ""

    def _under_data(self, name: str) -> Path:
        base = self.data_dir if self.data_dir.is_absolute() else PROJECT_ROOT / self.data_dir
        return base / name

    @property
    def database_dir(self) -> Path:
        return self._under_data("database")

    @property
    def imports_dir(self) -> Path:
        return self._under_data("imports")

    @property
    def exports_dir(self) -> Path:
        return self._under_data("exports")

    @property
    def backups_dir(self) -> Path:
        return self._under_data("backups")

    @property
    def models_dir(self) -> Path:
        return self._under_data("models")

    @property
    def methodology_path(self) -> Path:
        return self.config_dir / "methodology" / f"{self.methodology_version}.yaml"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
