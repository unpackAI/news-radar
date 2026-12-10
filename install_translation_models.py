"""Install Mozilla's offline English, Chinese and Russian translation models."""

import argparse
import hashlib
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from translation import MODEL_DIRECTORY, RUNTIME_PATH


REGISTRY = "https://firefox.settings.services.mozilla.com/v1/buckets/main/collections/translations-models/records"
ATTACHMENTS = "https://firefox-settings-attachments.cdn.mozilla.net/"
ENGINE = "@mkljczk/bergamot-translator@0.4.16"
LANGUAGES = {"en": "en", "ru": "ru", "zh-Hans": "zh"}
VERSIONS = {("en", "zh-Hans"): "2.2", ("zh-Hans", "en"): "2.1", ("en", "ru"): "2.1", ("ru", "en"): "2.1"}


def verify_file(path, attachment):
    if not path.is_file() or path.stat().st_size != attachment["size"]:
        return False
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() == attachment["hash"]


def install_model_file(record, downloads):
    source, target = record["fromLang"], record["toLang"]
    name, attachment = record["name"], record["attachment"]
    if Path(name).name != name or name in {".", ".."}:
        raise ValueError("Invalid Mozilla model filename")
    destination = MODEL_DIRECTORY / f"{LANGUAGES[source]}_{LANGUAGES[target]}" / name
    if verify_file(destination, attachment):
        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="model_", dir=destination.parent) as staging:
        temporary = Path(staging) / name
        if downloads:
            shutil.copyfile(downloads / f"{source}_{target}" / name, temporary)
        else:
            with urlopen(ATTACHMENTS + attachment["location"], timeout=30) as response:
                with temporary.open("wb") as output:
                    shutil.copyfileobj(response, output)
        if not verify_file(temporary, attachment):
            raise ValueError(f"Mozilla model checksum failed for {name}")
        temporary.replace(destination)


def install_runtime():
    parent = RUNTIME_PATH.parents[2]
    subprocess.run(
        ["npm", "install", "--prefix", str(parent), "--save-exact", "--ignore-scripts", "--no-audit", "--no-fund", ENGINE],
        check=True,
    )
    # The package's worker uses CommonJS under Node.
    (RUNTIME_PATH / "worker" / "package.json").write_text('{"type":"commonjs"}\n', encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--downloads", type=Path, help="Directory of already downloaded Mozilla model files")
    args = parser.parse_args()
    with urlopen(REGISTRY, timeout=15) as response:
        records = json.load(response)["data"]
    records = [record for record in records if VERSIONS.get((record["fromLang"], record["toLang"])) == record["version"]]
    if len(records) != 13:
        raise RuntimeError("Mozilla's registry did not return all four offline language packs")

    with ThreadPoolExecutor(max_workers=4) as pool:
        runtime = pool.submit(install_runtime)
        for file in pool.map(install_model_file, records, [args.downloads] * len(records)):
            pass
        runtime.result()
    print("Offline English, Chinese and Russian translation is installed.")


if __name__ == "__main__":
    main()
