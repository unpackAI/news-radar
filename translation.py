"""Translate short news text locally with Firefox's Bergamot translation models."""

import json
import re
import subprocess
from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

from stories import read_timestamp


LANGUAGES = frozenset({"en", "zh", "ru"})
MODEL_DIRECTORY = Path(__file__).parent / ".local" / "translation_models"
WORKER_PATH = Path(__file__).parent / "translation_worker.mjs"
RUNTIME_PATH = MODEL_DIRECTORY.parent / "translation_runtime" / "node_modules" / "@mkljczk" / "bergamot-translator"
RETENTION = timedelta(days=7)
CACHE_LIMIT = 8192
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

    def _translate_pair(self, source, target, texts):
        try:
            result = subprocess.run(
                ["node", str(WORKER_PATH), str(self.model_directory), str(RUNTIME_PATH)],
                input=json.dumps({"source": source, "target": target, "texts": texts}),
                text=True, encoding="utf-8", capture_output=True, timeout=30, check=True,
            )
            translated = json.loads(result.stdout)
            if not isinstance(translated, list) or len(translated) != len(texts):
                raise ValueError("Wrong number of translations")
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

            for source, texts in pending.items():
                translated = self._translate_pair(source, language, list(texts))
                for (text, references), value in zip(texts.items(), translated):
                    if not value:
                        continue
                    self._cache[language, text] = value, max(stamp for _, stamp in references) + RETENTION
                    for index, _ in references:
                        results[index] = value

            while len(self._cache) > CACHE_LIMIT:
                self._cache.popitem(last=False)
            return results, results.count(None)


translate_items = NewsTranslator().translate_items
