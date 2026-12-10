import hashlib
import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch

import install_translation_models as installer
from translation import LANGUAGES, MODEL_DIRECTORY, NewsTranslator


ADDED_LANGUAGES = {"es", "fr", "de", "ar", "hi", "bn", "pt"}


def headline(text, age=timedelta(minutes=2)):
    return {"text": text, "published_at": (datetime.now(timezone.utc) - age).isoformat()}


class TranslationRoutingTests(unittest.TestCase):
    def test_mixed_batch_merges_direct_and_pivoted_english_into_one_target_worker(self):
        translator = NewsTranslator()
        original = ["Same headline", "同一篇新闻", "Другой заголовок", "无法翻译的标题", "同一篇新闻"]
        inputs = [headline(text) for text in original]
        output_by_text = {
            ("zh", "en"): {"同一篇新闻": "Same headline", "无法翻译的标题": None},
            ("ru", "en"): {"Другой заголовок": "Another headline"},
            ("en", "ar"): {"Same headline": "نفس العنوان", "Another headline": None},
        }

        def worker(source, target, texts):
            return [output_by_text[source, target][text] for text in texts]

        with patch.object(translator, "_run_worker", side_effect=worker) as run:
            self.assertEqual(translator.translate_items("ar", inputs),
                             (["نفس العنوان", "نفس العنوان", None, None, "نفس العنوان"], 2))
            self.assertEqual(translator.translate_items("ar", inputs[:2]), (["نفس العنوان"] * 2, 0))
        self.assertEqual([call.args for call in run.call_args_list], [
            ("zh", "en", ["同一篇新闻", "无法翻译的标题"]),
            ("ru", "en", ["Другой заголовок"]),
            ("en", "ar", ["Same headline", "Another headline"]),
        ])

    def test_pivot_releases_the_first_worker_and_preserves_missing_output_positions(self):
        translator = NewsTranslator()
        texts = ["第一篇新闻", "第二篇新闻", "第三篇新闻", "第四篇新闻"]
        stages = [["First headline", None, "Third headline", "Fourth headline"], ["الأول", None, "الرابع"]]
        replies = [CompletedProcess([], 0, stdout=json.dumps(result)) for result in stages]
        with patch("translation.subprocess.run", side_effect=replies) as run:
            output = translator.translate_items("ar", [headline(text) for text in texts])
        self.assertEqual(output, (["الأول", None, None, "الرابع"], 2))
        requests = [json.loads(call.kwargs["input"]) for call in run.call_args_list]
        self.assertEqual([(request["source"], request["target"], request["texts"]) for request in requests],
                         [("zh", "en", texts), ("en", "ar", ["First headline", "Third headline", "Fourth headline"])])

    def test_radar_routes_the_ten_accepted_languages_without_changing_source_detection(self):
        self.assertEqual(LANGUAGES, {"en", "zh", "ru", *ADDED_LANGUAGES})
        inputs = [headline("Microsoft released a model"), headline("微软发布新模型"), headline("Вышла новая модель")]

        def worker(_source, destination, texts):
            return texts if destination == "en" else ["translated"] * len(texts)

        for target in sorted(ADDED_LANGUAGES):
            with self.subTest(target=target):
                translator = NewsTranslator()
                with patch.object(translator, "_run_worker", side_effect=worker) as translate:
                    self.assertEqual(translator.translate_items(target, inputs), (["translated"] * 3, 0))
                self.assertEqual([call.args[:2] for call in translate.call_args_list],
                                 [("zh", "en"), ("ru", "en"), ("en", target)])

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
        with patch.object(translator, "_run_worker", return_value=["Первый", "Второй"]) as translate_pair:
            self.assertEqual(translator.translate_items("ru", items), (["Первый", "Второй", "Первый"], 0))
            self.assertEqual(translator.translate_items("ru", items[:1]), (["Первый"], 0))
        translate_pair.assert_called_once_with("en", "ru", ["First item", "Second item"])

    def test_english_pivot_can_be_reused_across_target_languages(self):
        translator = NewsTranslator()
        items = [headline("长期采用的模型")]
        with patch.object(translator, "_run_worker", side_effect=[
            ["Model in long-term use"], ["Modelo en uso"], ["نموذج قيد الاستخدام"],
        ]) as run:
            self.assertEqual(translator.translate_items("en", items), (["Model in long-term use"], 0))
            self.assertEqual(translator.translate_items("es", items), (["Modelo en uso"], 0))
            self.assertEqual(translator.translate_items("ar", items), (["نموذج قيد الاستخدام"], 0))
        self.assertEqual([call.args for call in run.call_args_list], [
            ("zh", "en", ["长期采用的模型"]),
            ("en", "es", ["Model in long-term use"]),
            ("en", "ar", ["Model in long-term use"]),
        ])

    def test_worker_runs_at_lower_priority_where_nice_is_available(self):
        with (patch("translation.NICE_EXECUTABLE", "/usr/bin/nice", create=True),
              patch("translation.subprocess.run", return_value=CompletedProcess([], 0, stdout='["Titre"]')) as run):
            self.assertEqual(NewsTranslator().translate_items("fr", [headline("Title")]), (["Titre"], 0))
        self.assertEqual(run.call_args.args[0][:4], ["/usr/bin/nice", "-n", "10", "node"])


class ModelInstallerTests(unittest.TestCase):
    @staticmethod
    def registry():
        versions = {
            ("en", "zh-Hans"): "2.2", ("zh-Hans", "en"): "2.1", ("en", "ru"): "2.1", ("ru", "en"): "2.1",
            ("en", "es"): "2.1", ("en", "fr"): "2.0", ("en", "de"): "2.1", ("en", "ar"): "2.2",
            ("en", "hi"): "1.0", ("en", "bn"): "1.0", ("en", "pt"): "2.1",
        }
        for (source, target), version in versions.items():
            vocabs = ("srcvocab", "trgvocab") if (source, target) == ("en", "zh-Hans") else ("vocab",)
            for kind in ("model", "lex", *vocabs):
                extension = "spm" if kind in vocabs else "bin"
                filename = f"{kind}.{source}{target}.{extension}"
                content = filename.encode("utf-8")
                yield {
                    "fromLang": source, "toLang": target, "version": version, "fileType": kind, "name": filename,
                    "attachment": {"size": len(content), "hash": hashlib.sha256(content).hexdigest()},
                }

    def test_models_only_installs_all_directions_and_reuses_verified_existing_files(self):
        records = list(self.registry())
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            models = base / "models"
            downloads = base / "downloads"
            for index, record in enumerate(records):
                pair = f"{record['fromLang']}_{record['toLang']}"
                if index == 0:
                    path = models / "en_zh" / record["name"]
                else:
                    path = downloads / pair / record["name"]
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(record["name"].encode("utf-8"))
            body = json.dumps({"data": records}).encode("utf-8")
            with (patch.object(installer, "MODEL_DIRECTORY", models),
                  patch.object(installer, "urlopen", side_effect=[io.BytesIO(body), io.BytesIO(body)]),
                  patch.object(installer, "install_runtime") as install_runtime):
                installer.main(["--models-only", "--downloads", str(downloads)])
                installer.main(["--models-only", "--downloads", str(base / "empty")])
            install_runtime.assert_not_called()
            self.assertEqual(len(list(models.glob("*/*"))), 34)
            self.assertEqual({path.name for path in models.iterdir()},
                             {"en_zh", "zh_en", "en_ru", "ru_en", *(f"en_{target}" for target in ADDED_LANGUAGES)})

    def test_registry_rejects_a_missing_file_or_duplicate_even_when_count_matches(self):
        records = list(self.registry())
        for invalid in (records[:-1], [*records[:-1], records[0]]):
            with self.subTest(count=len(invalid)), self.assertRaises(RuntimeError):
                installer.select_model_records(invalid)

    def test_bad_download_checksum_leaves_the_previous_model_file_intact(self):
        record = next(self.registry())
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            destination = base / "models" / "en_zh" / record["name"]
            download = base / "downloads" / "en_zh-Hans" / record["name"]
            destination.parent.mkdir(parents=True)
            download.parent.mkdir(parents=True)
            previous = b"Previous model file"
            destination.write_bytes(previous)
            download.write_bytes(b"x" * record["attachment"]["size"])
            with (patch.object(installer, "MODEL_DIRECTORY", base / "models"),
                  self.assertRaisesRegex(ValueError, "checksum failed")):
                installer.install_model_file(record, base / "downloads")
            self.assertEqual(destination.read_bytes(), previous)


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

    @unittest.skipUnless(all((MODEL_DIRECTORY / f"en_{language}").is_dir() for language in ADDED_LANGUAGES),
                         "additional offline models are not installed")
    def test_additional_offline_models_translate_english_and_support_the_english_pivot(self):
        translator = NewsTranslator()
        english = "Microsoft released a new model for software developers today."
        cases = [
            ("es", english, r"(?i)modelo"),
            ("fr", english, r"(?i)modèle"),
            ("de", english, r"(?i)modell"),
            ("ar", english, r"[\u0600-\u06ff]"),
            ("hi", english, r"[\u0900-\u097f]"),
            ("bn", english, r"[\u0980-\u09ff]"),
            ("pt", english, r"(?i)modelo"),
            ("es", "微软发布了一款新模型。", r"(?i)modelo"),
            ("ar", "Microsoft выпустила новую модель.", r"[\u0600-\u06ff]"),
        ]
        for target, source, language_pattern in cases:
            with self.subTest(target=target, source=source):
                translated, failed = translator.translate_items(target, [headline(source)])
                self.assertEqual(failed, 0)
                self.assertNotEqual(translated[0], source)
                self.assertRegex(translated[0], language_pattern)


if __name__ == "__main__":
    unittest.main()
