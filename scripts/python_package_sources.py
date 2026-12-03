"""List source references for the Python distributions installed in the Bot image."""

import argparse
from collections.abc import Iterable
from importlib.metadata import distributions
import json
from pathlib import Path
import re
import tomllib


_WHEEL_ONLY_SOURCES = {
    ("meme-generator", "0.2.2"): [
        "https://github.com/MemeCrafters/meme-generator-rs/tree/95c9d76c31b88bab640289be1d28597e09e41868",
    ],
    ("playwright", "1.57.0"): [
        "https://github.com/microsoft/playwright-python/tree/732639b35a0b1ba51134a851c39897e945466a94",
        "https://github.com/microsoft/playwright/tree/80581972582c9565e141c5fedd3c5fa10cc0e38b",
        "https://github.com/nodejs/node/tree/18aefb2d2b36938316d27b5cb53089e97632f0c3",
    ],
    ("psycopg-binary", "3.3.4"): [
        "https://github.com/psycopg/psycopg/tree/83f110367cdd249cc0a352e2246ecea9e878e5a0",
    ],
    ("skia-python", "144.0.post2"): [
        "https://github.com/kyamagu/skia-python/tree/375cc8a79926f979e47c5258af6fa28a07bd3731",
        "https://skia.googlesource.com/skia/+/2708a1b1540e59b8e3407405b0c991a5c7b69523",
    ],
}


def package_sources(lock_file: Path, installed: Iterable[tuple[str, str]]) -> list[dict[str, object]]:
    with lock_file.open("rb") as file:
        packages = tomllib.load(file)["package"]
    locked = {(package["name"], package["version"]): package for package in packages}
    normalized = sorted((re.sub(r"[-_.]+", "-", name).lower(), version) for name, version in installed)
    rows = []
    for name, version in normalized:
        key = (name, version)
        package = locked.get(key)
        if package is None:
            raise ValueError(f"{name}=={version} is missing from uv.lock")
        if archive := package.get("sdist"):
            source = {"type": "archive", "url": archive["url"], "hash": archive["hash"]}
        elif path := package["source"].get("editable"):
            source = {"type": "checkout", "path": path}
        elif urls := _WHEEL_ONLY_SOURCES.get(key):
            source = {"type": "git", "urls": urls}
        else:
            raise ValueError(f"no verified source for {name}=={version}")
        rows.append({"name": name, "version": version, "source": source})
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lock_file", type=Path)
    args = parser.parse_args()
    installed = ((dist.metadata["Name"], dist.version) for dist in distributions())
    try:
        sources = package_sources(args.lock_file, installed)
    except ValueError as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(json.dumps(sources, indent=2))


if __name__ == "__main__":
    main()
