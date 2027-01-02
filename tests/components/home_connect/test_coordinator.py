"""Test for Home Connect coordinator."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from http import HTTPStatus
import re
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, call, patch

from aiohomeconnect.const import OAUTH2_TOKEN
from aiohomeconnect.model import (
    ApplianceType,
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
    HomeConnectResponseError,
    InternalServerError,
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
    API_DEFAULT_RETRY_AFTER,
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
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntries, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_REPORTED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    CommonServiceArgument,
    Platform,
)
from homeassistant.core import (
    Event as HassEvent,
    EventStateReportedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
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

    # Move time forward to pass the debounce time.
    freezer.tick(timedelta(hours=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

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
    assert state.state != STATE_UNAVAILABLE
    state = hass.states.get(entity_id_2)
    assert state
    assert state.state != STATE_UNAVAILABLE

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


async def _async_tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move the time and finish the scheduled refreshes."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_failed_initial_refresh_recovers(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that an appliance recovers without events if the first refresh fails."""
    connected_appliance = replace(appliance)
    client.get_specific_appliance = AsyncMock(side_effect=HomeConnectRequestError())
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await hass.async_block_till_done()

    client.get_specific_appliance.assert_awaited_once_with(appliance.ha_id)
    assert not hass.states.get("sensor.washer_door")

    client.get_specific_appliance = AsyncMock(return_value=connected_appliance)
    await _async_tick(hass, freezer, timedelta(minutes=5, seconds=1))

    for method in INITIAL_FETCH_CLIENT_METHODS:
        getattr(client, method).assert_awaited_once()
    assert hass.states.is_state("sensor.washer_door", "closed")

    # The data is only updated by events after the recovery
    client.get_specific_appliance.reset_mock()
    await _async_tick(hass, freezer, timedelta(hours=1))

    client.get_specific_appliance.assert_not_awaited()


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_failed_refresh_retry_backoff(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that the time between the retries increases up to a maximum."""
    client.get_specific_appliance = AsyncMock(side_effect=HomeConnectRequestError())
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await hass.async_block_till_done()

    for minutes in (5, 10, 20, 30, 30):
        client.get_specific_appliance.reset_mock()
        await _async_tick(hass, freezer, timedelta(minutes=minutes, seconds=-5))
        client.get_specific_appliance.assert_not_awaited()

        await _async_tick(hass, freezer, timedelta(seconds=6))
        client.get_specific_appliance.assert_awaited_once()


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
@pytest.mark.parametrize(
    "retry_side_effect",
    [
        pytest.param(HomeConnectRequestError(), id="request_error"),
        pytest.param(
            lambda ha_id: HomeAppliance(
                ha_id, "Washer", ApplianceType.WASHER, "BOSCH", "vib", "1/1", False
            ),
            id="disconnected",
        ),
    ],
)
async def test_failed_refresh_retry_updates_availability(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
    retry_side_effect: Any,
) -> None:
    """Test the availability if a retry fails after an event from the appliance."""
    await async_setup_component(hass, HA_DOMAIN, {})
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await hass.async_block_till_done()
    entity_id = "sensor.washer_door"
    assert hass.states.is_state(entity_id, "closed")

    client.get_specific_appliance = AsyncMock(side_effect=HomeConnectRequestError())
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)

    await client.add_events(
        [EventMessage(appliance.ha_id, EventType.STATUS, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(entity_id, "closed")

    client.get_specific_appliance = AsyncMock(side_effect=retry_side_effect)
    await _async_tick(hass, freezer, timedelta(minutes=5, seconds=1))

    client.get_specific_appliance.assert_awaited_once()
    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_failed_refresh_retry_stops_when_disconnected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test that a disconnected appliance is not polled after a failed refresh."""
    get_specific_appliance = client.get_specific_appliance
    client.get_specific_appliance = AsyncMock(side_effect=HomeConnectRequestError())
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await hass.async_block_till_done()

    appliance.connected = False
    client.get_specific_appliance = get_specific_appliance
    await _async_tick(hass, freezer, timedelta(minutes=5, seconds=1))

    get_specific_appliance.assert_awaited_once_with(appliance.ha_id)

    get_specific_appliance.reset_mock()
    await _async_tick(hass, freezer, timedelta(hours=1))

    get_specific_appliance.assert_not_awaited()


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_failed_refresh_not_retried_with_polling_disabled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that a failed refresh is not retried if polling is disabled."""
    hass.config_entries.async_update_entry(config_entry, pref_disable_polling=True)
    client.get_specific_appliance = AsyncMock(side_effect=HomeConnectRequestError())
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await _async_tick(hass, freezer, timedelta(hours=1))

    client.get_specific_appliance.assert_awaited_once()


@pytest.mark.parametrize("appliance", [ApplianceType.WASHER], indirect=True)
async def test_failed_refresh_not_retried_after_auth_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test that the retries stop after an auth error."""
    client.get_specific_appliance = AsyncMock(
        side_effect=[HomeConnectRequestError(), UnauthorizedError("unauthorized")]
    )
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await _async_tick(hass, freezer, timedelta(minutes=5, seconds=1))

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]

    await _async_tick(hass, freezer, timedelta(hours=1))

    assert client.get_specific_appliance.await_count == 2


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
            "sensor.dishwasher_salt_nearly_empty",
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
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test config entry reloads on event stream API error after connection."""
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    with patch.object(
        ConfigEntries,
        "async_schedule_reload",
    ) as mock_schedule_reload:
        await client.add_events(
            [
                HomeConnectApiError(
                    "unknown",
                    "Unknown HTTP error (Status code: 503): envoy overloaded",
                )
            ]
        )
        await hass.async_block_till_done()

    mock_schedule_reload.assert_called_once_with(config_entry.entry_id)
    assert all(task.done() for task in config_entry._background_tasks)


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(
            HomeConnectApiError(
                "unknown", "Unknown HTTP error (Status code: 503): envoy overloaded"
            ),
            id="unknown_api_error",
        ),
        pytest.param(
            InternalServerError("error.key", "error description"),
            id="internal_server_error",
        ),
        pytest.param(
            TooManyRequestsError("error.key", "error description"),
            id="too_many_requests",
        ),
        pytest.param(
            HomeConnectRequestError("error description"),
            id="request_error",
        ),
        pytest.param(TimeoutError(), id="timeout"),
    ],
)
async def test_event_stream_connection_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    platforms: list[Platform],
    exception: Exception,
) -> None:
    """Test the config entry setup retries if the event stream can't connect."""
    working_stream = client.stream_all_events
    client.stream_all_events = MagicMock(side_effect=exception)
    stop_listeners = hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)

    with patch.object(
        ConfigEntries,
        "async_schedule_reload",
    ) as mock_schedule_reload:
        assert not await integration_setup(client)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.SETUP_RETRY
        client.stream_all_events.assert_called_once()
        mock_schedule_reload.assert_not_called()
        assert not config_entry._background_tasks
        assert not hass.states.async_all()
        # The appliance coordinators are shut down
        assert (
            hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)
            == stop_listeners
        )

    # The next setup attempt works when the event stream connects again
    client.stream_all_events = MagicMock(side_effect=working_stream)
    with (
        patch("homeassistant.components.home_connect.PLATFORMS", platforms),
        patch(
            "homeassistant.components.home_connect.HomeConnectClient",
            return_value=client,
        ),
    ):
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    client.stream_all_events.assert_called_once()


async def test_event_stream_connection_auth_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
) -> None:
    """Test the config entry setup starts reauth if the event stream is unauthorized."""
    client.stream_all_events = MagicMock(
        side_effect=UnauthorizedError("error.key", "error description")
    )
    stop_listeners = hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)

    with patch.object(
        ConfigEntries,
        "async_schedule_reload",
    ) as mock_schedule_reload:
        assert not await integration_setup(client)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.SETUP_ERROR
        client.stream_all_events.assert_called_once()
        mock_schedule_reload.assert_not_called()
        assert not config_entry._background_tasks
        assert not hass.states.async_all()
        # The appliance coordinators are shut down
        assert (
            hass.bus.async_listeners().get(EVENT_HOMEASSISTANT_STOP, 0)
            == stop_listeners
        )

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.parametrize(
    ("retry_after", "expected_retry_after"),
    [(None, API_DEFAULT_RETRY_AFTER), (120, 120)],
)
async def test_event_stream_connection_rate_limit(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    caplog: pytest.LogCaptureFixture,
    retry_after: float | None,
    expected_retry_after: int,
) -> None:
    """Test the setup retry waits for the rate limit of the event stream."""
    client.stream_all_events = MagicMock(
        side_effect=TooManyRequestsError(
            "error.key", "error description", retry_after=retry_after
        )
    )

    assert not await integration_setup(client)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert f"Retrying in {expected_retry_after} seconds" in caplog.text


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
            HomeConnectResponseError(),
            "DEBUG",
            "Non-breaking error",
            id="response_error",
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
        yield None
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

    for method in INITIAL_FETCH_CLIENT_METHODS:
        # Reset call count to check only the refresh after the reconnection
        getattr(client, method).reset_mock()
    client.get_status.return_value = ArrayOfStatus(
        [Status(status_key, status_key.value, status_value)]
    )

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()

    assert client.stream_all_events.call_count == 2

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


@pytest.fixture(name="known_and_unknown_appliance")
def known_and_unknown_appliance_fixture(
    client: MagicMock,
) -> tuple[HomeAppliance, HomeAppliance]:
    """Return a washer known at setup and a dishwasher unknown at setup."""
    appliances = {
        appliance.type: appliance
        for appliance in client.get_home_appliances.return_value.homeappliances
    }
    known_appliance = appliances[ApplianceType.WASHER]
    client.get_home_appliances = AsyncMock(
        return_value=ArrayOfHomeAppliances([known_appliance])
    )
    return known_appliance, appliances[ApplianceType.DISHWASHER]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    (
        "event_type",
        "event_key",
        "event_value",
        "known_entity_id",
        "entity_id",
        "expected_state",
    ),
    [
        pytest.param(
            EventType.STATUS,
            EventKey.BSH_COMMON_STATUS_DOOR_STATE,
            BSH_DOOR_STATE_OPEN,
            "sensor.washer_door",
            "sensor.dishwasher_door",
            "open",
            id="status",
        ),
        pytest.param(
            EventType.NOTIFY,
            EventKey.BSH_COMMON_SETTING_POWER_STATE,
            BSH_POWER_OFF,
            "switch.washer_power",
            "switch.dishwasher_power",
            STATE_OFF,
            id="notify",
        ),
        pytest.param(
            EventType.EVENT,
            EventKey.DISHCARE_DISHWASHER_EVENT_SALT_NEARLY_EMPTY,
            BSH_EVENT_PRESENT_STATE_PRESENT,
            "sensor.washer_door",
            "sensor.dishwasher_salt_nearly_empty",
            "present",
            id="event",
        ),
        pytest.param(
            EventType.CONNECTED,
            EventKey.BSH_COMMON_APPLIANCE_CONNECTED,
            "",
            "sensor.washer_door",
            "sensor.dishwasher_door",
            "closed",
            id="connected",
        ),
        pytest.param(
            EventType.DISCONNECTED,
            EventKey.BSH_COMMON_APPLIANCE_DISCONNECTED,
            "",
            "sensor.washer_door",
            "sensor.dishwasher_door",
            STATE_UNAVAILABLE,
            id="disconnected",
        ),
    ],
)
async def test_event_from_unknown_appliance_adds_appliance(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    known_and_unknown_appliance: tuple[HomeAppliance, HomeAppliance],
    event_type: EventType,
    event_key: EventKey,
    event_value: str,
    known_entity_id: str,
    entity_id: str,
    expected_state: str,
) -> None:
    """Test that an event from an unknown appliance adds the appliance."""
    known_appliance, unknown_appliance = known_and_unknown_appliance
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await client.add_events(
        [EventMessage(known_appliance.ha_id, EventType.STATUS, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    known_state = hass.states.get(known_entity_id)
    assert known_state
    assert not hass.states.get(entity_id)
    client.get_settings.reset_mock()
    client.get_status.reset_mock()

    await client.add_events(
        [
            EventMessage(
                unknown_appliance.ha_id,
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
        ]
    )
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, unknown_appliance.ha_id), config_entry.entry_id
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    client.get_settings.assert_awaited_once_with(unknown_appliance.ha_id)
    client.get_status.assert_awaited_once_with(unknown_appliance.ha_id)

    new_known_state = hass.states.get(known_entity_id)
    assert new_known_state
    assert new_known_state.state == known_state.state


async def test_depaired_event_from_unknown_appliance_ignored(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    known_and_unknown_appliance: tuple[HomeAppliance, HomeAppliance],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a depaired event from an unknown appliance is ignored."""
    known_appliance, unknown_appliance = known_and_unknown_appliance
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    await client.add_events(
        [EventMessage(known_appliance.ha_id, EventType.STATUS, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()
    client.get_specific_appliance.reset_mock()

    await client.add_events(
        [EventMessage(unknown_appliance.ha_id, EventType.DEPAIRED, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, known_appliance.ha_id), config_entry.entry_id
    )
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, unknown_appliance.ha_id), config_entry.entry_id
    )
    client.get_specific_appliance.assert_not_awaited()
    assert (
        f"Ignoring DEPAIRED event from unknown appliance {unknown_appliance.ha_id}"
        in caplog.text
    )


@pytest.mark.parametrize("event_type", [EventType.PAIRED, EventType.STATUS])
@pytest.mark.parametrize(
    ("exception", "delay"),
    [
        pytest.param(
            HomeConnectApiError("error.key", "error description"), 600, id="api_error"
        ),
        pytest.param(
            TooManyRequestsError("error.key", "error description", retry_after=60),
            60,
            id="rate_limit",
        ),
        pytest.param(
            TooManyRequestsError("error.key", "error description"),
            600,
            id="rate_limit_without_retry_after",
        ),
        pytest.param(HomeConnectRequestError(), 600, id="request_error"),
        pytest.param(HomeConnectResponseError(), 600, id="response_error"),
    ],
)
async def test_unknown_appliance_fetch_error(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    known_and_unknown_appliance: tuple[HomeAppliance, HomeAppliance],
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    exception: HomeConnectError,
    delay: int,
    event_type: EventType,
) -> None:
    """Test that an unknown appliance is fetched again after a failed fetch."""
    _, unknown_appliance = known_and_unknown_appliance
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED
    client.get_home_appliances.reset_mock()
    event_message = EventMessage(unknown_appliance.ha_id, event_type, ArrayOfEvents([]))

    get_specific_appliance = client.get_specific_appliance
    client.get_specific_appliance = AsyncMock(side_effect=exception)
    await client.add_events([event_message])
    await hass.async_block_till_done()

    client.get_specific_appliance.assert_awaited_once_with(unknown_appliance.ha_id)
    assert (
        f"Ignoring {event_type} event from unknown appliance {unknown_appliance.ha_id},"
        " fetching the appliance failed" in caplog.text
    )
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, unknown_appliance.ha_id), config_entry.entry_id
    )

    client.get_specific_appliance = get_specific_appliance
    get_specific_appliance.reset_mock()
    freezer.tick(delay - 1)
    await client.add_events([event_message])
    await hass.async_block_till_done()

    get_specific_appliance.assert_not_awaited()
    assert "waiting to fetch the appliance again" in caplog.text

    freezer.tick(1)
    await client.add_events([event_message])
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, unknown_appliance.ha_id), config_entry.entry_id
    )
    # The config entry is not reloaded
    client.get_home_appliances.assert_not_awaited()


@pytest.mark.parametrize(
    ("exception", "expected_ha_ids"),
    [
        pytest.param(
            TooManyRequestsError("error.key", "error description", retry_after=60),
            ["unknown_1"],
            id="rate_limit",
        ),
        pytest.param(
            HomeConnectApiError("error.key", "error description"),
            ["unknown_1", "unknown_2"],
            id="api_error",
        ),
    ],
)
async def test_unknown_appliance_fetch_error_other_unknown_appliance(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    exception: HomeConnectError,
    expected_ha_ids: list[str],
) -> None:
    """Test that only a rate limit delays the fetch of other unknown appliances."""
    client.get_home_appliances = AsyncMock(return_value=ArrayOfHomeAppliances([]))
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    client.get_specific_appliance = AsyncMock(side_effect=exception)
    await client.add_events(
        [
            EventMessage("unknown_1", EventType.STATUS, ArrayOfEvents([])),
            EventMessage("unknown_2", EventType.STATUS, ArrayOfEvents([])),
        ]
    )
    await hass.async_block_till_done()

    assert client.get_specific_appliance.await_args_list == [
        call(ha_id) for ha_id in expected_ha_ids
    ]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "event_type", [EventType.STATUS, EventType.NOTIFY, EventType.EVENT]
)
async def test_unknown_appliance_connected_after_event(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    known_and_unknown_appliance: tuple[HomeAppliance, HomeAppliance],
    event_type: EventType,
) -> None:
    """Test that an event marks a new appliance as connected if the API doesn't."""
    _, unknown_appliance = known_and_unknown_appliance
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    unknown_appliance.connected = False
    await client.add_events(
        [EventMessage(unknown_appliance.ha_id, event_type, ArrayOfEvents([]))]
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.dishwasher_salt_nearly_empty")
    assert state
    assert state.state == STATE_OFF


async def test_unknown_appliance_fetch_auth_error(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    known_and_unknown_appliance: tuple[HomeAppliance, HomeAppliance],
) -> None:
    """Test that an auth error when fetching an unknown appliance starts reauth."""
    _, unknown_appliance = known_and_unknown_appliance
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    error = UnauthorizedError("error.key", "error description")
    client.get_specific_appliance = AsyncMock(side_effect=error)
    client.get_home_appliances = AsyncMock(side_effect=error)
    with patch(
        "homeassistant.components.home_connect.HomeConnectClient",
        return_value=client,
    ):
        await client.add_events(
            [EventMessage(unknown_appliance.ha_id, EventType.STATUS, ArrayOfEvents([]))]
        )
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.parametrize(
    "event_type",
    [
        EventType.STATUS,
        EventType.NOTIFY,
        EventType.EVENT,
        EventType.CONNECTED,
        EventType.DISCONNECTED,
        EventType.DEPAIRED,
    ],
)
async def test_first_event_from_unknown_appliance(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    known_and_unknown_appliance: tuple[HomeAppliance, HomeAppliance],
    caplog: pytest.LogCaptureFixture,
    event_type: EventType,
) -> None:
    """Test that the listener continues if an unknown appliance sends the first event."""
    known_appliance, unknown_appliance = known_and_unknown_appliance
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    event_key = EventKey.BSH_COMMON_STATUS_DOOR_STATE
    await client.add_events(
        [
            EventMessage(unknown_appliance.ha_id, event_type, ArrayOfEvents([])),
            EventMessage(
                known_appliance.ha_id,
                EventType.STATUS,
                ArrayOfEvents(
                    [
                        Event(
                            key=event_key,
                            raw_key=event_key.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=BSH_DOOR_STATE_OPEN,
                        )
                    ]
                ),
            ),
        ]
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.washer_door")
    assert state
    assert state.state == "open"
    assert "Unexpected error while listening for events" not in caplog.text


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
async def test_option_values_kept_when_options_fetch_fails(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test a failed option definitions fetch keeps live option values.

    A transient error must not be treated as an empty option set, otherwise
    cached values would be pruned and defaults would replace them on recovery.
    """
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
        side_effect=HomeConnectError("error.key", "error description")
    )
    program_event = EventMessage(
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
                    value=ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                ),
            ]
        ),
    )
    await client.add_events([program_event])
    await hass.async_block_till_done()

    assert hass.states.is_state(entity_id, "on")

    client.get_available_program = AsyncMock(
        return_value=ProgramDefinition(
            ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            options=[],
        )
    )
    await client.add_events([program_event])
    await hass.async_block_till_done()

    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_option_event_in_program_change_message_is_kept(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test option events are not pruned by the update they arrived with.

    All NOTIFY items are stored before the program options are refreshed, so
    pruning must not remove an option value received in the same message.
    """
    appliance_ha_id = appliance.ha_id
    entity_id = "switch.dishwasher_half_load"
    client.get_available_program = AsyncMock(
        side_effect=[
            ProgramDefinition(
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[
                    ProgramDefinitionOption(
                        OptionKey.DISHCARE_DISHWASHER_HALF_LOAD,
                        "Boolean",
                        constraints=ProgramDefinitionConstraints(default=False),
                    )
                ],
            ),
            ProgramDefinition(
                ProgramKey.DISHCARE_DISHWASHER_ECO_50,
                options=[],
            ),
        ]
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
                            key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM,
                            raw_key=EventKey.BSH_COMMON_ROOT_ACTIVE_PROGRAM.value,
                            timestamp=0,
                            level="",
                            handling="",
                            value=ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                        ),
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


@pytest.mark.parametrize("appliance", [ApplianceType.DISHWASHER], indirect=True)
async def test_stale_option_events_pruned_on_refresh(
    hass: HomeAssistant,
    client: MagicMock,
    config_entry: MockConfigEntry,
    integration_setup: Callable[[MagicMock], Awaitable[bool]],
    appliance: HomeAppliance,
) -> None:
    """Test stale option events are dropped when a refresh replaces the program.

    Events are merged on refresh, so without pruning an option removed while
    the appliance was unreachable would stay available with a stale value.
    """
    entity_id = "switch.dishwasher_half_load"
    client.get_available_program = AsyncMock(
        side_effect=[
            ProgramDefinition(
                ProgramKey.DISHCARE_DISHWASHER_AUTO_1,
                options=[
                    ProgramDefinitionOption(
                        OptionKey.DISHCARE_DISHWASHER_HALF_LOAD,
                        "Boolean",
                        constraints=ProgramDefinitionConstraints(default=False),
                    )
                ],
            ),
            ProgramDefinition(
                ProgramKey.DISHCARE_DISHWASHER_ECO_50,
                options=[],
            ),
        ]
    )
    assert await integration_setup(client)
    assert config_entry.state is ConfigEntryState.LOADED

    await client.add_events(
        [
            EventMessage(
                appliance.ha_id,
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

    client.get_all_programs = AsyncMock(
        return_value=ArrayOfPrograms(
            [
                EnumerateProgram(
                    ProgramKey.DISHCARE_DISHWASHER_ECO_50,
                    ProgramKey.DISHCARE_DISHWASHER_ECO_50.value,
                )
            ],
            Program(
                key=ProgramKey.DISHCARE_DISHWASHER_ECO_50,
            ),
            None,
        )
    )

    await async_setup_component(hass, HA_DOMAIN, {})
    await hass.services.async_call(
        HA_DOMAIN, SERVICE_UPDATE_ENTITY, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    await hass.async_block_till_done()

    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)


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
