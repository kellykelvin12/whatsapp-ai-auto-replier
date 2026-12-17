from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from .ai_providers import AIProviderError, provider_from_config
from .config import AppConfig
from .prompt_builder import PromptContext, build_messages, looks_like_refusal, speaker_names, strip_speaker_prefix
from .scheduler import is_allowed_now
from .storage import ContactExampleStore, ContactProfileStore, RuntimeState, message_fingerprint
from .whatsapp_driver import WhatsAppDriver, chat_titles_match, latest_incoming_batch, short_error


@dataclass
class ReplyDraft:
    contact_name: str
    incoming_text: str
    reply_text: str
    fingerprint: str
    created_at: float
    # Title WhatsApp actually showed for the opened chat. The fingerprint and the
    # duplicate check are keyed on this, so sending must record it under the same
    # name or the reply would be regenerated on the next poll.
    chat_name: str = ""

    @property
    def state_key(self) -> str:
        return self.chat_name or self.contact_name


class AutoReplyService:
    def __init__(
        self,
        config_getter: Callable[[], AppConfig],
        driver: WhatsAppDriver,
        contact_store: ContactExampleStore,
        profile_store: ContactProfileStore,
        runtime_state: RuntimeState,
        event_callback: Callable[[str, object], None],
    ):
        self.config_getter = config_getter
        self.driver = driver
        self.contact_store = contact_store
        self.profile_store = profile_store
        self.runtime_state = runtime_state
        self.event_callback = event_callback
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._pending_fingerprints: set[str] = set()
        self._last_schedule_log = 0.0
        self._last_idle_log = 0.0
        self._baseline_pending = False

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> bool:
        if self.is_running:
            self._emit("log", "Auto replier is already running.")
            return False
        config = self.config_getter()
        self._baseline_pending = config.safety.ignore_existing_on_start
        self._pending_fingerprints.clear()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="wa-ai-auto-replier", daemon=True)
        self._thread.start()
        self._emit("log", "Auto replier started.")
        self._emit("status", "Running")
        if config.safety.ignore_existing_on_start:
            self._emit("log", "Existing unanswered messages will be ignored; only new incoming messages will trigger replies.")
        if config.safety.auto_send:
            self._emit("log", "Auto-send is ON; replies will be sent automatically.")
        else:
            self._emit("log", "Auto-send is OFF; replies will appear under Pending replies for approval.")
        return True

    def stop(self) -> bool:
        if not self.is_running:
            self._stop_event.set()
            self._emit("status", "Idle")
            return False
        self._stop_event.set()
        self._emit("log", "Auto replier stopping...")
        self._emit("status", "Stopping")
        return True

    def send_draft(self, draft: ReplyDraft, text: str | None = None) -> None:
        config = self.config_getter()
        body = _apply_bot_indicator((text if text is not None else draft.reply_text).strip(), config)
        if not body:
            raise ValueError("The reply is empty; write something before sending.")
        # Hold the browser for the whole open -> verify -> send sequence so the
        # poll loop cannot switch chats underneath us between the checks.
        with self.driver.exclusive():
            self.driver.open_chat(draft.contact_name)
            active_contact = self.driver.get_active_chat_title() or draft.contact_name
            if not self._chat_is_allowed_for_reply(active_contact, config, known_is_group=False, expected_contact=draft.contact_name):
                self._pending_fingerprints.discard(draft.fingerprint)
                self._emit("log", f"Blocked approved draft for {draft.contact_name} by group protection.")
                return
            self.driver.send_message(body, config.safety.typing_delay_seconds)
        self.runtime_state.remember_reply(draft.state_key, draft.fingerprint)
        self._pending_fingerprints.discard(draft.fingerprint)
        self._emit("log", f"Approved reply sent to {draft.contact_name}.")

    def discard_draft(self, draft: ReplyDraft) -> None:
        self._pending_fingerprints.discard(draft.fingerprint)
        self._emit("log", f"Discarded draft for {draft.contact_name}.")

    def _run_loop(self) -> None:
        final_status = "Idle"
        while not self._stop_event.is_set():
            config = self.config_getter()
            try:
                self.run_once(config)
            except Exception as exc:
                message = short_error(exc)
                if _is_browser_session_error(message):
                    self.driver.reset_session()
                    self._emit("log", "WhatsApp browser was closed. Auto replier stopped; use Open QR Login to reopen it.")
                    final_status = "Browser closed"
                    self._stop_event.set()
                    break
                self._emit("log", f"Auto replier error: {message}")
            self._stop_event.wait(max(2, config.whatsapp.poll_seconds))
        self._emit("log", "Auto replier stopped.")
        self._emit("status", final_status)

    def run_once(self, config: AppConfig | None = None) -> None:
        config = config or self.config_getter()
        if not is_allowed_now(config.schedule):
            now = time.time()
            if now - self._last_schedule_log > 300:
                self._emit("log", "Schedule is currently off; waiting.")
                self._last_schedule_log = now
            return

        if not self.driver.ensure_on_whatsapp(timeout=20):
            self._emit("log", "WhatsApp is not linked yet.")
            return

        scan_limit = max(1, config.safety.scan_recent_chats)
        chats = self.driver.get_chats(limit=scan_limit)
        if not chats:
            self._log_idle("No chats were found in WhatsApp Web.")
            return

        if self._baseline_pending:
            self._baseline_pending = False
            self._baseline_existing_messages(chats, config)
            return

        unread_chats = [chat for chat in chats if chat.unread]
        other_chats = [chat for chat in chats if not chat.unread]
        if not unread_chats:
            self._log_idle(
                f"No unread badge found; scanning the latest {len(chats)} chat(s) for new incoming messages."
            )

        handled_any = False
        for chat in [*unread_chats, *other_chats]:
            if self._stop_event.is_set():
                return
            if self._should_ignore_chat(chat.name, config):
                continue
            if self.runtime_state.is_muted(chat.name) or chat.name in set(config.muted_contacts):
                continue
            if chat.is_group and not config.safety.reply_to_groups:
                self._emit("log", f"Skipped group chat: {chat.name}")
                continue
            if self.runtime_state.is_in_cooldown(chat.name, config.safety.cooldown_seconds):
                continue
            if self.runtime_state.is_rate_limited(chat.name, config.safety.max_replies_per_chat_per_hour):
                self._emit("log", f"Rate limit reached for {chat.name}.")
                continue

            try:
                if self._handle_chat(
                    chat.name,
                    config,
                    known_is_group=chat.is_group,
                    was_unread=chat.unread,
                ):
                    handled_any = True
                    if not config.safety.auto_send:
                        break
            except Exception as exc:
                self._emit("log", f"Skipped {chat.name}: {short_error(exc)}")
                continue

        if not handled_any:
            self._log_idle("No chat currently has a latest incoming message that needs a reply.")

    def _handle_chat(
        self,
        contact_name: str,
        config: AppConfig,
        known_is_group: bool = False,
        was_unread: bool = False,
    ) -> bool:
        # Read phase: hold the browser so nothing switches chats between opening
        # and reading. The AI call afterwards runs without the lock, because it
        # can take tens of seconds and would otherwise freeze every GUI action.
        with self.driver.exclusive():
            self.driver.open_chat(contact_name)
            active_contact = self.driver.get_active_chat_title() or contact_name
            if not self._chat_is_allowed_for_reply(active_contact, config, known_is_group, expected_contact=contact_name):
                return False
            messages = self.driver.get_current_messages(limit=40)
        incoming = latest_incoming_batch(messages, config.safety.max_incoming_messages)
        if not incoming:
            if was_unread:
                if not messages:
                    self._emit(
                        "log",
                        f"Unread chat {active_contact} opened, but WhatsApp exposed no readable messages.",
                    )
                else:
                    latest = messages[-1]
                    preview = latest.text.replace("\n", " ")[:80]
                    self._emit(
                        "log",
                        f"Unread chat {active_contact} opened; latest detected message is {latest.sender}: {preview}",
                    )
            return False

        lowered = "\n".join(incoming).lower()
        if any(keyword.lower() in lowered for keyword in config.safety.opt_out_keywords):
            self.runtime_state.mute(active_contact)
            self._emit("log", f"Muted {active_contact} because they used an opt-out keyword.")
            return False

        fingerprint = message_fingerprint(active_contact, incoming)
        if self.runtime_state.was_replied(active_contact, fingerprint):
            if was_unread:
                self._emit("log", f"Ignored duplicate incoming message from {active_contact}.")
            return False
        if fingerprint in self._pending_fingerprints:
            return False

        recent_chat = [
            ("Me" if message.sender == "me" else active_contact, message.text)
            for message in messages[-20:]
        ]
        example_chat = self.contact_store.read_example(contact_name)
        contact_profile = self.profile_store.read_profile(contact_name)
        prompt = build_messages(
            PromptContext(
                biography=config.biography,
                contact_name=active_contact,
                incoming_messages=incoming,
                recent_chat=recent_chat,
                example_chat=example_chat,
                contact_profile=contact_profile,
                safety=config.safety,
            )
        )

        try:
            reply = provider_from_config(config.provider).generate(prompt)
        except AIProviderError as exc:
            self._emit("log", f"AI provider failed for {active_contact}: {exc}")
            return False

        # Models often echo the "Speaker: message" layout of the transcript.
        # Sending that verbatim puts the contact's own name in the message.
        reply = strip_speaker_prefix(reply, speaker_names(active_contact, contact_name, contact_profile))
        if not reply:
            self._emit("log", f"AI returned an empty reply for {active_contact}.")
            return False
        if looks_like_refusal(reply):
            self._emit("log", f"AI declined to reply to {active_contact}; nothing sent.")
            return False

        if config.safety.auto_send:
            # Send phase: re-open and re-verify. The browser may have moved on
            # while the model was generating.
            with self.driver.exclusive():
                self.driver.open_chat(contact_name)
                current_title = self.driver.get_active_chat_title() or contact_name
                if not chat_titles_match(current_title, active_contact):
                    self._emit(
                        "log",
                        f"Reply not sent: chat changed from {active_contact} to {current_title} while the AI was replying.",
                    )
                    return False
                if not self._chat_is_allowed_for_reply(active_contact, config, known_is_group, expected_contact=contact_name):
                    self._emit("log", f"Reply blocked before sending to {active_contact}.")
                    return False
                self.driver.send_message(
                    _apply_bot_indicator(reply, config), config.safety.typing_delay_seconds
                )
            self.runtime_state.remember_reply(active_contact, fingerprint)
            self._emit("log", f"Auto reply sent to {active_contact}.")
            return True

        draft = ReplyDraft(
            contact_name=contact_name,
            incoming_text="\n".join(incoming),
            reply_text=reply,
            fingerprint=fingerprint,
            created_at=time.time(),
            chat_name=active_contact,
        )
        self._pending_fingerprints.add(fingerprint)
        self._emit("draft", draft)
        self._emit("log", f"Draft created for {active_contact}; waiting for approval.")
        return True

    def _emit(self, event_type: str, payload: object) -> None:
        self.event_callback(event_type, payload)

    def _log_idle(self, message: str) -> None:
        now = time.time()
        if now - self._last_idle_log >= 60:
            self._emit("log", message)
            self._last_idle_log = now

    def _chat_is_allowed_for_reply(
        self,
        contact_name: str,
        config: AppConfig,
        known_is_group: bool,
        expected_contact: str = "",
    ) -> bool:
        if config.safety.reply_to_groups:
            return True
        if known_is_group:
            self._emit("log", f"Skipped group chat: {contact_name}")
            return False
        snapshot = self.driver.classify_active_chat(expected_contact or contact_name)
        if snapshot.is_group:
            self.runtime_state.mute(contact_name)
            self._emit(
                "log",
                f"Skipped and muted group chat: {contact_name} ({snapshot.reason}).",
            )
            return False
        if config.safety.strict_group_protection and not snapshot.is_individual:
            self._emit(
                "log",
                f"Skipped {contact_name}: chat type is unknown while strict group protection is on ({snapshot.reason}).",
            )
            return False
        return True

    def _baseline_existing_messages(self, chats, config: AppConfig) -> None:
        marked = 0
        skipped = 0
        ordered_chats = [*([chat for chat in chats if chat.unread]), *([chat for chat in chats if not chat.unread])]
        for chat in ordered_chats:
            if self._stop_event.is_set():
                return
            if self._should_ignore_chat(chat.name, config):
                continue
            if self.runtime_state.is_muted(chat.name) or chat.name in set(config.muted_contacts):
                continue
            if self._baseline_chat(chat.name, config, known_is_group=chat.is_group):
                marked += 1
            else:
                skipped += 1
        self._emit(
            "log",
            f"Baseline complete: ignored existing latest incoming messages in {marked} chat(s).",
        )
        if skipped:
            self._emit("log", f"Baseline skipped {skipped} chat(s) with no incoming message or blocked chat type.")

    def _baseline_chat(self, contact_name: str, config: AppConfig, known_is_group: bool = False) -> bool:
        try:
            with self.driver.exclusive():
                self.driver.open_chat(contact_name)
                active_contact = self.driver.get_active_chat_title() or contact_name
                if not config.safety.reply_to_groups:
                    if known_is_group:
                        return False
                    snapshot = self.driver.classify_active_chat(contact_name)
                    if snapshot.is_group:
                        return False
                    if config.safety.strict_group_protection and not snapshot.is_individual:
                        return False
                messages = self.driver.get_current_messages(limit=40)
            incoming = latest_incoming_batch(messages, config.safety.max_incoming_messages)
            if not incoming:
                return False
            self.runtime_state.remember_seen(active_contact, message_fingerprint(active_contact, incoming))
            return True
        except Exception as exc:
            self._emit("log", f"Baseline skipped {contact_name}: {short_error(exc)}")
            return False

    def _should_ignore_chat(self, contact_name: str, config: AppConfig) -> bool:
        ignored = {_normalize_chat_name(name) for name in config.safety.ignored_chat_names}
        return _normalize_chat_name(contact_name) in ignored


def _normalize_chat_name(value: str) -> str:
    return " ".join(value.strip().lower().split())


def _apply_bot_indicator(body: str, config: AppConfig) -> str:
    safety = config.safety
    if not safety.bot_indicator_enabled:
        return body
    tag = safety.bot_indicator_text.strip()
    if not tag or not body:
        return body
    if safety.bot_indicator_position == "start":
        return f"{tag} {body}"
    return f"{body} {tag}"


def _is_browser_session_error(message: str) -> bool:
    lowered = message.lower()
    markers = (
        "invalid session id",
        "no such window",
        "target window already closed",
        "chrome not reachable",
        "disconnected: not connected to devtools",
        "could not start the whatsapp browser",
        "failed to write prefs file",
        "session not created",
    )
    return any(marker in lowered for marker in markers)
