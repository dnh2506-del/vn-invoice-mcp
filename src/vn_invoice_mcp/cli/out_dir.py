"""Safe `--out` directory resolution preventing accidental overwrites."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

ClockFn = Callable[[], datetime]


def resolve_out_dir(
    out_dir: Path,
    *,
    expected_files: Sequence[str],
    overwrite: bool = False,
    clock_fn: ClockFn | None = None,
) -> Path:
    """Resolve destination directory without deleting unrelated files.

    When `overwrite=False` and `out_dir` already contains any expected output file (or any entry
    when `expected_files` is empty), creates a deterministic timestamp subdirectory
    `YYYYMMDD_HHMMSS` (with `_1`, `_2`, ... suffixes if that directory already exists).
    """
    if overwrite:
        out_dir.mkdir(parents=True, exist_ok=True)
        return out_dir

    has_existing = out_dir.exists() and (
        any((out_dir / name).exists() for name in expected_files)
        if expected_files
        else any(out_dir.iterdir())
    )
    if not has_existing:
        out_dir.mkdir(parents=True, exist_ok=True)
        return out_dir

    now = clock_fn() if clock_fn is not None else datetime.now()
    base_stamp = now.strftime("%Y%m%d_%H%M%S")
    candidate = out_dir / base_stamp
    suffix = 1
    while candidate.exists():
        candidate = out_dir / f"{base_stamp}_{suffix}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


__all__ = ["ClockFn", "resolve_out_dir"]
