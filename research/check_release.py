"""Check an extracted submission against its file inventory with Python 3.11+ only.

The inventory catches accidental changes. Authenticity depends on the ZIP hash
distributed separately, not on a self-contained, unsigned manifest.
"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re

ROOT = Path(__file__).resolve().parents[1]
INDEX = "SHA256SUMS.txt"
WEIGHTS = "models/agentcontent-110m/model.safetensors"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def parse(lines):
    records = {}
    names = set()
    for line in lines:
        match = re.fullmatch(r"([a-f0-9]{64})  (.+)", line)
        if not match:
            raise ValueError("Invalid SHA-256 record")
        h, name = match.groups()
        posix = PurePosixPath(name)
        if (posix.is_absolute() or not posix.parts or ".." in posix.parts or
                posix.as_posix() != name or PureWindowsPath(name).drive or
                "\\" in name or ":" in name or name == INDEX or
                name.casefold() in names or any(s.endswith((".", " ")) for s in posix.parts)):
            raise ValueError("Invalid or duplicate relative path in manifest")
        records[name] = h
        names.add(name.casefold())
    if not records:
        raise ValueError("Empty file inventory")
    return records


def check(base=ROOT, strict=False):
    base = base.resolve(strict=True)
    manifest = base / INDEX
    if not manifest.resolve(strict=True).is_relative_to(base):
        raise ValueError("Manifest is outside the release")
    records = parse(manifest.read_text(encoding="utf-8-sig").splitlines())
    for name, expected in records.items():
        p = base / name
        if not p.resolve().is_relative_to(base) or p.is_symlink() or not p.is_file():
            raise ValueError(f"Missing file or unexpected link: {name}")
        if digest(p) != expected:
            raise ValueError(f"SHA-256 mismatch: {name}")
    if strict:
        files = {p.relative_to(base).as_posix() for p in base.rglob("*")
                 if p.is_file() and "__pycache__" not in p.relative_to(base).parts}
        if files != set(records) | {INDEX}:
            raise ValueError("Unlisted files detected. Use a fresh extraction for strict verification.")
    if not {"REVISION.json", WEIGHTS} <= records.keys():
        raise ValueError("Missing release metadata or weights")
    revision = json.loads((base / "REVISION.json").read_text(encoding="utf-8"))
    if not all(re.fullmatch(r"[0-9a-f]{40}", revision.get(k, "")) for k in ("commit", "tree")):
        raise ValueError("Invalid Git object ID")
    if (revision.get("weight_sha256") != records[WEIGHTS] or
            revision.get("payload_files") != len(records) - 1):
        raise ValueError("Release identity mismatch")
    return len(records), revision["commit"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true", help="reject unlisted files except Python bytecode caches")
    args = parser.parse_args()
    try:
        n, commit = check(strict=args.strict)
    except (ValueError, OSError) as error:
        parser.exit(1, f"Integrity check failed: {error}\n")
    print(f"OK  {n} SHA-256 file checks  |  source {commit}")


if __name__ == "__main__":
    main()
