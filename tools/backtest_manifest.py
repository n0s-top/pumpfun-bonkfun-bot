#!/usr/bin/env python3
"""Reproducible-backtest manifest: checksums and row counts for the trade tape.

A backtest result is only reproducible if the exact input bytes are pinned. This
tool writes ``data/backtest_manifest.json`` with each ``rec_*.jsonl`` file's
SHA-256, byte size and row count, plus the ordered file list ``backtest_all.py``
ingests. ``--check`` re-hashes the files and exits non-zero on any mismatch, so
CI (or a reviewer) can prove the tape has not changed since a result was
recorded.

Read-only: writes only the manifest, moves no funds.

Usage:
    python tools/backtest_manifest.py            # write the manifest
    python tools/backtest_manifest.py --check    # verify files match it
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backtest_all import ALL_FILES

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST = REPO_ROOT / "data" / "backtest_manifest.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _row_count(path: Path) -> int:
    with path.open("rb") as handle:
        return sum(1 for _ in handle)


def build() -> dict:
    files = []
    for name in ALL_FILES:
        path = REPO_ROOT / name
        if not path.is_file():
            files.append({"file": name, "present": False})
            continue
        files.append(
            {
                "file": name,
                "present": True,
                "sha256": _sha256(path),
                "bytes": path.stat().st_size,
                "rows": _row_count(path),
            }
        )
    return {"files": files}


def check(manifest: dict) -> int:
    problems = 0
    for entry in manifest.get("files", []):
        name = entry["file"]
        path = REPO_ROOT / name
        if not entry.get("present"):
            print(f"SKIP {name}: not in manifest generation set")
            continue
        if not path.is_file():
            print(f"FAIL {name}: missing")
            problems += 1
            continue
        digest = _sha256(path)
        if digest != entry["sha256"]:
            print(
                f"FAIL {name}: sha256 changed ({digest[:12]} != {entry['sha256'][:12]})"
            )
            problems += 1
        else:
            print(f"OK   {name}: {digest[:12]} rows={entry['rows']}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="Backtest tape checksum manifest")
    ap.add_argument(
        "--check", action="store_true", help="verify files match the manifest"
    )
    args = ap.parse_args()

    if args.check:
        if not MANIFEST.is_file():
            print(f"no manifest at {MANIFEST}; run without --check first")
            return 2
        problems = check(json.loads(MANIFEST.read_text(encoding="utf-8")))
        print(f"\n{problems} problem(s)")
        return 1 if problems else 0

    manifest = build()
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    present = sum(1 for entry in manifest["files"] if entry.get("present"))
    print(f"wrote {MANIFEST} ({present}/{len(manifest['files'])} files present)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
