from wa_ai_replier.storage import (
    ContactExampleStore,
    ContactProfile,
    ContactProfileStore,
    message_fingerprint,
    sanitize_contact_name,
)


def test_sanitize_contact_name_keeps_names_file_safe():
    value = sanitize_contact_name('Jane: "Work/Client"?')
    assert ":" not in value
    assert "/" not in value
    assert value.endswith(value[-8:])


def test_contact_example_store_round_trip(tmp_path):
    store = ContactExampleStore(tmp_path)
    store.write_example("Jane", "hello\nthere")
    assert store.has_example("Jane")
    assert store.read_example("Jane") == "hello\nthere\n"


def test_contact_profile_store_round_trip(tmp_path):
    store = ContactProfileStore(tmp_path)
    store.write_profile(
        "Jane",
        ContactProfile(
            address_as="J",
            relationship="Friend from school",
            my_reply_style="Short and friendly",
        ),
    )
    profile = store.read_profile("Jane")
    assert profile.address_as == "J"
    assert profile.relationship == "Friend from school"
    assert profile.my_reply_style == "Short and friendly"


def test_message_fingerprint_changes_with_message():
    first = message_fingerprint("Jane", ["hi"])
    second = message_fingerprint("Jane", ["hello"])
    assert first != second


def test_runtime_state_cooldown(tmp_path):
    from wa_ai_replier.storage import RuntimeState

    state = RuntimeState(tmp_path / "state.json")
    state.remember_reply("Jane", "abc")
    assert state.is_in_cooldown("Jane", 60)
    assert not state.is_in_cooldown("Jane", 0)


def test_read_only_queries_do_not_create_entries(tmp_path):
    from wa_ai_replier.storage import RuntimeState

    state = RuntimeState(tmp_path / "state.json")
    assert not state.is_muted("Never Seen")
    assert not state.was_replied("Never Seen", "abc")
    assert not state.is_in_cooldown("Never Seen", 60)
    assert not state.is_rate_limited("Never Seen", 5)
    assert state.replies_in_last_hour("Never Seen") == 0
    assert state.chats == {}


def test_runtime_state_persists_and_reloads(tmp_path):
    from wa_ai_replier.storage import RuntimeState

    path = tmp_path / "state.json"
    state = RuntimeState(path)
    state.mute("Jane")
    state.remember_reply("Bob", "fingerprint")

    reloaded = RuntimeState(path)
    assert reloaded.is_muted("Jane")
    assert reloaded.was_replied("Bob", "fingerprint")
    assert reloaded.muted_names() == {"Jane"}


def test_unmuting_a_chat_with_no_history_leaves_no_stored_entry(tmp_path):
    from wa_ai_replier.storage import RuntimeState

    path = tmp_path / "state.json"
    state = RuntimeState(path)
    state.mute("Jane")
    state.unmute("Jane")
    assert RuntimeState(path).chats == {}


def test_import_example_file_normalizes_encoding(tmp_path):
    source = tmp_path / "chat.txt"
    source.write_bytes("Jane: café\nMe: oui\n".encode("cp1252"))
    store = ContactExampleStore(tmp_path / "examples")
    store.import_example_file("Jane", source)
    assert "café" in store.read_example("Jane")


def test_atomic_write_leaves_no_temp_files(tmp_path):
    from wa_ai_replier.storage import atomic_write_text

    target = tmp_path / "out.json"
    atomic_write_text(target, '{"a": 1}')
    assert target.read_text(encoding="utf-8") == '{"a": 1}'
    assert [item.name for item in tmp_path.iterdir()] == ["out.json"]
