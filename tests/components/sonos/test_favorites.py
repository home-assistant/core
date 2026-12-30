"""Test Sonos favorites updates."""

from copy import copy

import pytest
from soco.data_structures import SearchResult

from homeassistant.core import HomeAssistant

from .conftest import MockSoCo, SonosMockEvent


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_missing_favorite_metadata(
    hass: HomeAssistant, soco: MockSoCo, sonos_favorites: SearchResult
) -> None:
    """Skip only the favorite without resource metadata."""
    broken = copy(sonos_favorites[0])
    valid = sonos_favorites[1]
    del broken.resource_meta_data
    soco.music_library.get_sonos_favorites.return_value = SearchResult(
        [broken, valid], "favorites", 2, 2, 2
    )
    service = soco.contentDirectory
    service.subscribe.return_value.callback(
        SonosMockEvent(
            soco,
            service,
            {
                "favorites_update_id": "RINCON_test,14",
                "container_update_i_ds": "FV:2,2,SQ:,34",
            },
        )
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    sources = hass.states.get("media_player.zone_a").attributes["source_list"]
    assert valid.title in sources
    assert broken.title not in sources


@pytest.mark.usefixtures("async_autosetup_sonos")
@pytest.mark.parametrize(
    "changes",
    [
        pytest.param(
            {"favorites_update_id": "RINCON_test,15"}, id="missing-containers"
        ),
        pytest.param(
            {
                "favorites_update_id": "RINCON_test,15",
                "container_update_i_ds": "SQ:,35",
            },
            id="other-container",
        ),
        pytest.param(
            {
                "favorites_update_id": "RINCON_test,15",
                "container_update_i_ds": "FV:2,2,SQ:,34",
            },
            id="already-polled",
        ),
        pytest.param(
            {
                "favorites_update_id": "RINCON_test,14",
                "container_update_i_ds": "FV:2,3",
            },
            id="repeated-event",
        ),
    ],
)
async def test_ignore_favorites_update(
    hass: HomeAssistant, soco: MockSoCo, changes: dict[str, str]
) -> None:
    """Do not refresh favorites twice for the same change."""
    service = soco.contentDirectory
    callback = service.subscribe.return_value.callback
    fetch = soco.music_library.get_sonos_favorites
    fetch.return_value = SearchResult([], "favorites", 0, 0, 2)
    fetch.reset_mock()
    callback(
        SonosMockEvent(
            soco,
            service,
            {
                "favorites_update_id": "RINCON_test,14",
                "container_update_i_ds": "FV:2,2",
            },
        )
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    fetch.assert_called_once()
    assert (
        "66 - Watercolors"
        not in hass.states.get("media_player.zone_a").attributes["source_list"]
    )
    callback(SonosMockEvent(soco, service, changes))
    await hass.async_block_till_done(wait_background_tasks=True)
    fetch.assert_called_once()
