from wa_ai_replier.whatsapp_driver import ChatMessage, chat_titles_match, latest_incoming_batch
from wa_ai_replier.worker import ReplyDraft, _is_browser_session_error, _normalize_chat_name


def _draft(**overrides) -> ReplyDraft:
    values = {
        "contact_name": "Jane",
        "incoming_text": "hi",
        "reply_text": "hello",
        "fingerprint": "fp",
        "created_at": 0.0,
    }
    values.update(overrides)
    return ReplyDraft(**values)


def test_draft_state_key_prefers_the_title_whatsapp_actually_showed():
    # The fingerprint and the duplicate check are keyed on the opened chat's
    # title, so an approved send must record the reply under the same name.
    draft = _draft(contact_name="Jane", chat_name="Jane Doe")
    assert draft.state_key == "Jane Doe"


def test_draft_state_key_falls_back_to_the_selected_contact():
    assert _draft().state_key == "Jane"


def test_latest_incoming_batch_stops_at_the_last_outgoing_message():
    messages = [
        ChatMessage(sender="them", text="old"),
        ChatMessage(sender="me", text="my reply"),
        ChatMessage(sender="them", text="first"),
        ChatMessage(sender="them", text="second"),
    ]
    assert latest_incoming_batch(messages, max_count=4) == ["first", "second"]


def test_latest_incoming_batch_respects_the_limit():
    messages = [ChatMessage(sender="them", text=str(index)) for index in range(6)]
    assert latest_incoming_batch(messages, max_count=2) == ["4", "5"]


def test_latest_incoming_batch_is_empty_when_we_spoke_last():
    messages = [ChatMessage(sender="them", text="hi"), ChatMessage(sender="me", text="hey")]
    assert latest_incoming_batch(messages) == []


def test_ignored_chat_names_match_regardless_of_case_and_spacing():
    assert _normalize_chat_name("  Meta   AI ") == _normalize_chat_name("meta ai")


def test_browser_session_errors_are_recognized():
    assert _is_browser_session_error("invalid session id: blah")
    assert _is_browser_session_error("no such window: target window already closed")
    assert not _is_browser_session_error("AI provider request failed")


def test_chat_titles_match_tolerates_truncation_and_punctuation():
    assert chat_titles_match("Jane Doe…", "Jane Doe")
    assert not chat_titles_match("Jane Doe", "Family Group")


def test_chat_titles_match_ignores_phone_number_spacing():
    # WhatsApp groups digits differently in the chat list and the header.
    assert chat_titles_match("+254 733 961441", "+254733961441")
    assert chat_titles_match("+254-733-961441", "254 733 961441")
    assert not chat_titles_match("+254 733 961441", "+254 733 111222")
