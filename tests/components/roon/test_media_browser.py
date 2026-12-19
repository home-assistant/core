"""Tests for the Roon media browser."""

from unittest.mock import MagicMock

import pytest

from homeassistant.components.media_player import BrowseError
from homeassistant.components.roon.media_browser import browse_media


@pytest.mark.parametrize("browse_result", ["MOO/1 COMPLETE InvalidItemKey", None])
def test_browse_failed(browse_result: str | None) -> None:
    """Raise a browse error when Roon does not return the list."""
    server = MagicMock()
    server.roonapi.browse_browse.return_value = browse_result

    with pytest.raises(BrowseError, match="Media not found: library / 16:0"):
        browse_media("zone", server, "library", "16:0")

    server.roonapi.browse_load.assert_not_called()
