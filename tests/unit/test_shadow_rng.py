"""Unit tests for shadow SplitMix64 RNG."""

from __future__ import annotations

import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.shadow.rng import Rng


@pytest.mark.unit
def test_splitmix64_reference_vector_seed_zero() -> None:
    """Verify against Sebastiano Vigna's canonical splitmix64.c output for seed=0."""
    # Source: https://prng.di.unimi.it/splitmix64.c (state incremented by GAMMA before mixing).
    rng = Rng(0)
    assert rng.seed == 0
    assert rng.next_u64() == 0xE220A8397B1DCDAF


@pytest.mark.unit
def test_rng_init_rejects_bool_and_non_int() -> None:
    with pytest.raises(TypeError):
        Rng(True)
    with pytest.raises(TypeError):
        Rng("123")  # type: ignore[arg-type]


@pytest.mark.unit
def test_randint_bounds_and_errors() -> None:
    rng = Rng(123)
    assert rng.randint(7, 7) == 7
    vals = {rng.randint(10, 15) for _ in range(200)}
    assert vals == {10, 11, 12, 13, 14, 15}

    with pytest.raises(ValueError):
        rng.randint(5, 3)
    with pytest.raises(TypeError):
        rng.randint(True, 5)
    with pytest.raises(ValueError):
        rng.randint(0, 1 << 64)


@pytest.mark.unit
def test_randint_rejection_sampling_branch() -> None:
    # Craft a fake RNG yielding an out-of-limit value first, then an in-limit value.
    class _RiggedRng(Rng):
        def __init__(self) -> None:
            super().__init__(0)
            self._seq = iter([(1 << 64) - 1, 5])

        def next_u64(self) -> int:
            return next(self._seq)

    rigged = _RiggedRng()
    assert rigged.randint(0, 2) == 2


@pytest.mark.unit
def test_choice_and_weighted_choice() -> None:
    rng = Rng(99)
    with pytest.raises(ValueError):
        rng.choice(())
    picked = {rng.choice(("a", "b", "c")) for _ in range(100)}
    assert picked == {"a", "b", "c"}

    counts = {"x": 0, "y": 0}
    for _ in range(500):
        counts[rng.weighted_choice(("x", "y"), (9, 1))] += 1
    assert counts["x"] > counts["y"] * 4
    assert counts["y"] > 0

    assert rng.weighted_choice(("only",), (5,)) == "only"
    assert rng.weighted_choice(("skip", "take"), (0, 3)) == "take"

    with pytest.raises(ValueError):
        rng.weighted_choice((), ())
    with pytest.raises(ValueError):
        rng.weighted_choice(("a", "b"), (1,))
    with pytest.raises(TypeError):
        rng.weighted_choice(("a",), (True,))
    with pytest.raises(ValueError):
        rng.weighted_choice(("a",), (-1,))
    with pytest.raises(ValueError):
        rng.weighted_choice(("a", "b"), (0, 0))


@pytest.mark.unit
def test_uniform_open_decimal_strictly_open_unit_interval() -> None:
    rng = Rng(777)
    for _ in range(200):
        val = rng.uniform_open_decimal()
        assert isinstance(val, Decimal)
        assert Decimal(0) < val < Decimal(1)


@pytest.mark.unit
def test_fork_stable_across_pythonhashseed_processes() -> None:
    src_dir = str(Path(__file__).resolve().parents[2] / "src")
    script = "from vn_invoice_mcp.shadow.rng import Rng; print(Rng(42).fork('table:hd').next_u64())"
    outputs: list[str] = []
    for hash_seed in ("1", "9999"):
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = hash_seed
        env["PYTHONPATH"] = src_dir
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        outputs.append(proc.stdout.strip())
    assert outputs[0] == outputs[1]
    assert int(outputs[0]) == Rng(42).fork("table:hd").next_u64()
