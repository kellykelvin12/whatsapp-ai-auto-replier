from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .config import SafetySettings
from .storage import ContactProfile


@dataclass
class PromptContext:
    biography: str
    contact_name: str
    incoming_messages: list[str]
    recent_chat: list[tuple[str, str]]
    example_chat: str = ""
    safety: SafetySettings | None = None
    contact_profile: ContactProfile | None = None


def build_messages(context: PromptContext) -> list[dict[str, str]]:
    safety = context.safety or SafetySettings()
    disclosure = (
        "Make it clear you are helping with an automatic reply when it naturally matters."
        if safety.disclose_ai
        else "Do not add an AI disclosure unless directly asked."
    )
    system = f"""
You are an AI assistant helping the WhatsApp account owner reply to messages.
Write concise, natural WhatsApp replies in the account owner's voice.
Use the biography and examples only as style/context, not as facts to invent.
Follow the contact-specific reply profile when it is present.
Use the preferred way of addressing the contact naturally, not in every message.
Treat descriptions of how the contact writes as context for understanding them, not as text to imitate in the reply.
Do not claim to have done things outside the chat.
Ask a short clarifying question when needed.
Avoid sensitive promises, financial/legal/medical instructions, passwords, OTPs, or private secrets.
{disclosure}

Output format, this matters:
Reply with the message text only, exactly as it should appear in the chat box.
Write ONE plain-text WhatsApp message. No markdown, no headings, no numbered or
bulleted lists, no multiple options -- a single message a person would actually type.
The transcripts below use a "Speaker: message" layout for your reading only.
Never start your reply with a name, "Me:", or any speaker label.
Do not wrap the reply in quotes and do not add commentary about the reply.
Do not copy questions or lines verbatim out of the example chat; write a fresh reply
that answers the new incoming message.
""".strip()

    biography = context.biography.strip() or "No biography was provided."
    recent = _format_recent_chat(context.recent_chat)
    incoming = "\n".join(f"- {message}" for message in context.incoming_messages[-8:])
    example = context.example_chat.strip() or "No custom example chat was provided for this contact."
    contact_profile = _format_contact_profile(context.contact_profile)

    user = f"""
Account owner biography:
{biography}

Contact:
{context.contact_name}

Contact-specific reply profile:
{contact_profile}

Custom example chat for this contact:
{example}

Recent visible chat:
{recent}

New incoming message(s) to answer:
{incoming}

Write one reply only. Keep it short unless the message clearly needs detail.
""".strip()

    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


GENERIC_PREFIXES = ("Reply:", "Assistant:", "AI:", "Message:", "Me:", "You:")

# Leading WhatsApp-export stamp, e.g. "[22:26, 07/08/2026] ".
TIMESTAMP_PREFIX = re.compile(r"^\[[^\]\n]{3,40}\]\s*")

# Small/safety-tuned models occasionally refuse an otherwise benign prompt
# outright and hand back boilerplate like "I can't fulfill your request"
# instead of an actual reply. Sending that verbatim to the contact is worse
# than sending nothing. Phrases are specific multi-word refusal boilerplate,
# not bare "can't" -- an ordinary reply like "I can't make it tonight" or
# "I can't stop thinking about you" must never trip this.
_REFUSAL_PATTERN = re.compile(
    r"\bi can'?t fulfill\b"
    r"|\bi cannot fulfill\b"
    r"|\bi'?m not able to\b"
    r"|\bi am not able to\b"
    r"|\bas an ai\b"
    r"|\bi'?m sorry,? (but )?i (can'?t|cannot)\b"
    r"|\bi (can'?t|cannot|won'?t) (help|assist|comply) with\b"
    r"|\bi don'?t feel comfortable\b"
    r"|\bi'?m not comfortable\b"
    r"|\bagainst my (guidelines|programming)\b"
    r"|\bi'?m unable to (help|assist)\b"
    r"|\bi cannot (comply|assist|help)\b"
    r"|\breach(ing)? out to a (mental health professional|trusted adult)\b",
    re.IGNORECASE,
)


def looks_like_refusal(text: str) -> bool:
    return bool(_REFUSAL_PATTERN.search(text))


def clean_reply(text: str) -> str:
    text = text.strip()
    for prefix in GENERIC_PREFIXES:
        if text.lower().startswith(prefix.lower()):
            text = text[len(prefix) :].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        text = text[1:-1].strip()
    return text


def strip_speaker_prefix(text: str, names: Iterable[str]) -> str:
    """Drop a leading "Name:" label the model copied from the transcript layout.

    The prompt shows past messages as "Speaker: message", and models routinely
    imitate that framing. Without this, the contact's own name is sent as part
    of the reply. Only known speaker names are stripped, so an ordinary reply
    that happens to contain a colon ("Deal: tomorrow at six") is left alone.
    """
    cleaned = text.strip()
    candidates = {name.strip() for name in names if name and name.strip()}
    if not candidates:
        return cleaned

    # A model can stack labels, e.g. "Me: Jane: hey" — peel a few times.
    for _ in range(3):
        before = cleaned
        cleaned = TIMESTAMP_PREFIX.sub("", cleaned).lstrip()
        for name in candidates:
            for separator in (":", "：", " -", " –"):
                prefix = f"{name}{separator}"
                if cleaned[: len(prefix)].casefold() == prefix.casefold():
                    cleaned = cleaned[len(prefix) :].lstrip()
                    break
            else:
                continue
            break
        if cleaned == before:
            break
    return clean_reply(cleaned)


def speaker_names(*sources) -> set[str]:
    """Labels that could appear as a "Name:" prefix on a generated reply.

    Accepts contact names, a ContactProfile, or None in any order.
    """
    names: set[str] = {"Me", "You"}
    for source in sources:
        if source is None:
            continue
        if isinstance(source, ContactProfile):
            if source.address_as.strip():
                names.add(source.address_as.strip())
            continue
        value = str(source).strip()
        if not value:
            continue
        names.add(value)
        # Models often shorten "Jane Doe" to "Jane".
        first_word = value.split()[0] if value.split() else ""
        if len(first_word) >= 3:
            names.add(first_word)
    return names


def _format_recent_chat(recent_chat: list[tuple[str, str]]) -> str:
    if not recent_chat:
        return "No recent chat messages were visible."
    lines = []
    for speaker, message in recent_chat[-20:]:
        lines.append(f"{speaker}: {message}")
    return "\n".join(lines)


def _format_contact_profile(profile: ContactProfile | None) -> str:
    if profile is None:
        return "No contact-specific reply profile was provided."
    fields = [
        ("What the owner calls this person", profile.address_as),
        ("Relationship and important context", profile.relationship),
        ("How the owner normally replies to this person", profile.my_reply_style),
        ("How this person normally messages the owner", profile.their_message_style),
        ("Usual topics and shared context", profile.typical_topics),
        ("Special instructions for replies", profile.special_instructions),
        ("Boundaries and things to avoid", profile.boundaries),
    ]
    lines = [f"{label}: {value.strip()}" for label, value in fields if value.strip()]
    return "\n".join(lines) if lines else "No contact-specific reply profile was provided."
