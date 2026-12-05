"""Read-only custom-extension compatibility check used by managed updates."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from bot.utils.custom_extensions import validate_custom_extensions_dir


def inspect_extension_compatibility(
    extensions_dir: str | Path,
) -> dict[str, object]:
    """Return a bounded compatibility report without loading extension code."""
    root = Path(extensions_dir)
    if not root.exists():
        return {
            "ok": True,
            "directory_status": "missing",
            "checked": 0,
            "errors": [],
        }
    result = validate_custom_extensions_dir(root)
    files = list(result.get("files") or [])
    errors = [
        {
            "file": str(item.get("file") or "unknown")[:160],
            "error": str(item.get("error") or "incompatible")[:500],
        }
        for item in files
        if not item.get("ok")
    ][:20]
    return {
        "ok": bool(result.get("ok")),
        "directory_status": str(result.get("directory_status") or "unknown")[:64],
        "checked": len(files),
        "errors": errors,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Check gimnast extension compatibility")
    parser.add_argument("--extensions-dir", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    report = inspect_extension_compatibility(args.extensions_dir)
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
