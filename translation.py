"""Translate short news text locally with Firefox's Bergamot translation models."""

import json
import re
import shutil
import subprocess
from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

from stories import read_timestamp


MODEL_VERSIONS = {
    ("en", "zh"): "2.2", ("zh", "en"): "2.1", ("en", "ru"): "2.1", ("ru", "en"): "2.1",
    ("en", "es"): "2.1", ("en", "fr"): "2.0", ("en", "de"): "2.1", ("en", "ar"): "2.2",
    ("en", "hi"): "1.0", ("en", "bn"): "1.0", ("en", "pt"): "2.1",
}
LANGUAGES = frozenset(target for _, target in MODEL_VERSIONS)
MODEL_PAIRS = tuple(MODEL_VERSIONS)
MODEL_DIRECTORY = Path(__file__).parent / ".local" / "translation_models"
WORKER_PATH = Path(__file__).parent / "translation_worker.mjs"
RUNTIME_PATH = MODEL_DIRECTORY.parent / "translation_runtime" / "node_modules" / "@mkljczk" / "bergamot-translator"
RETENTION = timedelta(days=7)
CACHE_LIMIT = 8192
NICE_EXECUTABLE = shutil.which("nice")
HAN_PATTERN = re.compile(r"[\u3400-\u9fff\U00020000-\U0002fa1f]")
CYRILLIC_PATTERN = re.compile(r"[\u0400-\u052f]")


def source_language(text):
    han = len(HAN_PATTERN.findall(text))
    cyrillic = len(CYRILLIC_PATTERN.findall(text))
    if han >= 2 and han >= cyrillic:
        return "zh"
    if cyrillic >= 2:
        return "ru"
    return "en"


class NewsTranslator:
    def __init__(self, model_directory=MODEL_DIRECTORY):
        self.model_directory = Path(model_directory)
        self._cache = OrderedDict()
        self._lock = Lock()

    def _run_worker(self, source, target, texts):
        command = ["node", str(WORKER_PATH), str(self.model_directory), str(RUNTIME_PATH)]
        if NICE_EXECUTABLE:
            command[:0] = [NICE_EXECUTABLE, "-n", "10"]
        try:
            result = subprocess.run(
                command,
                input=json.dumps({"source": source, "target": target, "texts": texts, "modelPairs": MODEL_PAIRS}),
                text=True, encoding="utf-8", capture_output=True, timeout=30, check=True,
            )
            translated = json.loads(result.stdout)
            if not isinstance(translated, list) or len(translated) != len(texts):
                raise ValueError("Wrong number of translations")
            if any(value is not None and not isinstance(value, str) for value in translated):
                raise ValueError("Expected text or null for each translation")
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            detail = (getattr(error, "stderr", None) or "").strip().splitlines()
            message = f"The offline translation model for {source} → {target} could not complete the batch"
            raise RuntimeError(f"{message}: {detail[0]}" if detail else message) from error
        return translated

    def translate_items(self, language, items):
        """Return one value per input and count items without a usable translation."""
        if language not in LANGUAGES:
            raise ValueError("Unsupported translation language")
        with self._lock:
            now = datetime.now(timezone.utc)
            cutoff = now - RETENTION
            for key, (_, expires) in list(self._cache.items()):
                if expires < now:
                    del self._cache[key]

            results = [None] * len(items)
            pending = defaultdict(dict)
            for index, item in enumerate(items):
                stamp = read_timestamp(item["published_at"])
                if stamp is None or not cutoff <= stamp <= now:
                    continue
                text = item["text"].strip()
                source = source_language(text)
                if source == language:
                    results[index] = text
                    continue
                key = (language, text)
                if key in self._cache:
                    results[index], expires = self._cache[key]
                    self._cache[key] = results[index], max(expires, stamp + RETENTION)
                    self._cache.move_to_end(key)
                    continue
                pending[source].setdefault(text, []).append((index, stamp))

            # Each inbound model exits before the single target model is loaded.
            by_english = defaultdict(list)
            for source, texts in pending.items():
                english = dict.fromkeys(texts)
                if source == "en":
                    english.update((text, text) for text in texts)
                else:
                    missing = [text for text in texts if ("en", text) not in self._cache]
                    if missing:
                        for text, pivot in zip(missing, self._run_worker(source, "en", missing)):
                            if pivot:
                                expires = max(stamp for _, stamp in texts[text]) + RETENTION
                                self._cache["en", text] = pivot, expires
                    for text in texts:
                        if ("en", text) in self._cache:
                            english[text], expires = self._cache["en", text]
                            latest = max(stamp for _, stamp in texts[text]) + RETENTION
                            self._cache["en", text] = english[text], max(expires, latest)
                            self._cache.move_to_end(("en", text))
                for text, references in texts.items():
                    pivot = english[text]
                    if pivot:
                        by_english[pivot].append((text, references))

            translated = list(by_english)
            if translated and language != "en":
                translated = self._run_worker("en", language, translated)
            for originals, value in zip(by_english.values(), translated):
                if not value:
                    continue
                for text, references in originals:
                    self._cache[language, text] = value, max(stamp for _, stamp in references) + RETENTION
                    for index, _ in references:
                        results[index] = value

            while len(self._cache) > CACHE_LIMIT:
                self._cache.popitem(last=False)
            return results, results.count(None)


translate_items = NewsTranslator().translate_items
