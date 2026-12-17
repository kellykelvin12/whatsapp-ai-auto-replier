import json

from wa_ai_replier.config import (
    AppConfig,
    ProviderConfig,
    SafetySettings,
    clamp_config,
    config_from_dict,
    load_config,
    save_config,
)


def test_string_numbers_from_hand_edited_config_are_coerced():
    config = config_from_dict(
        {
            "provider": {"temperature": "0.7", "max_tokens": "250", "request_timeout_seconds": "120"},
            "safety": {"cooldown_seconds": "45", "auto_send": "true", "typing_delay_seconds": "1.5"},
            "whatsapp": {"poll_seconds": "10"},
        }
    )
    assert config.provider.temperature == 0.7
    assert config.provider.max_tokens == 250
    assert config.provider.request_timeout_seconds == 120
    assert config.safety.cooldown_seconds == 45
    assert config.safety.auto_send is True
    assert config.safety.typing_delay_seconds == 1.5
    assert config.whatsapp.poll_seconds == 10


def test_unknown_and_malformed_values_fall_back_to_defaults():
    config = config_from_dict(
        {
            "theme": "neon",
            "provider": {"max_tokens": "not a number", "surprise": 1},
            "whatsapp": {"browser": "netscape"},
            "safety": "this should be a dict",
        }
    )
    assert config.theme == "system"
    assert config.provider.max_tokens == ProviderConfig().max_tokens
    assert config.whatsapp.browser == "chrome"
    assert config.safety.cooldown_seconds == SafetySettings().cooldown_seconds


def test_out_of_range_values_are_clamped():
    config = AppConfig()
    config.provider.temperature = 9.0
    config.provider.request_timeout_seconds = 1
    config.safety.scan_recent_chats = 0
    config.safety.max_incoming_messages = 900
    config.whatsapp.poll_seconds = 0
    config.schedule.days = [9, 3, 3, -1]
    clamp_config(config)
    assert config.provider.temperature == 2.0
    assert config.provider.request_timeout_seconds == 30
    assert config.safety.scan_recent_chats == 1
    assert config.safety.max_incoming_messages == 20
    assert config.whatsapp.poll_seconds == 2
    assert config.schedule.days == [3]


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "config.json"
    config = AppConfig()
    config.biography = "I am Alex."
    config.safety.opt_out_keywords = ["stop ai"]
    config.schedule.days = [0, 2, 4]
    save_config(path, config)

    loaded = load_config(path)
    assert loaded.biography == "I am Alex."
    assert loaded.safety.opt_out_keywords == ["stop ai"]
    assert loaded.schedule.days == [0, 2, 4]


def test_corrupt_config_file_falls_back_to_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{ this is not json", encoding="utf-8")
    assert load_config(path).theme == AppConfig().theme


def test_save_config_writes_valid_json(tmp_path):
    path = tmp_path / "config.json"
    save_config(path, AppConfig())
    assert isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
