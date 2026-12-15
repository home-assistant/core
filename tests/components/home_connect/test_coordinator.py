"""Test for Home Connect coordinator."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
import gc
from http import HTTPStatus
import logging
import re
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, call, patch
import weakref

from aiohomeconnect.const import OAUTH2_TOKEN
from aiohomeconnect.model import (
    ApplianceType,
    ArrayOfCommands,
    ArrayOfEvents,
    ArrayOfHomeAppliances,
    ArrayOfPrograms,
    ArrayOfSettings,
    ArrayOfStatus,
    Event,
    EventKey,
    EventMessage,
    EventType,
    GetSetting,
    HomeAppliance,
    SettingKey,
    Status,
    StatusKey,
)
from aiohomeconnect.model.error import (
    EventStreamInterruptedError,
    HomeConnectApiError,
    HomeConnectError,
    HomeConnectRequestError,
    TooManyRequestsError,
    UnauthorizedError,
)
from aiohomeconnect.model.program import (
    EnumerateProgram,
    Option,
    OptionKey,
    Program,
    ProgramDefinition,
    ProgramDefinitionConstraints,
    ProgramDefinitionOption,
    ProgramKey,
)
from aiohttp import ConnectionTimeoutError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.home_connect.const import (
    BSH_DOOR_STATE_LOCKED,
    BSH_DOOR_STATE_OPEN,
    BSH_EVENT_PRESENT_STATE_PRESENT,
    BSH_OPERATION_STATE_FINISHED,
    BSH_OPERATION_STATE_READY,
    BSH_POWER_OFF,
    DOMAIN,
)
from homeassistant.components.homeassistant import (
    DOMAIN as HA_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.select import SelectEntityCapabilityAttribute
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntries, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_STATE_REPORTED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    CommonServiceArgument,
    Platform,
)
from homeassistant.core import (
    Event as HassEvent,
    EventStateChangedData,
    EventStateReportedData,
    HomeAssistant,
    ServiceResponse,
    callback,
)
from homeassistant.exceptions import (
    OAuth2TokenRequestConnectionError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_state_report_event,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import SERVER_ACCESS_TOKEN

INITIAL_FETCH_CLIENT_METHODS = [
    "get_settings",
    "get_status",
    "get_all_programs",
    "get_available_commands",
    "get_available_program",
]
DISHWASHER_CONNECTIVITY_ENTITY_ID = "binary_sensor.dishwasher_connectivity"
DISHWASHER_DOOR_ENTITY_ID = "sensor.dishwasher_door"
DISHWASHER_SALT_ENTITY_ID = "sensor.dishwasher_salt_nearly_empty"
WASHER_CONNECTIVITY_ENTITY_ID = "binary_sensor.washer_connectivity"
DISHWASHER_PROGRAM_OPTIONS = [
    "dishcare_dishwasher_program_auto_1",
    "dishcare_dishwasher_program_auto_2",
    "dishcare_dishwasher_program_auto_3",
    "dishcare_dishwasher_program_eco_50",
    "dishcare_dishwasher_program_quick_45",
]


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to specify platforms to test."""
    return [Platform.SENSOR, Platform.SWITCH]


@pytest.mark.parametrize("platforms", [("binary_sensor",)])
@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_coordinator_failure_refresh_and_stream(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test entity available state via coordinator refresh and event stream."""
    appliance_data = (
        cast(str, appliance.to_json())
        .replace("ha_id", "haId")
        .replace("e_number", "enumber")
    )
    entity_id_1 = "binary_sensor.washer_remote_control"
    entity_id_2 = "binary_sensor.washer_remote_start"
    await async_setup_component(hass, HA_DOMAIN, {})
    await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    state = hass.states.get(entity_id_1)
    assert state
    assert state.state != STATE_UNAVAILABLE
    state = hass.states.get(entity_id_2)
    assert state
    assert state.state != STATE_UNAVAILABLE

    client.get_specific_appliance.side_effect = HomeConnectError()

    # Force a coordinator refresh.
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: entity_id_1},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id_1)
    assert state
    assert state.state == STATE_UNAVAILABLE
    state = hass.states.get(entity_id_2)
    assert state
    assert state.state == STATE_UNAVAILABLE

    # Test that the entity becomes available again after a successful update.

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = HomeAppliance.from_json(appliance_data)
    await_count = client.get_specific_appliance.await_count

    # Move time forward to pass the debounce time,
    # but not as far as the retry of the failed refresh.
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert client.get_specific_appliance.await_count == await_count

    # Force a coordinator refresh.
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: entity_id_1},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert client.get_specific_appliance.await_count == await_count + 1
    state = hass.states.get(entity_id_1)
    assert state
    assert state.state != STATE_UNAVAILABLE
    state = hass.states.get(entity_id_2)
    assert state
    assert state.state != STATE_UNAVAILABLE

    # The successful refresh stopped the retries.
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert client.get_specific_appliance.await_count == await_count + 1

    # Test that the event stream makes the entity go available too.

    # First make the entity unavailable.
    client.get_specific_appliance.side_effect = HomeConnectError()

    # Move time forward to pass the debounce time
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Force a coordinator refresh
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: entity_id_1},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id_1)
    assert state
    assert state.state == STATE_UNAVAILABLE
    state = hass.states.get(entity_id_2)
    assert state
    assert state.state == STATE_UNAVAILABLE

    # Now make the entity available again.
    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = HomeAppliance.from_json(appliance_data)

    # One event should make all entities for this appliance available again.
    event_message = EventMessage(
        appliance.ha_id,
        EventType.STATUS,
        ArrayOfEvents(
            [
                Event(
                    key=EventKey.BSH_COMMON_STATUS_REMOTE_CONTROL_ACTIVE,
                    raw_key=EventKey.BSH_COMMON_STATUS_REMOTE_CONTROL_ACTIVE.value,
                    timestamp=0,
                    level="",
                    handling="",
                    value=False,
                )
            ],
        ),
    )
    await client.add_events([event_message])
    await hass.async_block_till_done()

    state = hass.states.get(entity_id_1)
    assert state
    assert state.state != STATE_UNAVAILABLE
    state = hass.states.get(entity_id_2)
    assert state
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_not_fetching_on_disconnected_appliance(
    client: MagicMock,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that the coordinator does not fetch anything on disconnected appliance."""
    appliance.connected = False

    await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    for method in INITIAL_FETCH_CLIENT_METHODS:
        assert getattr(client, method).call_count == 0
    assert "is unavailable" in caplog.text
    assert "Error fetching" not in caplog.text


@pytest.mark.parametrize(
    "mock_method",
    INITIAL_FETCH_CLIENT_METHODS,
)
async def test_coordinator_update_failing(
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    mock_method: str,
) -> None:
    """Test config entry loads even when settings/status fetch fails.

    This is for cases where some appliances are reachable and some are not in the same
    configuration entry.
    """
    setattr(client, mock_method, AsyncMock(side_effect=HomeConnectError()))

    await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    getattr(client, mock_method).assert_called()


async def _advance_time(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move the time forward and run what was scheduled until then."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _setup_with_failed_lookup(
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Set up the integration while the appliance can't be looked up."""
    client.get_specific_appliance.side_effect = HomeConnectRequestError(
        "ConnectTimeout: "
    )
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    client.get_specific_appliance.assert_awaited_once()


def _start_entity_update(
    hass: HomeAssistant, entity_id: str
) -> asyncio.Task[ServiceResponse]:
    """Update an entity, like a script that can be stopped meanwhile."""
    return hass.async_create_background_task(
        hass.services.async_call(
            HA_DOMAIN,
            HomeAssistantService.UPDATE_ENTITY,
            {CommonServiceArgument.ENTITY_ID: entity_id},
            blocking=True,
        ),
        "update_entity",
    )


async def _unload_entry(
    hass: HomeAssistant,
    _client: MagicMock,
    config_entry: MockConfigEntry,
    _ha_id: str,
) -> None:
    """Unload the config entry."""
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def _depair_appliance(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    ha_id: str,
) -> None:
    """Depair the appliance, which removes its device."""
    device_registry = dr.async_get(hass)
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, ha_id), config_entry.entry_id
    )
    await client.add_events(
        [EventMessage(ha_id, EventType.DEPAIRED, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, ha_id), config_entry.entry_id
    )


async def _disable_polling(
    hass: HomeAssistant,
    _client: MagicMock,
    config_entry: MockConfigEntry,
    _ha_id: str,
) -> None:
    """Disable polling without reloading the config entry."""
    hass.config_entries.async_update_entry(config_entry, pref_disable_polling=True)


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("connected", "connectivity_state", "settings_fetches"),
    [
        pytest.param(True, STATE_ON, 1, id="connected"),
        # The event stream tells when it connects
        pytest.param(False, STATE_UNAVAILABLE, 0, id="disconnected"),
    ],
)
async def test_coordinator_retries_failed_initial_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    connected: bool,
    connectivity_state: str,
    settings_fetches: int,
) -> None:
    """Test that a failed initial refresh is retried until the appliance is found."""
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=connected)
    await _advance_time(hass, freezer, timedelta(minutes=1))

    assert client.get_specific_appliance.await_count == 2
    assert client.get_settings.await_count == settings_fetches
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, connectivity_state)

    # Back to event updates only
    await _advance_time(hass, freezer, timedelta(hours=1))
    assert client.get_specific_appliance.await_count == 2


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_failed_refresh_retry_backoff(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that the retry interval doubles on each failure up to a maximum."""
    await _setup_with_failed_lookup(client, config_entry, integration_setup)

    for lookups, interval_minutes in enumerate((1, 2, 4, 8, 16, 30, 30), start=1):
        await _advance_time(
            hass, freezer, timedelta(minutes=interval_minutes, seconds=-5)
        )
        assert client.get_specific_appliance.await_count == lookups
        await _advance_time(hass, freezer, timedelta(seconds=5))
        assert client.get_specific_appliance.await_count == lookups + 1

    # The retries don't count as connected/paired events,
    # which disable the updates when there are 8 in less than an hour
    await_count = client.get_specific_appliance.await_count
    await client.add_events(
        [
            EventMessage(appliance.ha_id, EventType.CONNECTED, ArrayOfEvents([]))
            for _ in range(7)
        ]
    )
    await hass.async_block_till_done()
    assert client.get_specific_appliance.await_count == await_count + 7


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    "shutdown",
    [
        pytest.param(_unload_entry, id="unload"),
        pytest.param(_depair_appliance, id="depaired"),
        pytest.param(_disable_polling, id="polling_disabled"),
    ],
)
@pytest.mark.parametrize(
    ("retry_lookup_side_effect", "time_before_shutdown", "lookups_before_shutdown"),
    [
        pytest.param(
            HomeConnectRequestError("ConnectTimeout: "),
            timedelta(0),
            1,
            id="retry_scheduled",
        ),
        pytest.param(
            TooManyRequestsError("rate-limit-error", retry_after=30),
            timedelta(minutes=1),
            2,
            id="retry_waiting_for_rate_limit",
        ),
    ],
)
async def test_coordinator_failed_refresh_retry_stopped_on_shutdown(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    shutdown: Callable[
        [HomeAssistant, MagicMock, MockConfigEntry, str], Awaitable[None]
    ],
    retry_lookup_side_effect: HomeConnectError,
    time_before_shutdown: timedelta,
    lookups_before_shutdown: int,
) -> None:
    """Test that no retry is done after shutting down or disabling polling."""
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    client.get_specific_appliance.side_effect = retry_lookup_side_effect
    await _advance_time(hass, freezer, time_before_shutdown)
    assert client.get_specific_appliance.await_count == lookups_before_shutdown

    await shutdown(hass, client, config_entry, appliance.ha_id)
    await _advance_time(hass, freezer, timedelta(hours=1))

    assert client.get_specific_appliance.await_count == lookups_before_shutdown
    for method in INITIAL_FETCH_CLIENT_METHODS:
        getattr(client, method).assert_not_awaited()


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_entity_update_ends_when_appliance_depaired(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that an entity update waiting for the API ends when depairing."""
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    lookup_started = asyncio.Event()

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        lookup_started.set()
        await asyncio.Event().wait()
        return appliance

    client.get_specific_appliance.side_effect = get_specific_appliance
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    async with asyncio.timeout(1):
        await lookup_started.wait()
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.DEPAIRED, ArrayOfEvents([]))]
    )

    # Not cancelled itself
    async with asyncio.timeout(1):
        await update_task


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize(
    "appliances", [[ApplianceType.DISHWASHER, ApplianceType.WASHER]], indirect=True
)
@pytest.mark.parametrize(
    ("event_types", "time_before_lookup"),
    [
        pytest.param([EventType.CONNECTED], timedelta(0), id="connected"),
        # The retry of the failed refresh is still due
        pytest.param([], timedelta(minutes=1), id="retry"),
    ],
)
async def test_coordinator_refresh_after_refresh_of_cancelled_caller(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliances: list[HomeAppliance],
    event_types: list[EventType],
    time_before_lookup: timedelta,
) -> None:
    """Test that cancelling the caller stops its refresh, so the next one runs."""
    dishwasher, washer = appliances
    lookups = {
        dishwasher.ha_id: AsyncMock(
            side_effect=HomeConnectRequestError("ConnectTimeout: ")
        ),
        washer.ha_id: AsyncMock(return_value=washer),
    }

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        return await lookups[ha_id](ha_id)

    client.get_specific_appliance.side_effect = get_specific_appliance
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)

    lookup_started = asyncio.Event()
    lookup_cancelled = asyncio.Event()
    end_cleanup = asyncio.Event()

    async def hold_lookup(ha_id: str) -> HomeAppliance:
        lookup_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            lookup_cancelled.set()
            await end_cleanup.wait()
        return dishwasher

    lookups[dishwasher.ha_id].side_effect = hold_lookup
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    async with asyncio.timeout(1):
        await lookup_started.wait()
    await client.add_events(
        [
            *(
                EventMessage(dishwasher.ha_id, event_type, ArrayOfEvents([]))
                for event_type in event_types
            ),
            EventMessage(washer.ha_id, EventType.DEPAIRED, ArrayOfEvents([])),
        ]
    )
    # The connected event waits for the refresh in progress
    await asyncio.sleep(0)
    update_task.cancel()
    async with asyncio.timeout(1):
        await lookup_cancelled.wait()

    fresh_lookup_started = asyncio.Event()

    async def answer_lookup(ha_id: str) -> HomeAppliance:
        fresh_lookup_started.set()
        return replace(dishwasher, connected=True)

    lookups[dishwasher.ha_id].side_effect = answer_lookup
    # The cancelled refresh ends only now
    end_cleanup.set()
    async with asyncio.timeout(1):
        with pytest.raises(asyncio.CancelledError):
            await update_task
    async_fire_time_changed(hass, dt_util.utcnow() + time_before_lookup)
    async with asyncio.timeout(1):
        await fresh_lookup_started.wait()
    await hass.async_block_till_done()

    assert lookups[dishwasher.ha_id].await_count == 3
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)
    # The events after the connected event are handled
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, washer.ha_id), config_entry.entry_id
    )
    # The successful refresh stopped the retries
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=1))
    await hass.async_block_till_done()
    assert lookups[dishwasher.ha_id].await_count == 3


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_recovery_kept_when_caller_cancelled_late(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that a recovery is kept when its caller is cancelled as it completes."""
    await async_setup_component(hass, HA_DOMAIN, {})
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    get_available_commands = client.get_available_commands.side_effect

    async def get_last_data(ha_id: str) -> ArrayOfCommands:
        await asyncio.sleep(0)
        # Cancel the caller before the completed refresh wakes it up
        hass.loop.call_soon(update_task.cancel)
        return await get_available_commands(ha_id)

    client.get_available_commands.side_effect = get_last_data
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    with pytest.raises(asyncio.CancelledError):
        await update_task
    await hass.async_block_till_done()

    client.get_available_commands.assert_awaited_once()
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)
    await _advance_time(hass, freezer, timedelta(hours=1))
    assert client.get_specific_appliance.await_count == 2


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_failure_kept_when_caller_cancelled_late(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that a failure is kept when its caller is cancelled as it fails."""
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        await asyncio.sleep(0)
        # Cancel the caller before the failed refresh wakes it up
        hass.loop.call_soon(update_task.cancel)
        raise HomeConnectRequestError("ConnectTimeout: ")

    client.get_specific_appliance.side_effect = get_specific_appliance
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    with pytest.raises(asyncio.CancelledError):
        await update_task
    await hass.async_block_till_done()

    assert client.get_specific_appliance.await_count == 2
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    await _advance_time(hass, freezer, timedelta(minutes=1))

    assert client.get_specific_appliance.await_count == 3
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_retry_kept_when_rate_limited_caller_cancelled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that the retry stays due when a rate limited caller is cancelled."""
    await async_setup_component(hass, HA_DOMAIN, {})
    await _setup_with_failed_lookup(client, config_entry, integration_setup)

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        await asyncio.sleep(0)
        # Cancel the caller before the rate limited refresh wakes it up
        hass.loop.call_soon(update_task.cancel)
        raise TooManyRequestsError("rate-limit-error", retry_after=120)

    client.get_specific_appliance.side_effect = get_specific_appliance
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    with pytest.raises(asyncio.CancelledError):
        await update_task

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    # The retry comes a second after the rate limit is over
    await _advance_time(hass, freezer, timedelta(seconds=119))
    assert client.get_specific_appliance.await_count == 2
    await _advance_time(hass, freezer, timedelta(seconds=2))
    assert client.get_specific_appliance.await_count == 3
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    "token_request_failure",
    [
        pytest.param({"exc": ConnectionTimeoutError()}, id="connection_timeout"),
        pytest.param({"exc": TimeoutError()}, id="total_timeout"),
        pytest.param({"status": HTTPStatus.SERVICE_UNAVAILABLE}, id="server_error"),
    ],
)
async def test_coordinator_failed_refresh_retry_after_token_refresh_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    token_expiration_time: float,
    aioclient_mock: AiohttpClientMocker,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    token_request_failure: dict[str, Any],
) -> None:
    """Test that retries go on when the access token can't be refreshed for now."""
    await _setup_with_failed_lookup(client, config_entry, integration_setup)

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        # Like aiohomeconnect, get the access token first
        await client._auth.async_get_access_token()
        return replace(appliance, connected=True)

    client.get_specific_appliance.side_effect = get_specific_appliance
    aioclient_mock.post(OAUTH2_TOKEN, **token_request_failure)
    # Jump past the token expiration; this also fires the retry
    freezer.move_to(dt_util.utc_from_timestamp(token_expiration_time + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert client.get_specific_appliance.await_count == 2
    assert aioclient_mock.call_count == 1
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)

    aioclient_mock.clear_requests()
    aioclient_mock.post(OAUTH2_TOKEN, json=SERVER_ACCESS_TOKEN)
    await _advance_time(hass, freezer, timedelta(minutes=2, seconds=-5))
    assert client.get_specific_appliance.await_count == 2
    await _advance_time(hass, freezer, timedelta(seconds=5))

    assert client.get_specific_appliance.await_count == 3
    assert aioclient_mock.call_count == 1
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)
    await _advance_time(hass, freezer, timedelta(hours=1))
    assert client.get_specific_appliance.await_count == 3


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_failed_refresh_retry_stops_on_token_reauth_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    token_expiration_time: float,
    aioclient_mock: AiohttpClientMocker,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that retries stop when the token refresh needs reauthentication."""
    await _setup_with_failed_lookup(client, config_entry, integration_setup)

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        # Like aiohomeconnect, get the access token first
        await client._auth.async_get_access_token()
        return replace(appliance, connected=True)

    client.get_specific_appliance.side_effect = get_specific_appliance
    aioclient_mock.post(
        OAUTH2_TOKEN,
        status=HTTPStatus.BAD_REQUEST,
        json={"error": "invalid_grant"},
    )
    # Jump past the token expiration; this also fires the retry
    freezer.move_to(dt_util.utc_from_timestamp(token_expiration_time + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert client.get_specific_appliance.await_count == 2
    assert aioclient_mock.call_count == 1
    flows_in_progress = hass.config_entries.flow.async_progress()
    assert len(flows_in_progress) == 1
    assert flows_in_progress[0]["context"]["source"] == SOURCE_REAUTH
    assert flows_in_progress[0]["context"]["entry_id"] == config_entry.entry_id

    await _advance_time(hass, freezer, timedelta(hours=1))
    assert client.get_specific_appliance.await_count == 2
    assert aioclient_mock.call_count == 1


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_failed_refresh_not_retried_with_polling_disabled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that failed refreshes are not retried when polling is disabled."""
    hass.config_entries.async_update_entry(config_entry, pref_disable_polling=True)
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    await _advance_time(hass, freezer, timedelta(hours=1))
    client.get_specific_appliance.assert_awaited_once()

    # Event driven refreshes still work
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.CONNECTED, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()

    assert client.get_specific_appliance.await_count == 2
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("events_during_lookup", "events_after_update"),
    [
        pytest.param([], [], id="waited_out"),
        # No retry follows, so the rate limit doesn't hold off the connected event
        pytest.param(
            [EventType.DISCONNECTED],
            [EventType.CONNECTED],
            id="connected_during_rate_limit",
        ),
    ],
)
async def test_coordinator_rate_limited_update_with_polling_disabled(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    events_during_lookup: list[EventType],
    events_after_update: list[EventType],
) -> None:
    """Test that a rate limit doesn't keep the appliance unavailable without polling."""
    await async_setup_component(hass, HA_DOMAIN, {})
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    # The retry of the failed refresh can't run anymore
    hass.config_entries.async_update_entry(config_entry, pref_disable_polling=True)
    lookup_started = asyncio.Event()
    lookup_answered = asyncio.Event()
    lookup_rate_limited = asyncio.Event()
    answer_lookup = AsyncMock(
        side_effect=[
            TooManyRequestsError("rate-limit-error", retry_after=2),
            replace(appliance, connected=True),
        ]
    )

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        lookup_started.set()
        await lookup_answered.wait()
        lookup_rate_limited.set()
        return await answer_lookup(ha_id)

    client.get_specific_appliance.side_effect = get_specific_appliance
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    async with asyncio.timeout(1):
        await lookup_started.wait()
    await client.add_events(
        [
            EventMessage(appliance.ha_id, event_type, ArrayOfEvents([]))
            for event_type in events_during_lookup
        ]
    )
    lookup_answered.set()
    async with asyncio.timeout(1):
        await lookup_rate_limited.wait()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    async with asyncio.timeout(1):
        await update_task
    await client.add_events(
        [
            EventMessage(appliance.ha_id, event_type, ArrayOfEvents([]))
            for event_type in events_after_update
        ]
    )
    await hass.async_block_till_done()

    assert answer_lookup.await_count == 2
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_retry_rate_limited_after_polling_disabled(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that a retry rate limited after polling was disabled waits it out."""
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    lookup_started = asyncio.Event()
    lookup_answered = asyncio.Event()
    second_lookup = asyncio.Event()
    answer_lookup = AsyncMock(
        side_effect=[
            TooManyRequestsError("rate-limit-error", retry_after=2),
            replace(appliance, connected=True),
        ]
    )

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        if lookup_started.is_set():
            second_lookup.set()
        lookup_started.set()
        await lookup_answered.wait()
        return await answer_lookup(ha_id)

    client.get_specific_appliance.side_effect = get_specific_appliance
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1, seconds=1))
    async with asyncio.timeout(1):
        await lookup_started.wait()
    hass.config_entries.async_update_entry(config_entry, pref_disable_polling=True)
    lookup_answered.set()
    await hass.async_block_till_done()

    # The retry waits out the rate limit instead of asking again at once
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.1):
            await second_lookup.wait()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    async with asyncio.timeout(1):
        await second_lookup.wait()
    await hass.async_block_till_done()
    assert answer_lookup.await_count == 2
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_failed_refresh_retry_stopped_on_disconnected_event(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that a disconnected event stops the retries until it connects again."""
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.DISCONNECTED, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()

    await _advance_time(hass, freezer, timedelta(hours=1))
    client.get_specific_appliance.assert_awaited_once()

    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.CONNECTED, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert client.get_specific_appliance.await_count == 2
    await _advance_time(hass, freezer, timedelta(minutes=1))
    assert client.get_specific_appliance.await_count == 3


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("events_during_lookup", "events_when_due", "lookups_when_due", "lookups_later"),
    [
        # The connected event refreshes first and fails again
        pytest.param([EventType.CONNECTED], [], 3, 4, id="newer_backoff"),
        pytest.param([], [EventType.DISCONNECTED], 2, 2, id="disconnected"),
    ],
)
async def test_coordinator_due_retry_waiting_for_refresh_lock(
    hass: HomeAssistant,
    client: MagicMock,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    events_during_lookup: list[EventType],
    events_when_due: list[EventType],
    lookups_when_due: int,
    lookups_later: int,
) -> None:
    """Test that a due retry waiting for the refresh lock only runs if still needed."""
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    lookup_started = asyncio.Event()
    lookup_answered = asyncio.Event()
    lookup_failed = asyncio.Event()

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        lookup_started.set()
        await lookup_answered.wait()
        lookup_failed.set()
        raise HomeConnectRequestError("ConnectTimeout: ")

    client.get_specific_appliance.side_effect = get_specific_appliance
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    async with asyncio.timeout(1):
        await lookup_started.wait()
    await client.add_events(
        [
            EventMessage(appliance.ha_id, event_type, ArrayOfEvents([]))
            for event_type in events_during_lookup
        ]
    )
    # The connected event waits for the refresh in progress
    await asyncio.sleep(0)
    lookup_answered.set()
    async with asyncio.timeout(1):
        await lookup_failed.wait()
    # The retry is due before the failed refresh releases the lock
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await client.add_events(
        [
            EventMessage(appliance.ha_id, event_type, ArrayOfEvents([]))
            for event_type in events_when_due
        ]
    )
    async with asyncio.timeout(1):
        await update_task
    await hass.async_block_till_done()
    assert client.get_specific_appliance.await_count == lookups_when_due

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=121))
    await hass.async_block_till_done()
    assert client.get_specific_appliance.await_count == lookups_later


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("lookup_error", "end_lookup", "lookups_after_connected_event"),
    [
        pytest.param(
            HomeConnectRequestError("ConnectTimeout: "),
            lambda _, answered: answered.set,
            3,
            id="lookup_error",
        ),
        # The connected event refreshes only once the rate limit is over
        pytest.param(
            TooManyRequestsError("rate-limit-error", retry_after=7200),
            lambda _, answered: answered.set,
            2,
            id="rate_limit",
        ),
        # The API still reports the appliance as connected
        pytest.param(
            None, lambda _, answered: answered.set, 3, id="stale_connected_answer"
        ),
        pytest.param(None, lambda update, _: update.cancel, 3, id="update_cancelled"),
    ],
)
async def test_coordinator_refresh_superseded_by_disconnected_event(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    lookup_error: HomeConnectError | None,
    end_lookup: Callable[
        [asyncio.Task[ServiceResponse], asyncio.Event], Callable[[], object]
    ],
    lookups_after_connected_event: int,
) -> None:
    """Test that a disconnected event during a lookup ends the refresh as disconnected."""
    await async_setup_component(hass, HA_DOMAIN, {})
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    lookup_started = asyncio.Event()
    lookup_answered = asyncio.Event()
    answer_lookup = AsyncMock(
        side_effect=lookup_error, return_value=replace(appliance, connected=True)
    )

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        lookup_started.set()
        await lookup_answered.wait()
        return await answer_lookup(ha_id)

    client.get_specific_appliance.side_effect = get_specific_appliance
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    await lookup_started.wait()
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.DISCONNECTED, ArrayOfEvents([]))]
    )
    # Callbacks run in the order they are scheduled, so the event comes first
    hass.loop.call_soon(end_lookup(update_task, lookup_answered))
    await asyncio.wait([update_task])
    assert client.get_specific_appliance.await_count == 2
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)
    client.get_settings.assert_not_awaited()

    await _advance_time(hass, freezer, timedelta(hours=1))
    assert client.get_specific_appliance.await_count == 2

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.CONNECTED, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert client.get_specific_appliance.await_count == lookups_after_connected_event
    await _advance_time(hass, freezer, timedelta(hours=1, minutes=1))
    assert client.get_specific_appliance.await_count == 3
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("held_method", "later_methods"),
    [
        pytest.param(
            "get_specific_appliance",
            [
                "get_settings",
                "get_status",
                "get_all_programs",
                "get_available_commands",
            ],
            id="lookup",
        ),
        pytest.param(
            "get_settings",
            ["get_status", "get_all_programs", "get_available_commands"],
            id="settings",
        ),
        pytest.param("get_available_commands", [], id="commands"),
    ],
)
@pytest.mark.parametrize(
    ("event_types", "later_fetches", "connectivity_state", "door_state"),
    [
        pytest.param(
            [EventType.DISCONNECTED], 0, STATE_UNAVAILABLE, "closed", id="disconnected"
        ),
        pytest.param(
            [EventType.DISCONNECTED, EventType.STATUS],
            1,
            STATE_ON,
            "locked",
            id="newer_event",
        ),
    ],
)
async def test_coordinator_refresh_ended_by_disconnected_event(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    held_method: str,
    later_methods: list[str],
    event_types: list[EventType],
    later_fetches: int,
    connectivity_state: str,
    door_state: str,
) -> None:
    """Test that a disconnected event ends a refresh, unless a newer event follows."""
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.is_state(DISHWASHER_DOOR_ENTITY_ID, "closed")

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    client.get_status.return_value = ArrayOfStatus(
        [
            Status(
                key=StatusKey.BSH_COMMON_DOOR_STATE,
                raw_key=StatusKey.BSH_COMMON_DOOR_STATE.value,
                value=BSH_DOOR_STATE_LOCKED,
            )
        ]
    )
    read_started = asyncio.Event()
    read_answered = asyncio.Event()
    held_read = getattr(client, held_method)
    answer_read = AsyncMock(
        side_effect=held_read.side_effect, return_value=held_read.return_value
    )

    async def hold_read(ha_id: str) -> Any:
        read_started.set()
        await read_answered.wait()
        return await answer_read(ha_id)

    held_read.side_effect = hold_read
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    async with asyncio.timeout(1):
        await read_started.wait()
        # The refresh holds the lock, so this only requests another refresh
        await _start_entity_update(hass, DISHWASHER_DOOR_ENTITY_ID)
    await client.add_events(
        [
            EventMessage(appliance.ha_id, event_type, ArrayOfEvents([]))
            for event_type in event_types
        ]
    )
    # Callbacks run in the order they are scheduled, so the events come first
    hass.loop.call_soon(read_answered.set)
    async with asyncio.timeout(1):
        await update_task

    answer_read.assert_awaited_once()
    for method in later_methods:
        assert getattr(client, method).await_count == 1 + later_fetches
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, connectivity_state)
    # The disconnected event also cancelled the requested refresh
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    assert client.get_specific_appliance.await_count == 2
    # Any event marks the appliance as connected, which shows the stored data
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.STATUS, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(DISHWASHER_DOOR_ENTITY_ID, door_state)


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_rate_limit_wait_ended_by_disconnected_event(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that a refresh waiting out a rate limit stops on a disconnected event."""
    client.get_specific_appliance.side_effect = [
        TooManyRequestsError("rate-limit-error", retry_after=30),
        replace(appliance, connected=True),
    ]
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    client.get_specific_appliance.assert_awaited_once()

    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.DISCONNECTED, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_OFF)
    await _advance_time(hass, freezer, timedelta(seconds=30))

    client.get_specific_appliance.assert_awaited_once()
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)
    await _advance_time(hass, freezer, timedelta(hours=1))
    client.get_specific_appliance.assert_awaited_once()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("platforms", [[Platform.SENSOR, Platform.SELECT]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("lookup_error", "program_options"),
    [
        pytest.param(
            HomeConnectRequestError("ConnectTimeout: "),
            DISHWASHER_PROGRAM_OPTIONS,
            id="api_error",
        ),
        # Without an error, the API reports the appliance as disconnected
        pytest.param(None, [], id="appliance_disconnected"),
    ],
)
@pytest.mark.parametrize(
    (
        "events_before_lookup",
        "state_before_lookup",
        "events_during_lookup",
        "state_during_lookup",
    ),
    [
        pytest.param(1, STATE_OFF, 0, STATE_OFF, id="event_before_lookup"),
        pytest.param(0, STATE_UNAVAILABLE, 1, STATE_OFF, id="event_during_lookup"),
        pytest.param(0, STATE_UNAVAILABLE, 0, STATE_UNAVAILABLE, id="no_event"),
    ],
)
async def test_coordinator_failed_refresh_retry_updates_availability(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    lookup_error: HomeConnectError | None,
    program_options: list[str],
    events_before_lookup: int,
    state_before_lookup: str,
    events_during_lookup: int,
    state_during_lookup: str,
) -> None:
    """Test that entities are updated when a retry fails after a failed refresh.

    Any event marks the appliance as connected in between.
    """
    program_select_id = "select.dishwasher_selected_program"
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    state = hass.states.get(program_select_id)
    assert state
    assert (
        state.attributes[SelectEntityCapabilityAttribute.OPTIONS]
        == DISHWASHER_PROGRAM_OPTIONS
    )

    # A refresh that can't look up the appliance keeps its data
    client.get_specific_appliance.side_effect = HomeConnectRequestError(
        "ConnectTimeout: "
    )
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.CONNECTED, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert client.get_specific_appliance.await_count == 2
    assert hass.states.is_state(DISHWASHER_SALT_ENTITY_ID, STATE_UNAVAILABLE)

    lookup_answered = asyncio.Event()
    answer_lookup = AsyncMock(
        side_effect=lookup_error, return_value=replace(appliance, connected=False)
    )

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        await lookup_answered.wait()
        return await answer_lookup(ha_id)

    client.get_specific_appliance.side_effect = get_specific_appliance
    event = EventMessage(appliance.ha_id, EventType.EVENT, ArrayOfEvents([]))
    await client.add_events([event] * events_before_lookup)
    await hass.async_block_till_done()
    assert hass.states.is_state(DISHWASHER_SALT_ENTITY_ID, state_before_lookup)

    # The retry waits for the API to answer
    await _advance_time(hass, freezer, timedelta(minutes=1))
    await client.add_events([event] * events_during_lookup)
    await hass.async_block_till_done()
    assert hass.states.is_state(DISHWASHER_SALT_ENTITY_ID, state_during_lookup)
    lookup_answered.set()
    await hass.async_block_till_done()

    assert client.get_specific_appliance.await_count == 3
    assert hass.states.is_state(DISHWASHER_SALT_ENTITY_ID, STATE_UNAVAILABLE)
    state = hass.states.get(program_select_id)
    assert state
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == program_options


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_coordinator_failed_refresh_retry_rate_limit_keeps_availability(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that a rate limited lookup doesn't mark the appliance as disconnected."""
    # Log records would keep the rate limit error alive
    caplog.set_level(logging.ERROR, logger="homeassistant.components.home_connect")
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    # Any event marks the appliance as connected
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.EVENT, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(DISHWASHER_SALT_ENTITY_ID, STATE_OFF)

    state_changes: list[HassEvent[EventStateChangedData]] = []

    @callback
    def record_state_change(event: HassEvent[EventStateChangedData]) -> None:
        state_changes.append(event)

    unsub = async_track_state_change_event(
        hass, DISHWASHER_SALT_ENTITY_ID, record_state_change
    )
    rate_limit_errors: list[weakref.ref[TooManyRequestsError]] = []

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        error = TooManyRequestsError("rate-limit-error", retry_after=30)
        rate_limit_errors.append(weakref.ref(error))
        raise error

    client.get_specific_appliance.side_effect = get_specific_appliance
    await _advance_time(hass, freezer, timedelta(minutes=1))
    assert client.get_specific_appliance.await_count == 2
    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    # The retry comes a second after the rate limit is over
    await _advance_time(hass, freezer, timedelta(seconds=29))
    assert client.get_specific_appliance.await_count == 2
    await _advance_time(hass, freezer, timedelta(seconds=2))
    assert client.get_specific_appliance.await_count == 3
    unsub()

    # Not even briefly unavailable
    assert state_changes == []
    # The error and the frames of its traceback are freed
    gc.collect()
    assert rate_limit_errors[0]() is None
    # Back to event updates only
    await _advance_time(hass, freezer, timedelta(hours=1))
    assert client.get_specific_appliance.await_count == 3
    assert hass.states.is_state(DISHWASHER_SALT_ENTITY_ID, STATE_OFF)
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("settings_error", "salt_state", "time_to_retry"),
    [
        pytest.param(
            TooManyRequestsError("rate-limit-error", retry_after=30),
            STATE_OFF,
            timedelta(seconds=31),
            id="rate_limit",
        ),
        # Only the next event shows the appliance
        pytest.param(
            OAuth2TokenRequestConnectionError(domain=DOMAIN),
            STATE_UNAVAILABLE,
            timedelta(minutes=2),
            id="token_request_error",
        ),
    ],
)
async def test_coordinator_failed_refresh_retry_shows_reconnection(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    settings_error: Exception,
    salt_state: str,
    time_to_retry: timedelta,
) -> None:
    """Test how a retry that finds the appliance but not its data shows it."""
    await _setup_with_failed_lookup(client, config_entry, integration_setup)
    assert hass.states.is_state(DISHWASHER_SALT_ENTITY_ID, STATE_UNAVAILABLE)

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    get_settings = client.get_settings.side_effect
    client.get_settings.side_effect = settings_error
    await _advance_time(hass, freezer, timedelta(minutes=1))

    client.get_settings.assert_awaited_once()
    assert hass.states.is_state(DISHWASHER_SALT_ENTITY_ID, salt_state)
    # It follows the refresh, which is retried
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.STATUS, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(DISHWASHER_SALT_ENTITY_ID, STATE_OFF)

    client.get_settings.side_effect = get_settings
    await _advance_time(hass, freezer, time_to_retry)
    assert client.get_specific_appliance.await_count == 3
    assert client.get_settings.await_count == 2
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)


async def _fire_retry(
    hass: HomeAssistant, _client: MagicMock, _appliance: HomeAppliance
) -> None:
    """Fire the retry of the failed refresh."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1))
    await hass.async_block_till_done()


async def _update_dishwasher(
    hass: HomeAssistant, _client: MagicMock, _appliance: HomeAppliance
) -> None:
    """Update a dishwasher entity once the last update is no longer debounced."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=15))
    await _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)


@asynccontextmanager
async def _retry_fetching_settings(
    hass: HomeAssistant, client: MagicMock
) -> AsyncGenerator[None]:
    """Fire the retry of the failed refresh and hold it while it fetches the settings."""
    settings_started = asyncio.Event()
    settings_answered = asyncio.Event()
    get_settings = client.get_settings.side_effect

    async def hold_settings(ha_id: str) -> ArrayOfSettings:
        settings_started.set()
        await settings_answered.wait()
        return await get_settings(ha_id)

    client.get_settings.side_effect = hold_settings
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1))
    try:
        async with asyncio.timeout(1):
            await settings_started.wait()
            yield
    finally:
        # The stream reader wakes up first for the events added before
        settings_answered.set()
    await hass.async_block_till_done()
    # The retry ends in its caller, after the refresh task has ended
    await asyncio.sleep(0)


async def _update_door_during_retry(
    hass: HomeAssistant, client: MagicMock, _appliance: HomeAppliance
) -> None:
    """Update the door while the retry of the failed refresh fetches the settings."""
    async with _retry_fetching_settings(hass, client):
        # The retry holds the refresh lock, so this only requests another refresh
        await _start_entity_update(hass, DISHWASHER_DOOR_ENTITY_ID)


async def _disconnect_during_retry(
    hass: HomeAssistant, client: MagicMock, appliance: HomeAppliance
) -> None:
    """Disconnect the appliance while the retry of the failed refresh fetches the settings."""
    async with _retry_fetching_settings(hass, client):
        await client.add_events(
            [EventMessage(appliance.ha_id, EventType.DISCONNECTED, ArrayOfEvents([]))]
        )


async def _event_during_retry(
    hass: HomeAssistant, client: MagicMock, appliance: HomeAppliance
) -> None:
    """Receive an event while the retry of the failed refresh fetches the settings."""
    async with _retry_fetching_settings(hass, client):
        # Any event marks the appliance as connected
        await client.add_events(
            [EventMessage(appliance.ha_id, EventType.EVENT, ArrayOfEvents([]))]
        )


async def _event_during_failing_retry(
    hass: HomeAssistant, client: MagicMock, appliance: HomeAppliance
) -> None:
    """Receive an event while the retry fetches the settings, which then fail."""

    async def get_settings(ha_id: str) -> ArrayOfSettings:
        raise OAuth2TokenRequestConnectionError(domain=DOMAIN)

    client.get_settings.side_effect = get_settings
    await _event_during_retry(hass, client, appliance)


async def _stop_after_event_during_retry(
    hass: HomeAssistant, client: MagicMock, appliance: HomeAppliance
) -> None:
    """Stop Home Assistant after an event while the retry fetches the settings."""
    async with _retry_fetching_settings(hass, client):
        await client.add_events(
            [EventMessage(appliance.ha_id, EventType.EVENT, ArrayOfEvents([]))]
        )
        # Stopping cancels the stream reader, so let it handle the event first
        await hass.async_block_till_done()
        await hass.async_stop(force=True)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("refresh", "expected_door_states"),
    [
        pytest.param(_fire_retry, ["open"], id="retry"),
        pytest.param(_update_dishwasher, ["open"], id="entity_update"),
        pytest.param(
            _update_door_during_retry, ["open"], id="entity_update_during_retry"
        ),
        pytest.param(_disconnect_during_retry, [], id="disconnected_during_retry"),
        pytest.param(_event_during_retry, ["open"], id="event_during_retry"),
        # Without fetched data, the event shows the stored data
        pytest.param(
            _event_during_failing_retry, ["closed"], id="event_during_failing_retry"
        ),
        pytest.param(_stop_after_event_during_retry, [], id="stop_after_event"),
    ],
)
async def test_coordinator_recovery_publishes_fetched_data_only(
    hass: HomeAssistant,
    client: MagicMock,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    refresh: Callable[[HomeAssistant, MagicMock, HomeAppliance], Awaitable[None]],
    expected_door_states: list[str],
) -> None:
    """Test that a refresh that finds the appliance again publishes no stored data."""
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    assert hass.states.is_state(DISHWASHER_DOOR_ENTITY_ID, "closed")
    client.get_specific_appliance.side_effect = HomeConnectRequestError(
        "ConnectTimeout: "
    )
    await _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    assert hass.states.is_state(DISHWASHER_DOOR_ENTITY_ID, STATE_UNAVAILABLE)

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    client.get_status.return_value = ArrayOfStatus(
        [
            Status(
                key=StatusKey.BSH_COMMON_DOOR_STATE,
                raw_key=StatusKey.BSH_COMMON_DOOR_STATE.value,
                value=BSH_DOOR_STATE_OPEN,
            )
        ]
    )
    door_states: list[str] = []

    @callback
    def record_door_state(event: HassEvent[EventStateChangedData]) -> None:
        door_states.append(event.data["new_state"].state)

    unsub = async_track_state_change_event(
        hass, DISHWASHER_DOOR_ENTITY_ID, record_door_state
    )
    await refresh(hass, client, appliance)
    unsub()

    assert door_states == expected_door_states


async def _answer_after_event(
    send_event: Callable[[], Awaitable[None]],
    read_answered: asyncio.Event,
    update_task: asyncio.Task[ServiceResponse],
) -> None:
    """Receive an event, then answer the held read."""
    await send_event()
    # Callbacks run in the order they are scheduled, so the event comes first
    read_answered.set()


async def _event_after_answer(
    send_event: Callable[[], Awaitable[None]],
    read_answered: asyncio.Event,
    update_task: asyncio.Task[ServiceResponse],
) -> None:
    """Answer the held read, then receive an event while the refresh waits."""
    read_answered.set()
    await send_event()


async def _cancel_after_event(
    send_event: Callable[[], Awaitable[None]],
    read_answered: asyncio.Event,
    update_task: asyncio.Task[ServiceResponse],
) -> None:
    """Receive an event, then cancel the entity update."""
    await send_event()
    update_task.cancel()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SENSOR]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("read_error", "end_refresh", "events", "door_states", "connectivity_states"),
    [
        pytest.param(
            TooManyRequestsError("rate-limit-error", retry_after=0.1),
            _answer_after_event,
            [EventType.EVENT],
            ["open"],
            [STATE_ON],
            id="event_before_rate_limit",
        ),
        pytest.param(
            TooManyRequestsError("rate-limit-error", retry_after=0.1),
            _event_after_answer,
            [EventType.EVENT],
            ["open"],
            [STATE_ON],
            id="event_during_rate_limit",
        ),
        # Without fetched data, the event shows the stored data
        pytest.param(
            OAuth2TokenRequestConnectionError(domain=DOMAIN),
            _answer_after_event,
            [EventType.EVENT],
            ["closed"],
            [STATE_UNAVAILABLE],
            id="token_request_error",
        ),
        pytest.param(
            OAuth2TokenRequestReauthError(domain=DOMAIN, request_info=MagicMock()),
            _answer_after_event,
            [EventType.EVENT],
            ["closed"],
            [STATE_UNAVAILABLE],
            id="token_reauth_error",
        ),
        pytest.param(
            None,
            _cancel_after_event,
            [EventType.EVENT],
            ["closed"],
            [STATE_UNAVAILABLE],
            id="cancelled",
        ),
        # The stream reader handles both events before the refresh's caller resumes
        pytest.param(
            None,
            _event_after_answer,
            [EventType.DISCONNECTED, EventType.EVENT],
            ["open", STATE_UNAVAILABLE, "open"],
            [STATE_ON, STATE_OFF, STATE_ON],
            id="disconnected_and_event_after_commit",
        ),
    ],
)
async def test_coordinator_event_during_refresh_shown_after_its_outcome(
    hass: HomeAssistant,
    client: MagicMock,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    read_error: Exception | None,
    end_refresh: Callable[
        [
            Callable[[], Awaitable[None]],
            asyncio.Event,
            asyncio.Task[ServiceResponse],
        ],
        Awaitable[None],
    ],
    events: list[EventType],
    door_states: list[str],
    connectivity_states: list[str],
) -> None:
    """Test that an event during a refresh after a disconnection waits for its outcome."""
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.DISCONNECTED, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(DISHWASHER_DOOR_ENTITY_ID, STATE_UNAVAILABLE)
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_OFF)

    client.get_specific_appliance.side_effect = None
    client.get_specific_appliance.return_value = replace(appliance, connected=True)
    client.get_status.return_value = ArrayOfStatus(
        [
            Status(
                key=StatusKey.BSH_COMMON_DOOR_STATE,
                raw_key=StatusKey.BSH_COMMON_DOOR_STATE.value,
                value=BSH_DOOR_STATE_OPEN,
            )
        ]
    )
    read_started = asyncio.Event()
    read_answered = asyncio.Event()
    get_available_commands = client.get_available_commands.side_effect
    answer_read = AsyncMock(side_effect=read_error)

    async def hold_read(ha_id: str) -> ArrayOfCommands:
        # A read retried within the same refresh is answered at once
        client.get_available_commands.side_effect = get_available_commands
        read_started.set()
        await read_answered.wait()
        return await answer_read(ha_id)

    client.get_available_commands.side_effect = hold_read
    states: dict[str, list[str]] = {
        DISHWASHER_DOOR_ENTITY_ID: [],
        DISHWASHER_CONNECTIVITY_ENTITY_ID: [],
    }

    @callback
    def record_state(
        event: HassEvent[EventStateChangedData] | HassEvent[EventStateReportedData],
    ) -> None:
        states[event.data["entity_id"]].append(event.data["new_state"].state)

    async def send_event() -> None:
        await client.add_events(
            [
                EventMessage(appliance.ha_id, event_type, ArrayOfEvents([]))
                for event_type in events
            ]
        )

    unsub = async_track_state_change_event(hass, list(states), record_state)
    # A repeated notification writes the door again with the same state
    unsub_report = async_track_state_report_event(
        hass, DISHWASHER_DOOR_ENTITY_ID, record_state
    )
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    async with asyncio.timeout(1):
        await read_started.wait()
        await end_refresh(send_event, read_answered, update_task)
        await asyncio.wait([update_task])
    unsub()
    unsub_report()

    assert states == {
        DISHWASHER_DOOR_ENTITY_ID: door_states,
        DISHWASHER_CONNECTIVITY_ENTITY_ID: connectivity_states,
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.SWITCH]])
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    "active_program",
    [
        pytest.param(
            Program(key=ProgramKey.DISHCARE_DISHWASHER_AUTO_1), id="active_program"
        ),
        # The setup fetches the options of the selected program
        pytest.param(None, id="selected_program"),
    ],
)
async def test_coordinator_program_options_fetched_after_ended_refresh(
    hass: HomeAssistant,
    client: MagicMock,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    active_program: Program | None,
) -> None:
    """Test that a refresh ended before its option fetch doesn't skip a later one."""

    def event_message(
        event_type: EventType, key: EventKey, value: str | None
    ) -> EventMessage:
        return EventMessage(
            appliance.ha_id,
            event_type,
            ArrayOfEvents([Event(key, key.value, 0, "", "", value)]),
        )

    selected_program = Program(key=ProgramKey.DISHCARE_DISHWASHER_ECO_50)
    client.get_all_programs.side_effect = None
    client.get_all_programs.return_value = ArrayOfPrograms(
        [], active=active_program, selected=selected_program
    )
    client.get_available_program.return_value = ProgramDefinition(
        selected_program.key,
        options=[
            ProgramDefinitionOption(
                OptionKey.DISHCARE_DISHWASHER_HALF_LOAD,
                "Boolean",
                constraints=ProgramDefinitionConstraints(default=False),
            )
        ],
    )
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    await client.add_events(
        [
            event_message(
                EventType.STATUS,
                EventKey.BSH_COMMON_STATUS_OPERATION_STATE,
                BSH_OPERATION_STATE_FINISHED,
            )
        ]
    )
    await hass.async_block_till_done()

    programs_started = asyncio.Event()
    programs_answered = asyncio.Event()

    async def get_all_programs(ha_id: str) -> ArrayOfPrograms:
        programs_started.set()
        await programs_answered.wait()
        return ArrayOfPrograms([], selected=selected_program)

    client.get_all_programs.side_effect = get_all_programs
    update_task = _start_entity_update(hass, DISHWASHER_CONNECTIVITY_ENTITY_ID)
    async with asyncio.timeout(1):
        await programs_started.wait()
    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.DISCONNECTED, ArrayOfEvents([]))]
    )
    # Callbacks run in the order they are scheduled, so the event comes first
    hass.loop.call_soon(programs_answered.set)
    async with asyncio.timeout(1):
        await update_task
    client.get_available_program.assert_awaited_once()

    # The program run ends
    await client.add_events(
        [
            event_message(
                EventType.NOTIFY, EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM, None
            ),
            event_message(
                EventType.STATUS,
                EventKey.BSH_COMMON_STATUS_OPERATION_STATE,
                BSH_OPERATION_STATE_READY,
            ),
        ]
    )
    await hass.async_block_till_done()
    assert client.get_available_program.await_count == 2
    client.get_available_program.assert_awaited_with(
        appliance.ha_id, program_key=selected_program.key
    )
    assert hass.states.is_state("switch.dishwasher_half_load", STATE_OFF)


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.parametrize(
    "appliances", [[ApplianceType.DISHWASHER, ApplianceType.WASHER]], indirect=True
)
@pytest.mark.parametrize(
    ("events_before_rate_limit", "time_before_rate_limit"),
    [
        pytest.param([], timedelta(minutes=1), id="retry"),
        # Any refresh while a retry is due takes its place
        pytest.param([EventType.CONNECTED], timedelta(0), id="connected_event"),
    ],
)
async def test_coordinator_failed_refresh_retry_rate_limit_not_blocking_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliances: list[HomeAppliance],
    events_before_rate_limit: list[EventType],
    time_before_rate_limit: timedelta,
) -> None:
    """Test that refreshes wait out the rate limit of a retry without blocking events."""
    dishwasher, washer = appliances
    lookups = {
        dishwasher.ha_id: AsyncMock(
            side_effect=[
                HomeConnectRequestError("ConnectTimeout: "),
                TooManyRequestsError("rate-limit-error", retry_after=30),
                replace(dishwasher, connected=True),
            ]
        ),
        washer.ha_id: AsyncMock(return_value=washer),
    }

    async def get_specific_appliance(ha_id: str) -> HomeAppliance:
        return await lookups[ha_id](ha_id)

    client.get_specific_appliance.side_effect = get_specific_appliance
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_UNAVAILABLE)
    assert hass.states.is_state(WASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)
    await client.add_events(
        [
            EventMessage(dishwasher.ha_id, event_type, ArrayOfEvents([]))
            for event_type in events_before_rate_limit
        ]
    )
    await _advance_time(hass, freezer, time_before_rate_limit)
    assert lookups[dishwasher.ha_id].await_count == 2

    # Before the rate limit is over
    await client.add_events(
        [
            EventMessage(dishwasher.ha_id, EventType.DISCONNECTED, ArrayOfEvents([])),
            EventMessage(dishwasher.ha_id, EventType.CONNECTED, ArrayOfEvents([])),
            EventMessage(washer.ha_id, EventType.DISCONNECTED, ArrayOfEvents([])),
        ]
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(WASHER_CONNECTIVITY_ENTITY_ID, STATE_OFF)
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: DISHWASHER_CONNECTIVITY_ENTITY_ID},
        blocking=True,
    )
    await _advance_time(hass, freezer, timedelta(seconds=29))
    assert lookups[dishwasher.ha_id].await_count == 2

    # The retry comes a second after the rate limit is over
    await _advance_time(hass, freezer, timedelta(seconds=2))
    assert lookups[dishwasher.ha_id].await_count == 3
    assert hass.states.is_state(DISHWASHER_CONNECTIVITY_ENTITY_ID, STATE_ON)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("event_type", "event_key", "event_value", ATTR_ENTITY_ID),
    [
        (
            EventType.STATUS,
            EventKey.BSH_COMMON_STATUS_DOOR_STATE,
            BSH_DOOR_STATE_OPEN,
            "sensor.dishwasher_door",
        ),
        (
            EventType.NOTIFY,
            EventKey.BSH_COMMON_SETTING_POWER_STATE,
            BSH_POWER_OFF,
            "switch.dishwasher_power",
        ),
        (
            EventType.EVENT,
            EventKey.DISHCARE_DISHWASHER_EVENT_SALT_NEARLY_EMPTY,
            BSH_EVENT_PRESENT_STATE_PRESENT,
            DISHWASHER_SALT_ENTITY_ID,
        ),
    ],
)
async def test_event_listener(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    event_type: EventType,
    event_key: EventKey,
    event_value: str,
    entity_id: str,
) -> None:
    """Test that the event listener works."""
    await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(entity_id)
    assert state
    event_message = EventMessage(
        appliance.ha_id,
        event_type,
        ArrayOfEvents(
            [
                Event(
                    key=event_key,
                    raw_key=event_key.value,
                    timestamp=0,
                    level="",
                    handling="",
                    value=event_value,
                )
            ],
        ),
    )
    await client.add_events([event_message])
    await hass.async_block_till_done()

    new_state = hass.states.get(entity_id)
    assert new_state
    assert new_state.state != state.state

    # Following, we are gonna check that the listeners are clean up correctly
    new_entity_id = entity_id + "_new"
    listener = MagicMock()

    @callback
    def listener_callback(event: HassEvent[EventStateReportedData]) -> None:
        listener(event.data["entity_id"])

    @callback
    def event_filter(_: EventStateReportedData) -> bool:
        return True

    hass.bus.async_listen(EVENT_STATE_REPORTED, listener_callback, event_filter)

    entity_registry.async_update_entity(entity_id, new_entity_id=new_entity_id)
    await hass.async_block_till_done()
    await client.add_events([event_message])
    await hass.async_block_till_done()

    # Because the entity's id has been updated, the entity has been unloaded
    # and the listener has been removed, and the new entity adds a new listener,
    # so the only entity that should report states is the one with the new entity id
    listener.assert_called_once_with(new_entity_id)


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def tests_receive_setting_and_status_for_first_time_at_events(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test event listener receives settings and status initially."""
    client.get_setting = AsyncMock(return_value=ArrayOfSettings([]))
    client.get_status = AsyncMock(return_value=ArrayOfStatus([]))

    await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.NOTIFY,
                ArrayOfEvents(
                    [
                        Event(
                            key=EventKey.LAUNDRY_CARE_WASHER_SETTING_I_DOS_1_BASE_LEVEL,
                            raw_key=EventKey.LAUNDRY_CARE_WASHER_SETTING_I_DOS_1_BASE_LEVEL.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value="some value",
                        )
                    ],
                ),
            ),
            EventMessage(
                appliance.ha_id,
                EventType.STATUS,
                ArrayOfEvents(
                    [
                        Event(
                            key=EventKey.BSH_COMMON_STATUS_DOOR_STATE,
                            raw_key=EventKey.BSH_COMMON_STATUS_DOOR_STATE.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value="some value",
                        )
                    ],
                ),
            ),
        ]
    )
    await hass.async_block_till_done()
    assert len(config_entry._background_tasks) == 1
    assert config_entry.state is ConfigEntryState.LOADED


async def test_event_listener_error(
    hass: HomeAssistant,
    client_with_exception: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test config entry reloads on event stream API error."""
    client_with_exception.stream_all_events = MagicMock(
        side_effect=HomeConnectApiError("error.key", "error description")
    )

    with patch.object(
        ConfigEntries,
        "async_schedule_reload",
    ) as mock_schedule_reload:
        await integration_setup(client_with_exception)
        await hass.async_block_till_done()

    client_with_exception.stream_all_events.assert_called_once()
    mock_schedule_reload.assert_called_once_with(config_entry.entry_id)
    assert not config_entry._background_tasks


async def _setup_with_token_refresh_on_connect(
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> MagicMock:
    """Set up the integration with an event stream that gets a token first.

    Like aiohomeconnect, the stream gets the access token from the real
    OAuth2 session before connecting.
    """
    queue_stream = client.stream_all_events

    async def stream_all_events() -> AsyncGenerator[EventMessage]:
        await client._auth.async_get_access_token()
        async for event in queue_stream():
            yield event

    client.stream_all_events = MagicMock(side_effect=stream_all_events)

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    assert client.stream_all_events.call_count == 1
    return client.stream_all_events


@pytest.mark.parametrize("platforms", [("sensor",)])
@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
@pytest.mark.parametrize(
    "token_request_failure",
    [
        pytest.param({"exc": ConnectionTimeoutError()}, id="connection_timeout"),
        pytest.param({"exc": TimeoutError()}, id="total_timeout"),
        pytest.param({"status": HTTPStatus.SERVICE_UNAVAILABLE}, id="server_error"),
    ],
)
async def test_event_listener_token_refresh_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    token_expiration_time: float,
    aioclient_mock: AiohttpClientMocker,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    token_request_failure: dict[str, Any],
) -> None:
    """Test the event listener reconnects after a failed token refresh."""
    stream_all_events = await _setup_with_token_refresh_on_connect(
        client, config_entry, integration_setup
    )
    assert hass.states.get("sensor.washer_door").state == "closed"
    # Setup kept the fixture token, so it expires at token_expiration_time
    assert config_entry.data["token"]["expires_at"] == token_expiration_time

    aioclient_mock.post(OAUTH2_TOKEN, **token_request_failure)
    await client.add_events([EventStreamInterruptedError()])
    await hass.async_block_till_done()
    # Jump to 1 s after the token expires; this also fires the 10 s retry
    freezer.move_to(dt_util.utc_from_timestamp(token_expiration_time + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert stream_all_events.call_count == 2
    assert aioclient_mock.call_count == 1

    aioclient_mock.clear_requests()
    aioclient_mock.post(OAUTH2_TOKEN, json=SERVER_ACCESS_TOKEN)
    # Fire the next retry (20 s backoff) without moving the clock again
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done()

    assert stream_all_events.call_count == 3
    assert aioclient_mock.call_count == 1
    assert (
        config_entry.data["token"]["access_token"]
        == SERVER_ACCESS_TOKEN["access_token"]
    )

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.STATUS,
                ArrayOfEvents(
                    [
                        Event(
                            key=EventKey.BSH_COMMON_STATUS_DOOR_STATE,
                            raw_key=EventKey.BSH_COMMON_STATUS_DOOR_STATE.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=BSH_DOOR_STATE_OPEN,
                        )
                    ],
                ),
            ),
        ]
    )
    await hass.async_block_till_done()

    assert hass.states.get("sensor.washer_door").state == "open"


@pytest.mark.parametrize("platforms", [("sensor",)])
@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_event_listener_token_refresh_reauth_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    token_expiration_time: float,
    aioclient_mock: AiohttpClientMocker,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test config entry reloads when the token refresh needs reauth."""
    stream_all_events = await _setup_with_token_refresh_on_connect(
        client, config_entry, integration_setup
    )
    # Setup kept the fixture token, so it expires at token_expiration_time
    assert config_entry.data["token"]["expires_at"] == token_expiration_time

    aioclient_mock.post(
        OAUTH2_TOKEN,
        status=HTTPStatus.BAD_REQUEST,
        json={"error": "invalid_grant"},
    )
    with patch.object(
        ConfigEntries,
        "async_schedule_reload",
    ) as mock_schedule_reload:
        await client.add_events([EventStreamInterruptedError()])
        await hass.async_block_till_done()
        # Jump to 1 s after the token expires; this also fires the 10 s retry
        freezer.move_to(dt_util.utc_from_timestamp(token_expiration_time + 1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        # Long past any retry delay: the stopped listener must not reconnect
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=1))
        await hass.async_block_till_done()

    assert stream_all_events.call_count == 2
    assert aioclient_mock.call_count == 1
    mock_schedule_reload.assert_called_once_with(config_entry.entry_id)
    assert not config_entry._background_tasks

    flows_in_progress = hass.config_entries.flow.async_progress()
    assert len(flows_in_progress) == 1
    assert flows_in_progress[0]["context"]["source"] == SOURCE_REAUTH
    assert flows_in_progress[0]["context"]["entry_id"] == config_entry.entry_id


@pytest.mark.parametrize("platforms", [("sensor",)])
@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
@pytest.mark.parametrize(
    ("exception", "log_level", "log_message"),
    [
        pytest.param(
            HomeConnectRequestError(),
            "DEBUG",
            "Non-breaking error",
            id="request_error",
        ),
        pytest.param(
            EventStreamInterruptedError(),
            "DEBUG",
            "Non-breaking error",
            id="stream_interrupted",
        ),
        pytest.param(Exception(), "ERROR", "Unexpected error", id="unexpected_error"),
    ],
)
@pytest.mark.parametrize(
    (
        "entity_id",
        "initial_state",
        "status_key",
        "status_value",
        "after_refresh_expected_state",
        "event_key",
        "event_value",
        "after_event_expected_state",
    ),
    [
        pytest.param(
            "sensor.washer_door",
            "closed",
            StatusKey.BSH_COMMON_DOOR_STATE,
            BSH_DOOR_STATE_LOCKED,
            "locked",
            EventKey.BSH_COMMON_STATUS_DOOR_STATE,
            BSH_DOOR_STATE_OPEN,
            "open",
            id="door_state",
        ),
    ],
)
async def test_event_listener_resilience(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
    log_level: str,
    log_message: str,
    entity_id: str,
    initial_state: str,
    status_key: StatusKey,
    status_value: Any,
    after_refresh_expected_state: str,
    event_key: EventKey,
    event_value: Any,
    after_event_expected_state: str,
) -> None:
    """Test that the event listener is resilient to interruptions."""
    future = hass.loop.create_future()

    async def stream_exception():
        yield await future

    client.stream_all_events = MagicMock(
        side_effect=[stream_exception(), client.stream_all_events()]
    )

    await integration_setup(client)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert len(config_entry._background_tasks) == 1

    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial_state

    future.set_exception(exception)
    await hass.async_block_till_done()

    assert any(
        record.levelname == log_level and log_message in record.message
        for record in caplog.records
    )

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()

    assert client.stream_all_events.call_count == 2

    for method in INITIAL_FETCH_CLIENT_METHODS:
        # Reset call count to check only the next refresh
        getattr(client, method).reset_mock()
    client.get_status.return_value = ArrayOfStatus(
        [Status(status_key, status_key.value, status_value)]
    )

    await client.add_events([None])
    await hass.async_block_till_done()

    for method in INITIAL_FETCH_CLIENT_METHODS:
        assert getattr(client, method).call_count == 1
    state = hass.states.get(entity_id)
    assert state
    assert state.state == after_refresh_expected_state

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.STATUS,
                ArrayOfEvents(
                    [
                        Event(
                            key=event_key,
                            raw_key=event_key.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=event_value,
                        )
                    ],
                ),
            ),
        ]
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == after_event_expected_state


async def test_devices_updated_on_refresh(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    platforms: list[str],
) -> None:
    """Test handling of devices added or deleted while event stream is down."""
    appliances: list[HomeAppliance] = (
        client.get_home_appliances.return_value.homeappliances
    )
    assert len(appliances) >= 3
    client.get_home_appliances = AsyncMock(
        return_value=ArrayOfHomeAppliances(appliances[:2]),
    )

    await async_setup_component(hass, HA_DOMAIN, {})
    await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    for appliance in appliances[:2]:
        assert device_registry.async_get_device_by_identifier(
            (DOMAIN, appliance.ha_id), config_entry.entry_id
        )
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, appliances[2].ha_id), config_entry.entry_id
    )

    client.get_home_appliances = AsyncMock(
        return_value=ArrayOfHomeAppliances(appliances[1:3]),
    )
    with (
        patch("homeassistant.components.home_connect.PLATFORMS", platforms),
        patch(
            "homeassistant.components.home_connect.HomeConnectClient",
            return_value=client,
        ),
    ):
        await client.add_events([HomeConnectApiError("error.key", "error description")])
        await hass.async_block_till_done()

    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, appliances[0].ha_id), config_entry.entry_id
    )
    for appliance in appliances[2:3]:
        assert device_registry.async_get_device_by_identifier(
            (DOMAIN, appliance.ha_id), config_entry.entry_id
        )


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_paired_event(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that Home Connect API is not fetched after pairing a disconnected device."""
    client.get_home_appliances = AsyncMock(return_value=ArrayOfHomeAppliances([]))
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.PAIRED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    # Ideally, the get_specific_appliance should be called once
    # but because paired event is not pretty frequent, we allow it to be
    # called twice. One when creating the coordinator,
    # and another on first coordinator refresh (to get connected status)
    assert client.get_specific_appliance.call_count == 2
    for _call in client.get_specific_appliance.call_args_list:
        assert _call.args[0] == appliance.ha_id
    for method in INITIAL_FETCH_CLIENT_METHODS:
        getattr(client, method).assert_awaited_once()


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_paired_disconnected_devices_not_fetching(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that Home Connect API is not fetched after pairing a disconnected device."""
    client.get_home_appliances = AsyncMock(return_value=ArrayOfHomeAppliances([]))
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    appliance.connected = False
    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
                EventType.PAIRED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    # Ideally, the get_specific_appliance should be called once
    # but because paired event is not pretty frequent, we allow it to be
    # called twice. One when creating the coordinator,
    # and another on first coordinator refresh (to get connected status)
    assert client.get_specific_appliance.call_count == 2
    for _call in client.get_specific_appliance.call_args_list:
        assert _call.args[0] == appliance.ha_id
    for method in INITIAL_FETCH_CLIENT_METHODS:
        getattr(client, method).assert_not_awaited()


async def test_coordinator_disabling_updates_for_appliance(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test coordinator disables appliance updates on frequent connect/paired events.

    A repair issue should be created when the updates are disabled.
    When the user confirms the issue the updates should be enabled again.
    """
    appliance_ha_id = "SIEMENS-HCS02DWH1-6BE58C26DCC1"

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    assert hass.states.is_state("switch.dishwasher_power", STATE_ON)

    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
            for _ in range(6)
        ]
    )
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=10))
    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
            for _ in range(2)
        ]
    )
    await hass.async_block_till_done()

    # At this point, the updates have been blocked because
    # 6 + 2 connected events have been received in less than an hour

    get_settings_original_side_effect = client.get_settings.side_effect

    async def get_settings_side_effect(ha_id: str) -> ArrayOfSettings:
        if ha_id == appliance_ha_id:
            return ArrayOfSettings(
                [
                    GetSetting(
                        SettingKey.BSH_COMMON_POWER_STATE,
                        SettingKey.BSH_COMMON_POWER_STATE.value,
                        BSH_POWER_OFF,
                    )
                ]
            )
        return cast(ArrayOfSettings, get_settings_original_side_effect(ha_id))

    client.get_settings = AsyncMock(side_effect=get_settings_side_effect)

    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    assert hass.states.is_state("switch.dishwasher_power", STATE_ON)

    # After 55 minutes, the updates should be enabled again
    # because one hour has passed since the first connect events,
    # so there are 2 connected events in the execution_tracker
    freezer.tick(timedelta(minutes=55))
    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    assert hass.states.is_state("switch.dishwasher_power", STATE_OFF)

    # If more connect events are sent, it should be blocked again
    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
            for _ in range(5)  # 2 + 1 + 5 = 8 connect events in less than an hour
        ]
    )
    await hass.async_block_till_done()
    client.get_settings = get_settings_original_side_effect
    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    assert hass.states.is_state("switch.dishwasher_power", STATE_OFF)


async def test_coordinator_disabling_updates_for_appliance_is_gone_after_entry_reload(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that updates are enabled again after unloading the entry.

    The repair issue should also be deleted.
    """
    appliance_ha_id = "SIEMENS-HCS02DWH1-6BE58C26DCC1"

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    assert hass.states.is_state("switch.dishwasher_power", STATE_ON)

    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
            for _ in range(8)
        ]
    )
    await hass.async_block_till_done()

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    get_settings_original_side_effect = client.get_settings.side_effect

    async def get_settings_side_effect(ha_id: str) -> ArrayOfSettings:
        if ha_id == appliance_ha_id:
            return ArrayOfSettings(
                [
                    GetSetting(
                        SettingKey.BSH_COMMON_POWER_STATE,
                        SettingKey.BSH_COMMON_POWER_STATE.value,
                        BSH_POWER_OFF,
                    )
                ]
            )
        return cast(ArrayOfSettings, get_settings_original_side_effect(ha_id))

    client.get_settings = AsyncMock(side_effect=get_settings_side_effect)

    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.CONNECTED,
                data=ArrayOfEvents([]),
            )
        ]
    )
    await hass.async_block_till_done()

    assert hass.states.is_state("switch.dishwasher_power", STATE_OFF)


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_auth_error_while_updating_appliance(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test config entry requires reauth on auth error."""
    entity_id = "switch.dishwasher_power"

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id)

    client.get_specific_appliance = AsyncMock(
        side_effect=UnauthorizedError("unauthorized")
    )

    await async_setup_component(hass, HA_DOMAIN, {})
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: entity_id},
        blocking=True,
    )

    flows_in_progress = hass.config_entries.flow.async_progress()
    assert len(flows_in_progress) == 1
    result = flows_in_progress[0]
    assert result["step_id"] == "reauth_confirm"
    assert result["context"]["entry_id"] == config_entry.entry_id
    assert result["context"]["source"] == "reauth"


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    ("side_effect", "log_level", "string_in_log"),
    [
        (
            HomeConnectError("mocked-error"),
            "ERROR",
            r".*mocked-error.*",
        ),
        (
            [
                TooManyRequestsError("rate-limit-error", retry_after=0.1),
                Exception("error-to-stop-retrying"),
            ],
            "WARNING",
            r"Rate limit exceeded, retrying in 0.1 seconds.*rate-limit-error",
        ),
    ],
)
async def test_other_errors_while_updating_appliance(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    caplog: pytest.LogCaptureFixture,
    side_effect: HomeConnectError | list[Exception],
    log_level: str,
    string_in_log: str,
) -> None:
    """Test that other errors are informed through the logs."""
    entity_id = "switch.dishwasher_power"

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id)

    client.get_specific_appliance = AsyncMock(side_effect=side_effect)

    await async_setup_component(hass, HA_DOMAIN, {})
    caplog.clear()
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert any(
        record.levelname == log_level and re.search(string_in_log, record.message)
        for record in caplog.records
    )


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize("array_of_programs_param", ["active", "selected"])
async def test_fetch_base_program_options_when_active_favorite_program(
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    array_of_programs_param: str,
) -> None:
    """Test usage of base program option.

    Test that when the favorite program is active or selected,
    the options are fetched from the base program.
    """
    client.get_all_programs = AsyncMock(
        return_value=ArrayOfPrograms(
            programs=[],
            **{
                array_of_programs_param: Program(
                    key=ProgramKey.BSH_COMMON_FAVORITE_001,
                    options=[
                        Option(
                            OptionKey.BSH_COMMON_BASE_PROGRAM,
                            ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                        )
                    ],
                ),
            },
        )
    )

    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    client.get_available_program.assert_awaited_once_with(
        appliance.ha_id, program_key=ProgramKey.DISHCARE_DISHWASHER_ECO_50
    )


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    "event_key",
    [
        EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
        EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
    ],
)
async def test_fetch_base_program_options_when_favorite_program_event(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    event_key: EventKey,
) -> None:
    """Test usage of base program option on event.

    Test that when a program event does report favorite program,
    the options are fetched from the base program.
    """
    appliance_ha_id = appliance.ha_id
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    client.get_available_program.reset_mock()
    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.NOTIFY,
                data=ArrayOfEvents(
                    [
                        Event(
                            key=event_key,
                            raw_key=event_key.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=ProgramKey.BSH_COMMON_FAVORITE_001.value,
                        ),
                        Event(
                            key=EventKey.BSH_COMMON_OPTION_BASE_PROGRAM,
                            raw_key=EventKey.BSH_COMMON_OPTION_BASE_PROGRAM.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                        ),
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    client.get_available_program.assert_awaited_once_with(
        appliance.ha_id, program_key=ProgramKey.DISHCARE_DISHWASHER_ECO_50
    )


@pytest.mark.parametrize(
    ("event_order", "initially_selected_program", "programs_fetched"),
    [
        pytest.param(
            [0, 1, 2],
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            [ProgramKey.DISHCARE_DISHWASHER_ECO_50],
            id="active_program_selected_program_operation_state",
        ),
        pytest.param(
            [0, 2, 1],
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            [
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            ],
            id="active_program_operation_state_selected_program",
        ),
        pytest.param(
            [1, 0, 2],
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            [ProgramKey.DISHCARE_DISHWASHER_ECO_50],
            id="selected_program_active_program_operation_state",
        ),
        pytest.param(
            [1, 2, 0],
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            [ProgramKey.DISHCARE_DISHWASHER_ECO_50],
            id="selected_program_operation_state_active_program",
        ),
        pytest.param(
            [2, 1, 0],
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            [ProgramKey.DISHCARE_DISHWASHER_ECO_50],
            id="operation_state_selected_program_active_program",
        ),
        pytest.param(
            [2, 0, 1],
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            [
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            ],
            id="operation_state_active_program_selected_program",
        ),
        # When the selected program is the default, no selected-program event
        # is emitted.
        pytest.param(
            [0, 2],
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            [ProgramKey.DISHCARE_DISHWASHER_ECO_50],
            id="active_program_operation_state",
        ),
        pytest.param(
            [2, 0],
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            [ProgramKey.DISHCARE_DISHWASHER_ECO_50],
            id="operation_state_active_program",
        ),
    ],
)
@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_fetch_options_for_selected_program_when_active_program_finishes(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    event_order: list[int],
    initially_selected_program: ProgramKey,
    programs_fetched: list[ProgramKey],
) -> None:
    """Test selected program options are fetched when the active program finishes.

    This should update the options to the selected program options; otherwise,
    we would keep the options from the last active program, which is no longer active.
    If the selected program has already been fetched, it should not be fetched again
    if it is the same.
    """
    appliance_ha_id = appliance.ha_id

    events = [
        EventMessage(
            appliance_ha_id,
            EventType.NOTIFY,
            data=ArrayOfEvents(
                [
                    Event(
                        key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                        raw_key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM.value,
                        timestamp=0,
                        level="",
                        handling="",
                        value=None,
                    )
                ]
            ),
        ),
        EventMessage(
            appliance_ha_id,
            EventType.NOTIFY,
            data=ArrayOfEvents(
                [
                    Event(
                        key=EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
                        raw_key=EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM.value,
                        timestamp=0,
                        level="",
                        handling="",
                        value=ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                    )
                ]
            ),
        ),
        EventMessage(
            appliance_ha_id,
            EventType.STATUS,
            data=ArrayOfEvents(
                [
                    Event(
                        key=StatusKey.BSH_COMMON_OPERATION_STATE,
                        raw_key=StatusKey.BSH_COMMON_OPERATION_STATE.value,
                        timestamp=0,
                        level="",
                        handling="",
                        value=BSH_OPERATION_STATE_READY,
                    )
                ]
            ),
        ),
    ]
    events = [events[i] for i in event_order]

    client.get_all_programs = AsyncMock(
        return_value=ArrayOfPrograms(
            [
                EnumerateProgram(
                    ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                    ProgramKey.DISHCARE_DISHWASHER_AUTO_1.value,
                )
            ],
            Program(
                key=ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[
                    Option(
                        value=True,
                        key=OptionKey.DISHCARE_DISHWASHER_SILENCE_ON_DEMAND,
                    )
                ],
            ),
            Program(
                key=initially_selected_program,
            ),
        )
    )
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            options=[
                ProgramDefinitionOption(
                    OptionKey.DISHCARE_DISHWASHER_SILENCE_ON_DEMAND,
                    "Boolean",
                    constraints=ProgramDefinitionConstraints(default=False),
                )
            ],
        )
    )
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    selected_program_option_entity_id = "switch.dishwasher_half_load"
    active_program_option_entity_id = "switch.dishwasher_silence_on_demand"
    await hass.async_block_till_done()
    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.STATUS,
                data=ArrayOfEvents(
                    [
                        Event(
                            key=StatusKey.BSH_COMMON_OPERATION_STATE,
                            raw_key=StatusKey.BSH_COMMON_OPERATION_STATE.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=BSH_OPERATION_STATE_FINISHED,
                        )
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    assert not hass.states.is_state(active_program_option_entity_id, STATE_UNAVAILABLE)
    assert not hass.states.get(selected_program_option_entity_id)

    client.get_available_program = AsyncMock(
        side_effect=[
            ProgramDefinition(
                program_key,
                options=[
                    ProgramDefinitionOption(
                        OptionKey.DISHCARE_DISHWASHER_HALF_LOAD,
                        "Boolean",
                        constraints=ProgramDefinitionConstraints(default=False),
                    )
                ],
            )
            for program_key in programs_fetched
        ]
    )

    await client.add_events(events)
    await hass.async_block_till_done()

    assert client.get_available_program.await_args_list == [
        call(appliance_ha_id, program_key=program_key)
        for program_key in programs_fetched
    ]
    assert hass.states.is_state(active_program_option_entity_id, STATE_UNAVAILABLE)
    selected_program_option_state = hass.states.get(selected_program_option_entity_id)
    assert selected_program_option_state
    assert selected_program_option_state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
@pytest.mark.parametrize(
    "event_key",
    [
        EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
        EventKey.BSH_COMMON_ROOT_SELECTED_PROGRAM,
    ],
)
async def test_option_values_kept_after_changing_program(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    event_key: EventKey,
) -> None:
    """Test program change keeps options instead of using defaults."""
    appliance_ha_id = appliance.ha_id
    entity_id = "switch.dishwasher_half_load"
    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
            options=[
                ProgramDefinitionOption(
                    OptionKey.DISHCARE_DISHWASHER_HALF_LOAD,
                    "Boolean",
                    constraints=ProgramDefinitionConstraints(default=False),
                )
            ],
        )
    )
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    assert not hass.states.is_state(entity_id, "on")
    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.NOTIFY,
                data=ArrayOfEvents(
                    [
                        Event(
                            key=EventKey.DISHCARE_DISHWASHER_OPTION_HALF_LOAD,
                            raw_key=EventKey.DISHCARE_DISHWASHER_OPTION_HALF_LOAD.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=True,
                        ),
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    assert hass.states.is_state(entity_id, "on")

    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            options=[
                ProgramDefinitionOption(
                    OptionKey.DISHCARE_DISHWASHER_HALF_LOAD,
                    "Boolean",
                    constraints=ProgramDefinitionConstraints(default=False),
                )
            ],
        )
    )
    await client.add_events(
        [
            EventMessage(
                appliance_ha_id,
                EventType.NOTIFY,
                data=ArrayOfEvents(
                    [
                        Event(
                            key=event_key,
                            raw_key=event_key.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                        ),
                    ]
                ),
            )
        ]
    )
    await hass.async_block_till_done()

    assert hass.states.is_state(entity_id, "on")
