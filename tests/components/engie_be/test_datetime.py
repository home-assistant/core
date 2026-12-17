"""Test the ENGIE Belgium datetime platform."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from unittest.mock import MagicMock, patch

from aioengiebelgium import (
    ChargingSessionChargeSettings,
    CustomerAccountRelations,
    ElectricVehiclesResponse,
    EngieBeAuthenticationError,
    EngieBeCommunicationError,
    EngieBeError,
    EngieBeInvalidResponseError,
    VehicleChargeState,
    VehicleChargeStatus,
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

from homeassistant.components.datetime import (
    DOMAIN as DATETIME_DOMAIN,
    DateTimeService,
    DateTimeServiceArgument,
)
from homeassistant.components.engie_be.const import (
    DOMAIN,
    RELATIONS_SCAN_INTERVAL,
    VEHICLE_DEVICE_PREFIX,
    VEHICLES_SCAN_INTERVAL,
)
from homeassistant.components.engie_be.datetime import departure_time_unique_id
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    BAN,
    VEHICLE_ID,
    VEHICLE_WITHOUT_SESSION_ID,
    VEHICLE_WITHOUT_SMART_CHARGING_ID,
    build_charge_settings,
    build_charge_settings_for_vehicle,
    build_vehicles,
    build_vehicles_with_smart_charging,
    setup_entry,
)

ENTITY_ID = "datetime.my_car_smart_charge_departure_time"
VEHICLE_DEVICE_ID = f"{VEHICLE_DEVICE_PREFIX}{VEHICLE_ID}"
NOW = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


async def _async_set_departure(hass: HomeAssistant, value: datetime) -> None:
    """Set the departure time of the test entity through its service."""
    await hass.services.async_call(
        DATETIME_DOMAIN,
        DateTimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            DateTimeServiceArgument.DATETIME: value.isoformat(),
        },
        blocking=True,
    )


def entity_id_of(hass: HomeAssistant, vehicle_id: int) -> str:
    """Return the entity id of a vehicle's departure time entity."""
    entity_registry = er.async_get(hass)
    entity_id = entity_registry.async_get_entity_id(
        "datetime", "engie_be", departure_time_unique_id(vehicle_id)
    )
    assert entity_id is not None
    return entity_id


def _vehicles_with_charge_status(status: str) -> ElectricVehiclesResponse:
    """Build the account's vehicles with the session vehicle's plug status."""
    return ElectricVehiclesResponse(
        items=tuple(
            replace(vehicle, charge_state=VehicleChargeState(status=status))
            if vehicle.id == VEHICLE_ID
            else vehicle
            for vehicle in build_vehicles().items
        )
    )


@pytest.fixture(autouse=True)
def frozen_now(freezer: FrozenDateTimeFactory) -> None:
    """Freeze time so the 7-day limit is deterministic."""
    freezer.move_to(NOW)


@pytest.fixture(autouse=True)
def vehicles(mock_engie_client: MagicMock) -> None:
    """Return the test vehicles from the mocked ENGIE client."""
    mock_engie_client.return_value.async_get_electric_vehicles.return_value = (
        build_vehicles()
    )


@pytest.mark.usefixtures("mock_engie_client")
async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test every vehicle that supports Smart Charge gets an entity, whatever its session."""
    with patch("homeassistant.components.engie_be._PLATFORMS", [Platform.DATETIME]):
        await setup_entry(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_set_value(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test setting the departure sends it to ENGIE and updates the state."""
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=3)
    client.async_update_latest_charging_session_charge_settings.return_value = (
        build_charge_settings(new_departure)
    )
    await setup_entry(hass, mock_config_entry)
    client.async_get_latest_charging_session_charge_settings.side_effect = (
        lambda _vehicle_id: build_charge_settings(new_departure)
    )

    await _async_set_departure(hass, new_departure)

    client.async_update_latest_charging_session_charge_settings.assert_awaited_once_with(
        VEHICLE_ID,
        departure_time_override=new_departure,
        target_battery_level=80,
        direct=False,
    )
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == new_departure.isoformat()


async def test_set_value_keeps_settings_changed_since_last_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test the write sends the current ENGIE settings, not the polled ones."""
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=2)
    changed = ChargingSessionChargeSettings(
        target_battery_level=90,
        departure_time_override=new_departure,
        direct=True,
    )
    client.async_update_latest_charging_session_charge_settings.return_value = changed
    await setup_entry(hass, mock_config_entry)
    client.async_get_latest_charging_session_charge_settings.side_effect = (
        lambda _vehicle_id: changed
    )

    await _async_set_departure(hass, new_departure)

    client.async_update_latest_charging_session_charge_settings.assert_awaited_once_with(
        VEHICLE_ID,
        departure_time_override=new_departure,
        target_battery_level=90,
        direct=True,
    )


async def test_set_value_without_direct_flag(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test a settings response without a direct flag writes smart charging."""
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=3)
    without_direct = ChargingSessionChargeSettings(
        target_battery_level=80,
        departure_time_override=new_departure,
        direct=None,
    )
    client.async_update_latest_charging_session_charge_settings.return_value = (
        build_charge_settings(new_departure)
    )
    await setup_entry(hass, mock_config_entry)
    client.async_get_latest_charging_session_charge_settings.side_effect = (
        lambda _vehicle_id: without_direct
    )

    await _async_set_departure(hass, new_departure)

    client.async_update_latest_charging_session_charge_settings.assert_awaited_once_with(
        VEHICLE_ID,
        departure_time_override=new_departure,
        target_battery_level=80,
        direct=False,
    )


async def test_set_value_vehicle_removed_during_write(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test the write's refresh restores a vehicle that a refresh removed mid-write.

    The three settings reads are the write's own read, then the reads of the two
    smart-charging vehicles by the refresh the write requests.
    """
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=3)
    await setup_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.vehicles

    async def _remove_vehicle_then_update(
        *_args: object, **_kwargs: object
    ) -> ChargingSessionChargeSettings:
        coordinator.async_set_updated_data(
            {
                vehicle_id: data
                for vehicle_id, data in coordinator.data.items()
                if vehicle_id != VEHICLE_ID
            }
        )
        return build_charge_settings(new_departure)

    client.async_update_latest_charging_session_charge_settings.side_effect = (
        _remove_vehicle_then_update
    )
    client.async_get_latest_charging_session_charge_settings.reset_mock()

    await _async_set_departure(hass, new_departure)
    await hass.async_block_till_done()

    assert client.async_get_latest_charging_session_charge_settings.await_count == 3
    assert VEHICLE_ID in coordinator.data


@pytest.mark.parametrize(
    "latest",
    [
        pytest.param(
            EngieBeCommunicationError("not found", status=HTTPStatus.NOT_FOUND),
            id="not-found",
        ),
        pytest.param(
            ChargingSessionChargeSettings(target_battery_level=None),
            id="no-battery-target",
        ),
    ],
)
async def test_set_value_without_active_session(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    latest: EngieBeCommunicationError | ChargingSessionChargeSettings,
) -> None:
    """Test a session that ended since the last poll is reported and nothing is sent."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    client.async_get_latest_charging_session_charge_settings.side_effect = [latest]

    with pytest.raises(HomeAssistantError, match="no active Smart Charge session"):
        await _async_set_departure(hass, NOW + timedelta(days=1))

    client.async_update_latest_charging_session_charge_settings.assert_not_awaited()


async def test_set_value_too_far(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test a departure more than 7 days ahead is rejected without calling ENGIE."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError, match="at most 7 days"):
        await _async_set_departure(hass, NOW + timedelta(days=7, hours=1))

    client.async_update_latest_charging_session_charge_settings.assert_not_awaited()


@pytest.mark.parametrize(
    ("exception", "message"),
    [
        pytest.param(
            EngieBeAuthenticationError("denied"),
            "Authentication with ENGIE Belgium failed",
            id="auth",
        ),
        pytest.param(
            EngieBeCommunicationError("boom"),
            "connection error",
            id="communication",
        ),
        pytest.param(
            EngieBeInvalidResponseError("bad"),
            "connection error",
            id="invalid-response",
        ),
    ],
)
async def test_set_value_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    exception: EngieBeError,
    message: str,
) -> None:
    """Test an API failure surfaces as a translated error and keeps the state."""
    client = mock_engie_client.return_value
    client.async_update_latest_charging_session_charge_settings.side_effect = exception
    await setup_entry(hass, mock_config_entry)
    before = hass.states.get(ENTITY_ID)

    with pytest.raises(HomeAssistantError, match=message):
        await _async_set_departure(hass, NOW + timedelta(days=1))

    assert hass.states.get(ENTITY_ID) == before


@pytest.mark.parametrize(
    "failing_call",
    [
        pytest.param(
            "async_get_latest_charging_session_charge_settings", id="settings-read"
        ),
        pytest.param(
            "async_update_latest_charging_session_charge_settings", id="settings-write"
        ),
    ],
)
async def test_set_value_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    failing_call: str,
) -> None:
    """Test an expired login during a departure-time write starts reauth."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    getattr(client, failing_call).side_effect = EngieBeAuthenticationError("denied")

    with pytest.raises(
        HomeAssistantError, match="Authentication with ENGIE Belgium failed"
    ):
        await _async_set_departure(hass, NOW + timedelta(days=1))

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_unavailable_without_session(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entity follows the session: unavailable when it ends, back when it returns."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE

    client.async_get_latest_charging_session_charge_settings.side_effect = (
        EngieBeCommunicationError("not found", status=HTTPStatus.NOT_FOUND)
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    client.async_get_latest_charging_session_charge_settings.side_effect = (
        build_charge_settings_for_vehicle
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE


async def test_entity_becomes_available_when_session_starts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entity of a vehicle without a session becomes available once one starts."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    entity_id = entity_id_of(hass, VEHICLE_WITHOUT_SESSION_ID)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    client.async_get_latest_charging_session_charge_settings.side_effect = (
        lambda _vehicle_id: build_charge_settings()
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE


async def test_unavailable_while_unplugged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entity ignores the finished session ENGIE keeps serving while unplugged."""
    client = mock_engie_client.return_value
    client.async_get_electric_vehicles.return_value = _vehicles_with_charge_status(
        VehicleChargeStatus.UNPLUGGED
    )
    await setup_entry(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    client.async_get_electric_vehicles.return_value = _vehicles_with_charge_status(
        "plugged_in_charging"
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE


async def test_set_value_while_unplugged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test Home Assistant skips the write while the vehicle is unplugged.

    Entity services never reach an unavailable entity, and the coordinator
    refuses the write once the poll has seen the unplug. A vehicle that
    unplugs between two polls passes the gate until the next poll.
    """
    client = mock_engie_client.return_value
    client.async_get_electric_vehicles.return_value = _vehicles_with_charge_status(
        VehicleChargeStatus.UNPLUGGED
    )
    await setup_entry(hass, mock_config_entry)
    client.async_get_latest_charging_session_charge_settings.side_effect = (
        lambda _vehicle_id: build_charge_settings()
    )

    await _async_set_departure(hass, NOW + timedelta(days=1))

    client.async_update_latest_charging_session_charge_settings.assert_not_awaited()

    with pytest.raises(HomeAssistantError, match="no active Smart Charge session"):
        await mock_config_entry.runtime_data.vehicles.async_set_departure_time(
            VEHICLE_ID, NOW + timedelta(days=1)
        )

    client.async_update_latest_charging_session_charge_settings.assert_not_awaited()


async def test_vehicles_error_makes_entity_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing refresh makes the entity unavailable but keeps the device."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VEHICLE_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device is not None

    client.async_get_electric_vehicles.side_effect = EngieBeCommunicationError("boom")
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert device_registry.async_get(device.id) is not None


async def test_set_value_vehicle_missing_from_last_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test the write passes on the session settings alone without a polled vehicle.

    A failed vehicles poll leaves the coordinator without the vehicle, so the
    plug check is skipped and the write must not be blocked.
    """
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=3)
    client.async_update_latest_charging_session_charge_settings.return_value = (
        build_charge_settings(new_departure)
    )
    await setup_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.vehicles
    coordinator.async_set_updated_data({})
    client.async_get_latest_charging_session_charge_settings.side_effect = (
        lambda _vehicle_id: build_charge_settings(new_departure)
    )

    await coordinator.async_set_departure_time(VEHICLE_ID, new_departure)

    client.async_update_latest_charging_session_charge_settings.assert_awaited_once_with(
        VEHICLE_ID,
        departure_time_override=new_departure,
        target_battery_level=80,
        direct=False,
    )


async def test_vehicles_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an auth error during a vehicles refresh starts reauth."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)

    client.async_get_electric_vehicles.side_effect = EngieBeAuthenticationError(
        "denied"
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler("engie_be")
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_settings_error_isolated_to_vehicle(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a settings error for one vehicle only makes that vehicle unavailable."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)

    def _settings_for(vehicle_id: int) -> ChargingSessionChargeSettings:
        """Fail the settings of the vehicle with an active session only."""
        if vehicle_id == VEHICLE_ID:
            raise EngieBeCommunicationError("boom", status=500)
        return build_charge_settings()

    client.async_get_latest_charging_session_charge_settings.side_effect = _settings_for
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert (
        hass.states.get(entity_id_of(hass, VEHICLE_WITHOUT_SESSION_ID)).state
        != STATE_UNAVAILABLE
    )


async def test_entity_added_after_failed_setup_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entity appears once a refresh succeeds after a failed first one."""
    client = mock_engie_client.return_value
    client.async_get_electric_vehicles.side_effect = EngieBeCommunicationError("boom")
    await setup_entry(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID) is None

    client.async_get_electric_vehicles.side_effect = None
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID) is not None


async def test_vehicle_device_kept_on_relations_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the household sync does not remove the vehicle device."""
    await setup_entry(hass, mock_config_entry)

    freezer.tick(RELATIONS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, VEHICLE_DEVICE_ID), mock_config_entry.entry_id
    )
    assert hass.states.get(ENTITY_ID) is not None


@pytest.mark.usefixtures("mock_engie_client")
async def test_vehicle_without_smart_charging_gets_no_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a vehicle without Smart Charge support gets no departure time entity."""
    await setup_entry(hass, mock_config_entry)
    unique_id = departure_time_unique_id(VEHICLE_WITHOUT_SMART_CHARGING_ID)
    assert entity_registry.async_get_entity_id("datetime", DOMAIN, unique_id) is None
    assert (
        device_registry.async_get_device_by_identifier(
            (
                DOMAIN,
                f"{VEHICLE_DEVICE_PREFIX}{VEHICLE_WITHOUT_SMART_CHARGING_ID}",
            ),
            mock_config_entry.entry_id,
        )
        is None
    )


async def test_entity_added_when_smart_charging_supported(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a vehicle gets its entity once ENGIE reports Smart Charge support."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    unique_id = departure_time_unique_id(VEHICLE_WITHOUT_SMART_CHARGING_ID)
    assert entity_registry.async_get_entity_id("datetime", DOMAIN, unique_id) is None

    client.async_get_electric_vehicles.return_value = (
        build_vehicles_with_smart_charging(VEHICLE_WITHOUT_SMART_CHARGING_ID)
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id("datetime", DOMAIN, unique_id) is not None
    )


async def test_remove_vehicle_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a vehicle device is refused while listed and removed once ENGIE unlists it."""
    client = mock_engie_client.return_value
    assert await async_setup_component(hass, "config", {})
    await setup_entry(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VEHICLE_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device is not None
    ws_client = await hass_ws_client(hass)

    response = await ws_client.remove_device(device.id)
    assert not response["success"]
    assert response["error"]["message"] == (
        "This vehicle is still listed in your ENGIE account. It can be removed once"
        " ENGIE no longer lists it"
    )

    client.async_get_electric_vehicles.return_value = ElectricVehiclesResponse()
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert device_registry.async_get(device.id) is None
    assert hass.states.get(ENTITY_ID) is None
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, BAN), mock_config_entry.entry_id
    )

    client.async_get_electric_vehicles.return_value = build_vehicles()
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, VEHICLE_DEVICE_ID), mock_config_entry.entry_id
    )
    assert hass.states.get(ENTITY_ID) is not None


async def test_refresh_during_write_keeps_new_departure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a write during a refresh keeps the new departure once ENGIE reflects it."""
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=3)
    await setup_entry(hass, mock_config_entry)
    old_state = hass.states.get(ENTITY_ID).state

    release = asyncio.Event()
    reading = asyncio.Event()

    async def _slow_vehicles(_account_number: str) -> ElectricVehiclesResponse:
        reading.set()
        await release.wait()
        return build_vehicles()

    client.async_get_electric_vehicles.side_effect = _slow_vehicles
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await reading.wait()

    async def _write_then_reflect(
        *_args: object, **_kwargs: object
    ) -> ChargingSessionChargeSettings:
        release.set()
        client.async_get_latest_charging_session_charge_settings.side_effect = (
            lambda _vehicle_id: build_charge_settings(new_departure)
        )
        return build_charge_settings(new_departure)

    client.async_update_latest_charging_session_charge_settings.side_effect = (
        _write_then_reflect
    )
    await _async_set_departure(hass, new_departure)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == new_departure.isoformat() != old_state


async def test_stale_refresh_during_write_is_corrected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the write's refresh replaces a busy poll that ends with the pre-write departure."""
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=3)
    await setup_entry(hass, mock_config_entry)
    old_state = hass.states.get(ENTITY_ID).state

    release = asyncio.Event()
    reading = asyncio.Event()

    async def _slow_vehicles(_account_number: str) -> ElectricVehiclesResponse:
        """Hold the poll until the write reached ENGIE."""
        reading.set()
        await release.wait()
        return build_vehicles()

    stale_reads = 1

    def _settings_after_write(vehicle_id: int) -> ChargingSessionChargeSettings:
        """Answer the busy poll with the pre-write departure, later reads with the new one."""
        nonlocal stale_reads
        if vehicle_id == VEHICLE_ID:
            if stale_reads:
                stale_reads -= 1
                return build_charge_settings()
            return build_charge_settings(new_departure)
        return build_charge_settings_for_vehicle(vehicle_id)

    async def _write_then_release(
        *_args: object, **_kwargs: object
    ) -> ChargingSessionChargeSettings:
        """Release the busy poll and let its settings reads answer the old departure."""
        release.set()
        client.async_get_latest_charging_session_charge_settings.side_effect = (
            _settings_after_write
        )
        return build_charge_settings(new_departure)

    client.async_get_electric_vehicles.side_effect = _slow_vehicles
    client.async_update_latest_charging_session_charge_settings.side_effect = (
        _write_then_release
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await reading.wait()

    await _async_set_departure(hass, new_departure)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == new_departure.isoformat() != old_state


async def test_remove_vehicle_device_while_vehicles_unknown(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a vehicle device is not removed while the last vehicles refresh failed."""
    client = mock_engie_client.return_value
    assert await async_setup_component(hass, "config", {})
    await setup_entry(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VEHICLE_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device is not None

    client.async_get_electric_vehicles.side_effect = EngieBeCommunicationError("boom")
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert not response["success"]
    assert response["error"]["message"] == (
        "The vehicles of your ENGIE account could not be checked. Try again once"
        " ENGIE Belgium is reachable"
    )
    assert device_registry.async_get(device.id) is not None


async def test_set_value_after_failed_poll_keeps_vehicles_unknown(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a successful write does not mark a coordinator healthy that failed its poll."""
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=3)
    client.async_update_latest_charging_session_charge_settings.return_value = (
        build_charge_settings(new_departure)
    )
    assert await async_setup_component(hass, "config", {})
    await setup_entry(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VEHICLE_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device is not None
    coordinator = mock_config_entry.runtime_data.vehicles
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE

    write_started = asyncio.Event()
    poll_failed = asyncio.Event()

    async def _settings_holding_the_write(
        vehicle_id: int,
    ) -> ChargingSessionChargeSettings:
        """Hold the write of the test vehicle until the concurrent poll has failed."""
        if vehicle_id == VEHICLE_ID:
            write_started.set()
            await poll_failed.wait()
        return build_charge_settings_for_vehicle(vehicle_id)

    healthy_at_refresh: list[bool] = []

    def _failing_vehicles(_account_number: str) -> ElectricVehiclesResponse:
        """Fail the fetch and record the health reported to every later refresh."""
        if poll_failed.is_set():
            healthy_at_refresh.append(coordinator.last_update_success)
        poll_failed.set()
        raise EngieBeCommunicationError("boom")

    client.async_get_latest_charging_session_charge_settings.side_effect = (
        _settings_holding_the_write
    )
    client.async_get_electric_vehicles.side_effect = _failing_vehicles

    write_task = asyncio.create_task(_async_set_departure(hass, new_departure))
    await write_started.wait()

    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await poll_failed.wait()
    await write_task
    await hass.async_block_till_done()

    assert healthy_at_refresh == [False]
    assert coordinator.last_update_success is False
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert not response["success"]
    assert response["error"]["message"] == (
        "The vehicles of your ENGIE account could not be checked. Try again once"
        " ENGIE Belgium is reachable"
    )


async def test_disabled_entity_comes_back_after_device_removal(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the auto-removal of the device of a disabled entity lets a later poll add it again."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    entity_registry.async_update_entity(
        ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID) is None

    client.async_get_electric_vehicles.return_value = ElectricVehiclesResponse()
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VEHICLE_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device is None
    assert entity_registry.async_get(ENTITY_ID) is None

    client.async_get_electric_vehicles.return_value = build_vehicles()
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.USER


async def test_relations_poll_without_accounts_keeps_vehicles(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a relations poll that lists no accounts does not make the vehicles unavailable."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)

    client.async_get_customer_account_relations.return_value = CustomerAccountRelations(
        accounts=()
    )
    freezer.tick(RELATIONS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE


async def test_restart_without_accounts_keeps_vehicles_and_refuses_removal(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a restart whose first relations response lists no accounts.

    The vehicle devices and entities survive the restart, and removing a
    vehicle device is refused while no accounts are discovered.
    """
    client = mock_engie_client.return_value
    assert await async_setup_component(hass, "config", {})
    await setup_entry(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, VEHICLE_DEVICE_ID), mock_config_entry.entry_id
    )
    assert device is not None

    client.async_get_customer_account_relations.return_value = CustomerAccountRelations(
        accounts=()
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get(device.id) is not None
    assert entity_registry.async_get(ENTITY_ID) is not None

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert not response["success"]
    assert response["error"]["message"] == (
        "The vehicles of your ENGIE account could not be checked. Try again once"
        " ENGIE Belgium is reachable"
    )
    assert device_registry.async_get(device.id) is not None


async def test_refresh_during_write_keeps_written_vehicle(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a refresh that misses the session during a write keeps the vehicle."""
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=3)
    await setup_entry(hass, mock_config_entry)

    release = asyncio.Event()
    reading = asyncio.Event()

    async def _slow_vehicles(_account_number: str) -> ElectricVehiclesResponse:
        reading.set()
        await release.wait()
        return build_vehicles()

    misses = 0

    def _settings_after_write(vehicle_id: int) -> ChargingSessionChargeSettings:
        """Answer with a 404 once, then with the settings ENGIE stored."""
        nonlocal misses
        if misses and vehicle_id == VEHICLE_ID:
            misses -= 1
            raise EngieBeCommunicationError("not found", status=HTTPStatus.NOT_FOUND)
        if vehicle_id == VEHICLE_ID:
            return build_charge_settings(new_departure)
        return build_charge_settings_for_vehicle(vehicle_id)

    async def _write_then_miss(
        *_args: object, **_kwargs: object
    ) -> ChargingSessionChargeSettings:
        """Let the refresh proceed and miss the just-written session once."""
        nonlocal misses
        misses = 1
        release.set()
        client.async_get_latest_charging_session_charge_settings.side_effect = (
            _settings_after_write
        )
        return build_charge_settings(new_departure)

    client.async_get_electric_vehicles.side_effect = _slow_vehicles
    client.async_update_latest_charging_session_charge_settings.side_effect = (
        _write_then_miss
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await reading.wait()

    await _async_set_departure(hass, new_departure)
    await hass.async_block_till_done()
    coordinator = mock_config_entry.runtime_data.vehicles
    assert VEHICLE_ID in coordinator.data
    assert misses == 0

    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == new_departure.isoformat()
