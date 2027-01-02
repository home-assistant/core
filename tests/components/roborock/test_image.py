"""Test Roborock Image platform."""

import copy
from datetime import timedelta
from http import HTTPStatus
import logging
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import ClientSessionGenerator
from roborock import MultiMapsList, MultiMapsListMapInfo, RoborockException
from roborock.data import CombinedMapInfo, RoborockStateCode
from roborock.devices.traits.v1.map_content import MapContent

from homeassistant.components.roborock.const import V1_LOCAL_NOT_CLEANING_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import FakeDevice, make_home_trait, set_trait_attributes
from .mock_data import (
    HOME_DATA,
    MAP_DATA,
    MULTI_MAP_LIST,
    MULTI_MAP_LIST_NO_MAP_NAMES,
    ROOM_MAPPING,
    STATUS,
)

_LOGGER = logging.getLogger(__name__)


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to set platforms used in the test."""
    return [Platform.IMAGE]


async def test_floorplan_image(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_devices: list[FakeDevice],
) -> None:
    """Test floor plan map image is correctly set up."""
    assert len(hass.states.async_all("image")) == 6
    assert hass.states.get("image.roborock_q7_map") is not None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None
    # Load the image on demand
    client = await hass_client()
    resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
    assert resp.status == HTTPStatus.OK
    body = await resp.read()
    assert body is not None
    assert body == b"\x89PNG-001"

    # Call a second time - this time forcing it to update - and save new image
    now = dt_util.utcnow() + timedelta(minutes=61)

    # Update maps for all v1 devices
    for fake_vacuum in fake_devices:
        if fake_vacuum.v1_properties is None:
            continue
        assert fake_vacuum.v1_properties
        fake_vacuum.v1_properties.status.in_cleaning = 1
        assert fake_vacuum.v1_properties.map_content
        fake_vacuum.v1_properties.map_content.image_content = b"\x89PNG-002"

    with (
        patch(
            "homeassistant.components.roborock.coordinator.dt_util.utcnow",
            return_value=now,
        ),
    ):
        # This should call parse_map twice as the both devices are in cleaning.
        async_fire_time_changed(hass, now)
        # Refresh device in the background
        await hass.async_block_till_done()

        resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
        assert resp.status == HTTPStatus.OK
        resp = await client.get("/api/image_proxy/image.roborock_s7_2_upstairs")
        assert resp.status == HTTPStatus.OK
        resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_downstairs")
    assert resp.status == HTTPStatus.OK
    body = await resp.read()
    assert body is not None


async def test_fail_updating_image(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_vacuum: FakeDevice,
) -> None:
    """Test that we handle failing getting the image after it has already been setup."""
    client = await hass_client()

    previous_state = hass.states.get("image.roborock_s7_maxv_upstairs").state

    # Refreshing the map should fail, but we should still be able
    # to get the existing image.
    assert fake_vacuum.v1_properties
    fake_vacuum.v1_properties.home.refresh.side_effect = RoborockException
    fake_vacuum.v1_properties.status.in_cleaning = 1

    now = dt_util.utcnow() + timedelta(seconds=91)
    with (
        patch(
            "homeassistant.components.roborock.coordinator.dt_util.utcnow",
            return_value=now,
        ),
    ):
        async_fire_time_changed(hass, now)
        # Refresh device in the background
        await hass.async_block_till_done()

        resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
    # The map should load fine from the coordinator, but it should not update the
    # last_updated timestamp.
    assert resp.ok
    assert previous_state == hass.states.get("image.roborock_s7_maxv_upstairs").state


async def test_map_status_change(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_vacuum: FakeDevice,
) -> None:
    """Test floor plan map image is correctly updated on status change."""
    assert len(hass.states.async_all("image")) == 6

    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None
    client = await hass_client()
    resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
    assert resp.status == HTTPStatus.OK
    old_body = await resp.read()
    assert old_body == b"\x89PNG-001"

    _LOGGER.debug("First image fetch complete")

    # Call a second time. This interval does not directly trigger a map update, but does
    # trigger a status update which detects the state has changed and uddates the map
    now = dt_util.utcnow() + V1_LOCAL_NOT_CLEANING_INTERVAL

    assert fake_vacuum.v1_properties
    fake_vacuum.v1_properties.status.state = RoborockStateCode.returning_home
    fake_vacuum.v1_properties.home.home_map_content = {
        0: MapContent(
            image_content=b"\x89PNG-003",
            map_data=copy.deepcopy(MAP_DATA),
        )
    }

    with patch(
        "homeassistant.components.roborock.coordinator.dt_util.utcnow",
        return_value=now,
    ):
        async_fire_time_changed(hass, now)
        # Refresh device in the background
        await hass.async_block_till_done()

        resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")

        assert resp.status == HTTPStatus.OK
        body = await resp.read()
        assert body is not None
        assert body != old_body


@pytest.mark.parametrize(
    ("multi_maps_list", "expected_entity_ids"),
    [
        (
            MULTI_MAP_LIST,
            {
                "image.roborock_s7_2_downstairs",
                "image.roborock_s7_2_upstairs",
                "image.roborock_s7_maxv_downstairs",
                "image.roborock_s7_maxv_upstairs",
                "image.roborock_q7_map",
                "image.roborock_q10_s5_map",
            },
        ),
        (
            MULTI_MAP_LIST_NO_MAP_NAMES,
            {
                "image.roborock_s7_2_downstairs",
                "image.roborock_s7_2_upstairs",
                "image.roborock_q7_map",
                # Expect default names based on map flags
                "image.roborock_s7_maxv_map_0",
                "image.roborock_s7_maxv_map_1",
                "image.roborock_q10_s5_map",
            },
        ),
    ],
)
async def test_image_entity_naming(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
    multi_maps_list: MultiMapsList,
    expected_entity_ids: set[str],
) -> None:
    """Test entity naming when no map name is set."""
    # Override one of the vacuums multi map list response based on the
    # test parameterization
    assert fake_vacuum.v1_properties
    fake_vacuum.v1_properties.home = make_home_trait(
        map_info=multi_maps_list.map_info or [],
        current_map=STATUS.current_map,
        room_mapping=ROOM_MAPPING,
        rooms=HOME_DATA.rooms,
    )

    # Setup the config entry
    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    # Verify the image entities are created with the expected names
    assert {
        state.entity_id for state in hass.states.async_all("image")
    } == expected_entity_ids


async def test_q10_map_image(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q10_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the push-driven Q10 map image."""
    entity_id = "image.roborock_q10_s5_map"
    assert hass.states.get(entity_id) is not None

    # The map pushed before startup is served
    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-q10"

    assert fake_q10_vacuum.b01_q10_properties is not None
    map_trait = fake_q10_vacuum.b01_q10_properties.map

    def push_update() -> None:
        for call in map_trait.add_update_listener.call_args_list:
            call.args[0]()

    # A push that does not change the map content must not update the entity
    state = hass.states.get(entity_id)
    assert state is not None
    last_updated = state.state
    freezer.tick(timedelta(seconds=30))
    push_update()
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == last_updated

    # The device pushes an updated map
    freezer.tick(timedelta(seconds=30))
    map_trait.image_content = b"\x89PNG-q10-new"
    push_update()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state != last_updated
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-q10-new"


async def test_q7_map_image_push_update(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_devices: list[FakeDevice],
) -> None:
    """Test the Q7 map image is updated from a push notification."""
    entity_id = "image.roborock_q7_map"
    assert hass.states.get(entity_id) is not None

    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-q7"

    q7_devices = [
        device for device in fake_devices if device.b01_q7_properties is not None
    ]
    assert len(q7_devices) == 1
    map_content = q7_devices[0].b01_q7_properties.map_content
    map_content.image_content = b"\x89PNG-q7-new"

    # Simulate a map-content update from the device.
    map_content.add_update_listener.call_args.args[0]()
    await hass.async_block_till_done()

    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-q7-new"


async def test_map_load_delayed(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test map entities are not created if no maps initially exist, but are added dynamically later."""
    assert fake_vacuum.v1_properties
    home_trait = fake_vacuum.v1_properties.home

    def notify_listeners() -> None:
        for call in home_trait.add_update_listener.call_args_list:
            call.args[0]()

    # Start with no maps
    home_trait.home_map_info = None
    home_trait.home_map_content = None

    # Setup the config entry
    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    # Assert no map entities for fake_vacuum are created initially
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is None

    # Add first map (Main Floor, flag 0)
    home_trait.home_map_info = {
        0: CombinedMapInfo(name="Main Floor", map_flag=0, rooms=[])
    }
    home_trait.home_map_content = {
        0: MapContent(image_content=b"\x89PNG-001", map_data=None)
    }

    # Notify update listener
    notify_listeners()
    await hass.async_block_till_done()

    # Assert first map entity is created, second is still None
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is not None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is None

    # Add second map (Upstairs, flag 1)
    home_trait.home_map_info = {
        **home_trait.home_map_info,
        1: CombinedMapInfo(name="Upstairs", map_flag=1, rooms=[]),
    }
    home_trait.home_map_content = {
        **home_trait.home_map_content,
        1: MapContent(image_content=b"\x89PNG-002", map_data=None),
    }

    # Notify update listener
    notify_listeners()
    await hass.async_block_till_done()

    # Assert both map entities exist
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is not None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None

    # No-op update (no changes)
    notify_listeners()
    await hass.async_block_till_done()

    # Assert both map entities still exist
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is not None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None

    # Remove first map (Main Floor, flag 0)
    home_trait.home_map_info = {
        1: CombinedMapInfo(name="Upstairs", map_flag=1, rooms=[])
    }
    home_trait.home_map_content = {
        1: MapContent(image_content=b"\x89PNG-002", map_data=None)
    }

    # Notify update listener
    notify_listeners()
    await hass.async_block_till_done()

    # Assert first map entity is removed, second still exists
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None


async def test_q7_map_image_coordinator_update(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Q7 map image is updated by the coordinator."""
    entity_id = "image.roborock_q7_map"
    assert hass.states.get(entity_id) is not None

    assert fake_q7_vacuum.b01_q7_properties is not None
    api = fake_q7_vacuum.b01_q7_properties
    map_content_trait = api.map_content

    api.map.refresh.assert_awaited()

    map_content_trait.image_content = b"\x89PNG-q7"
    freezer.tick(timedelta(seconds=65))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # The initial image is served via the proxy
    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-q7"

    # A coordinator tick that does not change image_content must not update the entity
    state = hass.states.get(entity_id)
    assert state is not None
    last_updated = state.state
    freezer.tick(timedelta(seconds=65))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == last_updated

    map_content_trait.image_content = b"\x89PNG-q7-new"
    freezer.tick(timedelta(seconds=65))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state != last_updated
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-q7-new"

    # Setting image_content to None keeps the last cached image
    map_content_trait.image_content = None
    freezer.tick(timedelta(seconds=65))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-q7-new"


async def test_q7_map_initial_fetch_exception(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_q7_vacuum: FakeDevice,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test Q7 map initial fetch handles a refresh failure gracefully."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.roborock")
    assert fake_q7_vacuum.b01_q7_properties is not None

    fake_q7_vacuum.b01_q7_properties.map.refresh.side_effect = RoborockException("boom")

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_roborock_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("image.roborock_q7_map") is not None
    assert "Failed to refresh Q7 map: boom" in caplog.text


@patch("homeassistant.components.roborock.coordinator.MAP_SLEEP", 0)
async def test_recover_missing_map_when_map_present_is_zero(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_vacuum: FakeDevice,
) -> None:
    """Test reloading selected map automatically when map_present is 0."""
    assert fake_vacuum.v1_properties
    status_trait = fake_vacuum.v1_properties.status
    maps_trait = fake_vacuum.v1_properties.maps
    home_trait = fake_vacuum.v1_properties.home

    map_present_value = 0

    async def refresh_status() -> None:
        set_trait_attributes(status_trait, STATUS)
        status_trait.map_present = map_present_value

    async def set_current_map(map_flag: int) -> None:
        nonlocal map_present_value
        map_present_value = 1
        status_trait.map_present = 1
        home_trait.home_map_content = {
            **home_trait.home_map_content,
            map_flag: MapContent(
                image_content=b"\x89PNG-RECOVERED",
                map_data=copy.deepcopy(MAP_DATA),
            ),
        }

    status_trait.refresh.side_effect = refresh_status
    maps_trait.current_map = 0
    maps_trait.set_current_map.side_effect = set_current_map
    home_trait.home_map_content = {
        0: MapContent(
            image_content=b"\x89PNG-NO-MAP",
            map_data=copy.deepcopy(MAP_DATA),
        ),
        1: MapContent(
            image_content=b"\x89PNG-001",
            map_data=copy.deepcopy(MAP_DATA),
        ),
    }

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    maps_trait.set_current_map.assert_awaited_once_with(0)
    client = await hass_client()
    resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-RECOVERED"


@patch("homeassistant.components.roborock.coordinator.MAP_SLEEP", 0)
async def test_recover_missing_map_not_repeated_when_still_zero(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test missing map recovery is not spammed if map_present remains 0."""
    assert fake_vacuum.v1_properties
    status_trait = fake_vacuum.v1_properties.status
    maps_trait = fake_vacuum.v1_properties.maps

    async def refresh_status() -> None:
        set_trait_attributes(status_trait, STATUS)
        status_trait.map_present = 0

    status_trait.refresh.side_effect = refresh_status
    maps_trait.current_map = 0

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    assert maps_trait.set_current_map.await_count == 1

    now = dt_util.utcnow() + V1_LOCAL_NOT_CLEANING_INTERVAL
    with patch(
        "homeassistant.components.roborock.coordinator.dt_util.utcnow",
        return_value=now,
    ):
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()

    assert maps_trait.set_current_map.await_count == 1


@patch("homeassistant.components.roborock.coordinator.MAP_SLEEP", 0)
async def test_recover_missing_map_skipped_while_cleaning(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test missing map recovery is skipped while cleaning and runs once idle."""
    assert fake_vacuum.v1_properties
    status_trait = fake_vacuum.v1_properties.status
    maps_trait = fake_vacuum.v1_properties.maps

    in_cleaning_value = 1
    state_value = RoborockStateCode.cleaning
    map_present_value = 0

    async def refresh_status() -> None:
        set_trait_attributes(status_trait, STATUS)
        status_trait.in_cleaning = in_cleaning_value
        status_trait.state = state_value
        status_trait.map_present = map_present_value

    async def set_current_map(map_flag: int) -> None:
        nonlocal map_present_value
        map_present_value = 1
        status_trait.map_present = 1

    status_trait.refresh.side_effect = refresh_status
    maps_trait.current_map = 0
    maps_trait.set_current_map.side_effect = set_current_map

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    maps_trait.set_current_map.assert_not_awaited()

    in_cleaning_value = 0
    state_value = RoborockStateCode.charging
    now = dt_util.utcnow() + V1_LOCAL_NOT_CLEANING_INTERVAL
    with patch(
        "homeassistant.components.roborock.coordinator.dt_util.utcnow",
        return_value=now,
    ):
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()

    maps_trait.set_current_map.assert_awaited_once_with(0)


@patch("homeassistant.components.roborock.coordinator.MAP_SLEEP", 0)
async def test_recover_missing_map_skipped_while_returning_and_retries_when_docked(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test recovery waits until idle/charging even if in_cleaning is 0."""
    assert fake_vacuum.v1_properties
    status_trait = fake_vacuum.v1_properties.status
    maps_trait = fake_vacuum.v1_properties.maps

    state_value = RoborockStateCode.returning_home
    map_present_value = 0

    async def refresh_status() -> None:
        set_trait_attributes(status_trait, STATUS)
        status_trait.in_cleaning = 0
        status_trait.state = state_value
        status_trait.map_present = map_present_value

    async def set_current_map(map_flag: int) -> None:
        nonlocal map_present_value
        map_present_value = 1
        status_trait.map_present = 1

    status_trait.refresh.side_effect = refresh_status
    maps_trait.current_map = 0
    maps_trait.set_current_map.side_effect = set_current_map

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    maps_trait.set_current_map.assert_not_awaited()

    state_value = RoborockStateCode.charging
    now = dt_util.utcnow() + V1_LOCAL_NOT_CLEANING_INTERVAL
    with patch(
        "homeassistant.components.roborock.coordinator.dt_util.utcnow",
        return_value=now,
    ):
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()

    maps_trait.set_current_map.assert_awaited_once_with(0)


@patch("homeassistant.components.roborock.coordinator.MAP_SLEEP", 0)
async def test_recover_missing_map_single_map_fallbacks_and_no_selection(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test fallback map flag resolution when current_map is None."""
    assert fake_vacuum.v1_properties
    status_trait = fake_vacuum.v1_properties.status
    maps_trait = fake_vacuum.v1_properties.maps
    home_trait = fake_vacuum.v1_properties.home

    state_value = RoborockStateCode.charging

    async def refresh_status() -> None:
        set_trait_attributes(status_trait, STATUS)
        status_trait.state = state_value
        status_trait.state_name = state_value.display_name
        status_trait.map_present = 0

    status_trait.refresh.side_effect = refresh_status
    maps_trait.current_map = None

    # Fallback 1: single entry in maps.map_info
    maps_trait.map_info = [MultiMapsListMapInfo(map_flag=2, name="OnlyMap")]
    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()
    maps_trait.set_current_map.assert_awaited_once_with(2)

    # Fallback 2: single entry in home.home_map_info when maps.map_info is None
    maps_trait.set_current_map.reset_mock()
    maps_trait.map_info = None
    home_trait.home_map_info = {
        3: CombinedMapInfo(name="CachedOnly", map_flag=3, rooms=[])
    }
    state_value = RoborockStateCode.idle
    freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    maps_trait.set_current_map.assert_awaited_once_with(3)

    # Multiple maps with current_map=None -> ambiguous, does not reload
    maps_trait.set_current_map.reset_mock()
    status_trait.refresh.reset_mock()
    home_trait.home_map_info = {
        0: CombinedMapInfo(name="Upstairs", map_flag=0, rooms=[]),
        1: CombinedMapInfo(name="Downstairs", map_flag=1, rooms=[]),
    }
    state_value = RoborockStateCode.charging
    freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    status_trait.refresh.assert_awaited()
    maps_trait.set_current_map.assert_not_awaited()

    # Known multi-map list is authoritative even if home_map_info has one entry
    maps_trait.set_current_map.reset_mock()
    maps_trait.map_info = [
        MultiMapsListMapInfo(map_flag=0, name="Upstairs"),
        MultiMapsListMapInfo(map_flag=1, name="Downstairs"),
    ]
    home_trait.home_map_info = {
        3: CombinedMapInfo(name="CachedOnly", map_flag=3, rooms=[])
    }
    state_value = RoborockStateCode.charging_complete
    freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    maps_trait.set_current_map.assert_not_awaited()


@patch("homeassistant.components.roborock.coordinator.MAP_SLEEP", 0)
async def test_recover_missing_map_handles_command_and_refresh_errors(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test error handling when set_current_map or update_map fails during recovery."""
    assert fake_vacuum.v1_properties
    status_trait = fake_vacuum.v1_properties.status
    maps_trait = fake_vacuum.v1_properties.maps
    home_trait = fake_vacuum.v1_properties.home

    state_value = RoborockStateCode.charging

    async def refresh_status() -> None:
        set_trait_attributes(status_trait, STATUS)
        status_trait.state = state_value
        status_trait.state_name = state_value.display_name
        status_trait.map_present = 0

    status_trait.refresh.side_effect = refresh_status
    maps_trait.current_map = 0
    maps_trait.set_current_map.side_effect = RoborockException("load failed")

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_roborock_entry.state is ConfigEntryState.LOADED

    # Next state transition retries and covers update_map raising HomeAssistantError
    maps_trait.set_current_map.side_effect = None
    home_trait.refresh.side_effect = RoborockException("refresh failed")
    state_value = RoborockStateCode.idle
    freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert maps_trait.set_current_map.await_count == 2

    # Unchanged idle state retries failed map refresh without repeating LOAD_MULTI_MAP
    home_trait.refresh.side_effect = None
    home_trait.refresh.reset_mock()
    freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert maps_trait.set_current_map.await_count == 2
    home_trait.refresh.assert_awaited_once()

    # When recovery fails on a transition, fallback map update error is also handled
    maps_trait.set_current_map.side_effect = RoborockException("load failed")
    home_trait.refresh.reset_mock()
    state_value = RoborockStateCode.charging
    freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert maps_trait.set_current_map.await_count == 3
    home_trait.refresh.assert_awaited_once()
