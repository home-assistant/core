"""Tests for browsing image collections."""

from pathlib import Path

import pytest

from homeassistant.components import media_source
from homeassistant.components.media_player import BrowseError
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .helpers import config_entry_from_uri

COLLECTIONS = "media-source://collection_image"
LOCAL = "media-source://media_source/local"


async def test_browse_collection(
    hass: HomeAssistant, tmp_path: Path, entity_registry: er.EntityRegistry
) -> None:
    """Browse a collection and open a photo through its original source."""
    hass.config.media_dirs["local"] = str(tmp_path)
    for name in ("summer", "spring"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "photo.png").touch()
        (folder / "track.mp3").touch()

    assert await async_setup_component(hass, "media_source", {})
    entry = config_entry_from_uri([f"{LOCAL}/summer", f"{LOCAL}/spring"])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    root = await media_source.async_browse_media(hass, None)
    assert any(child.media_content_id == COLLECTIONS for child in root.children)
    collections = await media_source.async_browse_media(hass, COLLECTIONS)
    assert collections.title == "Collections"
    [collection] = collections.children
    assert collection.title == entry.title
    assert collection.can_expand
    assert not collection.can_play

    entity_registry.async_update_entity("image.random_image", name="Holidays")
    await hass.async_block_till_done()
    collections = await media_source.async_browse_media(hass, COLLECTIONS)
    [renamed] = collections.children
    assert renamed.title == "Holidays"
    assert renamed.media_content_id == collection.media_content_id

    current_image = hass.states.get("image.random_image")
    album = await media_source.async_browse_media(hass, collection.media_content_id)
    assert album.title == "Holidays"
    assert [photo.media_content_id for photo in album.children] == [
        f"{LOCAL}/summer/photo.png",
        f"{LOCAL}/spring/photo.png",
    ]
    photo = album.children[0]
    assert photo.can_play
    resolved = await media_source.async_resolve_media(
        hass, photo.media_content_id, None
    )
    assert resolved.path == tmp_path / "summer" / "photo.png"
    assert hass.states.get("image.random_image") is current_image

    with pytest.raises(media_source.Unresolvable):
        await media_source.async_resolve_media(hass, collection.media_content_id, None)

    assert await hass.config_entries.async_unload(entry.entry_id)
    collections = await media_source.async_browse_media(hass, COLLECTIONS)
    assert collections.children == []
    with pytest.raises(BrowseError, match="The image collection could not be found"):
        await media_source.async_browse_media(hass, collection.media_content_id)
