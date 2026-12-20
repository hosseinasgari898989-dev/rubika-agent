import json
import unittest
from types import SimpleNamespace

from agent.selfbot.s0_probe import describe_event, describe_me, guid_kind


class SelfBotS0ProbeTests(unittest.TestCase):
    def test_guid_kind_returns_only_known_two_character_prefixes(self):
        for kind in ("u0", "g0", "c0", "b0", "s0"):
            with self.subTest(kind=kind):
                self.assertEqual(guid_kind(kind + "ABCDEF123456"), kind)

        self.assertEqual(guid_kind("x0UNKNOWN123"), "other")
        self.assertEqual(guid_kind(None), "none")
        self.assertEqual(guid_kind("u"), "none")

    def test_describe_event_reports_shape_without_message_or_full_guids(self):
        text = "/ secret-link"
        chat_guid = "g0ABCDEF123456"
        author_guid = "u0ZZZ999"
        event = SimpleNamespace(
            text=text,
            chat_guid=chat_guid,
            author_guid=author_guid,
            message_id="message-123",
            is_group=True,
            is_pv=False,
            is_reply=False,
        )

        result = describe_event(event, group_id=chat_guid)
        self.assertTrue(result["chat_is_main_group"])
        self.assertEqual(result["text_len"], len(text))
        self.assertTrue(result["starts_with_slash"])

        encoded = json.dumps(result)
        self.assertNotIn("secret-link", encoded)
        self.assertNotIn("ABCDEF123456", encoded)
        self.assertNotIn("ZZZ999", encoded)

    def test_describe_event_rejects_different_or_empty_group_id(self):
        event = SimpleNamespace(chat_guid="g0ABCDEF123456", text="")
        self.assertFalse(
            describe_event(event, group_id="g0DIFFERENT")["chat_is_main_group"]
        )
        self.assertFalse(describe_event(event, group_id="")["chat_is_main_group"])

    def test_missing_is_me_is_reported_as_unknown(self):
        event = SimpleNamespace(chat_guid="g0ABCDEF123456")
        self.assertEqual(describe_event(event)["is_me"], "unknown")

    def test_attribute_names_are_public_and_bounded(self):
        event = SimpleNamespace(
            text="hello",
            chat_guid="g0ABCDEF123456",
            author_guid="u0ZZZ999",
            message_id="message-123",
        )
        names = describe_event(event)["attribute_names"]
        self.assertLessEqual(len(names), 60)
        self.assertTrue(all(not name.startswith("_") for name in names))

    def test_describe_me_handles_dict_and_object_without_full_guids(self):
        dict_result = describe_me({
            "user": {
                "user_guid": "u0DICT-FULL-SECRET",
                "username": "dict-user",
            }
        })
        object_result = describe_me(SimpleNamespace(
            guid="g0OBJECT-FULL-SECRET",
            username="object-user",
        ))

        self.assertEqual(
            dict_result,
            {"guid_kind": "u0", "has_username": True},
        )
        self.assertEqual(
            object_result,
            {"guid_kind": "g0", "has_username": True},
        )

        encoded = json.dumps([dict_result, object_result])
        self.assertNotIn("DICT-FULL-SECRET", encoded)
        self.assertNotIn("OBJECT-FULL-SECRET", encoded)


if __name__ == "__main__":
    unittest.main()
