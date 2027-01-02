"""Test Roborock Image platform."""

import asyncio
import copy
from datetime import timedelta
from http import HTTPStatus
import logging
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import ClientSessionGenerator
from roborock import MultiMapsList, RoborockException
from roborock.data import CombinedMapInfo, RoborockStateCode
from roborock.devices.traits.v1.map_content import MapContent

from homeassistant.components.homeassistant import (
    DOMAIN as HA_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.roborock.const import (
    V1_LOCAL_IN_CLEANING_INTERVAL,
    V1_LOCAL_NOT_CLEANING_INTERVAL,
)
from homeassistant.components.roborock.coordinator import MIN_UNAVAILABLE_DURATION
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, CommonServiceArgument, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import REQUEST_REFRESH_DEFAULT_COOLDOWN
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import FakeDevice, make_home_trait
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


@pytest.mark.parametrize("platforms", [[Platform.IMAGE, Platform.VACUUM]])
@pytest.mark.usefixtures("setup_entry")
async def test_map_update_does_not_block_state_updates(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test slow map updates run in the background without blocking entity updates."""
    assert fake_vacuum.v1_properties is not None
    initial_image_state = hass.states.get("image.roborock_s7_maxv_upstairs")
    assert initial_image_state is not None

    map_started = asyncio.Event()
    release_map = asyncio.Event()

    async def slow_first_refresh() -> None:
        map_started.set()
        await release_map.wait()
        fake_vacuum.v1_properties.home.home_map_content = {
            0: MapContent(
                image_content=b"\x89PNG-updated-1",
                map_data=copy.deepcopy(MAP_DATA),
            )
        }

    async def second_refresh() -> None:
        fake_vacuum.v1_properties.home.home_map_content = {
            0: MapContent(
                image_content=b"\x89PNG-updated-2",
                map_data=copy.deepcopy(MAP_DATA),
            )
        }

    refresh_handlers = iter([slow_first_refresh, second_refresh])

    async def next_refresh() -> None:
        await next(refresh_handlers)()

    fake_vacuum.v1_properties.home.refresh.reset_mock()
    fake_vacuum.v1_properties.home.refresh.side_effect = next_refresh
    # Prevent the fixture's default refresh() from resetting status back to STATUS.
    fake_vacuum.v1_properties.status.refresh.side_effect = None
    fake_vacuum.v1_properties.status.state = RoborockStateCode.cleaning
    fake_vacuum.v1_properties.status.state_name = (
        RoborockStateCode.cleaning.display_name
    )
    fake_vacuum.v1_properties.status.in_cleaning = 1

    try:
        # Poll completes immediately even though map refresh is still waiting.
        freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
        async_fire_time_changed(hass)
        await asyncio.wait_for(map_started.wait(), timeout=1.0)
        await asyncio.sleep(0)

        vacuum_state = hass.states.get("vacuum.roborock_s7_maxv")
        assert vacuum_state is not None
        assert vacuum_state.state == "cleaning"
        assert fake_vacuum.v1_properties.home.refresh.call_count == 1

        # A state transition during an in-flight map update still updates status
        # entities immediately, skips starting a concurrent map refresh, and leaves
        # last_update_state unchanged so the next poll refreshes the map.
        fake_vacuum.v1_properties.status.state = RoborockStateCode.returning_home
        fake_vacuum.v1_properties.status.state_name = (
            RoborockStateCode.returning_home.display_name
        )
        fake_vacuum.v1_properties.status.in_cleaning = 0
        freezer.tick(V1_LOCAL_IN_CLEANING_INTERVAL)
        async_fire_time_changed(hass)
        await asyncio.sleep(0)

        vacuum_state = hass.states.get("vacuum.roborock_s7_maxv")
        assert vacuum_state is not None
        assert vacuum_state.state == "returning"
        assert fake_vacuum.v1_properties.home.refresh.call_count == 1
    finally:
        release_map.set()

    # Completing the first refresh updates the image without immediately firing
    # a back-to-back second refresh.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_vacuum.v1_properties.home.refresh.call_count == 1

    first_image_state = hass.states.get("image.roborock_s7_maxv_upstairs")
    assert first_image_state is not None
    assert first_image_state.state != initial_image_state.state

    client = await hass_client()
    resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-updated-1"

    # The next timer tick catches the deferred state transition and refreshes the map.
    freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_vacuum.v1_properties.home.refresh.call_count == 2

    second_image_state = hass.states.get("image.roborock_s7_maxv_upstairs")
    assert second_image_state is not None
    assert second_image_state.state != first_image_state.state

    resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-updated-2"


@pytest.mark.usefixtures("setup_entry")
async def test_background_map_update_does_not_override_unavailable_status(
    hass: HomeAssistant,
    fake_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test background map completion does not mark an unavailable coordinator available."""
    assert fake_vacuum.v1_properties is not None
    entity_id = "image.roborock_s7_maxv_upstairs"

    map_started = asyncio.Event()
    release_map = asyncio.Event()

    async def slow_refresh() -> None:
        map_started.set()
        await release_map.wait()
        fake_vacuum.v1_properties.home.home_map_content = {
            0: MapContent(
                image_content=b"\x89PNG-while-offline",
                map_data=copy.deepcopy(MAP_DATA),
            )
        }
        for call in fake_vacuum.v1_properties.home.add_update_listener.call_args_list:
            call.args[0]()

    fake_vacuum.v1_properties.home.refresh.side_effect = slow_refresh
    fake_vacuum.v1_properties.status.refresh.side_effect = None
    fake_vacuum.v1_properties.status.state = RoborockStateCode.cleaning
    fake_vacuum.v1_properties.status.state_name = (
        RoborockStateCode.cleaning.display_name
    )
    fake_vacuum.v1_properties.status.in_cleaning = 1

    try:
        freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
        async_fire_time_changed(hass)
        await asyncio.wait_for(map_started.wait(), timeout=1.0)

        fake_vacuum.v1_properties.status.refresh.side_effect = RoborockException(
            "offline"
        )
        freezer.tick(MIN_UNAVAILABLE_DURATION + V1_LOCAL_IN_CLEANING_INTERVAL)
        async_fire_time_changed(hass)
        await asyncio.sleep(0)

        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
    finally:
        release_map.set()

    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    fake_vacuum.v1_properties.status.refresh.side_effect = None
    fake_vacuum.v1_properties.home.refresh.side_effect = None
    freezer.tick(V1_LOCAL_IN_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


async def test_background_map_update_cancelled_on_unload(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unloading cancels an in-flight background map update task."""
    assert fake_vacuum.v1_properties is not None
    map_started = asyncio.Event()
    map_cancelled = False

    async def hanging_refresh() -> None:
        nonlocal map_cancelled
        map_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            map_cancelled = True
            raise

    fake_vacuum.v1_properties.home.refresh.side_effect = hanging_refresh
    fake_vacuum.v1_properties.status.refresh.side_effect = None
    fake_vacuum.v1_properties.status.state = RoborockStateCode.cleaning
    fake_vacuum.v1_properties.status.state_name = (
        RoborockStateCode.cleaning.display_name
    )

    freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await asyncio.wait_for(map_started.wait(), timeout=1.0)

    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    assert setup_entry.state is ConfigEntryState.NOT_LOADED
    assert map_cancelled


@pytest.mark.usefixtures("setup_entry")
async def test_external_home_update_refreshes_image_timestamp(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test external home updates refresh image timestamp even during a background map update."""
    assert fake_vacuum.v1_properties is not None
    entity_id = "image.roborock_s7_maxv_upstairs"
    initial_state = hass.states.get(entity_id)
    assert initial_state is not None

    map_started = asyncio.Event()
    release_map = asyncio.Event()

    async def slow_failing_refresh() -> None:
        map_started.set()
        await release_map.wait()
        raise RoborockException("timeout")

    fake_vacuum.v1_properties.home.refresh.side_effect = slow_failing_refresh
    fake_vacuum.v1_properties.status.refresh.side_effect = None
    fake_vacuum.v1_properties.status.state = RoborockStateCode.cleaning
    fake_vacuum.v1_properties.status.state_name = (
        RoborockStateCode.cleaning.display_name
    )

    try:
        freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
        async_fire_time_changed(hass)
        await asyncio.wait_for(map_started.wait(), timeout=1.0)

        freezer.tick(timedelta(seconds=5))
        fake_vacuum.v1_properties.home.home_map_content = {
            0: MapContent(
                image_content=b"\x89PNG-external",
                map_data=copy.deepcopy(MAP_DATA),
            )
        }
        for call in fake_vacuum.v1_properties.home.add_update_listener.call_args_list:
            call.args[0]()
        await hass.async_block_till_done()

        updated_state = hass.states.get(entity_id)
        assert updated_state is not None
        assert updated_state.state != initial_state.state
    finally:
        release_map.set()

    await hass.async_block_till_done(wait_background_tasks=True)

    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-external"


@pytest.mark.usefixtures("setup_entry")
async def test_background_map_update_round_trip_state_change_refreshes_on_next_poll(
    hass: HomeAssistant,
    fake_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a state round-trip during an in-flight map update still refreshes on the next poll."""
    assert fake_vacuum.v1_properties is not None
    map_started = asyncio.Event()
    release_map = asyncio.Event()

    async def slow_refresh() -> None:
        map_started.set()
        await release_map.wait()

    fake_vacuum.v1_properties.home.refresh.reset_mock()
    fake_vacuum.v1_properties.home.refresh.side_effect = slow_refresh
    fake_vacuum.v1_properties.status.refresh.side_effect = None
    fake_vacuum.v1_properties.status.state = RoborockStateCode.cleaning
    fake_vacuum.v1_properties.status.state_name = (
        RoborockStateCode.cleaning.display_name
    )
    fake_vacuum.v1_properties.status.in_cleaning = 1

    try:
        # Start map update while cleaning (last_update_state becomes "cleaning").
        freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
        async_fire_time_changed(hass)
        await asyncio.wait_for(map_started.wait(), timeout=1.0)
        assert fake_vacuum.v1_properties.home.refresh.call_count == 1

        # State transitions away to charging and back to cleaning (idle) while
        # the first map task is still running.
        fake_vacuum.v1_properties.status.state = RoborockStateCode.charging
        fake_vacuum.v1_properties.status.state_name = (
            RoborockStateCode.charging.display_name
        )
        fake_vacuum.v1_properties.status.in_cleaning = 0
        freezer.tick(V1_LOCAL_IN_CLEANING_INTERVAL)
        async_fire_time_changed(hass)
        await asyncio.sleep(0)

        fake_vacuum.v1_properties.status.state = RoborockStateCode.cleaning
        fake_vacuum.v1_properties.status.state_name = (
            RoborockStateCode.cleaning.display_name
        )
        freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
        async_fire_time_changed(hass)
        await asyncio.sleep(0)
        assert fake_vacuum.v1_properties.home.refresh.call_count == 1
    finally:
        release_map.set()

    # Completing the first task does not immediately fire a back-to-back refresh.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_vacuum.v1_properties.home.refresh.call_count == 1

    # Next poll still triggers a map refresh because last_update_state was cleared.
    freezer.tick(V1_LOCAL_NOT_CLEANING_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_vacuum.v1_properties.home.refresh.call_count == 2


async def test_background_map_update_deferred_when_polling_disabled(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    setup_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test manual refreshes schedule a deferred follow-up when polling is disabled."""
    await async_setup_component(hass, HA_DOMAIN, {})
    assert fake_vacuum.v1_properties is not None
    hass.config_entries.async_update_entry(setup_entry, pref_disable_polling=True)
    entity_id = "image.roborock_s7_maxv_upstairs"

    map_started = asyncio.Event()
    release_map = asyncio.Event()

    async def refresh_map() -> None:
        if not release_map.is_set():
            map_started.set()
            await release_map.wait()
            content = b"\x89PNG-manual-1"
        else:
            content = b"\x89PNG-manual-2"
        fake_vacuum.v1_properties.home.home_map_content = {
            0: MapContent(
                image_content=content,
                map_data=copy.deepcopy(MAP_DATA),
            )
        }

    fake_vacuum.v1_properties.home.refresh.reset_mock()
    fake_vacuum.v1_properties.home.refresh.side_effect = refresh_map
    fake_vacuum.v1_properties.status.refresh.side_effect = None
    fake_vacuum.v1_properties.status.state = RoborockStateCode.cleaning
    fake_vacuum.v1_properties.status.state_name = (
        RoborockStateCode.cleaning.display_name
    )
    fake_vacuum.v1_properties.status.in_cleaning = 1

    try:
        # First manual refresh starts map update without blocking on it.
        await hass.services.async_call(
            HA_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {CommonServiceArgument.ENTITY_ID: entity_id},
            blocking=True,
        )
        await asyncio.wait_for(map_started.wait(), timeout=1.0)
        assert fake_vacuum.v1_properties.home.refresh.call_count == 1

        # Second manual refresh after debounce cooldown sees a state change while
        # the first task is running and returns immediately with a follow-up pending.
        freezer.tick(timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN + 1))
        fake_vacuum.v1_properties.status.state = RoborockStateCode.charging
        fake_vacuum.v1_properties.status.state_name = (
            RoborockStateCode.charging.display_name
        )
        fake_vacuum.v1_properties.status.in_cleaning = 0
        await hass.services.async_call(
            HA_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {CommonServiceArgument.ENTITY_ID: entity_id},
            blocking=True,
        )
        assert fake_vacuum.v1_properties.home.refresh.call_count == 1
    finally:
        release_map.set()

    # Releasing the first task runs the deferred follow-up without any timer tick.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_vacuum.v1_properties.home.refresh.call_count == 2

    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-manual-2"


async def test_background_map_update_not_scheduled_after_shutdown(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test an in-flight refresh completing after shutdown does not start a map task."""
    await async_setup_component(hass, HA_DOMAIN, {})
    assert fake_vacuum.v1_properties is not None
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()

    async def slow_status_refresh() -> None:
        refresh_started.set()
        await release_refresh.wait()

    fake_vacuum.v1_properties.home.refresh.reset_mock()
    fake_vacuum.v1_properties.status.refresh.side_effect = slow_status_refresh
    fake_vacuum.v1_properties.status.state = RoborockStateCode.cleaning
    fake_vacuum.v1_properties.status.state_name = (
        RoborockStateCode.cleaning.display_name
    )

    refresh_task = hass.async_create_task(
        hass.services.async_call(
            HA_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {CommonServiceArgument.ENTITY_ID: "image.roborock_s7_maxv_upstairs"},
            blocking=True,
        )
    )
    try:
        await asyncio.wait_for(refresh_started.wait(), timeout=1.0)
        assert await hass.config_entries.async_unload(setup_entry.entry_id)
        assert setup_entry.state is ConfigEntryState.NOT_LOADED
    finally:
        release_refresh.set()
        await refresh_task

    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_vacuum.v1_properties.home.refresh.call_count == 0
