"""Deterministic SplitMix64 PRNG using pure Python integers (zero float, zero `random`)."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from decimal import Decimal
from typing import TypeVar

MASK = 0xFFFFFFFFFFFFFFFF
GAMMA = 0x9E3779B97F4A7C15
_MUL1 = 0xBF58476D1CE4E5B9
_MUL2 = 0x94D049BB133111EB
_UINT64_SPACE = 1 << 64
_OPEN_DECIMAL_MOD = 999_999_999_999_999

T = TypeVar("T")


class Rng:
    """Seed-deterministic SplitMix64 random number generator."""

    __slots__ = ("_seed", "_state")

    def __init__(self, seed: int) -> None:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError("seed must be an int (not bool)")
        self._seed = seed
        self._state = seed & MASK

    @property
    def seed(self) -> int:
        """Original integer seed used to initialize this generator."""
        return self._seed

    def next_u64(self) -> int:
        """Advance SplitMix64 state and return the next unsigned 64-bit integer."""
        self._state = (self._state + GAMMA) & MASK
        z = self._state
        z = ((z ^ (z >> 30)) * _MUL1) & MASK
        z = ((z ^ (z >> 27)) * _MUL2) & MASK
        return z ^ (z >> 31)

    def randint(self, a: int, b: int) -> int:
        """Return an unbiased integer in inclusive range `[a, b]` via rejection sampling."""
        if isinstance(a, bool) or isinstance(b, bool):
            raise TypeError("randint bounds must be ints (not bool)")
        if a > b:
            raise ValueError(f"randint lower bound {a} > upper bound {b}")
        if a == b:
            return a
        span = b - a + 1
        if span > _UINT64_SPACE:
            raise ValueError("randint span exceeds 64-bit SplitMix64 range")
        limit = (_UINT64_SPACE // span) * span
        while True:
            value = self.next_u64()
            if value < limit:
                return a + (value % span)

    def choice(self, seq: Sequence[T]) -> T:
        """Choose one element uniformly from a non-empty sequence."""
        if not seq:
            raise ValueError("choice sequence must not be empty")
        return seq[self.randint(0, len(seq) - 1)]

    def weighted_choice(self, items: Sequence[T], weights: Sequence[int]) -> T:
        """Choose an element using non-negative integer weights via cumulative scan."""
        if not items or len(items) != len(weights):
            raise ValueError("items and weights must be non-empty and equal length")
        total = 0
        for w in weights:
            if isinstance(w, bool) or not isinstance(w, int):
                raise TypeError("weights must be ints (not bool)")
            if w < 0:
                raise ValueError("weights must be non-negative")
            total += w
        if total <= 0:
            raise ValueError("sum of weights must be positive")
        target = self.randint(0, total - 1)
        cumulative = 0
        for item, w in zip(items, weights, strict=True):
            cumulative += w
            if target < cumulative:
                return item
        return items[-1]  # pragma: no cover

    def uniform_open_decimal(self) -> Decimal:
        """Return a Decimal strictly inside `(0, 1)` with 15 fractional digits, no division."""
        mantissa = 1 + (self.next_u64() % _OPEN_DECIMAL_MOD)
        return Decimal(mantissa).scaleb(-15)

    def fork(self, label: str) -> Rng:
        """Derive a deterministic child `Rng` independent of Python `hash()` randomization."""
        digest = hashlib.sha256(f"{self._seed}:{label}".encode()).digest()
        sub_seed = int.from_bytes(digest[:8], byteorder="big", signed=False)
        return Rng(sub_seed)
