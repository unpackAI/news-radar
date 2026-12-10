import unittest
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
from unittest.mock import patch

from translation import MODEL_DIRECTORY, NewsTranslator


def headline(text, age=timedelta(minutes=2)):
    return {"text": text, "published_at": (datetime.now(timezone.utc) - age).isoformat()}


class TranslationRoutingTests(unittest.TestCase):
    def test_text_already_in_selected_language_needs_no_model(self):
        with TemporaryDirectory() as unused_models:
            translator = NewsTranslator(unused_models)
            cases = [
                ("en", "Cohere introduces Transcribe 2"),
                ("zh", "OpenAI 发布 GPT-5.4 模型"),
                ("ru", "OpenAI представила новую модель"),
            ]
            for target, source in cases:
                self.assertEqual(translator.translate_items(target, [headline(source)]), ([source], 0))

    def test_expired_items_are_unavailable_and_valid_items_keep_input_order(self):
        translator = NewsTranslator()
        items = [
            headline("First headline"),
            headline("Expired headline", timedelta(days=7, seconds=1)),
            headline("Last headline"),
        ]
        self.assertEqual(translator.translate_items("en", items), (["First headline", None, "Last headline"], 1))

    def test_repeated_headlines_are_translated_once_and_keep_input_order(self):
        translator = NewsTranslator()
        items = [headline("First item"), headline("Second item"), headline("First item")]
        with patch.object(translator, "_translate_pair", return_value=["Первый", "Второй"]) as translate_pair:
            self.assertEqual(translator.translate_items("ru", items), (["Первый", "Второй", "Первый"], 0))
            self.assertEqual(translator.translate_items("ru", items[:1]), (["Первый"], 0))
        translate_pair.assert_called_once_with("en", "ru", ["First item", "Second item"])


@unittest.skipUnless(MODEL_DIRECTORY.is_dir(), "offline models are not installed")
class OfflineModelTests(unittest.TestCase):
    def test_model_translates_chinese_russian_and_english_and_keeps_version_numbers(self):
        translator = NewsTranslator()
        samples = [
            ("en", "微软发布 Python 3.12 新版本", r"(?i)Microsoft"),
            ("zh", "Microsoft released Python 3.12 for Windows", r"[\u3400-\u9fff]"),
            ("ru", "微软发布 Python 3.12 新版本", r"[А-Яа-я]"),
            ("zh", "Microsoft выпустила новую версию Python 3.12", r"[\u3400-\u9fff]"),
        ]
        for target, source, language_pattern in samples:
            with self.subTest(source=source, language=target):
                translated, failed = translator.translate_items(target, [headline(source)])
                self.assertEqual(failed, 0)
                self.assertRegex(translated[0], language_pattern)
                self.assertIn("Python 3.12", translated[0])


if __name__ == "__main__":
    unittest.main()
