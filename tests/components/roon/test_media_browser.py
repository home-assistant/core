"""Tests for the Roon media browser."""

from unittest.mock import MagicMock

import pytest

from homeassistant.components.media_player import BrowseError
from homeassistant.components.roon.media_browser import browse_media


@pytest.mark.parametrize(
    ("folder_id", "expected_thumbnail"),
    [
        (None, "/api/brands/integration/roon/logo.png"),
        ("artists", None),
    ],
)
def test_folder_thumbnails(
    folder_id: str | None, expected_thumbnail: str | None
) -> None:
    """Use the logo only for root folders without artwork."""
    server = MagicMock()
    api = server.roonapi
    api.browse_browse.return_value = {"list": {"title": "Library", "count": 3}}
    api.browse_load.return_value = {
        "items": [
            {"title": "Genres", "item_key": "genres", "hint": "list"},
            {
                "title": "Albums",
                "item_key": "albums",
                "hint": "list",
                "image_key": "art",
            },
            {"title": "Shuffle", "item_key": "shuffle", "hint": "action"},
        ]
    }
    api.get_image.return_value = "https://example.com/cover.jpg"

    result = browse_media("zone", server, "library", folder_id)

    assert [item.thumbnail for item in result.children] == [
        expected_thumbnail,
        "https://example.com/cover.jpg",
        None,
    ]


@pytest.mark.parametrize("browse_result", ["MOO/1 COMPLETE InvalidItemKey", None])
def test_browse_failed(browse_result: str | None) -> None:
    """Raise a browse error when Roon does not return the list."""
    server = MagicMock()
    server.roonapi.browse_browse.return_value = browse_result

    with pytest.raises(BrowseError, match="Media not found: library / 16:0"):
        browse_media("zone", server, "library", "16:0")

    server.roonapi.browse_load.assert_not_called()
