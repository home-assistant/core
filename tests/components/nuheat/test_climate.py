"""NuHeat climate controls through Home Assistant."""

from asyncio import Event, create_task, sleep
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from chemelex_nuheat import (
    HoldUntilStatus,
    NuHeatApiError,
    NuHeatAuthError,
    NuHeatDataError,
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
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import HVACMode
from homeassistant.components.nuheat.const import SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from .control_helpers import advance
from .helpers import FakeOAuthImplementation, permanent, scheduled, thermostat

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
            ("nuheat", "ABC123"), config_entry_id=mock_config_entry.entry_id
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
    with patch(
        "homeassistant.components.nuheat.async_get_config_entry_implementation",
        return_value=FakeOAuthImplementation(),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    mock_nuheat_client.set_schedule_mode.return_value = permanent(
        target=round(native * 100)
    )
    state = hass.states.get(ENTITY_ID)
    assert state.attributes["min_temp"] == minimum
    assert state.attributes["max_temp"] == maximum
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": requested, "hvac_mode": HVACMode.HEAT},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123",
        ScheduleMode.PERMANENT_HOLD,
        temperature=pytest.approx(native),
        hold_until=None,
    )
    assert hass.states.get(ENTITY_ID).attributes["temperature"] == pytest.approx(
        requested, abs=0.5
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize("temperature", [4.5, 40.5])
async def test_temperature_outside_limits(
    hass: HomeAssistant, mock_nuheat_client: AsyncMock, temperature: float
) -> None:
    """Core rejects targets outside the documented range."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": ENTITY_ID, "temperature": temperature},
            blocking=True,
        )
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
    with patch(
        "homeassistant.components.nuheat.async_get_config_entry_implementation",
        return_value=FakeOAuthImplementation(),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    state = hass.states.get(ENTITY_ID)
    assert state.state == mode
    assert state.attributes["preset_mode"] == preset
    assert state.attributes["hvac_action"] == action
    assert state.attributes["temperature"] == target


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
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 24, "hvac_mode": HVACMode.AUTO},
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
        "climate",
        "set_preset_mode",
        {"entity_id": ENTITY_ID, "preset_mode": preset},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).attributes["preset_mode"] == preset
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 25},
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
        ("turn_off", {}),
        ("set_hvac_mode", {"hvac_mode": HVACMode.OFF}),
        ("set_temperature", {"temperature": 24, "hvac_mode": HVACMode.OFF}),
    ],
)
async def test_standby_resume(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    service: str,
    data: dict[str, str | float],
) -> None:
    """Off publishes Standby and On resumes the schedule."""
    mock_nuheat_client.set_standby.return_value = permanent(target=500, operating=2)
    await hass.services.async_call(
        "climate", service, {"entity_id": ENTITY_ID, **data}, blocking=True
    )
    assert hass.states.get(ENTITY_ID).state == HVACMode.OFF
    assert hass.states.get(ENTITY_ID).attributes["temperature"] is None
    mock_nuheat_client.set_standby.assert_awaited_once_with("ABC123")
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "climate",
            "set_hvac_mode",
            {"entity_id": ENTITY_ID, "hvac_mode": HVACMode.HEAT},
            blocking=True,
        )
    mock_nuheat_client.set_schedule_mode.return_value = scheduled()
    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": ENTITY_ID}, blocking=True
    )
    assert hass.states.get(ENTITY_ID).state == HVACMode.AUTO


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "error",
    [
        NuHeatApiError("failed"),
        NuHeatDataError("rejected"),
        NuHeatAuthError("expired"),
        NuHeatPermissionError("denied", status=403),
        NuHeatRateLimitError(60),
    ],
)
async def test_failed_write_allows_next_command(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    error: Exception,
) -> None:
    """A failed write preserves real state and cannot latch dependent controls."""
    before = hass.states.get(ENTITY_ID)
    mock_nuheat_client.set_schedule_mode.side_effect = error
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "climate",
            "set_preset_mode",
            {"entity_id": ENTITY_ID, "preset_mode": "Permanent Hold"},
            blocking=True,
        )
    assert hass.states.get(ENTITY_ID) == before
    mock_nuheat_client.set_schedule_mode.side_effect = None
    mock_nuheat_client.set_schedule_mode.return_value = permanent()
    await hass.services.async_call(
        "climate",
        "set_preset_mode",
        {"entity_id": ENTITY_ID, "preset_mode": "Permanent Hold"},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).attributes["preset_mode"] == "Permanent Hold"


@pytest.mark.usefixtures("setup_integration")
async def test_expired_hold_reply(
    hass: HomeAssistant, mock_nuheat_client: AsyncMock
) -> None:
    """A hold expiring during the SDK readback leaves schedule controls usable."""
    mock_nuheat_client.set_schedule_mode.return_value = scheduled()
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 24},
        blocking=True,
    )
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 25},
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
    """Polling preserves missing identities and discovers new devices on reload."""
    original_id = entity_registry.async_get_entity_id("climate", "nuheat", "ABC123")
    mock_nuheat_client.list_thermostats.return_value = [thermostat("NEW456")]
    await advance(hass, freezer, 300)
    assert hass.states.get(original_id).state == "unavailable"
    assert entity_registry.async_get_entity_id("climate", "nuheat", "NEW456") is None
    with patch(
        "homeassistant.components.nuheat.async_get_config_entry_implementation",
        return_value=FakeOAuthImplementation(),
    ):
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    assert (
        entity_registry.async_get_entity_id("climate", "nuheat", "NEW456") is not None
    )
    assert (
        entity_registry.async_get_entity_id("climate", "nuheat", "ABC123")
        == original_id
    )


@pytest.mark.usefixtures("setup_integration")
async def test_services_serialize_during_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
) -> None:
    """A queued service cannot send a command after the entity unloads."""
    started = Event()
    release = Event()

    async def write(*_args: object, **_kwargs: object) -> Thermostat:
        started.set()
        await release.wait()
        return scheduled()

    mock_nuheat_client.set_schedule_mode.side_effect = write
    active = create_task(
        hass.services.async_call(
            "climate", "turn_on", {"entity_id": ENTITY_ID}, blocking=True
        )
    )
    await started.wait()
    queued = create_task(
        hass.services.async_call(
            "climate", "turn_off", {"entity_id": ENTITY_ID}, blocking=True
        )
    )
    await sleep(0)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    release.set()
    await active
    with pytest.raises(HomeAssistantError, match="NuHeat is unloading"):
        await queued
    mock_nuheat_client.set_standby.assert_not_awaited()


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
            "climate", "turn_on", {"entity_id": ENTITY_ID}, blocking=True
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
    """Missing optional details refuse implicit mode changes, but allow explicit Auto."""
    with pytest.raises(ServiceValidationError) as error:
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": ENTITY_ID, "temperature": 24},
            blocking=True,
        )
    assert error.value.translation_key == "unsupported_state"
    mock_nuheat_client.set_schedule_mode.return_value = thermostat()
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 24, "hvac_mode": HVACMode.AUTO},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once()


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
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 24},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123", mode, temperature=24, hold_until=reply.hold_until
    )
    state = hass.states.get(ENTITY_ID)
    assert state.attributes["temperature"] == 24
    assert state.attributes["preset_mode"] == preset


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    "error",
    [
        NuHeatApiError("readback"),
        NuHeatPermissionError("readback"),
        NuHeatRateLimitError(120),
    ],
)
async def test_accepted_write_readback_failure(
    hass: HomeAssistant, mock_nuheat_client: AsyncMock, error: NuHeatApiError
) -> None:
    """An uncertain write is not retried and does not install command intent."""
    error.write_applied = True
    before = hass.states.get(ENTITY_ID)
    mock_nuheat_client.set_schedule_mode.side_effect = error
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            "climate",
            "set_preset_mode",
            {"entity_id": ENTITY_ID, "preset_mode": "Permanent Hold"},
            blocking=True,
        )
    assert raised.value.translation_key == "write_unconfirmed"
    assert hass.states.get(ENTITY_ID) == before
    mock_nuheat_client.set_schedule_mode.assert_awaited_once()
    mock_nuheat_client.set_schedule_mode.side_effect = None
    mock_nuheat_client.set_schedule_mode.return_value = thermostat()
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": ENTITY_ID, "temperature": 24},
        blocking=True,
    )
    assert mock_nuheat_client.set_schedule_mode.await_count == 2


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("mock_nuheat_client", "target"),
    [(permanent(target=500), 500), (permanent(target=4000), 4000)],
    indirect=["mock_nuheat_client"],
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
        "climate",
        "set_preset_mode",
        {"entity_id": ENTITY_ID, "preset_mode": "Permanent Hold"},
        blocking=True,
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123", ScheduleMode.PERMANENT_HOLD, temperature=target / 100, hold_until=None
    )


@pytest.mark.usefixtures("setup_integration")
@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("turn_on", {}),
        ("set_hvac_mode", {"hvac_mode": HVACMode.AUTO}),
        ("set_preset_mode", {"preset_mode": "Run Schedule"}),
    ],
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
        "climate", service, {"entity_id": ENTITY_ID, **data}, blocking=True
    )
    mock_nuheat_client.set_schedule_mode.assert_awaited_once_with(
        "ABC123", ScheduleMode.AUTO, temperature=None, hold_until=None
    )
    assert hass.states.get(ENTITY_ID).state == HVACMode.AUTO
    assert hass.states.get(ENTITY_ID).attributes["preset_mode"] == "Run Schedule"


@pytest.mark.usefixtures("setup_integration")
async def test_inflight_poll_preserves_newer_command_readback(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_nuheat_client: AsyncMock,
) -> None:
    """An older poll cannot roll back a successful write."""
    started = Event()
    release = Event()

    async def stale_poll() -> list[Thermostat]:
        started.set()
        await release.wait()
        return [scheduled()]

    mock_nuheat_client.list_thermostats.side_effect = stale_poll
    mock_nuheat_client.set_schedule_mode.return_value = permanent(target=2400)
    freezer.tick(timedelta(seconds=300))
    async_fire_time_changed(hass)
    await started.wait()
    try:
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": ENTITY_ID, "temperature": 24, "hvac_mode": HVACMode.HEAT},
            blocking=True,
        )
    finally:
        release.set()
        await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state.attributes["temperature"] == 24
    assert state.attributes["preset_mode"] == "Permanent Hold"

    mock_nuheat_client.list_thermostats.side_effect = None
    mock_nuheat_client.list_thermostats.return_value = [scheduled()]
    await advance(hass, freezer, 300)
    assert hass.states.get(ENTITY_ID).state == HVACMode.AUTO


@pytest.mark.usefixtures("setup_integration")
async def test_periodic_poll_after_confirmed_write(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_nuheat_client: AsyncMock,
) -> None:
    """Publishing command readback resets the regular poll interval."""
    mock_nuheat_client.set_schedule_mode.return_value = permanent(target=2400)
    await hass.services.async_call(
        "climate",
        "set_preset_mode",
        {"entity_id": ENTITY_ID, "preset_mode": "Permanent Hold"},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).attributes["temperature"] == 24
    mock_nuheat_client.list_thermostats.return_value = [scheduled()]
    await advance(hass, freezer, SCAN_INTERVAL.total_seconds() - 2)
    mock_nuheat_client.list_thermostats.assert_awaited_once()
    await advance(hass, freezer, 3)
    assert mock_nuheat_client.list_thermostats.await_count == 2
    assert hass.states.get(ENTITY_ID).state == HVACMode.AUTO
