from wa_ai_replier.config import SafetySettings
from wa_ai_replier.prompt_builder import (
    PromptContext,
    build_messages,
    clean_reply,
    speaker_names,
    strip_speaker_prefix,
)
from wa_ai_replier.storage import ContactProfile


def test_prompt_includes_biography_and_contact_example():
    messages = build_messages(
        PromptContext(
            biography="I am Alex and I run a small shop.",
            contact_name="Jane",
            incoming_messages=["Can you deliver today?"],
            recent_chat=[("Jane", "Hi"), ("Me", "Hello")],
            example_chat="Jane: thanks\nMe: anytime",
            safety=SafetySettings(disclose_ai=False),
        )
    )
    joined = "\n".join(item["content"] for item in messages)
    assert "Alex" in joined
    assert "Jane" in joined
    assert "thanks" in joined


def test_clean_reply_strips_labels_and_quotes():
    assert clean_reply('Reply: "Sure, see you soon."') == "Sure, see you soon."


def test_strips_contact_name_label_that_leaked_into_the_reply():
    # Observed in the wild: the model copied the "Speaker: message" layout of the
    # transcript and the contact's own name was sent as part of the message.
    contact = "Ñøthïñg lãsts. førëvêr"
    raw = f"{contact}: What's something about yourself you don't tell people often?"
    assert strip_speaker_prefix(raw, speaker_names(contact)) == (
        "What's something about yourself you don't tell people often?"
    )


def test_strips_me_and_you_labels():
    assert strip_speaker_prefix("Me: on my way", speaker_names("Jane")) == "on my way"
    assert strip_speaker_prefix("You: on my way", speaker_names("Jane")) == "on my way"


def test_strips_a_shortened_first_name_label():
    assert strip_speaker_prefix("Jane: see you soon", speaker_names("Jane Doe")) == "see you soon"


def test_strips_stacked_labels_and_export_timestamps():
    raw = "[22:26, 07/08/2026] Me: Jane: hey there"
    assert strip_speaker_prefix(raw, speaker_names("Jane")) == "hey there"


def test_strips_the_address_as_label_from_the_profile():
    profile = ContactProfile(address_as="bro")
    assert strip_speaker_prefix("bro: all good", speaker_names("Kevin", profile)) == "all good"


def test_leaves_ordinary_replies_with_colons_alone():
    names = speaker_names("Jane Doe")
    assert strip_speaker_prefix("Deal: tomorrow at six", names) == "Deal: tomorrow at six"
    assert strip_speaker_prefix("Here's the plan: we meet at 6", names) == "Here's the plan: we meet at 6"
    assert strip_speaker_prefix("18:30 works for me", names) == "18:30 works for me"


def test_speaker_prefix_stripping_still_removes_quotes_and_generic_labels():
    assert strip_speaker_prefix('Jane: "sure thing"', speaker_names("Jane")) == "sure thing"
    assert strip_speaker_prefix("Reply: sure thing", speaker_names("Jane")) == "sure thing"


def test_prompt_tells_the_model_not_to_prefix_with_a_name():
    messages = build_messages(
        PromptContext(biography="", contact_name="Jane", incoming_messages=["hi"], recent_chat=[])
    )
    system = messages[0]["content"].lower()
    assert "never start your reply with a name" in system


def test_prompt_includes_structured_contact_profile():
    messages = build_messages(
        PromptContext(
            biography="I am Alex.",
            contact_name="Jane Doe",
            incoming_messages=["How was school?"],
            recent_chat=[],
            contact_profile=ContactProfile(
                address_as="J",
                relationship="My older sister",
                my_reply_style="Warm and casual",
                their_message_style="Checks on school and family",
                boundaries="Do not discuss private family disagreements",
            ),
        )
    )
    joined = "\n".join(item["content"] for item in messages)
    assert "What the owner calls this person: J" in joined
    assert "My older sister" in joined
    assert "Warm and casual" in joined
    assert "private family disagreements" in joined
