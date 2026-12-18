"""Shared pytest fixtures and helpers."""

from __future__ import annotations

from pathlib import Path

import pytest

SYNTHETIC_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic"


@pytest.fixture(scope="session")
def valid_dir() -> Path:
    return SYNTHETIC_DIR / "xml"


@pytest.fixture(scope="session")
def defect_dir() -> Path:
    return SYNTHETIC_DIR / "xml_defects"


@pytest.fixture(scope="session")
def attack_dir() -> Path:
    return SYNTHETIC_DIR / "xml_attacks"
