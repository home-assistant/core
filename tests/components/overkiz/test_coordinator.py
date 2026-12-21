"""Tests for the Overkiz data update coordinator."""

from datetime import timedelta
import logging
from unittest.mock import MagicMock, Mock, patch

from aiohttp import ClientConnectorError, ServerDisconnectedError
from freezegun.api import FrozenDateTimeFactory
from pyoverkiz.enums import ExecutionState, OverkizState, Server
from pyoverkiz.exceptions import (
    BadCredentialsError,
    InvalidEventListenerIdError,
    MaintenanceError,
    ServiceUnavailableError,
    SomfyServiceError,
    TooManyConcurrentRequestsError,
    TooManyRequestsError,
)
from pyoverkiz.models import Event, Setup
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverService,
    CoverState,
)
from homeassistant.components.overkiz.const import (
    DOMAIN,
    RATE_LIMIT_RETRY_AFTER,
    UPDATE_INTERVAL,
    UPDATE_INTERVAL_ALL_ASSUMED_STATE,
    UPDATE_INTERVAL_EXECUTION,
    UPDATE_INTERVAL_SAUTER_SMART_CONTROL,
)
from homeassistant.components.overkiz.coordinator import AUTH_RETRY_WINDOW
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import OAuth2TokenRequestReauthError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import DEFAULT_SETUP_FIXTURE
from .conftest import FixtureDevice, MockOverkizClient, SetupOverkizIntegration
from .helpers import (
    async_deliver_events,
    device_created_event,
    device_removed_event,
    device_state_changed_event,
    device_updated_event,
    execution_registered_event,
    execution_state_changed_event,
    gateway_alive_event,
    gateway_down_event,
)
from .test_config_flow import TEST_EMAIL, TEST_GATEWAY_ID, TEST_PASSWORD

TEMPERATURE_SENSOR = FixtureDevice(
    "setup/cloud_nexity_rail_din_europe.json",
    "io://1234-5678-1698/15702199#2",
    "sensor.maple_residence_garden_radiator_bathroom_temperature_sensor_temperature",
)

POOL_PUMP = FixtureDevice(
    "setup/cloud_somfy_tahoma_v2_europe.json",
    "io://1234-1234-6233/16168460",
    "switch.music_room_pool_pump_on_off",
)

# A TaHoma v2 setup whose gateways list only holds the main box, while a
# swinging gate device is hosted by a secondary box absent from setup.gateways.
TAHOMA_V2_FIXTURE = "setup/cloud_somfy_tahoma_v2_europe.json"
MAIN_GATEWAY_ID = "1234-1234-6233"
SECONDARY_GATEWAY_ID = "1234-1234-8983"
MAIN_GATEWAY_CHILD_URL = "io://1234-1234-6233/12184029"
SECONDARY_GATEWAY_CHILD_URL = "io://1234-1234-8983/1959462"
SHUTTER = FixtureDevice(
    TAHOMA_V2_FIXTURE, MAIN_GATEWAY_CHILD_URL, "cover.office_garden_house_shutter"
)
GARAGE = FixtureDevice(
    TAHOMA_V2_FIXTURE,
    "io://1234-1234-6233/1166863",
    "cover.living_room_main_garage_door",
)
NEW_DEVICE_URLS = ("io://1234-1234-6233/9000001", "io://1234-1234-6233/9000002")
RTS_SHUTTER = FixtureDevice(
    "setup/cloud_somfy_connexoon_rts_asia.json",
    "rts://1234-1234-6362/16730022",
    "cover.palm_court_patio_shutter",
)


@pytest.mark.parametrize(
    ("exception", "level"),
    [
        pytest.param(
            TooManyConcurrentRequestsError("Too many concurrent requests"),
            logging.ERROR,
            id="too_many_concurrent_requests",
        ),
        pytest.param(
            MaintenanceError("Server is down for maintenance"),
            logging.INFO,
            id="maintenance",
        ),
        pytest.param(
            ServiceUnavailableError("Server is unavailable"),
            logging.INFO,
            id="service_unavailable",
        ),
        pytest.param(
            SomfyServiceError("Somfy token refresh failed"),
            logging.ERROR,
            id="somfy_service_error",
        ),
        pytest.param(
            InvalidEventListenerIdError("Invalid event listener id"),
            logging.ERROR,
            id="invalid_event_listener_id",
        ),
        pytest.param(TimeoutError("Timed out"), logging.ERROR, id="timeout"),
        pytest.param(
            ClientConnectorError(Mock(), Mock()),
            logging.INFO,
            id="client_connector_error",
        ),
    ],
)
async def test_transient_error_is_retried(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
    level: int,
) -> None:
    """Transient errors are handled cleanly: entities go unavailable, then recover."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)

    initial_state = hass.states.get(TEMPERATURE_SENSOR.entity_id)
    assert initial_state.state != STATE_UNAVAILABLE

    # A transient error during a refresh makes the entities unavailable.
    mock_client.fetch_events.side_effect = exception
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == STATE_UNAVAILABLE
    assert [
        record.levelno
        for record in caplog.records
        if record.name == "homeassistant.components.overkiz"
        and record.levelno > logging.DEBUG
    ] == [level]

    # Once the server recovers, the next refresh restores the entities.
    mock_client.fetch_events.side_effect = None
    mock_client.fetch_events.return_value = []
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == initial_state.state


async def test_rejected_credentials_are_retried_before_reauth(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Rejected credentials are retried every minute, then the entities recover."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    initial_state = hass.states.get(TEMPERATURE_SENSOR.entity_id)
    mock_client.login.reset_mock()

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.login.side_effect = BadCredentialsError("Bad credentials")
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == STATE_UNAVAILABLE
    assert mock_client.login.await_count == 1
    assert not hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )

    mock_client.fetch_events.side_effect = None
    mock_client.fetch_events.return_value = []
    mock_client.login.side_effect = None
    freezer.tick(RATE_LIMIT_RETRY_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == initial_state.state
    assert not hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )


async def test_rejected_credentials_at_setup_start_reauth_immediately(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
) -> None:
    """Credentials rejected during setup are not retried."""
    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")

    entry = await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )


@pytest.mark.parametrize(
    "login_error",
    [
        TooManyRequestsError("Too many requests"),
        MaintenanceError("Maintenance"),
        ServiceUnavailableError("Service unavailable"),
        SomfyServiceError("Somfy service error"),
    ],
)
async def test_failed_relogin_keeps_the_retry_delay(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    login_error: Exception,
) -> None:
    """A relogin failing on the cloud side does not bring back the normal rate."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.login.side_effect = login_error
    mock_client.fetch_events.reset_mock()
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_client.fetch_events.await_count == 1

    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_client.fetch_events.await_count == 1

    freezer.tick(RATE_LIMIT_RETRY_AFTER - UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_client.fetch_events.await_count == 2


async def test_successful_relogin_refreshes_devices_and_executions(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """After a relogin, missed events don't leave executions pending forever."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.OPENING

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.get_devices.reset_mock()
    freezer.tick(UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # The relogin worked: the devices are fetched again and the execution whose
    # end was missed is dropped, so polling is back to the default interval.
    assert mock_client.get_devices.await_count == 1
    assert hass.states.get(SHUTTER.entity_id).state != CoverState.OPENING

    mock_client.fetch_events.side_effect = None
    mock_client.fetch_events.return_value = []
    mock_client.fetch_events.reset_mock()
    freezer.tick(UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_client.fetch_events.await_count == 0

    freezer.tick(UPDATE_INTERVAL - UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_client.fetch_events.await_count == 1


async def test_failed_device_refresh_after_relogin_is_retried(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The devices are fetched again before resuming events after a relogin."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.get_devices.side_effect = ServiceUnavailableError("Unavailable")
    mock_client.get_devices.reset_mock()
    freezer.tick(UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_client.get_devices.await_count == 1

    mock_client.fetch_events.side_effect = None
    mock_client.fetch_events.return_value = []
    mock_client.get_devices.side_effect = mock_client._async_get_devices
    freezer.tick(RATE_LIMIT_RETRY_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.get_devices.await_count == 2
    assert hass.states.get(SHUTTER.entity_id).state != CoverState.OPENING


async def test_device_removed_during_auth_outage(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A device removed while the login was rejected is removed on relogin."""
    entry = await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    device_id = entity_registry.async_get(TEMPERATURE_SENSOR.entity_id).device_id
    base_device_url = TEMPERATURE_SENSOR.device_url.split("#", maxsplit=1)[0]
    remaining = [
        device
        for device in mock_client.setup.devices
        if device.device_url.split("#", maxsplit=1)[0] != base_device_url
    ]

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.get_devices.side_effect = None
    mock_client.get_devices.return_value = remaining
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert device_registry.async_get(device_id) is None
    assert entity_registry.async_get(TEMPERATURE_SENSOR.entity_id) is None
    # Its data stays until the reload, for entities not removed yet.
    assert TEMPERATURE_SENSOR.device_url in entry.runtime_data.coordinator.data
    mock_reload.assert_called_once()


async def test_subdevice_removed_during_auth_outage_reloads(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A missing subdevice loses its entities, the shared physical device stays."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    device_id = entity_registry.async_get(TEMPERATURE_SENSOR.entity_id).device_id
    base_device_url = TEMPERATURE_SENSOR.device_url.split("#", maxsplit=1)[0]
    siblings = [
        device
        for device in mock_client.setup.devices
        if device.device_url.split("#", maxsplit=1)[0] == base_device_url
        and device.device_url != TEMPERATURE_SENSOR.device_url
    ]
    assert siblings
    remaining = [
        device
        for device in mock_client.setup.devices
        if device.device_url != TEMPERATURE_SENSOR.device_url
    ]

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.get_devices.side_effect = None
    mock_client.get_devices.return_value = remaining
    with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
        freezer.tick(UPDATE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert device_registry.async_get(device_id) is not None
    assert entity_registry.async_get(TEMPERATURE_SENSOR.entity_id) is None
    assert hass.states.get(TEMPERATURE_SENSOR.entity_id) is None
    sibling_entities = [
        entity
        for entity in er.async_entries_for_device(entity_registry, device_id)
        if entity.unique_id.startswith(tuple(device.device_url for device in siblings))
    ]
    assert sibling_entities
    mock_reload.assert_called_once()


@pytest.mark.parametrize(
    ("error", "reauth"),
    [
        (BadCredentialsError("Bad credentials"), False),
        (TooManyRequestsError("Too many requests"), False),
        (TimeoutError, False),
        (OAuth2TokenRequestReauthError(request_info=MagicMock(), domain=DOMAIN), True),
    ],
)
async def test_pending_device_refresh_errors(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    error: Exception,
    reauth: bool,
) -> None:
    """A pending device refresh that fails again retries or starts reauth."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.get_devices.side_effect = ServiceUnavailableError("Unavailable")
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_client.get_devices.side_effect = error
    mock_client.get_devices.reset_mock()
    freezer.tick(RATE_LIMIT_RETRY_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.get_devices.await_count >= 1
    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == STATE_UNAVAILABLE
    assert (
        bool(
            hass.config_entries.flow.async_progress_by_handler(
                DOMAIN, match_context={"source": SOURCE_REAUTH}
            )
        )
        is reauth
    )


async def test_execution_started_during_resync_is_kept(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Only the executions from before the relogin are dropped."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )

    async def open_garage_while_fetching(refresh: bool = False) -> list:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: GARAGE.entity_id},
            blocking=True,
        )
        return mock_client.setup.devices

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.get_devices.side_effect = open_garage_while_fetching
    freezer.tick(UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHUTTER.entity_id).state != CoverState.OPENING
    assert hass.states.get(GARAGE.entity_id).state == CoverState.OPENING


async def test_command_added_to_known_execution_during_resync_is_kept(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command the action queue adds to an older execution is kept."""
    entry = await setup_overkiz_integration(fixture=SHUTTER.fixture)
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )
    (exec_id,) = entry.runtime_data.coordinator.executions

    async def open_garage_in_same_execution(refresh: bool = False) -> list:
        mock_client.execute_action_group.side_effect = None
        mock_client.execute_action_group.return_value = exec_id
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: GARAGE.entity_id},
            blocking=True,
        )
        return mock_client.setup.devices

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.get_devices.side_effect = open_garage_in_same_execution
    freezer.tick(UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(SHUTTER.entity_id).state != CoverState.OPENING
    assert hass.states.get(GARAGE.entity_id).state == CoverState.OPENING


async def test_relogin_reauth_error_starts_reauth(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A permanent token failure during the relogin starts reauth at once."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.login.side_effect = OAuth2TokenRequestReauthError(
        request_info=MagicMock(), domain=DOMAIN
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )


async def test_rejected_credentials_retry_independently_of_slow_polling(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A hub polled hourly still retries rejected credentials every minute."""
    await setup_overkiz_integration(fixture=RTS_SHUTTER.fixture)

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.login.side_effect = BadCredentialsError("Bad credentials")
    freezer.tick(UPDATE_INTERVAL_ALL_ASSUMED_STATE)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_client.login.side_effect = None
    mock_client.fetch_events.side_effect = None
    mock_client.fetch_events.return_value = []
    mock_client.fetch_events.reset_mock()
    freezer.tick(RATE_LIMIT_RETRY_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 1


async def test_persistently_rejected_credentials_start_reauth(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Reauth only starts once the credentials were rejected for the whole window."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)

    mock_client.fetch_events.side_effect = BadCredentialsError("Bad credentials")
    mock_client.login.side_effect = BadCredentialsError("Bad credentials")
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for _ in range(int(AUTH_RETRY_WINDOW / RATE_LIMIT_RETRY_AFTER) - 1):
        freezer.tick(RATE_LIMIT_RETRY_AFTER)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )

    freezer.tick(RATE_LIMIT_RETRY_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )


async def test_rate_limit_delays_next_refresh(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A rate limited refresh waits RATE_LIMIT_RETRY_AFTER before polling again."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    initial_state = hass.states.get(TEMPERATURE_SENSOR.entity_id)

    mock_client.fetch_events.side_effect = TooManyRequestsError("Too many requests")
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == STATE_UNAVAILABLE

    mock_client.fetch_events.side_effect = None
    mock_client.fetch_events.return_value = []
    mock_client.fetch_events.reset_mock()

    # Polling at the normal interval would keep the quota exhausted.
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 0

    freezer.tick(RATE_LIMIT_RETRY_AFTER - UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 1
    assert hass.states.get(TEMPERATURE_SENSOR.entity_id).state == initial_state.state


async def test_rate_limit_never_polls_faster_than_configured(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Backing off must not speed a hub up."""
    await setup_overkiz_integration(fixture=RTS_SHUTTER.fixture)

    mock_client.fetch_events.side_effect = TooManyRequestsError("Too many requests")
    freezer.tick(UPDATE_INTERVAL_ALL_ASSUMED_STATE)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_client.fetch_events.side_effect = None
    mock_client.fetch_events.return_value = []
    mock_client.fetch_events.reset_mock()

    freezer.tick(RATE_LIMIT_RETRY_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 0

    freezer.tick(UPDATE_INTERVAL_ALL_ASSUMED_STATE - RATE_LIMIT_RETRY_AFTER)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 1


async def test_commands_share_the_execution_poll(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Commands don't fetch events themselves; one poll runs while they execute."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    mock_client.fetch_events.reset_mock()

    for cover in (SHUTTER, GARAGE):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: cover.entity_id},
            blocking=True,
        )

    assert mock_client.fetch_events.await_count == 0
    # The in-progress state comes from the local executions, not from a fetch.
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.OPENING
    assert hass.states.get(GARAGE.entity_id).state == CoverState.OPENING

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                exec_id, ExecutionState.COMPLETED, ExecutionState.IN_PROGRESS
            )
            for exec_id in ("exec-1", "exec-2")
        ],
        update_interval=UPDATE_INTERVAL_EXECUTION,
    )

    assert mock_client.fetch_events.await_count == 1

    # Without pending executions, polling falls back to the default interval.
    freezer.tick(UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 1

    freezer.tick(UPDATE_INTERVAL - UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 2


@pytest.mark.parametrize(
    "final_state",
    [ExecutionState.COMPLETED, ExecutionState.FAILED],
    ids=["completed", "failed"],
)
async def test_execution_polls_fast_until_it_finishes(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    final_state: ExecutionState,
) -> None:
    """Events are fetched every execution interval until the execution finishes."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    mock_client.fetch_events.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: SHUTTER.entity_id},
        blocking=True,
    )

    assert mock_client.fetch_events.await_count == 0
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.OPENING

    # The registered event for our own execution must not drop its commands.
    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [execution_registered_event("exec-1", SHUTTER.device_url, "open")],
        update_interval=UPDATE_INTERVAL_EXECUTION,
    )

    assert mock_client.fetch_events.await_count == 1
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.OPENING

    await async_deliver_events(
        hass, freezer, mock_client, update_interval=UPDATE_INTERVAL_EXECUTION
    )

    assert mock_client.fetch_events.await_count == 2
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.OPENING

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                "exec-1", final_state, ExecutionState.IN_PROGRESS
            )
        ],
        update_interval=UPDATE_INTERVAL_EXECUTION,
    )

    assert mock_client.fetch_events.await_count == 3
    assert hass.states.get(SHUTTER.entity_id).state == CoverState.CLOSED

    await async_deliver_events(
        hass, freezer, mock_client, update_interval=UPDATE_INTERVAL_EXECUTION
    )

    assert mock_client.fetch_events.await_count == 3

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        update_interval=UPDATE_INTERVAL - UPDATE_INTERVAL_EXECUTION,
    )

    assert mock_client.fetch_events.await_count == 4


async def test_command_during_execution_poll_keeps_its_schedule(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A command sent while the execution poll is scheduled doesn't postpone it."""
    # Refreshes are scheduled up to a second off, so the default 2 second
    # interval is too short to tell a postponed poll apart.
    execution_interval = timedelta(seconds=10)
    with patch(
        "homeassistant.components.overkiz.coordinator.UPDATE_INTERVAL_EXECUTION",
        execution_interval,
    ):
        await setup_overkiz_integration(fixture=SHUTTER.fixture)
        mock_client.fetch_events.reset_mock()

        for cover in (SHUTTER, GARAGE):
            await hass.services.async_call(
                COVER_DOMAIN,
                CoverService.OPEN,
                {TargetKey.ENTITY_ID: cover.entity_id},
                blocking=True,
            )
            await async_deliver_events(
                hass, freezer, mock_client, update_interval=execution_interval / 2
            )

    assert mock_client.fetch_events.await_count == 1


async def test_external_execution_polls_fast_until_it_finishes(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """An execution started outside Home Assistant also speeds up polling."""
    await setup_overkiz_integration(fixture=SHUTTER.fixture)
    mock_client.fetch_events.reset_mock()

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_registered_event(
                "app-exec",
                SHUTTER.device_url,
                "open",
                label="Shutter - TaHoma PC",
                source="mobile:pc",
            )
        ],
    )

    assert mock_client.fetch_events.await_count == 1

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            execution_state_changed_event(
                "app-exec", ExecutionState.COMPLETED, ExecutionState.IN_PROGRESS
            )
        ],
        update_interval=UPDATE_INTERVAL_EXECUTION,
    )

    assert mock_client.fetch_events.await_count == 2

    await async_deliver_events(
        hass, freezer, mock_client, update_interval=UPDATE_INTERVAL_EXECUTION
    )

    assert mock_client.fetch_events.await_count == 2

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        update_interval=UPDATE_INTERVAL - UPDATE_INTERVAL_EXECUTION,
    )

    assert mock_client.fetch_events.await_count == 3


async def test_stateless_hub_skips_the_execution_poll(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """RTS devices report no state, so commands don't speed up polling."""
    await setup_overkiz_integration(fixture=RTS_SHUTTER.fixture)
    mock_client.fetch_events.reset_mock()

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: RTS_SHUTTER.entity_id},
        blocking=True,
    )
    assert mock_client.execute_action_group.await_count == 1

    freezer.tick(UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 0

    freezer.tick(UPDATE_INTERVAL_ALL_ASSUMED_STATE - UPDATE_INTERVAL_EXECUTION)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 1


async def test_device_removed_deletes_device(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A DEVICE_REMOVED event deletes a device owned only by this config entry."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    device_id = entity_registry.async_get(TEMPERATURE_SENSOR.entity_id).device_id

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [device_removed_event(TEMPERATURE_SENSOR.device_url)],
    )

    assert device_registry.async_get(device_id) is None


async def test_device_removed_keeps_device_owned_by_other_entry(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A DEVICE_REMOVED event does not delete a device owned by another entry."""
    await setup_overkiz_integration(fixture=TEMPERATURE_SENSOR.fixture)
    device_id = entity_registry.async_get(TEMPERATURE_SENSOR.entity_id).device_id

    # Move the device to another config entry; removing the Overkiz entry must then
    # leave it in place instead of deleting a device it no longer owns.
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    device_registry.async_update_device(
        device_id, new_config_entry_id=other_entry.entry_id
    )

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [device_removed_event(TEMPERATURE_SENSOR.device_url)],
    )

    device = device_registry.async_get(device_id)
    assert device is not None
    assert device.config_entry_id == other_entry.entry_id


@pytest.mark.parametrize(
    ("events", "expected_reloads"),
    [
        pytest.param(
            [
                device_created_event(SHUTTER.device_url),
                device_created_event(GARAGE.device_url),
            ],
            0,
            id="known_devices_reannounced_after_gateway_reboot",
        ),
        pytest.param(
            [device_created_event(device_url) for device_url in NEW_DEVICE_URLS],
            1,
            id="new_devices",
        ),
        pytest.param(
            [
                device_updated_event(SHUTTER.device_url),
                device_updated_event(GARAGE.device_url),
            ],
            1,
            id="updated_devices",
        ),
    ],
)
async def test_device_events_reload_once_per_batch(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    events: list[Event],
    expected_reloads: int,
) -> None:
    """Only new or updated devices reload the entry, once per event batch."""
    entry = await setup_overkiz_integration(fixture=TAHOMA_V2_FIXTURE)
    mock_client.reset_mock()

    with patch(
        "homeassistant.components.overkiz.create_cloud_client",
        return_value=mock_client,
    ):
        await async_deliver_events(hass, freezer, mock_client, events)

    assert mock_client.get_setup.await_count == expected_reloads
    assert entry.state is ConfigEntryState.LOADED


async def test_device_paired_during_disconnect(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device first seen during reconnect gains entities on its creation event."""
    mock_config_entry.add_to_hass(hass)
    mock_client.set_setup_fixture(TAHOMA_V2_FIXTURE)
    devices = mock_client.setup.devices
    garage = next(
        device for device in devices if device.device_url == GARAGE.device_url
    )
    devices.remove(garage)

    with patch(
        "homeassistant.components.overkiz.create_cloud_client",
        return_value=mock_client,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        devices.append(garage)
        with patch.object(
            mock_client, "fetch_events", side_effect=ServerDisconnectedError
        ):
            await async_deliver_events(hass, freezer, mock_client)
        mock_client.get_devices.assert_awaited_once_with(refresh=True)
        assert hass.states.get(GARAGE.entity_id) is None

        await async_deliver_events(
            hass, freezer, mock_client, [device_created_event(GARAGE.device_url)]
        )

    assert hass.states.get(GARAGE.entity_id) is not None


async def test_child_devices_link_to_their_gateway(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Every child device links to its gateway, even one absent from setup.gateways.

    The secondary box that hosts the swinging gate is not returned in
    setup.gateways, but the via_device link of its child must still resolve.
    A DEVICE_UPDATED event reloads the entry, which must keep the link intact.
    """
    mock_config_entry.add_to_hass(hass)
    mock_client.set_setup_fixture(TAHOMA_V2_FIXTURE)

    with patch(
        "homeassistant.components.overkiz.create_cloud_client",
        return_value=mock_client,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        main_gateway = device_registry.async_get_device_by_identifier(
            (DOMAIN, MAIN_GATEWAY_ID), mock_config_entry.entry_id
        )
        secondary_gateway = device_registry.async_get_device_by_identifier(
            (DOMAIN, SECONDARY_GATEWAY_ID), mock_config_entry.entry_id
        )
        assert main_gateway is not None
        assert secondary_gateway is not None

        main_child = device_registry.async_get_device_by_identifier(
            (DOMAIN, MAIN_GATEWAY_CHILD_URL), mock_config_entry.entry_id
        )
        secondary_child = device_registry.async_get_device_by_identifier(
            (DOMAIN, SECONDARY_GATEWAY_CHILD_URL), mock_config_entry.entry_id
        )
        assert main_child is not None
        assert secondary_child is not None
        assert main_child.via_device_id == main_gateway.id
        assert secondary_child.via_device_id == secondary_gateway.id

        # A DEVICE_UPDATED event reloads the entry; the links must survive.
        await async_deliver_events(
            hass,
            freezer,
            mock_client,
            [device_updated_event(SECONDARY_GATEWAY_CHILD_URL)],
        )

    assert mock_config_entry.state is ConfigEntryState.LOADED

    secondary_gateway = device_registry.async_get_device_by_identifier(
        (DOMAIN, SECONDARY_GATEWAY_ID), mock_config_entry.entry_id
    )
    secondary_child = device_registry.async_get_device_by_identifier(
        (DOMAIN, SECONDARY_GATEWAY_CHILD_URL), mock_config_entry.entry_id
    )
    assert secondary_gateway is not None
    assert secondary_child is not None
    assert secondary_child.via_device_id == secondary_gateway.id


async def test_gateway_down_marks_its_entities_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: MockOverkizClient,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """An unreachable gateway takes its devices' entities down with it.

    The server keeps answering for those devices out of its cache, so nothing
    in the device payload changes and only the gateway event reveals it.
    """
    await setup_overkiz_integration(fixture=POOL_PUMP.fixture)

    assert hass.states.get(POOL_PUMP.entity_id).state != STATE_UNAVAILABLE

    await async_deliver_events(
        hass, freezer, mock_client, [gateway_down_event(MAIN_GATEWAY_ID)]
    )

    assert hass.states.get(POOL_PUMP.entity_id).state == STATE_UNAVAILABLE

    await async_deliver_events(
        hass, freezer, mock_client, [gateway_alive_event(MAIN_GATEWAY_ID)]
    )

    assert hass.states.get(POOL_PUMP.entity_id).state != STATE_UNAVAILABLE


async def test_state_from_device_clears_its_gateway(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: MockOverkizClient,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Traffic from a device proves the gateway that carried it is back.

    GATEWAY_ALIVE is otherwise the only way out, so a missed one would strand
    every entity on that gateway until the config entry reloads.
    """
    await setup_overkiz_integration(fixture=POOL_PUMP.fixture)

    await async_deliver_events(
        hass, freezer, mock_client, [gateway_down_event(MAIN_GATEWAY_ID)]
    )

    assert hass.states.get(POOL_PUMP.entity_id).state == STATE_UNAVAILABLE

    await async_deliver_events(
        hass,
        freezer,
        mock_client,
        [
            device_state_changed_event(
                POOL_PUMP.device_url,
                [{"name": OverkizState.CORE_ON_OFF.value, "type": 3, "value": "on"}],
            )
        ],
    )

    assert hass.states.get(POOL_PUMP.entity_id).state != STATE_UNAVAILABLE


async def test_gateway_already_down_at_setup_marks_its_entities_unavailable(
    hass: HomeAssistant,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """A gateway down before setup has no event left to announce it."""

    def mark_gateways_down(setup: Setup) -> None:
        for gateway in setup.gateways:
            gateway.alive = False

    await setup_overkiz_integration(
        fixture=POOL_PUMP.fixture, mutate=mark_gateways_down
    )

    assert hass.states.get(POOL_PUMP.entity_id).state == STATE_UNAVAILABLE


async def test_gateway_down_leaves_other_gateways_alone(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: MockOverkizClient,
    setup_overkiz_integration: SetupOverkizIntegration,
) -> None:
    """Only the devices hosted by the downed gateway go unavailable."""
    await setup_overkiz_integration(fixture=POOL_PUMP.fixture)

    await async_deliver_events(
        hass, freezer, mock_client, [gateway_down_event("0000-0000-0000")]
    )

    assert hass.states.get(POOL_PUMP.entity_id).state != STATE_UNAVAILABLE


async def test_sauter_smart_control_polls_before_session_expires(
    hass: HomeAssistant,
    mock_client: MockOverkizClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Sauter Smart Control is polled before its listening session expires."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TEST_GATEWAY_ID,
        data={
            "username": TEST_EMAIL,
            "password": TEST_PASSWORD,
            "hub": Server.SAUTER_SMART_CONTROL,
        },
    )
    entry.add_to_hass(hass)
    mock_client.set_setup_fixture(DEFAULT_SETUP_FIXTURE)

    with patch(
        "homeassistant.components.overkiz.create_cloud_client",
        return_value=mock_client,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    mock_client.fetch_events.reset_mock()
    freezer.tick(UPDATE_INTERVAL_SAUTER_SMART_CONTROL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_client.fetch_events.await_count == 1
