"""Test the ENGIE Belgium datetime platform."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from aioengiebelgium import (
    ChargingSessionChargeSettings,
    CustomerAccountRelations,
    ElectricVehiclesResponse,
    EngieBeAuthenticationError,
    EngieBeCommunicationError,
    EngieBeError,
    EngieBeInvalidResponseError,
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
    VEHICLES_SCAN_INTERVAL,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    VEHICLE_ID,
    VEHICLE_WITHOUT_SESSION_ID,
    build_charge_settings,
    build_charge_settings_for_vehicle,
    build_vehicles,
    setup_entry,
)

ENTITY_ID = "datetime.my_car_departure_time"
NOW = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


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
    """Test only the active Smart Charge vehicle with a session gets an entity."""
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

    await hass.services.async_call(
        DATETIME_DOMAIN,
        DateTimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            DateTimeServiceArgument.DATETIME: new_departure.isoformat(),
        },
        blocking=True,
    )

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
    await setup_entry(hass, mock_config_entry)
    changed = ChargingSessionChargeSettings(
        target_battery_level=90,
        departure_time_override=NOW + timedelta(days=1),
        direct=True,
    )
    client.async_get_latest_charging_session_charge_settings.side_effect = [changed]
    client.async_update_latest_charging_session_charge_settings.return_value = (
        ChargingSessionChargeSettings(
            target_battery_level=90,
            departure_time_override=new_departure,
            direct=True,
        )
    )

    await hass.services.async_call(
        DATETIME_DOMAIN,
        DateTimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            DateTimeServiceArgument.DATETIME: new_departure.isoformat(),
        },
        blocking=True,
    )

    client.async_update_latest_charging_session_charge_settings.assert_awaited_once_with(
        VEHICLE_ID,
        departure_time_override=new_departure,
        target_battery_level=90,
        direct=True,
    )


async def test_set_value_vehicle_removed_during_write(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
) -> None:
    """Test a vehicle removed by a refresh during the write triggers a refresh."""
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

    await hass.services.async_call(
        DATETIME_DOMAIN,
        DateTimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            DateTimeServiceArgument.DATETIME: new_departure.isoformat(),
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    # One call before the write, then the requested refresh reads ENGIE again
    assert client.async_get_latest_charging_session_charge_settings.await_count > 1
    assert VEHICLE_ID in coordinator.data


@pytest.mark.parametrize(
    "latest",
    [
        pytest.param(
            EngieBeCommunicationError("not found", status=404), id="not-found"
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
        await hass.services.async_call(
            DATETIME_DOMAIN,
            DateTimeService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                DateTimeServiceArgument.DATETIME: (NOW + timedelta(days=1)).isoformat(),
            },
            blocking=True,
        )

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
        await hass.services.async_call(
            DATETIME_DOMAIN,
            DateTimeService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                DateTimeServiceArgument.DATETIME: (
                    NOW + timedelta(days=7, hours=1)
                ).isoformat(),
            },
            blocking=True,
        )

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
        await hass.services.async_call(
            DATETIME_DOMAIN,
            DateTimeService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                DateTimeServiceArgument.DATETIME: (NOW + timedelta(days=1)).isoformat(),
            },
            blocking=True,
        )

    assert hass.states.get(ENTITY_ID) == before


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
        EngieBeCommunicationError("not found", status=404)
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


async def test_entity_added_when_session_starts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a vehicle that gets a Smart Charge session later gets its entity."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)
    assert (
        entity_registry.async_get_entity_id(
            "datetime", "engie_be", f"{VEHICLE_WITHOUT_SESSION_ID}_departure_time"
        )
        is None
    )

    client.async_get_latest_charging_session_charge_settings.side_effect = (
        lambda _vehicle_id: build_charge_settings()
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            "datetime", "engie_be", f"{VEHICLE_WITHOUT_SESSION_ID}_departure_time"
        )
        is not None
    )


async def test_vehicles_error_makes_entity_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failing refresh makes the entity unavailable."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)

    client.async_get_electric_vehicles.side_effect = EngieBeCommunicationError("boom")
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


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


async def test_settings_error_makes_entity_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a settings error other than a missing session fails the whole refresh."""
    client = mock_engie_client.return_value
    await setup_entry(hass, mock_config_entry)

    client.async_get_latest_charging_session_charge_settings.side_effect = (
        EngieBeCommunicationError("boom", status=500)
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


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
        (DOMAIN, f"vehicle_{VEHICLE_ID}"), mock_config_entry.entry_id
    )
    assert hass.states.get(ENTITY_ID) is not None


async def test_remove_vehicle_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a vehicle device can only be removed once its session is gone."""
    assert await async_setup_component(hass, "config", {})
    await setup_entry(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"vehicle_{VEHICLE_ID}"), mock_config_entry.entry_id
    )
    assert device is not None
    ws_client = await hass_ws_client(hass)

    response = await ws_client.remove_device(device.id)
    assert not response["success"]
    assert response["error"]["message"] == (
        "This vehicle still has a Smart Charge session at ENGIE. It can be removed"
        " once the session is gone"
    )

    mock_engie_client.return_value.async_get_latest_charging_session_charge_settings.side_effect = EngieBeCommunicationError(
        "not found", status=404
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    response = await ws_client.remove_device(device.id)
    assert response["success"]
    assert device_registry.async_get(device.id) is None
    assert hass.states.get(ENTITY_ID) is None

    # A later session adds the vehicle again without reloading the entry
    mock_engie_client.return_value.async_get_latest_charging_session_charge_settings.side_effect = build_charge_settings_for_vehicle
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"vehicle_{VEHICLE_ID}"), mock_config_entry.entry_id
    )
    assert hass.states.get(ENTITY_ID) is not None


async def test_refresh_during_write_keeps_new_departure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a refresh that read ENGIE before the write does not bring back the old departure."""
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

    client.async_update_latest_charging_session_charge_settings.return_value = (
        build_charge_settings(new_departure)
    )
    await hass.services.async_call(
        DATETIME_DOMAIN,
        DateTimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            DateTimeServiceArgument.DATETIME: new_departure.isoformat(),
        },
        blocking=True,
    )
    release.set()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == new_departure.isoformat() != old_state


async def test_remove_vehicle_device_while_sessions_unknown(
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
        (DOMAIN, f"vehicle_{VEHICLE_ID}"), mock_config_entry.entry_id
    )
    assert device is not None

    # The session ends, then ENGIE becomes unreachable
    client.async_get_latest_charging_session_charge_settings.side_effect = (
        EngieBeCommunicationError("not found", status=404)
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    client.async_get_electric_vehicles.side_effect = EngieBeCommunicationError("boom")
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    ws_client = await hass_ws_client(hass)
    response = await ws_client.remove_device(device.id)
    assert not response["success"]
    assert response["error"]["message"] == (
        "The Smart Charge sessions of your vehicles could not be checked. Try again"
        " once ENGIE Belgium is reachable"
    )
    assert device_registry.async_get(device.id) is not None


async def test_disabled_entity_comes_back_after_device_removal(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing the device of a disabled entity lets a later session add it again."""
    client = mock_engie_client.return_value
    assert await async_setup_component(hass, "config", {})
    await setup_entry(hass, mock_config_entry)
    entity_registry.async_update_entity(
        ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID) is None

    client.async_get_latest_charging_session_charge_settings.side_effect = (
        EngieBeCommunicationError("not found", status=404)
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"vehicle_{VEHICLE_ID}"), mock_config_entry.entry_id
    )
    assert device is not None
    response = await (await hass_ws_client(hass)).remove_device(device.id)
    assert response["success"]
    assert entity_registry.async_get(ENTITY_ID) is None

    client.async_get_latest_charging_session_charge_settings.side_effect = (
        build_charge_settings_for_vehicle
    )
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # The registry restores the user's choice to keep it disabled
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


async def test_refresh_during_write_keeps_written_vehicle(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_engie_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a refresh that missed the session during a write keeps the vehicle."""
    client = mock_engie_client.return_value
    new_departure = NOW + timedelta(days=3)
    await setup_entry(hass, mock_config_entry)

    release = asyncio.Event()
    reading = asyncio.Event()

    async def _slow_vehicles(_account_number: str) -> ElectricVehiclesResponse:
        reading.set()
        await release.wait()
        return build_vehicles()

    write_done = False

    def _settings(vehicle_id: int) -> ChargingSessionChargeSettings:
        # The refresh reads after the write and gets a transient 404
        if vehicle_id == VEHICLE_ID and write_done:
            raise EngieBeCommunicationError("not found", status=404)
        return build_charge_settings_for_vehicle(vehicle_id)

    client.async_get_electric_vehicles.side_effect = _slow_vehicles
    client.async_get_latest_charging_session_charge_settings.side_effect = _settings
    freezer.tick(VEHICLES_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await reading.wait()

    client.async_update_latest_charging_session_charge_settings.return_value = (
        build_charge_settings(new_departure)
    )
    await hass.services.async_call(
        DATETIME_DOMAIN,
        DateTimeService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            DateTimeServiceArgument.DATETIME: new_departure.isoformat(),
        },
        blocking=True,
    )
    write_done = True
    release.set()
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == new_departure.isoformat()
