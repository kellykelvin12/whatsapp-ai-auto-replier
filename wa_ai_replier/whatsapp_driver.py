from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

try:
    import pyperclip
except ImportError:  # pragma: no cover - optional runtime fallback
    pyperclip = None

try:
    from PIL import Image
except ImportError:  # pragma: no cover - optional runtime fallback
    Image = None

from selenium import webdriver
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException, WebDriverException
from selenium.webdriver import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


WHATSAPP_URL = "https://web.whatsapp.com/"
WHATSAPP_ORIGIN = "https://web.whatsapp.com"


# Shared JavaScript for reading the conversation header. Both the title getter
# and the group classifier inject this, so they can never disagree about which
# header is the conversation one or what the chat is called.
#
# Two real-world traps this handles:
#   * The avatar renders the contact's initials as the first text in the header
#     ("SS" for "samantha once called"), so reading innerText line 1 gives the
#     initials. Its subtree is excluded by DOM position, not by text matching,
#     so a chat genuinely named "SS" still works.
#   * In a Community the only span[title] sits on the subgroup switcher
#     ("Announcements"), not the chat name, so preferring span[title] picked the
#     subgroup. The name now comes from document order, and span[title] is used
#     only to un-truncate the name it already found.
_HEADER_JS = r"""
function conversationHeader() {
  const footer = document.querySelector('footer');
  if (footer) {
    const footerRect = footer.getBoundingClientRect();
    const headers = Array.from(document.querySelectorAll('header'))
      .map((header) => ({ header, rect: header.getBoundingClientRect() }))
      .filter((item) => item.rect.width > 100 && item.rect.height > 20)
      .map((item) => {
        const horizontalOverlap =
          Math.min(item.rect.right, footerRect.right) - Math.max(item.rect.left, footerRect.left);
        const verticalDistance = Math.abs(item.rect.bottom - footerRect.top);
        return Object.assign({}, item, { horizontalOverlap, verticalDistance });
      })
      .filter((item) => item.horizontalOverlap > Math.min(120, footerRect.width * 0.45))
      .sort((a, b) => a.verticalDistance - b.verticalDistance);
    if (headers.length) {
      return headers[0].header;
    }
  }
  const message = document.querySelector('div.message-in, div.message-out');
  if (message) {
    let current = message.parentElement;
    while (current && current !== document.body) {
      const headers = Array.from(current.querySelectorAll('header'));
      if (headers.length) {
        return headers[headers.length - 1];
      }
      current = current.parentElement;
    }
  }
  const headers = Array.from(document.querySelectorAll('header'));
  return headers.length ? headers[Math.min(1, headers.length - 1)] : null;
}

// 'wa-wordmark' is the WhatsApp logo. It surfaces when a non-conversation pane
// is open (Meta AI, for one), and must never be mistaken for a chat name.
var BAD_LINE = /^(updates in status|profile\s*details|click here|contact info|group info|last seen\b.*|online|typing\.*|participants|members|official whatsapp account|add to list|today|yesterday|wa-wordmark|\d{1,2}:\d{2}(\s*[ap]m)?)$/i;

// The avatar button, whose initials would otherwise read as the chat name.
function avatarElements(header) {
  const found = [];
  for (const element of header.querySelectorAll('[title], [aria-label], [role="button"]')) {
    const label = ((element.getAttribute('title') || '') + ' ' +
                   (element.getAttribute('aria-label') || '')).toLowerCase();
    if (/profile\s*details|contact info|group info/.test(label)) {
      found.push(element);
      continue;
    }
    // Fallback for other locales: a tiny button holding 1-3 characters.
    const text = (element.innerText || '').trim();
    const rect = element.getBoundingClientRect();
    if (text && text.length <= 3 && rect.width > 0 && rect.width <= 80 && rect.height <= 80) {
      found.push(element);
    }
  }
  return found;
}

// Text fragments in document order, skipping excluded subtrees and hidden nodes.
function headerTextLines(header, excluded) {
  const lines = [];
  function isExcluded(node) {
    return excluded.some((item) => item === node || item.contains(node));
  }
  function walk(node) {
    if (node.nodeType === 3) {
      const text = (node.textContent || '').trim();
      if (text && lines[lines.length - 1] !== text) {
        lines.push(text);
      }
      return;
    }
    if (node.nodeType !== 1 || isExcluded(node)) {
      return;
    }
    const style = window.getComputedStyle(node);
    if (style.display === 'none' || style.visibility === 'hidden') {
      return;
    }
    for (const child of node.childNodes) {
      walk(child);
    }
  }
  walk(header);
  return lines;
}

function normalizeTitle(value) {
  return String(value || '').replace(/…/g, '').replace(/\.{3,}$/, '').trim().toLowerCase();
}

// A visible name may be truncated with an ellipsis while the title attribute
// holds the full text. Upgrade only when the element IS the name we picked.
function untruncate(header, chosen, excluded) {
  if (!chosen) {
    return chosen;
  }
  for (const element of header.querySelectorAll('span[title], div[title]')) {
    if (excluded.some((item) => item === element || item.contains(element))) {
      continue;
    }
    const attribute = (element.getAttribute('title') || '').trim();
    const text = (element.innerText || element.textContent || '').trim();
    if (!attribute || BAD_LINE.test(attribute)) {
      continue;
    }
    if (normalizeTitle(text) === normalizeTitle(chosen) && attribute.length >= chosen.length) {
      return attribute;
    }
  }
  return chosen;
}

function headerInfo() {
  const header = conversationHeader();
  if (!header) {
    return null;
  }
  const excluded = avatarElements(header);
  const allLines = headerTextLines(header, excluded);
  const lines = allLines.filter((line) => !BAD_LINE.test(line));
  const title = untruncate(header, lines[0] || '', excluded);
  const subtitle = lines.slice(1).join(' ');
  const labels = Array.from(header.querySelectorAll('[aria-label]'))
    .map((element) => element.getAttribute('aria-label') || '')
    .join(' ');
  const attributes = Array.from(header.querySelectorAll('[data-icon], [data-testid], [aria-label]'))
    .map((element) => [
      element.getAttribute('data-icon') || '',
      element.getAttribute('data-testid') || '',
      element.getAttribute('aria-label') || ''
    ].join(' '))
    .join(' ');
  return { title, subtitle, lines, allLines, labels, attributes };
}
"""


def serialized(method):
    """Run the method while holding the driver's action lock.

    Selenium sessions are not safe for concurrent use. The GUI fires background
    threads for user actions while the auto-reply worker drives the same browser,
    so every browser-touching entry point takes this lock.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._action_lock:
            return method(self, *args, **kwargs)

    return wrapper


@dataclass
class ChatSummary:
    name: str
    unread: bool = False
    last_message: str = ""
    is_group: bool = False


@dataclass
class ChatMessage:
    sender: str
    text: str
    timestamp: str = ""


@dataclass
class ChatSafetySnapshot:
    title: str = ""
    subtitle: str = ""
    is_group: bool = False
    is_individual: bool = False
    reason: str = "unknown"


class WhatsAppDriver:
    def __init__(
        self,
        profile_dir: Path,
        browser: str = "chrome",
        logger: Callable[[str], None] | None = None,
    ):
        self.profile_dir = Path(profile_dir)
        self.browser = browser
        self.logger = logger or (lambda message: None)
        self.driver = None
        self._lifecycle_lock = threading.RLock()
        self._action_lock = threading.RLock()

    @contextmanager
    def exclusive(self):
        """Hold the browser for a multi-step sequence (open chat, read, send)."""
        with self._action_lock:
            yield self

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._session_is_alive():
                return
            self._discard_driver()
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            try:
                if self.browser.lower() == "edge":
                    options = webdriver.EdgeOptions()
                    options.add_argument(f"--user-data-dir={self.profile_dir.resolve()}")
                    options.add_argument("--disable-notifications")
                    options.add_argument("--start-maximized")
                    options.add_argument("--no-first-run")
                    self.driver = webdriver.Edge(options=options)
                else:
                    options = webdriver.ChromeOptions()
                    options.add_argument(f"--user-data-dir={self.profile_dir.resolve()}")
                    options.add_argument("--disable-notifications")
                    options.add_argument("--start-maximized")
                    options.add_argument("--no-first-run")
                    options.add_argument("--no-default-browser-check")
                    self.driver = webdriver.Chrome(options=options)
            except WebDriverException as exc:
                self.driver = None
                detail = short_error(exc)
                raise RuntimeError(
                    "Could not start the WhatsApp browser. Close any Chrome/Edge window opened by this app, "
                    f"then try again. Browser detail: {detail}"
                ) from exc

    def close(self) -> None:
        with self._lifecycle_lock:
            self._discard_driver()

    def reset_session(self) -> None:
        with self._lifecycle_lock:
            self._discard_driver()

    def _session_is_alive(self) -> bool:
        if not self.driver:
            return False
        try:
            _ = self.driver.current_url
            return True
        except WebDriverException:
            return False

    def _discard_driver(self) -> None:
        driver = self.driver
        self.driver = None
        if not driver:
            return
        try:
            driver.quit()
        except WebDriverException:
            # A broken WebDriver session (e.g. "invalid session id") can make
            # quit() fail before chromedriver finishes tearing down the
            # browser process it spawned, leaving an orphaned Chrome/Edge
            # process that still holds every file in profile_dir locked.
            pass
        self._kill_orphaned_browser_process()

    def _kill_orphaned_browser_process(self) -> None:
        """Best-effort cleanup for browser processes quit() failed to reap.

        Targets only processes whose command line references this exact
        profile_dir, so it can never touch the user's own regular browser
        windows. Windows-only; a silent no-op everywhere else.
        """
        if os.name != "nt":
            return
        process_name = "msedge.exe" if self.browser.lower() == "edge" else "chrome.exe"
        marker = str(self.profile_dir.resolve()).replace("`", "``").replace("'", "''")
        marker = marker.replace("[", "`[").replace("]", "`]")
        script = (
            f"Get-CimInstance Win32_Process -Filter \"Name='{process_name}'\" | "
            f"Where-Object {{ $_.CommandLine -like '*{marker}*' }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    @serialized
    def open_for_qr_login(self) -> None:
        self.start()
        self.driver.get(WHATSAPP_URL)
        self.logger("WhatsApp Web opened. Scan the QR code with your phone if prompted.")

    @serialized
    def ensure_on_whatsapp(self, timeout: int = 20) -> bool:
        """Make sure the browser is open, on WhatsApp Web, and linked."""
        self.start()
        if not self._on_whatsapp():
            self.driver.get(WHATSAPP_URL)
        return self.wait_until_logged_in(timeout=timeout)

    def _on_whatsapp(self) -> bool:
        try:
            return (self.driver.current_url or "").startswith(WHATSAPP_ORIGIN)
        except WebDriverException:
            return False

    @serialized
    def link_with_phone_number(self, phone_number: str) -> str:
        self.start()
        self.driver.get(WHATSAPP_URL)
        wait = WebDriverWait(self.driver, 30)
        try:
            button = wait.until(
                EC.element_to_be_clickable(
                    (
                        By.XPATH,
                        "//*[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
                        "'link with phone number')]",
                    )
                )
            )
            button.click()
        except TimeoutException:
            return "Could not find WhatsApp's phone-number linking button. Use QR linking instead."

        try:
            input_box = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "input, div[contenteditable='true']")))
            input_box.click()
            input_box.send_keys(Keys.CONTROL, "a")
            input_box.send_keys(phone_number)
            input_box.send_keys(Keys.ENTER)
            time.sleep(2)
        except TimeoutException:
            return "The phone-number screen opened, but I could not find the number input."

        code = self._visible_text_contains_code()
        if code:
            return f"Enter this code in WhatsApp on your phone: {code}"
        return "Phone-number linking was opened. Follow the code shown in the browser."

    def is_logged_in(self) -> bool:
        if not self.driver:
            return False
        selectors = [
            "div[aria-label='Chat list']",
            "div[aria-label='Search input textbox']",
            "div[role='grid']",
            "div[data-testid='chat-list']",
        ]
        for selector in selectors:
            if self.driver.find_elements(By.CSS_SELECTOR, selector):
                return True
        return False

    def wait_until_logged_in(self, timeout: int = 180) -> bool:
        if not self.driver:
            return False
        end = time.time() + timeout
        while time.time() < end:
            if self.is_logged_in():
                return True
            time.sleep(2)
        return False

    @serialized
    def capture_qr_png(self) -> bytes | None:
        """Screenshot the QR-login canvas, for streaming to a web page.

        Returns None once logged in (nothing to show) or if the driver isn't
        up yet. The selector list is a best guess at WhatsApp's QR container;
        the full-page screenshot fallback means callers always get something
        useful even before it is confirmed against the live page.
        """
        if not self.driver or self.is_logged_in():
            return None
        raw: bytes | None = None
        for selector in ("canvas[aria-label]", "div[data-ref] canvas", "canvas"):
            for element in self.driver.find_elements(By.CSS_SELECTOR, selector):
                try:
                    raw = element.screenshot_as_png
                    break
                except WebDriverException:
                    continue
            if raw:
                break
        if raw is None:
            try:
                raw = self.driver.get_screenshot_as_png()
            except WebDriverException:
                return None
        return _add_qr_quiet_zone(raw)

    @serialized
    def get_chats(self, limit: int = 200) -> list[ChatSummary]:
        self._ensure_ready()
        self.dismiss_overlays()
        self._ensure_chats_tab()
        self._wait_for_chat_list()
        for _ in range(3):
            try:
                chats = self._extract_chats_from_dom(limit)
                if chats:
                    return chats
            except (StaleElementReferenceException, WebDriverException) as exc:
                self.logger(f"Chat list changed while reading it; retrying: {short_error(exc)}")
                time.sleep(0.8)

        rows = self._chat_rows()
        summaries: list[ChatSummary] = []
        seen: set[str] = set()
        for row in rows[:limit]:
            try:
                name = self._extract_chat_name(row)
                if not name or name in seen:
                    continue
                seen.add(name)
                text = row.text or ""
                unread = bool(row.find_elements(By.XPATH, ".//*[contains(@aria-label, 'unread')]"))
                summaries.append(
                    ChatSummary(
                        name=name,
                        unread=unread,
                        last_message=_compact_text(text.replace(name, "", 1)),
                        is_group=self._looks_like_group(row),
                    )
                )
            except StaleElementReferenceException:
                continue
        return summaries

    def get_unread_chats(self, limit: int = 50) -> list[ChatSummary]:
        chats = self.get_chats(limit=limit)
        return [chat for chat in chats if chat.unread]

    @serialized
    def open_chat(self, contact_name: str) -> None:
        self._ensure_ready()
        self.dismiss_overlays()
        self._ensure_chats_tab()

        # Clicking a visible row can silently do nothing (the click lands on a
        # non-interactive part of the row, or WhatsApp swallows it), leaving the
        # previous conversation open. Only trusting the click meant those chats
        # were skipped on every poll, so fall back to search and verify again.
        # Short wait on the first try: a working row click switches chats fast,
        # and a long wait here would be paid on every chat during a scan.
        clicked_row = self._open_chat_from_visible_row(contact_name)
        if clicked_row and self._wait_for_active_chat(contact_name, timeout=6):
            return

        try:
            self._open_chat_from_search(contact_name)
        except (TimeoutException, WebDriverException) as exc:
            self.logger(f"Search fallback failed for '{contact_name}': {short_error(exc)}")
        else:
            if self._wait_for_active_chat(contact_name):
                return

        active_title = self.get_active_chat_title() or "(no active chat title)"
        raise RuntimeError(
            f"Could not confirm opening '{contact_name}'. Active chat is '{active_title}'."
        )

    @serialized
    def get_active_chat_title(self) -> str:
        self._ensure_ready()
        try:
            info = self.driver.execute_script(_HEADER_JS + "\nreturn headerInfo();")
            if isinstance(info, dict) and str(info.get("title", "")).strip():
                return str(info["title"]).strip()
        except WebDriverException:
            pass
        # Last resort if the header could not be parsed at all.
        candidates = self.driver.find_elements(By.CSS_SELECTOR, "header span[title]")
        for item in reversed(candidates):
            title = (item.get_attribute("title") or "").strip()
            lowered = title.lower()
            if title and "click here" not in lowered and "updates in status" not in lowered and "profile details" not in lowered:
                return title
        return ""

    def dismiss_overlays(self) -> None:
        if not self.driver:
            return
        try:
            closed_side_panel = self.driver.execute_script(
                """
                const panelHeader = Array.from(document.querySelectorAll('header')).find((header) => {
                  return /profile\\s*details|contact info|group info/i.test(header.innerText || '');
                });
                if (!panelHeader) {
                  return false;
                }
                let panel = panelHeader;
                for (let i = 0; i < 6 && panel && panel !== document.body; i += 1) {
                  const rect = panel.getBoundingClientRect();
                  if (rect.width > 240 && rect.height > 250) {
                    break;
                  }
                  panel = panel.parentElement;
                }
                const close = Array.from((panel || panelHeader).querySelectorAll(
                  'button, [role="button"], span[data-icon="x"], span[data-icon="back"], [aria-label*="Close"], [aria-label*="Back"]'
                )).find((element) => {
                  const rect = element.getBoundingClientRect();
                  const text = `${element.getAttribute('aria-label') || ''} ${element.getAttribute('data-icon') || ''} ${element.textContent || ''}`;
                  return rect.width > 0 && rect.height > 0 && /close|back|x/i.test(text);
                });
                if (close) {
                  close.click();
                  return true;
                }
                return false;
                """
            )
            if closed_side_panel:
                time.sleep(0.35)
                return

            dialogs = self.driver.find_elements(By.CSS_SELECTOR, "[role='dialog'][aria-modal='true'], div[role='dialog']")
            if not dialogs:
                side_headers = self.driver.find_elements(
                    By.XPATH,
                    "//header[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'profile details') "
                    "or contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'profildetails') "
                    "or contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'contact info') "
                    "or contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'group info')]",
                )
                if side_headers:
                    ActionChains(self.driver).send_keys(Keys.ESCAPE).perform()
                    time.sleep(0.25)
                return
            for locator in [
                (By.CSS_SELECTOR, "div[role='dialog'] button[aria-label='Close']"),
                (By.CSS_SELECTOR, "div[role='dialog'] span[data-icon='x']"),
                (By.CSS_SELECTOR, "div[role='dialog'] span[data-icon='back']"),
                (By.XPATH, "//div[@role='dialog']//button[contains(@aria-label, 'Close')]"),
            ]:
                for element in self.driver.find_elements(*locator):
                    if element.is_displayed() and element.is_enabled():
                        element.click()
                        time.sleep(0.25)
                        return
            ActionChains(self.driver).send_keys(Keys.ESCAPE).perform()
            time.sleep(0.25)
            ActionChains(self.driver).send_keys(Keys.ESCAPE).perform()
            time.sleep(0.25)
        except WebDriverException as exc:
            self.logger(f"Could not dismiss WhatsApp overlay: {short_error(exc)}")

    def is_active_chat_group(self) -> bool:
        return self.classify_active_chat().is_group

    @serialized
    def classify_active_chat(self, expected_contact: str = "") -> ChatSafetySnapshot:
        self._ensure_ready()
        try:
            raw = self.driver.execute_script(
                    _HEADER_JS
                    + r"""
                    const info = headerInfo();
                    if (!info) {
                      return { title: '', subtitle: '', is_group: false, is_individual: false, reason: 'no header' };
                    }
                    const title = info.title;
                    const subtitle = info.subtitle;
                    const combined = `${info.labels} ${info.attributes} ${subtitle}`;
                    // 'subgroup switcher' only appears inside a Community, which is a group.
                    if (/group|default-group|participants|members|community|subgroup/i.test(combined)) {
                      return { title, subtitle, is_group: true, is_individual: false, reason: 'group marker in header' };
                    }

                    const incomingBubbles = Array.from(document.querySelectorAll('div.message-in')).slice(-8);
                    const incomingSenderLabels = incomingBubbles
                      .map((bubble) => {
                        const text = bubble.innerText || '';
                        const prePlain = Array.from(bubble.querySelectorAll('[data-pre-plain-text]'))
                          .map((item) => item.getAttribute('data-pre-plain-text') || '')
                          .join(' ');
                        const coloredNames = Array.from(bubble.querySelectorAll('[style*="color"], [data-testid*="author"], [data-testid*="pushname"]'))
                          .map((item) => item.textContent || '')
                          .join(' ');
                        return `${text}\n${prePlain}\n${coloredNames}`;
                      })
                      .join('\n');
                    if (/~|admin|joined using this group's invite link|changed this group's/i.test(incomingSenderLabels)) {
                      return { title, subtitle, is_group: true, is_individual: false, reason: 'group message metadata' };
                    }

                    const subtitleLooksLikeGroupList =
                      subtitle.includes(',') &&
                      !/last seen|online|typing|business account|click here|tap here/i.test(subtitle);
                    if (subtitleLooksLikeGroupList) {
                      return { title, subtitle, is_group: true, is_individual: false, reason: 'participant list in subtitle' };
                    }

                    const titleLooksLikePhone = /^\+?[0-9][0-9\s().-]{5,}$/.test(title);
                    const subtitleLooksIndividual = /last seen|online|typing|business account|message yourself|click here for contact info/i.test(subtitle);
                    const titleLooksIndividual = titleLooksLikePhone || /^\+?[0-9][0-9\s().-]{5,}$/.test(subtitle);
                    if (subtitleLooksIndividual || titleLooksIndividual) {
                      return { title, subtitle, is_group: false, is_individual: true, reason: 'one-to-one marker in header' };
                    }

                    return { title, subtitle, is_group: false, is_individual: false, reason: 'unknown chat type' };
                    """
                )
            if not isinstance(raw, dict):
                return ChatSafetySnapshot(reason="invalid classifier result")
            snapshot = ChatSafetySnapshot(
                title=str(raw.get("title", "")),
                subtitle=str(raw.get("subtitle", "")),
                is_group=bool(raw.get("is_group", False)),
                is_individual=bool(raw.get("is_individual", False)),
                reason=str(raw.get("reason", "unknown")),
            )
            if (
                expected_contact
                and snapshot.title
                and not snapshot.is_group
                and not snapshot.is_individual
                and chat_titles_match(snapshot.title, expected_contact)
            ):
                snapshot.is_individual = True
                snapshot.reason = "opened chat title matches selected contact"
            return snapshot
        except WebDriverException as exc:
            self.logger(f"Could not verify whether active chat is a group: {short_error(exc)}")
            return ChatSafetySnapshot(reason=f"classifier error: {short_error(exc)}")

    @serialized
    def get_current_messages(self, limit: int = 30) -> list[ChatMessage]:
        self._ensure_ready()
        raw_messages = self.driver.execute_script(
            """
            const limit = Math.max(1, Number(arguments[0]) || 30);
            const root = document.querySelector('#main') || document.querySelector('main') || document.body;

            function visible(element) {
              if (!element) return false;
              const rect = element.getBoundingClientRect();
              const style = window.getComputedStyle(element);
              return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
            }

            function candidatesFor(rootElement) {
              let items = Array.from(rootElement.querySelectorAll('div.message-in, div.message-out'));
              if (!items.length) {
                items = Array.from(rootElement.querySelectorAll('[data-testid="msg-container"]'));
              }
              if (!items.length) {
                items = Array.from(rootElement.querySelectorAll('[data-id]')).filter((element) =>
                  element.querySelector(
                    '[data-testid="msg-container"], span.selectable-text, [data-pre-plain-text], '
                    + '[data-icon="tail-in"], [data-icon="tail-out"], '
                    + '[data-icon="msg-check"], [data-icon="msg-dblcheck"]'
                  )
                );
              }
              return items.filter(visible);
            }

            function directionFor(element) {
              if (element.querySelector('[data-icon="tail-in"], [data-testid="tail-in"]')) return 'them';
              if (element.querySelector('[data-icon="tail-out"], [data-testid="tail-out"]')) return 'me';

              let current = element;
              for (let depth = 0; current && current !== root && depth < 5; depth += 1) {
                const className = String(current.className || '');
                if (/(^|\\s)message-in(\\s|$)/.test(className)) return 'them';
                if (/(^|\\s)message-out(\\s|$)/.test(className)) return 'me';
                current = current.parentElement;
              }

              const idElement = element.matches('[data-id]') ? element : element.querySelector('[data-id]');
              const dataId = idElement ? (idElement.getAttribute('data-id') || '') : '';
              if (/^true[_-]/i.test(dataId)) return 'me';
              if (/^false[_-]/i.test(dataId)) return 'them';

              if (element.querySelector('[data-icon="msg-check"], [data-icon="msg-dblcheck"], [data-icon="msg-time"], [aria-label*="sent" i], [aria-label*="delivered" i], [aria-label*="read" i]')) {
                return 'me';
              }

              const preElement = element.matches('[data-pre-plain-text]')
                ? element
                : element.querySelector('[data-pre-plain-text]');
              const pre = preElement ? (preElement.getAttribute('data-pre-plain-text') || '') : '';
              if (/\\]\\s*(you|me)\\s*:/i.test(pre)) return 'me';

              const content = preElement || element.querySelector('span.selectable-text, div.copyable-text') || element;
              const contentRect = content.getBoundingClientRect();
              const rootRect = root.getBoundingClientRect();
              if (contentRect.width > 0 && rootRect.width > 0) {
                const contentCenter = contentRect.left + (contentRect.width / 2);
                const rootCenter = rootRect.left + (rootRect.width / 2);
                return contentCenter > rootCenter ? 'me' : 'them';
              }
              return 'unknown';
            }

            function textFor(element) {
              const chunks = [];
              for (const item of element.querySelectorAll('span.selectable-text')) {
                if (item.closest('[data-testid="quoted-message"]')) continue;
                const text = (item.innerText || item.textContent || '').replace(/\u200e/g, '').trim();
                if (text && !chunks.includes(text)) chunks.push(text);
              }
              if (chunks.length) return chunks.join('\\n');

              const mediaHints = Array.from(element.querySelectorAll('[data-testid], [data-icon], [aria-label]'))
                .map((item) => `${item.getAttribute('data-testid') || ''} ${item.getAttribute('data-icon') || ''} ${item.getAttribute('aria-label') || ''}`)
                .join(' ');
              if (/document|attachment|document-thumb|document-[a-z]-icon/i.test(mediaHints)) return '[Attachment]';
              if (/ptt|voice|audio/i.test(mediaHints)) return '[Voice message]';
              if (/video/i.test(mediaHints)) return '[Video]';
              if (/sticker/i.test(mediaHints)) return '[Sticker]';
              if (/image|photo|media/i.test(mediaHints) || element.querySelector('img[src^="blob:"]')) return '[Image]';
              return '';
            }

            const seen = new Set();
            const messages = [];
            for (const element of candidatesFor(root)) {
              const text = textFor(element);
              if (!text) continue;
              const preElement = element.matches('[data-pre-plain-text]')
                ? element
                : element.querySelector('[data-pre-plain-text]');
              const timestamp = preElement ? (preElement.getAttribute('data-pre-plain-text') || '').trim() : '';
              const sender = directionFor(element);
              const key = `${sender}|${timestamp}|${text}`;
              if (seen.has(key)) continue;
              seen.add(key);
              messages.push({ sender, text, timestamp });
            }
            return messages.slice(-limit);
            """,
            limit,
        )
        messages: list[ChatMessage] = []
        for item in raw_messages or []:
            if not isinstance(item, dict):
                continue
            sender = str(item.get("sender", "unknown"))
            text = str(item.get("text", "")).strip()
            if not text:
                continue
            timestamp = str(item.get("timestamp", "")).strip()
            messages.append(ChatMessage(sender=sender, text=text, timestamp=timestamp))
        return messages

    @serialized
    def send_message(self, text: str, typing_delay_seconds: float = 0.5) -> None:
        body = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not body:
            raise ValueError("Refusing to send an empty message.")
        self._ensure_ready()
        box = self._send_box()
        box.click()
        if typing_delay_seconds > 0:
            time.sleep(min(30.0, typing_delay_seconds))

        if not self._paste_text(body):
            self._type_text(box, body)
        box.send_keys(Keys.ENTER)

    def _paste_text(self, body: str) -> bool:
        """Paste through the clipboard, restoring whatever the user had on it."""
        if not pyperclip:
            return False
        previous = None
        try:
            previous = pyperclip.paste()
        except Exception:  # pragma: no cover - clipboard access varies by platform
            previous = None
        try:
            pyperclip.copy(body)
            ActionChains(self.driver).key_down(Keys.CONTROL).send_keys("v").key_up(Keys.CONTROL).perform()
            return True
        except Exception as exc:  # pragma: no cover - falls back to typing
            self.logger(f"Clipboard paste failed, typing instead: {short_error(exc)}")
            return False
        finally:
            if previous is not None:
                # Give Chrome a moment to actually read the clipboard before restoring it.
                time.sleep(0.35)
                try:
                    pyperclip.copy(previous)
                except Exception:
                    pass

    def _type_text(self, box, body: str) -> None:
        """Type line by line. A bare ENTER would send the message early, so use SHIFT+ENTER."""
        lines = body.split("\n")
        for index, line in enumerate(lines):
            if index:
                ActionChains(self.driver).key_down(Keys.SHIFT).send_keys(Keys.ENTER).key_up(Keys.SHIFT).perform()
            if line:
                box.send_keys(line)

    @serialized
    def logout(self, clear_profile_fallback: bool = True) -> str:
        if self.driver:
            try:
                self.driver.get(WHATSAPP_URL)
                self._wait_for_chat_list(timeout=20)
                menu = self._first_clickable(
                    [
                        (By.CSS_SELECTOR, "span[data-icon='menu']"),
                        (By.CSS_SELECTOR, "button[aria-label='Menu']"),
                        (By.XPATH, "//button[contains(@aria-label, 'Menu')]"),
                    ],
                    timeout=10,
                )
                menu.click()
                logout_item = self._first_clickable(
                    [
                        (By.XPATH, "//*[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'log out')]"),
                        (By.XPATH, "//*[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'logout')]"),
                    ],
                    timeout=10,
                )
                logout_item.click()
                confirm = self._first_clickable(
                    [
                        (By.XPATH, "//button//*[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'log out')]/ancestor::button"),
                        (By.XPATH, "//button//*[contains(translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'logout')]/ancestor::button"),
                    ],
                    timeout=8,
                    required=False,
                )
                if confirm:
                    confirm.click()
                return "Logged out from WhatsApp Web."
            except Exception as exc:
                self.logger(f"WhatsApp UI logout failed: {exc}")
            finally:
                self.close()

        if clear_profile_fallback:
            self._clear_profile_dir()
            return "Browser session profile was cleared."
        return "Browser closed."

    def _ensure_ready(self) -> None:
        self.start()
        if not self._on_whatsapp():
            self.driver.get(WHATSAPP_URL)
        if not self.wait_until_logged_in(timeout=60):
            raise RuntimeError("WhatsApp is not linked yet. Open QR login and scan the code first.")

    def _wait_for_chat_list(self, timeout: int = 45) -> None:
        wait = WebDriverWait(self.driver, timeout)
        wait.until(
            lambda driver: driver.find_elements(
                By.CSS_SELECTOR,
                "div[aria-label='Chat list'], div[data-testid='chat-list'], div[aria-label='Search input textbox']",
            )
        )

    def _ensure_chats_tab(self) -> None:
        try:
            state = self.driver.execute_script(
                """
                const text = document.body?.innerText || '';
                const hasChatList = !!document.querySelector('div[aria-label="Chat list"], div[data-testid="chat-list"]');
                const hasChatSearch = !!document.querySelector('div[aria-label="Search input textbox"]');
                const looksLikeUpdates = /updates in status/i.test(text);
                return { hasChatList, hasChatSearch, looksLikeUpdates };
                """
            )
            if isinstance(state, dict) and (state.get("hasChatList") or state.get("hasChatSearch")) and not state.get("looksLikeUpdates"):
                return
        except WebDriverException:
            pass

        locators = [
            (By.CSS_SELECTOR, "button[aria-label='Chats']"),
            (By.CSS_SELECTOR, "[aria-label='Chats']"),
            (By.CSS_SELECTOR, "[title='Chats']"),
            (
                By.XPATH,
                "//*[contains(translate(@aria-label, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'chats')]",
            ),
            (
                By.XPATH,
                "//*[contains(translate(@title, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'chats')]",
            ),
        ]
        clicked = False
        for locator in locators:
            for element in self.driver.find_elements(*locator):
                try:
                    if element.is_displayed() and element.is_enabled():
                        self._safe_click(element)
                        clicked = True
                        break
                except WebDriverException:
                    continue
            if clicked:
                break
        if clicked:
            time.sleep(0.6)

    def _chat_rows(self):
        selectors = [
            "div[aria-label='Chat list'] div[role='listitem']",
            "div[aria-label='Chat list'] div[role='row']",
            "div[data-testid='chat-list'] div[role='row']",
            "div[role='grid'] div[role='row']",
        ]
        rows = []
        for selector in selectors:
            rows = self.driver.find_elements(By.CSS_SELECTOR, selector)
            if rows:
                return rows
        return rows

    def _extract_chats_from_dom(self, limit: int) -> list[ChatSummary]:
        raw_chats = self.driver.execute_script(
            """
            const limit = arguments[0] || 200;
            const chatRoots = Array.from(document.querySelectorAll(
              'div[aria-label="Chat list"], div[data-testid="chat-list"]'
            ));
            const roots = chatRoots.length ? chatRoots : Array.from(document.querySelectorAll('div[role="grid"]'));
            const root = roots.find((item) => item.querySelector('span[title]')) || roots[0] || document.body;

            function compact(text) {
              return (text || '').split('\\n').map((line) => line.trim()).filter(Boolean).join(' ');
            }

            function scrollContainerFor(element) {
              let current = element;
              while (current && current !== document.body) {
                const style = window.getComputedStyle(current);
                const overflow = `${style.overflowY} ${style.overflow}`;
                if (current.scrollHeight > current.clientHeight + 20 && /(auto|scroll)/i.test(overflow)) {
                  return current;
                }
                current = current.parentElement;
              }
              return document.scrollingElement;
            }

            const scroller = scrollContainerFor(root);
            const seen = new Set();
            const chats = [];
            const selectors = [
              'div[role="listitem"]',
              'div[role="row"]',
              '[data-testid="cell-frame-container"]',
              '[data-testid="list-item"]'
            ].join(',');

            function readRows() {
              const rows = Array.from(root.querySelectorAll(selectors));
              for (const row of rows) {
                const titleElement = row.querySelector('span[title]');
                let name = titleElement ? (titleElement.getAttribute('title') || '').trim() : '';
                if (!name) {
                  const ariaCandidate = Array.from(row.querySelectorAll('[aria-label]')).find((element) => {
                    const label = (element.getAttribute('aria-label') || '').trim();
                    return label && !/unread|muted|pinned|archived|status|menu/i.test(label);
                  });
                  name = ariaCandidate ? (ariaCandidate.getAttribute('aria-label') || '').replace(/^chat with/i, '').trim() : '';
                }
                if (!name || seen.has(name)) {
                  continue;
                }
                const text = compact(row.innerText || row.textContent || '');
                const labels = Array.from(row.querySelectorAll('[aria-label]'))
                  .map((element) => element.getAttribute('aria-label') || '')
                  .join(' ');
                const rowAttributes = Array.from(row.querySelectorAll('[data-icon], [data-testid], [aria-label]'))
                  .map((element) => [
                    element.getAttribute('data-icon') || '',
                    element.getAttribute('data-testid') || '',
                    element.getAttribute('aria-label') || ''
                  ].join(' '))
                  .join(' ');
                const firstLine = (row.innerText || '')
                  .split('\\n')
                  .map((line) => line.trim())
                  .filter(Boolean)[0] || '';
                seen.add(name);
                chats.push({
                  name,
                  unread: /unread|unread-count|unread message|unread messages/i.test(`${labels} ${rowAttributes}`),
                  last_message: compact(text.replace(name, '')),
                  is_group: /group|default-group|participants|members/i.test(`${labels} ${rowAttributes}`)
                });
              }
            }

            if (scroller) {
              try {
                scroller.scrollTop = 0;
              } catch (error) {}
            }

            let stuck = 0;
            for (let step = 0; step < 80 && chats.length < limit; step += 1) {
              readRows();
              if (!scroller) {
                break;
              }
              const before = scroller.scrollTop;
              const jump = Math.max(450, scroller.clientHeight || 600);
              scroller.scrollTop = Math.min(scroller.scrollTop + jump, scroller.scrollHeight);
              if (scroller.scrollTop === before) {
                stuck += 1;
              } else {
                stuck = 0;
              }
              if (stuck > 3) {
                break;
              }
            }
            return chats.slice(0, limit);
            """,
            limit,
        )
        summaries: list[ChatSummary] = []
        seen: set[str] = set()
        for item in raw_chats or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            if not name or name in seen:
                continue
            seen.add(name)
            summaries.append(
                ChatSummary(
                    name=name,
                    unread=bool(item.get("unread", False)),
                    last_message=str(item.get("last_message", "")),
                    is_group=bool(item.get("is_group", False)),
                )
            )
        return summaries

    def _extract_chat_name(self, row) -> str:
        for item in row.find_elements(By.CSS_SELECTOR, "span[title]"):
            title = (item.get_attribute("title") or "").strip()
            if title:
                return title
        lines = [line.strip() for line in (row.text or "").splitlines() if line.strip()]
        return lines[0] if lines else ""

    def _looks_like_group(self, row) -> bool:
        lines = [line for line in (row.text or "").splitlines() if line.strip()]
        # A comma in the preview line usually means "Alice: hi" style participant prefixes.
        if lines and "," in lines[0]:
            return True
        return bool(row.find_elements(By.XPATH, ".//*[contains(@aria-label, 'group')]"))

    def _open_chat_from_visible_row(self, contact_name: str) -> bool:
        escaped = _xpath_literal(contact_name)
        candidates = self.driver.find_elements(By.XPATH, f"//span[@title={escaped}]/ancestor::*[@role='row' or @role='listitem'][1]")
        if not candidates:
            candidates = self.driver.find_elements(By.XPATH, f"//span[@title={escaped}]/ancestor::div[1]")
        if candidates:
            self._safe_click(candidates[0])
            time.sleep(1)
            return True
        return False

    def _open_chat_from_search(self, contact_name: str) -> None:
        search_box = self._first_clickable(
            [
                (By.CSS_SELECTOR, "div[aria-label='Search input textbox']"),
                (By.CSS_SELECTOR, "div[contenteditable='true'][role='textbox']"),
                (By.XPATH, "//div[@contenteditable='true' and contains(@aria-label, 'Search')]"),
            ],
            timeout=20,
        )
        search_box.click()
        ActionChains(self.driver).key_down(Keys.CONTROL).send_keys("a").key_up(Keys.CONTROL).send_keys(Keys.BACKSPACE).perform()
        search_box.send_keys(contact_name)
        escaped = _xpath_literal(contact_name)
        result = self._first_clickable(
            [
                (By.XPATH, f"//span[@title={escaped}]"),
                (By.XPATH, f"//*[contains(@title, {escaped})]"),
            ],
            timeout=20,
        )
        self._safe_click(result)
        time.sleep(1)

    def _wait_for_active_chat(self, contact_name: str, timeout: int = 12) -> bool:
        end = time.time() + timeout
        last_title = ""
        while time.time() < end:
            try:
                title = self.get_active_chat_title().strip()
                last_title = title or last_title
                if title and chat_titles_match(title, contact_name):
                    return True
            except (StaleElementReferenceException, WebDriverException):
                pass
            time.sleep(0.25)
        if last_title:
            self.logger(f"Active chat title after opening '{contact_name}' is '{last_title}'.")
        return False

    def _send_box(self):
        return self._first_clickable(
            [
                (By.CSS_SELECTOR, "footer div[contenteditable='true'][role='textbox']"),
                (By.CSS_SELECTOR, "footer div[contenteditable='true']"),
                (By.XPATH, "//footer//div[@contenteditable='true']"),
            ],
            timeout=20,
        )

    def _visible_text_contains_code(self) -> str:
        body = self.driver.find_element(By.TAG_NAME, "body").text
        tokens = []
        for chunk in body.replace("-", " ").split():
            if chunk.isalnum() and 4 <= len(chunk) <= 12:
                tokens.append(chunk)
        return " ".join(tokens[:2])

    def _first_clickable(self, locators, timeout: int = 10, required: bool = True):
        end = time.time() + timeout
        last_error = None
        while time.time() < end:
            for locator in locators:
                try:
                    elements = self.driver.find_elements(*locator)
                    for element in elements:
                        if element.is_displayed() and element.is_enabled():
                            return element
                except Exception as exc:
                    last_error = exc
            time.sleep(0.25)
        if required:
            raise TimeoutException(f"Could not find clickable element: {locators}") from last_error
        return None

    def _safe_click(self, element) -> None:
        self.dismiss_overlays()
        try:
            self.driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center', inline: 'center'});",
                element,
            )
            time.sleep(0.15)
        except WebDriverException:
            pass
        try:
            element.click()
            return
        except WebDriverException:
            pass
        self.dismiss_overlays()
        self.driver.execute_script("arguments[0].click();", element)

    def _clear_profile_dir(self) -> None:
        target = self.profile_dir.resolve()
        if not target.exists():
            return
        if target.name.lower() not in {"browser_profile", "whatsapp_profile"}:
            raise RuntimeError(f"Refusing to clear unexpected profile directory: {target}")
        shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)


def latest_incoming_batch(messages: list[ChatMessage], max_count: int = 4) -> list[str]:
    incoming: list[str] = []
    for message in reversed(messages):
        if message.sender != "them":
            break
        incoming.append(message.text)
        if len(incoming) >= max_count:
            break
    return list(reversed(incoming))


def _compact_text(text: str) -> str:
    return " ".join(line.strip() for line in text.splitlines() if line.strip())


def _add_qr_quiet_zone(png_bytes: bytes, target_size: int = 440, quiet_zone_fraction: float = 0.12) -> bytes:
    """Pad a captured QR screenshot with a white margin and upscale crisply.

    A tight element screenshot has no "quiet zone" (the blank border QR
    scanners rely on to lock on), and browsers blur a small image when CSS
    stretches it to fill the display box. Both make phones fail to read it.
    Pillow lets us fix both server-side; without it, the raw capture is
    returned as-is rather than failing the whole request.
    """
    if Image is None:
        return png_bytes
    try:
        import io

        with Image.open(io.BytesIO(png_bytes)) as source:
            source = source.convert("RGB")
            margin = max(16, int(target_size * quiet_zone_fraction))
            inner = target_size - 2 * margin
            resized = source.resize((inner, inner), Image.NEAREST)
            canvas = Image.new("RGB", (target_size, target_size), "white")
            canvas.paste(resized, (margin, margin))
            out = io.BytesIO()
            canvas.save(out, format="PNG")
            return out.getvalue()
    except Exception:  # noqa: BLE001 - malformed capture, fall back to the raw bytes
        return png_bytes


def short_error(error: Exception) -> str:
    text = str(error).strip().splitlines()[0] if str(error).strip() else error.__class__.__name__
    return text[:220]


def chat_titles_match(active_title: str, expected_title: str) -> bool:
    active = _normalize_chat_title(active_title)
    expected = _normalize_chat_title(expected_title)
    if not active or not expected:
        return False
    if active == expected:
        return True

    # Unsaved contacts show as phone numbers, and WhatsApp groups the digits
    # differently in the chat list and the conversation header.
    active_digits = _phone_digits(active_title)
    expected_digits = _phone_digits(expected_title)
    if active_digits and expected_digits:
        return active_digits.endswith(expected_digits) or expected_digits.endswith(active_digits)

    if len(active) >= 4 and active in expected:
        return True
    if len(expected) >= 4 and expected in active:
        return True
    active_words = set(active.split())
    expected_words = set(expected.split())
    if not active_words or not expected_words:
        return False
    overlap = active_words & expected_words
    return len(overlap) >= min(2, len(active_words), len(expected_words))


def _phone_digits(value: str) -> str:
    """Digits of a phone-number-looking title, or '' if it is a normal name."""
    stripped = value.replace("…", "").strip()
    if not re.fullmatch(r"\+?[0-9][0-9\s().\-]{5,}", stripped):
        return ""
    digits = re.sub(r"\D", "", stripped)
    return digits if len(digits) >= 7 else ""


def _normalize_chat_title(value: str) -> str:
    value = value.replace("…", "...")
    value = re.sub(r"\.{2,}$", "", value)
    value = value.lower()
    value = re.sub(r"[^0-9a-z+]+", " ", value)
    return " ".join(value.split())


def _xpath_literal(value: str) -> str:
    if "'" not in value:
        return f"'{value}'"
    if '"' not in value:
        return f'"{value}"'
    return "concat(" + ", \"'\", ".join(f"'{part}'" for part in value.split("'")) + ")"
