"""Configuration paths and merge order."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeVar

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore


DEFAULTS: dict[str, Any] = {
    "storage": "global",  # global | project
    "default_session_mode": "script",
    "export_on_close": True,
    "identity_required": False,
    "identity_export_pii": False,
    "identity_redact_fields": ["email", "name", "phone"],
}


_C = TypeVar("_C", bound=str)
Bound = Literal["> 0", ">= 0"]


def require_choice(where: str, value: object, choices: tuple[_C, ...]) -> _C:
    """``value`` when it is one of ``choices``, else a ValueError naming ``where``."""
    for choice in choices:
        if value == choice:
            return choice
    raise ValueError(f"{where} must be one of {', '.join(choices)}, got {value!r}")


def require_number(where: str, value: object, *, bound: Bound | None = None) -> float:
    """``value`` as a float when it is a finite number within ``bound``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{where} must be a finite number, got {value!r}")
    if (bound == "> 0" and value <= 0) or (bound == ">= 0" and value < 0):
        raise ValueError(f"{where} must be {bound}, got {value!r}")
    return float(value)


def require_int(where: str, value: object, *, minimum: int | None = None) -> int:
    """``value`` when it is an integer (not a bool) of at least ``minimum``."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or (minimum is not None and value < minimum)
    ):
        floor = "" if minimum is None else f" >= {minimum}"
        raise ValueError(f"{where} must be an integer{floor}, got {value!r}")
    return value


def require_str(where: str, value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{where} must be a string, got {value!r}")
    return value


ResourceBackend = Literal["memory", "file"]
RESOURCE_BACKENDS: tuple[ResourceBackend, ...] = ("memory", "file")


@dataclass(frozen=True)
class ResourceSettings:
    """The ``resources`` config block. Keys left unset keep these defaults."""

    backend: ResourceBackend = "memory"
    max_ttl_seconds: float = 300.0
    max_wait_seconds: float = 10.0
    poll_interval_seconds: float = 0.1
    escalation_threshold: int = 5
    escalation_window_seconds: float = 60.0

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> ResourceSettings:
        base = cls()
        return cls(
            backend=require_choice(
                "resources.backend", raw.get("backend", base.backend), RESOURCE_BACKENDS
            ),
            max_ttl_seconds=_setting_seconds(raw, "max_ttl_seconds", base.max_ttl_seconds),
            max_wait_seconds=_setting_seconds(
                raw, "max_wait_seconds", base.max_wait_seconds, bound=">= 0"
            ),
            poll_interval_seconds=_setting_seconds(
                raw, "poll_interval_seconds", base.poll_interval_seconds
            ),
            escalation_threshold=require_int(
                "resources.escalation_threshold",
                raw.get("escalation_threshold", base.escalation_threshold),
                minimum=1,
            ),
            escalation_window_seconds=_setting_seconds(
                raw, "escalation_window_seconds", base.escalation_window_seconds
            ),
        )


def _setting_seconds(
    raw: Mapping[str, object], key: str, default: float, *, bound: Bound = "> 0"
) -> float:
    return require_number(f"resources.{key}", raw.get(key, default), bound=bound)


def user_home() -> Path:
    return Path(os.environ.get("AURA_HOME", Path.home() / ".aura"))


@dataclass
class AuraConfig:
    """Merged configuration: defaults → global → project → overrides."""

    home: Path = field(default_factory=user_home)
    project_dir: Path | None = None
    values: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.values:
            self.values = self.load()

    def resource_settings(self) -> ResourceSettings:
        raw = self.values.get("resources")
        if raw is None:
            return ResourceSettings()
        if not isinstance(raw, Mapping):
            raise ValueError(f"resources must be a mapping, got {raw!r}")
        return ResourceSettings.from_mapping(raw)

    @property
    def project_aura_dir(self) -> Path | None:
        if self.project_dir is None:
            return None
        return self.project_dir / ".aura"

    def load(self, project_dir: Path | None = None) -> dict[str, Any]:
        merged = dict(DEFAULTS)
        global_file = self.home / "config.yaml"
        if global_file.is_file() and yaml is not None:
            merged.update(_read_yaml(global_file))
        proj = project_dir or self.project_dir
        if proj is not None:
            project_file = proj / "aura.project.yaml"
            if project_file.is_file() and yaml is not None:
                merged.update(_read_yaml(project_file))
        return merged

    def _storage_dir(self, name: str = "") -> Path:
        """``name`` under the storage root (project ``.aura`` or home), created if missing."""
        base = (
            self.project_aura_dir
            if self.values.get("storage") == "project" and self.project_aura_dir
            else self.home
        )
        path = base / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def registry_dir(self) -> Path:
        return self._storage_dir("agents")

    def sessions_dir(self) -> Path:
        return self._storage_dir("sessions")

    def locks_dir(self) -> Path:
        return self._storage_dir("locks")

    def state_file(self) -> Path:
        return self._storage_dir() / "registry_state.json"


_config: AuraConfig | None = None


def configure(project_dir: str | Path | None = None, **overrides: Any) -> AuraConfig:
    """Set global config. Call once at app startup if needed."""
    global _config
    proj = Path(project_dir).resolve() if project_dir else None
    cfg = AuraConfig(project_dir=proj)
    cfg = _apply_persisted_project(cfg)
    cfg.values.update(overrides)
    _config = cfg
    return cfg


def get_config() -> AuraConfig:
    global _config
    if _config is None:
        _config = AuraConfig()
        _config = _apply_persisted_project(_config)
    return _config


def _read_yaml(path: Path) -> dict[str, Any]:
    if yaml is None:
        return {}
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return dict(data) if isinstance(data, dict) else {}


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    if yaml is None:  # pragma: no cover
        raise RuntimeError("pyyaml is required to write config files")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)


def global_config_path(home: Path | None = None) -> Path:
    return (home or user_home()) / "config.yaml"


def project_config_path(project_dir: Path) -> Path:
    return project_dir / "aura.project.yaml"


def save_global_config(updates: dict[str, Any], home: Path | None = None) -> Path:
    path = global_config_path(home)
    merged = _read_yaml(path) if path.is_file() else {}
    merged.update(updates)
    _write_yaml(path, merged)
    return path


def save_project_config(updates: dict[str, Any], project_dir: Path) -> Path:
    path = project_config_path(project_dir)
    merged = _read_yaml(path) if path.is_file() else {}
    merged.update(updates)
    _write_yaml(path, merged)
    return path


def config_sources(cfg: AuraConfig | None = None) -> list[tuple[str, Path, bool]]:
    """Return (label, path, loaded) for each config layer."""
    cfg = cfg or get_config()
    layers: list[tuple[str, Path, bool]] = []
    global_path = global_config_path(cfg.home)
    layers.append(("global", global_path, global_path.is_file()))
    if cfg.project_dir is not None:
        proj_path = project_config_path(cfg.project_dir)
        layers.append(("project", proj_path, proj_path.is_file()))
    return layers


def _apply_persisted_project(cfg: AuraConfig) -> AuraConfig:
    if cfg.project_dir is not None:
        return cfg
    persisted = cfg.values.get("project_dir")
    if not persisted:
        return cfg
    cfg.project_dir = Path(str(persisted)).expanduser().resolve()
    cfg.values = cfg.load(project_dir=cfg.project_dir)
    return cfg


def reload_config(project_dir: str | Path | None = None, **overrides: Any) -> AuraConfig:
    """Reset and rebuild global config (after YAML writes)."""
    global _config
    _config = None
    return configure(project_dir=project_dir, **overrides)
