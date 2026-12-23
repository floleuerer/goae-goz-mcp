"""Configuration for the GOÄ & GOZ MCP server."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from .goae.db import get_default_db_path as get_default_goae_db_path
from .goz.db import get_default_db_path as get_default_goz_db_path


class Settings(BaseSettings):
    """Configuration for the unified GOÄ + GOZ MCP server."""

    goae_db_path: Path | None = None
    goz_db_path: Path | None = None

    # Server settings
    transport: Literal["streamable-http", "stdio"] = "streamable-http"
    host: str = "0.0.0.0"
    port: int = 8000
    mcp_path: str = "/mcp"
    mcp_stateless: bool = True
    debug: bool = False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def resolved_goae_db_path(self) -> Path:
        return self.goae_db_path if self.goae_db_path is not None else get_default_goae_db_path()

    def resolved_goz_db_path(self) -> Path:
        return self.goz_db_path if self.goz_db_path is not None else get_default_goz_db_path()


settings = Settings()
