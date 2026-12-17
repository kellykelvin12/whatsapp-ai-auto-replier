from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .storage import atomic_write_text


CONFIG_VERSION = 1

THEMES = ("system", "light", "dark")
BROWSERS = ("chrome", "edge")


@dataclass
class ProviderConfig:
    provider: str = "ollama"
    model: str = ""
    api_key: str = ""
    base_url: str = "http://localhost:11434"
    temperature: float = 0.4
    max_tokens: int = 350
    request_timeout_seconds: int = 240


@dataclass
class ScheduleWindow:
    enabled: bool = False
    days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    start_time: str = "08:00"
    end_time: str = "22:00"


@dataclass
class SafetySettings:
    auto_send: bool = False
    reply_to_groups: bool = False
    strict_group_protection: bool = True
    ignore_existing_on_start: bool = True
    disclose_ai: bool = True
    cooldown_seconds: int = 60
    max_replies_per_chat_per_hour: int = 12
    scan_recent_chats: int = 25
    typing_delay_seconds: float = 1.0
    max_incoming_messages: int = 4
    ignored_chat_names: list[str] = field(
        default_factory=lambda: [
            "Meta AI",
            "WhatsApp Business",
            "Instagram",
        ]
    )
    opt_out_keywords: list[str] = field(
        default_factory=lambda: [
            "stop auto",
            "stop ai",
            "human only",
            "don't auto reply",
            "dont auto reply",
        ]
    )
    bot_indicator_enabled: bool = False
    bot_indicator_text: str = "🤖"
    bot_indicator_position: str = "end"  # "start" or "end"


@dataclass
class WhatsAppConfig:
    browser: str = "chrome"
    profile_dir: str = "data/browser_profile"
    poll_seconds: int = 8


@dataclass
class AppConfig:
    version: int = CONFIG_VERSION
    first_run_complete: bool = False
    theme: str = "system"
    biography: str = ""
    provider: ProviderConfig = field(default_factory=ProviderConfig)
    schedule: ScheduleWindow = field(default_factory=ScheduleWindow)
    safety: SafetySettings = field(default_factory=SafetySettings)
    whatsapp: WhatsAppConfig = field(default_factory=WhatsAppConfig)
    muted_contacts: list[str] = field(default_factory=list)


def _coerce_value(default: Any, value: Any) -> Any:
    """Coerce a loaded JSON value to the type of the dataclass default.

    A hand-edited config.json (or one written by an older version) can hold
    strings where numbers belong; without this the GUI would crash on load.
    """
    if isinstance(default, bool):
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    if isinstance(default, int):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default
    if isinstance(default, float):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, list):
        if not isinstance(value, list):
            return list(default)
        if default and isinstance(default[0], int):
            return [int(item) for item in value if _looks_numeric(item)]
        return [str(item) for item in value]
    if isinstance(default, str):
        return str(value) if value is not None else default
    return value


def _looks_numeric(value: Any) -> bool:
    try:
        int(value)
        return True
    except (TypeError, ValueError):
        return False


def _coerce_dataclass(cls: type, value: dict[str, Any] | None):
    defaults = cls()
    merged = asdict(defaults)
    if not isinstance(value, dict):
        return cls(**merged)
    for key, item in value.items():
        if key in merged:
            merged[key] = _coerce_value(merged[key], item)
    return cls(**merged)


def config_from_dict(raw: dict[str, Any]) -> AppConfig:
    config = AppConfig()
    config.version = _coerce_value(CONFIG_VERSION, raw.get("version", CONFIG_VERSION))
    config.first_run_complete = _coerce_value(False, raw.get("first_run_complete", False))
    theme = str(raw.get("theme", config.theme)).strip().lower()
    config.theme = theme if theme in THEMES else "system"
    config.biography = str(raw.get("biography", "") or "")
    config.provider = _coerce_dataclass(ProviderConfig, raw.get("provider"))
    config.schedule = _coerce_dataclass(ScheduleWindow, raw.get("schedule"))
    config.safety = _coerce_dataclass(SafetySettings, raw.get("safety"))
    config.whatsapp = _coerce_dataclass(WhatsAppConfig, raw.get("whatsapp"))
    muted = raw.get("muted_contacts", [])
    config.muted_contacts = [str(item) for item in muted] if isinstance(muted, list) else []
    return clamp_config(config)


def clamp_config(config: AppConfig) -> AppConfig:
    """Keep every tunable inside a range the app can actually run with."""
    provider = config.provider
    provider.temperature = min(2.0, max(0.0, provider.temperature))
    provider.max_tokens = min(8000, max(16, provider.max_tokens))
    provider.request_timeout_seconds = min(900, max(30, provider.request_timeout_seconds))

    safety = config.safety
    safety.cooldown_seconds = max(0, safety.cooldown_seconds)
    safety.max_replies_per_chat_per_hour = max(0, safety.max_replies_per_chat_per_hour)
    safety.scan_recent_chats = min(500, max(1, safety.scan_recent_chats))
    safety.typing_delay_seconds = min(30.0, max(0.0, safety.typing_delay_seconds))
    safety.max_incoming_messages = min(20, max(1, safety.max_incoming_messages))

    config.whatsapp.poll_seconds = min(600, max(2, config.whatsapp.poll_seconds))
    if config.whatsapp.browser.strip().lower() not in BROWSERS:
        config.whatsapp.browser = "chrome"

    config.schedule.days = sorted({day for day in config.schedule.days if 0 <= day <= 6})
    if not config.schedule.days:
        config.schedule.days = [0, 1, 2, 3, 4, 5, 6]
    return config


def load_config(path: Path) -> AppConfig:
    if not path.exists():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return AppConfig()
    if not isinstance(raw, dict):
        return AppConfig()
    return config_from_dict(raw)


def save_config(path: Path, config: AppConfig) -> None:
    clamp_config(config)
    config.version = CONFIG_VERSION
    atomic_write_text(path, json.dumps(asdict(config), indent=2, ensure_ascii=False))
