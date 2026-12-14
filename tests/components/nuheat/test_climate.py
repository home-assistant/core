"""NuHeat climate controls through Home Assistant."""

from asyncio import Event, Semaphore, create_task, gather, timeout
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

from chemelex_nuheat import (
    NuHeatApiError,
    NuHeatAuthError,
    NuHeatDataError,
    NuHeatHoldTimeError,
    NuHeatPermissionError,
    NuHeatRateLimitError,
    ScheduleMode,
    Thermostat,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DATA_COMPONENT,
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.nuheat.const import DOMAIN
from homeassistant.components.nuheat.coordinator import SCAN_INTERVAL
from homeassistant.const import (
    ATTR_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from .helpers import advance, permanent, scheduled, thermostat, thermostat_sample

pytestmark = [
    pytest.mark.freeze_time("2026-07-07T00:00:00Z"),
    pytest.mark.usefixtures("mock_credentials"),
]

ENTITY_ID = "climate.bathroom_bathroom"


@pytest.mark.usefixtures("setup_integration")
async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot the platform and its serial-based device identity."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "ABC123"), config_entry_id=mock_config_entry.entry_id
        )
        == snapshot
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("units", "minimum", "maximum", "requested", "native"),
    [
        (METRIC_SYSTEM, 5, 40, 40, 40),
        (METRIC_SYSTEM, 5, 40, 5, 5),
        (US_CUSTOMARY_SYSTEM, 41, 104, 104, 40),
        (US_CUSTOMARY_SYSTEM, 41, 104, 41, 5),
        (US_CUSTOMARY_SYSTEM, 41, 104, 70, 21.111111),
    ],
    indirect=["units"],
    ids=[
        "celsius-max",
        "celsius-min",
        "fahrenheit-max",
        "fahrenheit-min",
        "fahrenheit-conversion",
    ],
)
async def test_units(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    minimum: float,
    maximum: float,
    requested: float,
    native: float,
) -> None:
    """Core converts native Celsius limits and service temperatures once."""
    mock_nuheat_client.set_schedule_mode.return_value = permanent(
        target=round(native * 100)
    )
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP] == minimum
    assert state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP] == maximum
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ATTR_TEMPERATURE: requested,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123",
        ScheduleMode.PERMANENT_HOLD,
        temperature=pytest.approx(native),
        hold_until=None,
    )
    assert hass.states.get(ENTITY_ID).attributes[ATTR_TEMPERATURE] == pytest.approx(
        requested, abs=0.5
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize("temperature", [4.5, 40.5])
async def test_temperature_outside_limits(
    hass: HomeAssistant, mock_nuheat_client: AsyncMock, temperature: float
) -> None:
    """Core rejects targets outside the documented range."""
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: temperature},
            blocking=True,
        )
    assert raised.value.translation_key == "temp_out_of_range"
    mock_nuheat_client.set_schedule_mode.assert_not_awaited()


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("mock_nuheat_client", "mode", "preset", "action", "target"),
    [
        (
            thermostat_sample("scheduled"),
            HVACMode.AUTO,
            "Run Schedule",
            HVACAction.HEATING,
            23,
        ),
        (
            thermostat_sample("temporary_hold"),
            HVACMode.HEAT,
            "Temporary Hold",
            HVACAction.HEATING,
            23,
        ),
        (
            thermostat_sample("permanent_hold"),
            HVACMode.HEAT,
            "Permanent Hold",
            HVACAction.HEATING,
            23,
        ),
        (thermostat_sample("manual"), HVACMode.HEAT, None, HVACAction.HEATING, 23),
        (permanent(operating=None), HVACMode.HEAT, None, HVACAction.HEATING, 23),
        (thermostat_sample("standby"), HVACMode.OFF, None, HVACAction.OFF, None),
    ],
    indirect=["mock_nuheat_client"],
    ids=["scheduled", "timed", "permanent", "manual", "ambiguous", "standby"],
)
async def test_state_mapping(
    hass: HomeAssistant,
    mode: HVACMode,
    preset: str | None,
    action: HVACAction,
    target: float | None,
) -> None:
    """Readback distinguishes Standby, physical Manual and both holds."""
    state = hass.states.get(ENTITY_ID)
    assert state.state == mode
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == preset
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == action
    assert state.attributes[ATTR_TEMPERATURE] == target


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "mock_nuheat_client",
    [
        pytest.param(thermostat_sample("scheduled"), id="scheduled"),
        pytest.param(thermostat_sample("temporary_hold"), id="timed"),
        pytest.param(thermostat_sample("permanent_hold"), id="permanent"),
        pytest.param(thermostat_sample("manual"), id="manual"),
        pytest.param(permanent(operating=None), id="ambiguous"),
        pytest.param(thermostat_sample("standby"), id="standby"),
    ],
    indirect=True,
)
async def test_auto_temperature(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
) -> None:
    """Explicit Auto plus temperature always requests a temporary hold."""
    mock_nuheat_client.set_schedule_mode.return_value = thermostat(
        raw_target_temperature=2400
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ATTR_TEMPERATURE: 24,
            ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO,
        },
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123",
        ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE,
        temperature=24,
        hold_until=None,
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("preset", "mode", "reply"),
    [
        ("Permanent Hold", ScheduleMode.PERMANENT_HOLD, permanent(target=2400)),
        (
            "Temporary Hold",
            ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE,
            thermostat(raw_target_temperature=2400),
        ),
    ],
    ids=["permanent", "temporary"],
)
async def test_consecutive_controls(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    preset: str,
    mode: ScheduleMode,
    reply: Thermostat,
) -> None:
    """Dependent controls use the SDK reply immediately, without a poll."""
    mock_nuheat_client.set_schedule_mode.side_effect = [reply, reply]
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ClimateServiceArgument.PRESET_MODE: preset},
        blocking=True,
    )
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == preset
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 25},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_with(
        "ABC123", mode, temperature=25, hold_until=reply.hold_until
    )
    mock_nuheat_client.list_thermostats.assert_awaited_once()


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("service", "data"),
    [
        pytest.param(SERVICE_TURN_OFF, {}, id="turn-off"),
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            id="off-mode",
        ),
        pytest.param(
            ClimateService.SET_TEMPERATURE,
            {ATTR_TEMPERATURE: 24, ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
            id="temperature-with-off",
        ),
    ],
)
async def test_standby(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    service: str,
    data: dict[str, str | float],
) -> None:
    """Every Off service route publishes Standby."""
    mock_nuheat_client.set_standby.return_value = permanent(target=500, operating=2)
    await hass.services.async_call(
        CLIMATE_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID, **data}, blocking=True
    )
    assert hass.states.get(ENTITY_ID).state == HVACMode.OFF
    assert hass.states.get(ENTITY_ID).attributes[ATTR_TEMPERATURE] is None
    mock_nuheat_client.set_standby.assert_awaited_once_with("ABC123")


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("error", "translation_key", "starts_reauth"),
    [
        pytest.param(NuHeatApiError("failed"), "request_failed", False, id="api"),
        pytest.param(NuHeatDataError("rejected"), "request_failed", False, id="data"),
        pytest.param(
            NuHeatAuthError("expired"), "authorization_expired", True, id="auth"
        ),
        pytest.param(
            NuHeatPermissionError("denied", status=403),
            "permission_denied",
            False,
            id="permission",
        ),
        pytest.param(NuHeatRateLimitError(60), "rate_limited", False, id="rate-limit"),
    ],
)
async def test_failed_write_allows_next_command(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    error: Exception,
    translation_key: str,
    starts_reauth: bool,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A failed write preserves real state and cannot latch dependent controls."""
    before = hass.states.get(ENTITY_ID)
    mock_nuheat_client.set_schedule_mode.side_effect = error
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: "Permanent Hold",
            },
            blocking=True,
        )
    assert raised.value.translation_key == translation_key
    await advance(hass, freezer, 3)
    assert (
        bool(hass.config_entries.flow.async_progress_by_handler(DOMAIN))
        is starts_reauth
    )
    mock_nuheat_client.list_thermostats.assert_awaited_once()
    assert hass.states.get(ENTITY_ID) == before
    mock_nuheat_client.set_schedule_mode.side_effect = None
    mock_nuheat_client.set_schedule_mode.return_value = permanent()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: "Permanent Hold",
        },
        blocking=True,
    )
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == "Permanent Hold"
    )


@pytest.mark.usefixtures("setup_integration")
async def test_expired_hold_reply(
    hass: HomeAssistant, mock_nuheat_client: AsyncMock
) -> None:
    """A hold expiring during the SDK readback leaves schedule controls usable."""
    mock_nuheat_client.set_schedule_mode.return_value = scheduled()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 24},
        blocking=True,
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 25},
        blocking=True,
    )
    assert mock_nuheat_client.set_schedule_mode.await_count == 2
    assert hass.states.get(ENTITY_ID).state == HVACMode.AUTO


@pytest.mark.usefixtures("setup_integration")
async def test_initial_entities_and_availability(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Polling preserves missing identities and discovers new devices."""
    original_id = entity_registry.async_get_entity_id(CLIMATE_DOMAIN, DOMAIN, "ABC123")
    mock_nuheat_client.list_thermostats.return_value = [thermostat("NEW456")]
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    assert hass.states.get(original_id).state == STATE_UNAVAILABLE
    assert (
        entity_registry.async_get_entity_id(CLIMATE_DOMAIN, DOMAIN, "NEW456")
        is not None
    )
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    assert (
        entity_registry.async_get_entity_id(CLIMATE_DOMAIN, DOMAIN, "NEW456")
        is not None
    )
    assert (
        entity_registry.async_get_entity_id(CLIMATE_DOMAIN, DOMAIN, "ABC123")
        == original_id
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("write_applied", "unload", "translation_key", "polls"),
    [
        pytest.param(True, True, "write_unconfirmed", 1, id="unload-cancels-refresh"),
        pytest.param(
            True, False, "write_unconfirmed", 2, id="accepted-write-refreshes"
        ),
        pytest.param(False, False, "request_failed", 1, id="rejected-write-no-refresh"),
    ],
)
async def test_refresh_after_failed_command(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    write_applied: bool,
    unload: bool,
    translation_key: str,
    polls: int,
) -> None:
    """Only an accepted write schedules a refresh, and unload cancels it."""
    error = NuHeatApiError("failed")
    error.write_applied = write_applied
    mock_nuheat_client.set_schedule_mode.side_effect = error
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert raised.value.translation_key == translation_key
    mock_nuheat_client.list_thermostats.assert_awaited_once()
    if unload:
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await advance(hass, freezer, 3)
    assert mock_nuheat_client.list_thermostats.await_count == polls


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "mock_nuheat_client",
    [pytest.param(permanent(operating=None), id="ambiguous-hold")],
    indirect=True,
)
async def test_ambiguous_readback(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
) -> None:
    """Missing optional details require an explicit mode for temperature changes."""
    with pytest.raises(ServiceValidationError) as error:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 24},
            blocking=True,
        )
    assert error.value.translation_key == "unsupported_state"
    mock_nuheat_client.set_schedule_mode.assert_not_awaited()


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("mock_nuheat_client", "mode", "reply", "preset"),
    [
        (
            scheduled(),
            ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE,
            thermostat(
                raw_target_temperature=2400,
                hold_until=None,
            ),
            "Temporary Hold",
        ),
        (
            permanent(),
            ScheduleMode.PERMANENT_HOLD,
            permanent(target=2400),
            "Permanent Hold",
        ),
        (
            thermostat(),
            ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE,
            thermostat(raw_target_temperature=2400),
            "Temporary Hold",
        ),
        (
            permanent(operating=2),
            ScheduleMode.MANUAL,
            permanent(target=2400, operating=2),
            None,
        ),
    ],
    indirect=["mock_nuheat_client"],
    ids=["scheduled", "permanent", "timed", "manual"],
)
async def test_frontend_temperature_only(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    mode: ScheduleMode,
    reply: Thermostat,
    preset: str | None,
) -> None:
    """Frontend-style temperature changes preserve native mode and expiration."""
    mock_nuheat_client.set_schedule_mode.return_value = reply
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 24},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123", mode, temperature=24, hold_until=reply.hold_until
    )
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_TEMPERATURE] == 24
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == preset


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("error_type", "error_args"),
    [
        pytest.param(NuHeatApiError, ("readback",), id="api"),
        pytest.param(NuHeatPermissionError, ("readback",), id="permission"),
        pytest.param(NuHeatRateLimitError, (120,), id="rate-limit"),
    ],
)
async def test_accepted_write_readback_failure(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    error_type: type[NuHeatApiError],
    error_args: tuple[str | int, ...],
) -> None:
    """An uncertain write is not retried and does not install command intent."""
    error = error_type(*error_args)
    error.write_applied = True
    before = hass.states.get(ENTITY_ID)
    mock_nuheat_client.set_schedule_mode.side_effect = error
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: "Permanent Hold",
            },
            blocking=True,
        )
    assert raised.value.translation_key == "write_unconfirmed"
    assert hass.states.get(ENTITY_ID) == before
    mock_nuheat_client.set_schedule_mode.assert_awaited_once()
    mock_nuheat_client.set_schedule_mode.side_effect = None
    mock_nuheat_client.set_schedule_mode.return_value = thermostat()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 24},
        blocking=True,
    )
    assert mock_nuheat_client.set_schedule_mode.await_count == 2


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("mock_nuheat_client", "target"),
    [(permanent(target=500), 500), (permanent(target=4000), 4000)],
    indirect=["mock_nuheat_client"],
    ids=["minimum", "maximum"],
)
@pytest.mark.parametrize(
    ("service", "data"),
    [
        pytest.param(
            ClimateService.SET_PRESET_MODE,
            {ClimateServiceArgument.PRESET_MODE: "Permanent Hold"},
            id="preset",
        ),
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            id="heat",
        ),
    ],
)
async def test_hold_uses_native_limits(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    target: int,
    service: str,
    data: dict[str, str],
) -> None:
    """Targetless hold accepts native limits outside HA's default range."""
    sample = permanent(target=target)
    mock_nuheat_client.set_schedule_mode.return_value = sample
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: ENTITY_ID, **data},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123", ScheduleMode.PERMANENT_HOLD, temperature=target / 100, hold_until=None
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("service", "data"),
    [
        pytest.param(SERVICE_TURN_ON, {}, id="turn-on"),
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO},
            id="auto-mode",
        ),
        pytest.param(
            ClimateService.SET_PRESET_MODE,
            {ClimateServiceArgument.PRESET_MODE: "Run Schedule"},
            id="run-schedule",
        ),
    ],
)
@pytest.mark.parametrize(
    "mock_nuheat_client",
    [thermostat(), permanent(target=500, operating=2)],
    indirect=True,
    ids=["hold", "standby"],
)
async def test_resume_schedule(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    service: str,
    data: dict[str, str],
) -> None:
    """On, Auto and the existing schedule preset all resume the schedule."""
    mock_nuheat_client.set_schedule_mode.return_value = scheduled()
    await hass.services.async_call(
        CLIMATE_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID, **data}, blocking=True
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123", ScheduleMode.AUTO, temperature=None, hold_until=None
    )
    assert hass.states.get(ENTITY_ID).state == HVACMode.AUTO
    assert (
        hass.states.get(ENTITY_ID).attributes[ClimateEntityStateAttribute.PRESET_MODE]
        == "Run Schedule"
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "mock_nuheat_client",
    [pytest.param([scheduled(), thermostat("XYZ789")], id="two-thermostats")],
    indirect=True,
)
async def test_inflight_poll_preserves_newer_command_readback(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    mock_nuheat_client: AsyncMock,
) -> None:
    """An older poll preserves a newer command and updates other thermostats."""
    other_id = entity_registry.async_get_entity_id(CLIMATE_DOMAIN, DOMAIN, "XYZ789")
    assert other_id is not None
    assert hass.states.get(other_id).attributes[ATTR_TEMPERATURE] != 20
    started = Event()
    release = Event()

    async def stale_poll() -> list[Thermostat]:
        started.set()
        await release.wait()
        return [scheduled(), thermostat("XYZ789", raw_target_temperature=2000)]

    mock_nuheat_client.list_thermostats.side_effect = stale_poll
    mock_nuheat_client.set_schedule_mode.return_value = permanent(target=2400)
    freezer.tick(timedelta(seconds=SCAN_INTERVAL.total_seconds()))
    async_fire_time_changed(hass)
    await started.wait()
    try:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ATTR_TEMPERATURE: 24,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )
    finally:
        release.set()
        await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[ATTR_TEMPERATURE] == 24
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == "Permanent Hold"
    assert hass.states.get(other_id).attributes[ATTR_TEMPERATURE] == 20

    mock_nuheat_client.list_thermostats.side_effect = None
    mock_nuheat_client.list_thermostats.return_value = [scheduled()]
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    assert hass.states.get(ENTITY_ID).state == HVACMode.AUTO


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "mock_nuheat_client",
    [pytest.param([scheduled(), thermostat("XYZ789")], id="two-thermostats")],
    indirect=True,
)
async def test_periodic_poll_after_repeated_commands(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_nuheat_client: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Repeated writes on one thermostat leave the account poll deadline intact."""
    other_id = entity_registry.async_get_entity_id(CLIMATE_DOMAIN, DOMAIN, "XYZ789")
    assert other_id is not None

    for target in (24, 25):
        await advance(hass, freezer, 120)
        mock_nuheat_client.set_schedule_mode.return_value = permanent(
            target=target * 100
        )
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ATTR_TEMPERATURE: target,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
            },
            blocking=True,
        )
        assert hass.states.get(ENTITY_ID).attributes[ATTR_TEMPERATURE] == target

    mock_nuheat_client.list_thermostats.assert_awaited_once()
    mock_nuheat_client.list_thermostats.return_value = [
        permanent(target=2500),
        thermostat("XYZ789", raw_target_temperature=2000),
        thermostat("NEW456"),
    ]
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds() - 240 + 1)
    assert mock_nuheat_client.list_thermostats.await_count == 2
    assert hass.states.get(other_id).attributes[ATTR_TEMPERATURE] == 20
    assert (
        entity_registry.async_get_entity_id(CLIMATE_DOMAIN, DOMAIN, "NEW456")
        is not None
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("seconds_from_deadline", "expected_deadline"),
    [(1, None), (0, None), (-60, thermostat().hold_until)],
    ids=["expired", "boundary", "active"],
)
async def test_cached_hold_deadline(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_nuheat_client: AsyncMock,
    seconds_from_deadline: int,
    expected_deadline: datetime | None,
) -> None:
    """Reuse only a hold deadline that has not expired between polls."""

    deadline = thermostat().hold_until
    assert deadline is not None
    freezer.move_to(deadline + timedelta(seconds=seconds_from_deadline))
    mock_nuheat_client.set_schedule_mode.return_value = thermostat()
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 24},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123",
        ScheduleMode.HOLD_UNTIL_NEXT_SCHEDULE,
        temperature=24,
        hold_until=expected_deadline,
    )


@pytest.mark.usefixtures("setup_integration")
async def test_hold_expiring_inside_sdk_window(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
) -> None:
    """The SDK deadline race produces a translated error without replaying writes."""
    mock_nuheat_client.set_schedule_mode.side_effect = NuHeatHoldTimeError("too soon")
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_TEMPERATURE,
            {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 24},
            blocking=True,
        )
    assert raised.value.translation_key == "request_failed"
    mock_nuheat_client.set_schedule_mode.assert_awaited_once()
    mock_nuheat_client.list_thermostats.assert_awaited_once()


@pytest.mark.usefixtures("setup_integration")
async def test_auto_refreshes_settled_schedule_target(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Auto readback is followed by one delayed read for the scheduled target."""
    mock_nuheat_client.set_schedule_mode.return_value = scheduled()
    mock_nuheat_client.list_thermostats.return_value = [
        thermostat(mode=1, raw_target_temperature=1900, hold_until=None)
    ]
    await hass.services.async_call(
        CLIMATE_DOMAIN, SERVICE_TURN_ON, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )
    assert hass.states.get(ENTITY_ID).attributes[ATTR_TEMPERATURE] == 23
    await advance(hass, freezer, 3)
    assert hass.states.get(ENTITY_ID).attributes[ATTR_TEMPERATURE] == 19
    assert mock_nuheat_client.list_thermostats.await_count == 2


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize("seconds", [0, 60, 600], ids=["zero", "short", "long"])
async def test_poll_rate_limit_does_not_accelerate_polling(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    seconds: int,
) -> None:
    """A rate limit never increases the regular polling frequency."""
    mock_nuheat_client.list_thermostats.side_effect = NuHeatRateLimitError(seconds)
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    assert mock_nuheat_client.list_thermostats.await_count == 2
    await advance(hass, freezer, max(seconds, SCAN_INTERVAL.total_seconds()) - 1)
    assert mock_nuheat_client.list_thermostats.await_count == 2
    await advance(hass, freezer, 2)
    assert mock_nuheat_client.list_thermostats.await_count == 3


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "mock_nuheat_client",
    [
        pytest.param(permanent(target=500, operating=2), id="standby"),
        pytest.param(permanent(target=0), id="missing"),
        pytest.param(permanent(target=450), id="too-low"),
        pytest.param(permanent(target=4050), id="too-high"),
    ],
    indirect=True,
)
@pytest.mark.parametrize(
    ("service", "data"),
    [
        pytest.param(
            ClimateService.SET_PRESET_MODE,
            {ClimateServiceArgument.PRESET_MODE: "Permanent Hold"},
            id="preset",
        ),
        pytest.param(
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT},
            id="heat",
        ),
    ],
)
async def test_targetless_hold_requires_valid_target(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    service: str,
    data: dict[str, str],
) -> None:
    """Hold actions reject a missing, Standby or out-of-range cached target."""
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, **data},
            blocking=True,
        )
    assert raised.value.translation_key == "target_temperature_required"
    mock_nuheat_client.set_schedule_mode.assert_not_awaited()


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "mock_nuheat_client",
    [pytest.param(thermostat_sample("standby"), id="standby")],
    indirect=True,
)
async def test_temperature_only_exits_standby(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
) -> None:
    """Temperature-only commands exit Standby into permanent hold."""
    mock_nuheat_client.set_schedule_mode.return_value = permanent(target=2400)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 24},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123", ScheduleMode.PERMANENT_HOLD, temperature=24, hold_until=None
    )


@pytest.mark.usefixtures("setup_integration")
async def test_remove_thermostat_no_longer_in_account(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Only devices omitted by a successful account poll can be removed."""
    assert await async_setup_component(hass, "config", {})
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "ABC123"), config_entry_id=mock_config_entry.entry_id
    )
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert not response["success"]
    mock_nuheat_client.list_thermostats.return_value = []
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    mock_nuheat_client.list_thermostats.side_effect = NuHeatApiError("poll failed")
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert not response["success"]
    assert device_registry.async_get(device.id) is not None

    mock_nuheat_client.list_thermostats.side_effect = None
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert response["success"]
    assert device_registry.async_get(device.id) is None
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "ABC123"), config_entry_id=mock_config_entry.entry_id
        )
        is None
    )
    mock_nuheat_client.list_thermostats.return_value = [thermostat()]
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    assert hass.states.get(ENTITY_ID).state == HVACMode.HEAT
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "ABC123"), config_entry_id=mock_config_entry.entry_id
        )
        is not None
    )


@pytest.mark.usefixtures("setup_integration")
async def test_queued_command_after_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
) -> None:
    """A service already queued for an entity cannot write after its removal."""
    write_started = Event()
    release_write = Event()
    queued_at_semaphore = Event()
    acquire = Semaphore.acquire
    entity = hass.data[DATA_COMPONENT].get_entity(ENTITY_ID)
    assert entity is not None
    service_semaphore = entity.parallel_updates
    assert service_semaphore is not None

    async def acquire_service_slot(semaphore: Semaphore) -> bool:
        if semaphore is service_semaphore and semaphore.locked():
            queued_at_semaphore.set()
        return await acquire(semaphore)

    async def write(*_args: object, **_kwargs: object) -> Thermostat:
        write_started.set()
        await release_write.wait()
        return scheduled()

    mock_nuheat_client.set_schedule_mode.side_effect = write
    mock_nuheat_client.set_standby.return_value = permanent(target=500, operating=2)
    with patch.object(Semaphore, "acquire", acquire_service_slot):
        active = create_task(
            hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_TURN_ON,
                {TargetKey.ENTITY_ID: ENTITY_ID},
                blocking=True,
            )
        )
        async with timeout(5):
            await write_started.wait()
        queued = create_task(
            hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_TURN_OFF,
                {TargetKey.ENTITY_ID: ENTITY_ID},
                blocking=True,
            )
        )
        try:
            async with timeout(5):
                await queued_at_semaphore.wait()
            assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        finally:
            release_write.set()
        await active
        result = await gather(queued, return_exceptions=True)

    mock_nuheat_client.set_schedule_mode.assert_awaited_once()
    mock_nuheat_client.set_standby.assert_not_awaited()
    assert isinstance(result[0], HomeAssistantError)
    assert result[0].translation_key == "thermostat_removed"


@pytest.mark.usefixtures("setup_integration")
async def test_permission_poll_does_not_start_reauth(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Permission denial marks the account unavailable without reauthentication."""
    mock_nuheat_client.list_thermostats.side_effect = NuHeatPermissionError("denied")
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


@pytest.mark.usefixtures("setup_integration")
async def test_offline_thermostat(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A successful account poll can report an individual thermostat offline."""
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE
    # Offline is a synthetic API condition. The physical captures stayed online.
    mock_nuheat_client.list_thermostats.return_value = [thermostat(online=False)]
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
