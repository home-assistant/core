"""Helpers for working with collections."""

from collections.abc import Collection, Iterable
from itertools import batched
from typing import Any


def chunked_or_all(iterable: Collection[Any], chunked_num: int) -> Iterable[Any]:
    """Return batches of up to chunked_num items without copying collections that fit."""
    if len(iterable) <= chunked_num:
        return (iterable,)
    return map(list, batched(iterable, chunked_num, strict=False))
