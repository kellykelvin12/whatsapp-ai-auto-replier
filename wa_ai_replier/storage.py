from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


@dataclass(frozen=True)
class AppPaths:
    root: Path
    data_dir: Path
    contacts_dir: Path
    profiles_dir: Path
    logs_dir: Path
    browser_profile_dir: Path
    config_path: Path
    runtime_state_path: Path


def default_paths(project_root: Path | None = None) -> AppPaths:
    root = project_root or Path(__file__).resolve().parents[1]
    data_dir = root / "data"
    contacts_dir = data_dir / "contact_examples"
    profiles_dir = data_dir / "contact_profiles"
    logs_dir = data_dir / "logs"
    browser_profile_dir = data_dir / "browser_profile"
    return AppPaths(
        root=root,
        data_dir=data_dir,
        contacts_dir=contacts_dir,
        profiles_dir=profiles_dir,
        logs_dir=logs_dir,
        browser_profile_dir=browser_profile_dir,
        config_path=data_dir / "config.json",
        runtime_state_path=data_dir / "runtime_state.json",
    )


def ensure_paths(paths: AppPaths) -> None:
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    paths.contacts_dir.mkdir(parents=True, exist_ok=True)
    paths.profiles_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    paths.browser_profile_dir.mkdir(parents=True, exist_ok=True)


def atomic_write_text(path: Path, text: str) -> None:
    """Write via a temp file in the same folder so a crash cannot truncate the original."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temp_path.write_text(text, encoding="utf-8")
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def sanitize_contact_name(name: str) -> str:
    cleaned = INVALID_FILENAME.sub("_", name).strip().strip(".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        cleaned = "unknown_contact"
    digest = hashlib.sha1(name.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{cleaned[:70]}__{digest}"


class ContactExampleStore:
    def __init__(self, contacts_dir: Path):
        self.contacts_dir = contacts_dir
        self.contacts_dir.mkdir(parents=True, exist_ok=True)

    def example_path(self, contact_name: str) -> Path:
        return self.contacts_dir / f"{sanitize_contact_name(contact_name)}.txt"

    def has_example(self, contact_name: str) -> bool:
        return self.example_path(contact_name).exists()

    def read_example(self, contact_name: str) -> str:
        path = self.example_path(contact_name)
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8", errors="replace")

    def write_example(self, contact_name: str, text: str) -> Path:
        path = self.example_path(contact_name)
        body = text.strip()
        atomic_write_text(path, body + ("\n" if body else ""))
        return path

    def import_example_file(self, contact_name: str, source: Path) -> Path:
        """Import any text file, normalizing the encoding so it always reads back cleanly."""
        raw = Path(source).read_bytes()
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:  # pragma: no cover - latin-1 never fails, kept for safety
            text = raw.decode("utf-8", errors="replace")
        return self.write_example(contact_name, text)

    def delete_example(self, contact_name: str) -> bool:
        path = self.example_path(contact_name)
        if not path.exists():
            return False
        path.unlink()
        return True


@dataclass
class ContactProfile:
    address_as: str = ""
    relationship: str = ""
    my_reply_style: str = ""
    their_message_style: str = ""
    typical_topics: str = ""
    special_instructions: str = ""
    boundaries: str = ""


class ContactProfileStore:
    def __init__(self, profiles_dir: Path):
        self.profiles_dir = profiles_dir
        self.profiles_dir.mkdir(parents=True, exist_ok=True)

    def profile_path(self, contact_name: str) -> Path:
        return self.profiles_dir / f"{sanitize_contact_name(contact_name)}.json"

    def has_profile(self, contact_name: str) -> bool:
        return self.profile_path(contact_name).exists()

    def read_profile(self, contact_name: str) -> ContactProfile:
        path = self.profile_path(contact_name)
        if not path.exists():
            return ContactProfile()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ContactProfile()
        if not isinstance(raw, dict):
            return ContactProfile()
        defaults = ContactProfile()
        values = {
            field_name: str(raw.get(field_name, getattr(defaults, field_name)) or "")
            for field_name in defaults.__dataclass_fields__
        }
        return ContactProfile(**values)

    def write_profile(self, contact_name: str, profile: ContactProfile) -> Path:
        path = self.profile_path(contact_name)
        payload = {
            field_name: str(getattr(profile, field_name, "")).strip()
            for field_name in profile.__dataclass_fields__
        }
        atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False))
        return path

    def is_empty(self, profile: ContactProfile) -> bool:
        return not any(str(getattr(profile, name, "")).strip() for name in profile.__dataclass_fields__)


@dataclass
class ChatRuntime:
    last_replied_fingerprint: str = ""
    reply_timestamps: list[float] = field(default_factory=list)
    muted: bool = False


class RuntimeState:
    """Per-chat runtime memory.

    The GUI thread and the auto-reply worker thread both touch this, so every
    access is guarded by a lock. Read-only queries never create entries, which
    keeps `runtime_state.json` from growing once per scanned chat.
    """

    def __init__(self, path: Path):
        self.path = path
        self.chats: dict[str, ChatRuntime] = {}
        self._lock = threading.RLock()
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        chats = raw.get("chats", {}) if isinstance(raw, dict) else {}
        if not isinstance(chats, dict):
            return
        loaded: dict[str, ChatRuntime] = {}
        for name, value in chats.items():
            if not isinstance(value, dict):
                continue
            timestamps = value.get("reply_timestamps", [])
            loaded[str(name)] = ChatRuntime(
                last_replied_fingerprint=str(value.get("last_replied_fingerprint", "")),
                reply_timestamps=[
                    float(item)
                    for item in (timestamps if isinstance(timestamps, list) else [])
                    if _is_number(item)
                ],
                muted=bool(value.get("muted", False)),
            )
        with self._lock:
            self.chats = loaded

    def save(self) -> None:
        with self._lock:
            payload = {
                "chats": {
                    name: {
                        "last_replied_fingerprint": chat.last_replied_fingerprint,
                        "reply_timestamps": chat.reply_timestamps[-100:],
                        "muted": chat.muted,
                    }
                    for name, chat in self.chats.items()
                    if chat.last_replied_fingerprint or chat.reply_timestamps or chat.muted
                }
            }
        atomic_write_text(self.path, json.dumps(payload, indent=2))

    def chat(self, contact_name: str) -> ChatRuntime:
        """Get or create the entry for a chat. Prefer `peek` for read-only checks."""
        with self._lock:
            if contact_name not in self.chats:
                self.chats[contact_name] = ChatRuntime()
            return self.chats[contact_name]

    def peek(self, contact_name: str) -> ChatRuntime | None:
        with self._lock:
            return self.chats.get(contact_name)

    def was_replied(self, contact_name: str, fingerprint: str) -> bool:
        chat = self.peek(contact_name)
        return bool(chat and chat.last_replied_fingerprint == fingerprint)

    def remember_reply(self, contact_name: str, fingerprint: str) -> None:
        with self._lock:
            chat = self.chat(contact_name)
            chat.last_replied_fingerprint = fingerprint
            chat.reply_timestamps.append(time.time())
            chat.reply_timestamps = chat.reply_timestamps[-100:]
        self.save()

    def remember_seen(self, contact_name: str, fingerprint: str) -> None:
        with self._lock:
            self.chat(contact_name).last_replied_fingerprint = fingerprint
        self.save()

    def is_rate_limited(self, contact_name: str, max_per_hour: int) -> bool:
        if max_per_hour <= 0:
            return False
        with self._lock:
            chat = self.peek(contact_name)
            if not chat:
                return False
            cutoff = time.time() - 3600
            chat.reply_timestamps = [stamp for stamp in chat.reply_timestamps if stamp >= cutoff]
            return len(chat.reply_timestamps) >= max_per_hour

    def is_in_cooldown(self, contact_name: str, cooldown_seconds: int) -> bool:
        if cooldown_seconds <= 0:
            return False
        chat = self.peek(contact_name)
        if not chat or not chat.reply_timestamps:
            return False
        return time.time() - max(chat.reply_timestamps) < cooldown_seconds

    def replies_in_last_hour(self, contact_name: str) -> int:
        chat = self.peek(contact_name)
        if not chat:
            return 0
        cutoff = time.time() - 3600
        return sum(1 for stamp in chat.reply_timestamps if stamp >= cutoff)

    def mute(self, contact_name: str) -> None:
        self.chat(contact_name).muted = True
        self.save()

    def unmute(self, contact_name: str) -> None:
        self.chat(contact_name).muted = False
        self.save()

    def is_muted(self, contact_name: str) -> bool:
        chat = self.peek(contact_name)
        return bool(chat and chat.muted)

    def muted_names(self) -> set[str]:
        with self._lock:
            return {name for name, chat in self.chats.items() if chat.muted}


def message_fingerprint(contact_name: str, messages: list[str]) -> str:
    joined = "\n".join([contact_name, *messages])
    return hashlib.sha256(joined.encode("utf-8", errors="ignore")).hexdigest()


def _is_number(value: Any) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False
