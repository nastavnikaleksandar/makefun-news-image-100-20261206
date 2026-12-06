#!/usr/bin/env python3
"""Write the prepared 6 December 2026 world-news image to the output path.

Validates the source PNG, then atomically writes the exact bytes to the
competition output location. Standard library only; no network access.
"""

from __future__ import annotations

import os
import struct
import tempfile
from pathlib import Path

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
EXPECTED_WIDTH = 1024
EXPECTED_HEIGHT = 1024
MAX_BYTES = 1024 * 1024  # 1 MiB
OUTPUT_NAME = "entry.png"


def asset_path() -> Path:
    return Path(__file__).resolve().parent / "assets" / OUTPUT_NAME


def read_asset_bytes() -> bytes:
    path = asset_path()
    data = path.read_bytes()
    validate_png(data)
    return data


def validate_png(data: bytes) -> None:
    if len(data) > MAX_BYTES:
        raise ValueError(f"image exceeds 1 MiB: {len(data)} bytes")
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("image is not a PNG (bad signature)")
    # IHDR: signature (8) + length (4) + type (4) + width (4) + height (4)
    if len(data) < 24:
        raise ValueError("image is truncated before IHDR")
    chunk_len = struct.unpack(">I", data[8:12])[0]
    chunk_type = data[12:16]
    if chunk_type != b"IHDR" or chunk_len != 13:
        raise ValueError("image has invalid IHDR chunk")
    width, height = struct.unpack(">II", data[16:24])
    if (width, height) != (EXPECTED_WIDTH, EXPECTED_HEIGHT):
        raise ValueError(
            f"image dimensions must be {EXPECTED_WIDTH}x{EXPECTED_HEIGHT}, got {width}x{height}"
        )


def resolve_output_path(env: dict[str, str] | None = None) -> Path:
    """Resolve the output file path from env directory settings.

    MAKEFUN_OUTPUT_DIR and OUTPUT_DIR are directory paths; always append the
    fixed output filename. An empty value is treated as unset and falls back.
    """
    environ = os.environ if env is None else env
    for name in ("MAKEFUN_OUTPUT_DIR", "OUTPUT_DIR"):
        value = environ.get(name)
        if value:  # empty string means unset/fallback per contract
            return Path(value) / OUTPUT_NAME
    return Path("/output") / OUTPUT_NAME


def atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = None
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if fd is not None:
            os.close(fd)
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()


def main() -> None:
    data = read_asset_bytes()
    destination = resolve_output_path()
    atomic_write(destination, data, mode=0o644)


if __name__ == "__main__":
    main()
