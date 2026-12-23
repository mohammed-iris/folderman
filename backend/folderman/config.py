"""Runtime settings, read from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _split_paths(value: str) -> list[Path]:
    return [Path(p.strip()).resolve() for p in value.split(",") if p.strip()]


@dataclass
class Settings:
    # OpenAI-compatible endpoint (LM Studio's local server by default).
    llm_url: str = field(default_factory=lambda: os.environ.get("FOLDERMAN_LLM_URL", "http://host.docker.internal:1234/v1").rstrip("/"))
    # Model id as LM Studio lists it. Empty = use the first loaded model.
    llm_model: str = field(default_factory=lambda: os.environ.get("FOLDERMAN_LLM_MODEL", ""))
    llm_timeout: float = field(default_factory=lambda: float(os.environ.get("FOLDERMAN_LLM_TIMEOUT", "180")))
    # Folders the app is allowed to scan and change. Anything outside is refused.
    roots: list[Path] = field(default_factory=lambda: _split_paths(os.environ.get("FOLDERMAN_ROOTS", "/data")))  # comma-separated
    # Where the database and the human-readable change log live.
    config_dir: Path = field(default_factory=lambda: Path(os.environ.get("FOLDERMAN_CONFIG", "/config")))
    thumbnail_px: int = field(default_factory=lambda: int(os.environ.get("FOLDERMAN_THUMBNAIL_PX", "512")))

    # Optional. When set, the browser asks for it (any user name).
    password: str = field(default_factory=lambda: os.environ.get("FOLDERMAN_PASSWORD", ""))

    @property
    def db_path(self) -> Path:
        return self.config_dir / "folderman.db"

    @property
    def changelog_path(self) -> Path:
        return self.config_dir / "changes.log.jsonl"

    def allowed(self, path: Path) -> bool:
        p = path.resolve()
        return any(p == r or r in p.parents for r in self.roots)
