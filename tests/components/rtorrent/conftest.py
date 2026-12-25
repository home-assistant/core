"""Fixtures for the rtorrent tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest

# system.multicall answer for an idle client: both global rates, then the five
# d.multicall2 views, each without torrents
IDLE_RESPONSE = ([[0], [0], [[]], [[]], [[]], [[]], [[]]],)


@pytest.fixture
def mock_rtorrent_request() -> Generator[MagicMock]:
    """Mock the XML-RPC requests to rtorrent."""
    with patch(
        "xmlrpc.client.Transport.request", return_value=IDLE_RESPONSE
    ) as mock_request:
        yield mock_request
