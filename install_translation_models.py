"""Install Mozilla's offline translation models for the News Radar."""

import argparse
import hashlib
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from translation import MODEL_DIRECTORY, MODEL_VERSIONS, RUNTIME_PATH


REGISTRY = "https://firefox.settings.services.mozilla.com/v1/buckets/main/collections/translations-models/records"
ATTACHMENTS = "https://firefox-settings-attachments.cdn.mozilla.net/"
ENGINE = "@mkljczk/bergamot-translator@0.4.16"


def mozilla_language(code):
    return "zh-Hans" if code == "zh" else code


def local_language(code):
    return "zh" if code == "zh-Hans" else code


def select_model_records(records):
    versions = {(mozilla_language(source), mozilla_language(target)): version
                for (source, target), version in MODEL_VERSIONS.items()}
    files = {pair: {} for pair in versions}
    for record in records:
        pair = record["fromLang"], record["toLang"]
        if pair not in versions or versions[pair] != record["version"]:
            continue
        file_type = record["fileType"]
        if file_type in files[pair]:
            raise RuntimeError(f"Mozilla's registry returned multiple {file_type} files for {' → '.join(pair)}")
        files[pair][file_type] = record

    chosen = []
    for pair, components in files.items():
        vocabs = {"srcvocab", "trgvocab"} if pair == ("en", "zh-Hans") else {"vocab"}
        if components.keys() != {"model", "lex", *vocabs}:
            raise RuntimeError(f"Mozilla's registry did not return the complete {' → '.join(pair)} model")
        chosen.extend(components.values())
    return chosen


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
    destination = MODEL_DIRECTORY / f"{local_language(source)}_{local_language(target)}" / name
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--downloads", type=Path, help="Directory of already downloaded Mozilla model files")
    parser.add_argument("--models-only", action="store_true", help="Leave the existing Bergamot runtime untouched")
    args = parser.parse_args(argv)
    with urlopen(REGISTRY, timeout=15) as response:
        records = select_model_records(json.load(response)["data"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        runtime = None if args.models_only else pool.submit(install_runtime)
        for _ in pool.map(install_model_file, records, [args.downloads] * len(records)):
            pass
        if runtime is not None:
            runtime.result()
    print(f"Verified {len(records)} model files for {len(MODEL_VERSIONS)} offline translation directions.")


if __name__ == "__main__":
    main()
