"""Test collection utils."""

import pytest

from homeassistant.util.collection import chunked_or_all


def test_chunked_or_all() -> None:
    """Split larger collections into lists, including a partial last batch."""
    assert list(chunked_or_all(range(5), 2)) == [[0, 1], [2, 3], [4]]


@pytest.mark.parametrize("size", [0, 1, 2])
def test_chunked_or_all_no_copy(size: int) -> None:
    """Return the original collection when it fits in one batch."""
    incoming = list(range(size))
    (batch,) = chunked_or_all(incoming, 2)
    assert batch is incoming
