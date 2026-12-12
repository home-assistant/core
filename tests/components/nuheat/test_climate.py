"""NuHeat climate controls through Home Assistant."""

from asyncio import Event, Semaphore, create_task, gather
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from chemelex_nuheat import (
    HoldUntilStatus,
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
    DOMAIN as CLIMATE_DOMAIN,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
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
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from .helpers import advance, permanent, scheduled, thermostat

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


@pytest.mark.parametrize(
    ("units", "minimum", "maximum", "requested", "native"),
    [
        (METRIC_SYSTEM, 5, 40, 40, 40),
        (METRIC_SYSTEM, 5, 40, 5, 5),
        (US_CUSTOMARY_SYSTEM, 41, 104, 104, 40),
        (US_CUSTOMARY_SYSTEM, 41, 104, 41, 5),
        (US_CUSTOMARY_SYSTEM, 41, 104, 70, 21.111111),
    ],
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
    mock_config_entry: MockConfigEntry,
    units: UnitSystem,
    minimum: float,
    maximum: float,
    requested: float,
    native: float,
) -> None:
    """Core converts native Celsius limits and service temperatures once."""
    hass.config.units = units
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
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
@pytest.mark.parametrize(ATTR_TEMPERATURE, [4.5, 40.5])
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


@pytest.mark.parametrize(
    ("sample", "mode", "preset", "action", "target"),
    [
        (scheduled(), HVACMode.AUTO, "Run Schedule", "heating", 23),
        (thermostat(), HVACMode.HEAT, "Temporary Hold", "heating", 23),
        (permanent(), HVACMode.HEAT, "Permanent Hold", "heating", 23),
        (permanent(operating=2), HVACMode.HEAT, None, "heating", 23),
        (permanent(operating=None), HVACMode.HEAT, None, "heating", 23),
        (permanent(target=500, operating=2), HVACMode.OFF, None, "off", None),
    ],
    ids=["scheduled", "timed", "permanent", "manual", "ambiguous", "standby"],
)
async def test_state_mapping(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    sample: Thermostat,
    mode: HVACMode,
    preset: str | None,
    action: str,
    target: float | None,
) -> None:
    """Readback distinguishes Standby, physical Manual and both holds."""
    mock_nuheat_client.list_thermostats.return_value = [sample]
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    state = hass.states.get(ENTITY_ID)
    assert state.state == mode
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == preset
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == action
    assert state.attributes[ATTR_TEMPERATURE] == target


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "mock_nuheat_client",
    [
        scheduled(),
        thermostat(),
        permanent(),
        permanent(operating=2),
        permanent(operating=None),
        permanent(target=500, operating=2),
    ],
    indirect=True,
    ids=["scheduled", "timed", "permanent", "manual", "ambiguous", "standby"],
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
        (SERVICE_TURN_OFF, {}),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
        ),
        (
            ClimateService.SET_TEMPERATURE,
            {ATTR_TEMPERATURE: 24, ClimateServiceArgument.HVAC_MODE: HVACMode.OFF},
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
    ("error", "translation_key"),
    [
        pytest.param(NuHeatApiError("failed"), "request_failed", id="api"),
        pytest.param(NuHeatDataError("rejected"), "request_failed", id="data"),
        pytest.param(NuHeatAuthError("expired"), "authorization_expired", id="auth"),
        pytest.param(
            NuHeatPermissionError("denied", status=403),
            "permission_denied",
            id="permission",
        ),
        pytest.param(NuHeatRateLimitError(60), "rate_limited", id="rate-limit"),
    ],
)
async def test_failed_write_allows_next_command(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    error: Exception,
    translation_key: str,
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
    await hass.async_block_till_done()
    assert bool(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == (
        translation_key == "authorization_expired"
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
async def test_unload_cancels_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A delayed error refresh cannot outlive the config entry."""
    mock_nuheat_client.set_schedule_mode.side_effect = NuHeatApiError("failed")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await advance(hass, freezer, 30)
    mock_nuheat_client.list_thermostats.assert_awaited_once()


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "mock_nuheat_client",
    [
        replace(
            permanent(operating=None),
            schedule_mode=None,
            schedule_details_requested=True,
        )
    ],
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
                hold_until_status=HoldUntilStatus.NULL,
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
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    mode: ScheduleMode,
    reply: Thermostat,
    preset: str | None,
) -> None:
    """Frontend-style temperature changes preserve native mode and expiration."""
    initial_deadline = mock_config_entry.runtime_data.data["ABC123"].hold_until
    mock_nuheat_client.set_schedule_mode.return_value = reply
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: ENTITY_ID, ATTR_TEMPERATURE: 24},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123", mode, temperature=24, hold_until=initial_deadline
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
async def test_hold_uses_native_limits(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    target: int,
) -> None:
    """Targetless hold accepts native limits outside HA's default range."""
    sample = permanent(target=target)
    mock_nuheat_client.set_schedule_mode.return_value = sample
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.PRESET_MODE: "Permanent Hold",
        },
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123", ScheduleMode.PERMANENT_HOLD, temperature=target / 100, hold_until=None
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("service", "data"),
    [
        (SERVICE_TURN_ON, {}),
        (
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.AUTO},
        ),
        (
            ClimateService.SET_PRESET_MODE,
            {ClimateServiceArgument.PRESET_MODE: "Run Schedule"},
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
async def test_inflight_poll_preserves_newer_command_readback(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mock_nuheat_client: AsyncMock,
) -> None:
    """An older poll preserves a newer command and updates other thermostats."""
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
    assert mock_config_entry.runtime_data.data["XYZ789"].target_temperature == 20

    mock_nuheat_client.list_thermostats.side_effect = None
    mock_nuheat_client.list_thermostats.return_value = [scheduled()]
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
    assert hass.states.get(ENTITY_ID).state == HVACMode.AUTO


async def test_periodic_poll_after_repeated_commands(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Repeated writes on one thermostat leave the account poll deadline intact."""
    mock_nuheat_client.list_thermostats.return_value = [
        scheduled(),
        thermostat("XYZ789"),
    ]
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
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
    ("seconds", "preserve"),
    [(-1, False), (0, False), (60, True)],
    ids=["expired", "boundary", "active"],
)
async def test_cached_hold_deadline(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    seconds: int,
    preserve: bool,
) -> None:
    """Reuse only a hold deadline that has not expired between polls."""

    deadline = dt_util.utcnow() + timedelta(seconds=seconds)
    sample = thermostat(hold_until=deadline)
    mock_config_entry.runtime_data.async_set_updated_data({"ABC123": sample})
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
        hold_until={True: deadline, False: None}[preserve],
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
        replace(scheduled(), target_temperature=19)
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
    "sample",
    [
        pytest.param(permanent(target=500, operating=2), id="standby"),
        pytest.param(permanent(target=0), id="missing"),
        pytest.param(permanent(target=450), id="too-low"),
        pytest.param(permanent(target=4050), id="too-high"),
    ],
)
async def test_targetless_hold_requires_valid_target(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    sample: Thermostat,
) -> None:
    """Hold actions reject a missing, Standby or out-of-range cached target."""
    mock_config_entry.runtime_data.async_set_updated_data({"ABC123": sample})
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_PRESET_MODE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                ClimateServiceArgument.PRESET_MODE: "Permanent Hold",
            },
            blocking=True,
        )
    assert raised.value.translation_key == "target_temperature_required"
    mock_nuheat_client.set_schedule_mode.assert_not_awaited()


@pytest.mark.usefixtures("setup_integration")
async def test_temperature_only_exits_standby(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
) -> None:
    """Temperature-only commands exit Standby into permanent hold."""
    mock_config_entry.runtime_data.async_set_updated_data(
        {"ABC123": permanent(target=500, operating=2)}
    )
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
    client = await hass_ws_client(hass)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "ABC123"), config_entry_id=mock_config_entry.entry_id
    )
    response = await client.remove_device(device.id)
    assert not response["success"]
    mock_nuheat_client.list_thermostats.return_value = []
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds())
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
    service_semaphore: Semaphore | None = None

    async def acquire_service_slot(semaphore: Semaphore) -> bool:
        nonlocal service_semaphore
        if service_semaphore is None:
            service_semaphore = semaphore
        elif semaphore is service_semaphore and semaphore.locked():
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
        await write_started.wait()
        queued = create_task(
            hass.services.async_call(
                CLIMATE_DOMAIN,
                SERVICE_TURN_OFF,
                {TargetKey.ENTITY_ID: ENTITY_ID},
                blocking=True,
            )
        )
        await queued_at_semaphore.wait()
        try:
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
