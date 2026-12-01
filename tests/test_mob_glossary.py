import unittest

from agent.brain.mob_glossary import names_ok


class MobGlossaryTests(unittest.TestCase):
    def test_chum_is_valid_when_persian_name_is_present(self):
        self.assertTrue(names_ok("Chum deserves a snack.", "چام هم خوراکی می‌خواهد."))

    def test_missing_name_in_sample_translation_is_rejected(self):
        source = "everyone deserves a friend and chum deserves a snack buy any plush, get 20% off the 2nd!"
        translated = "دوست‌داشتنی‌ها شایستهٔ خوراکی"
        self.assertFalse(names_ok(source, translated))

    def test_translation_is_valid_when_source_has_no_glossary_name(self):
        self.assertTrue(names_ok("A new official announcement is ready.", "یک اطلاعیه رسمی تازه آماده است."))


if __name__ == "__main__":
    unittest.main()
