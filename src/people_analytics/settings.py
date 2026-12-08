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
    methodology_version: str = "v2"

    min_group_size: int = Field(default=5, ge=2)
    max_upload_mb: int = Field(default=20, ge=1)
    # Days to keep a copy of an imported file (it contains source employee ids); 0 → no copy.
    import_retention_days: int = Field(default=0, ge=0)

    # Passwords for the demo users created by ``python -m people_analytics.db.seed``.
    # Empty → a random password is generated and shown once.
    demo_hr_password: SecretStr | None = None
    demo_manager_password: SecretStr | None = None
    demo_admin_password: SecretStr | None = None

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
    def logs_dir(self) -> Path:
        return self._under_data("logs")

    @property
    def upload_cache_dir(self) -> Path:
        """Temporary files of the web interface; deleted at every start."""
        return self._under_data("gradio_cache")

    @property
    def lock_path(self) -> Path:
        """Held by the running app, see ``app_lock``."""
        return self._under_data("app.lock")

    @property
    def database_path(self) -> Path:
        """Analytical database (pseudonymised data only)."""
        return self.database_dir / "people_analytics.db"

    @property
    def identity_database_path(self) -> Path:
        """Separate database with the pseudonym ↔ person mapping (TZ §16.2)."""
        return self.database_dir / "identity.db"

    @property
    def methodology_path(self) -> Path:
        return self.methodology_file(self.methodology_version)

    def methodology_file(self, version: str) -> Path:
        return self.config_dir / "methodology" / f"{version}.yaml"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
