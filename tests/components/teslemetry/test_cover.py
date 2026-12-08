"""Test the Teslemetry cover platform."""

from collections.abc import AsyncIterator, Generator
from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.const import ClosureState
from tesla_fleet_api.exceptions import BluetoothTransportError, InvalidCommand
from tesla_fleet_api.tesla.vehicle.bluetooth import VehicleBluetooth
from teslemetry_stream import Signal

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityStateAttribute,
    CoverService,
    CoverState,
)
from homeassistant.components.teslemetry.const import CONF_VIN, SUBENTRY_TYPE_VEHICLE
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import CONF_ADDRESS, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import async_get as async_get_restore_state

from . import assert_entities, mock_config_entry, setup_ble_platform, setup_platform
from .const import (
    COMMAND_ERRORS,
    COMMAND_OK,
    CYBERTRUCK_VIN,
    METADATA,
    METADATA_CYBERTRUCK,
    METADATA_NOSCOPE,
    PRODUCTS,
    PRODUCTS_CYBERTRUCK,
    VEHICLE_DATA_ALT,
    VEHICLE_DATA_NONE,
    VIN,
)

WINDOWS_ENTITY_ID = "cover.test_vent_windows"
TRUNK_ENTITY_ID = "cover.test_trunk"
TONNEAU_ENTITY_ID = "cover.test_tonneau"
BLE_ADDRESS = "AA:BB:CC:DD:EE:FF"
TONNEAU_SERVICES = [
    pytest.param(CoverService.OPEN, "open_tonneau", id="open"),
    pytest.param(CoverService.CLOSE, "close_tonneau", id="close"),
    pytest.param(CoverService.STOP, "stop_tonneau", id="stop"),
]


@pytest.fixture
async def ble_cybertruck(
    hass: HomeAssistant, mock_products: AsyncMock, mock_metadata: AsyncMock
) -> AsyncIterator[tuple[AsyncMock, MagicMock]]:
    """Set up a Bluetooth-paired Cybertruck, yielding its Bluetooth vehicle and lookup."""
    mock_products.return_value = PRODUCTS_CYBERTRUCK
    mock_metadata.return_value = METADATA_CYBERTRUCK
    base = mock_config_entry()
    entry = MockConfigEntry(
        domain=base.domain,
        version=base.version,
        unique_id=base.unique_id,
        data=dict(base.data),
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_TYPE_VEHICLE,
                unique_id=CYBERTRUCK_VIN,
                title="Test",
                data={CONF_VIN: CYBERTRUCK_VIN, CONF_ADDRESS: BLE_ADDRESS},
            )
        ],
    )
    entry.add_to_hass(hass)
    bluetooth_vehicle = AsyncMock(spec=VehicleBluetooth)
    bluetooth_vehicle.model = "Cybertruck"
    ble_lookup = MagicMock(return_value=MagicMock())

    with (
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            ble_lookup,
        ),
        patch(
            "homeassistant.components.teslemetry.helpers.TeslaBluetooth"
        ) as mock_parent,
        patch("homeassistant.components.teslemetry.PLATFORMS", [Platform.COVER]),
    ):
        mock_parent.return_value.get_private_key = AsyncMock()
        mock_parent.return_value.vehicles.createBluetooth.return_value = (
            bluetooth_vehicle
        )
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield bluetooth_vehicle, ble_lookup


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cover(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_legacy: AsyncMock,
) -> None:
    """Tests that the cover entities are correct."""

    entry = await setup_platform(hass, [Platform.COVER])
    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cover_alt(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
) -> None:
    """Tests that the cover entities are correct with alternate values."""

    mock_vehicle_data.return_value = VEHICLE_DATA_ALT
    entry = await setup_platform(hass, [Platform.COVER])
    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cover_none(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_vehicle_data: AsyncMock,
    mock_legacy: AsyncMock,
) -> None:
    """Tests that polling covers report unknown when coordinator data is null."""

    mock_vehicle_data.return_value = VEHICLE_DATA_NONE
    entry = await setup_platform(hass, [Platform.COVER])
    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cover_noscope(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_metadata: AsyncMock,
) -> None:
    """Tests that the cover entities are correct without scopes."""

    mock_metadata.return_value = METADATA_NOSCOPE
    entry = await setup_platform(hass, [Platform.COVER])
    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


@pytest.mark.parametrize(
    ("products", "metadata", "expected"),
    [
        pytest.param(PRODUCTS, METADATA, False, id="model3"),
        pytest.param(PRODUCTS_CYBERTRUCK, METADATA_CYBERTRUCK, True, id="cybertruck"),
    ],
)
async def test_cover_tonneau_model_gate(
    hass: HomeAssistant,
    mock_products: AsyncMock,
    mock_metadata: AsyncMock,
    products: dict,
    metadata: dict,
    expected: bool,
) -> None:
    """Tests that the tonneau cover is only created for a Cybertruck VIN."""

    mock_products.return_value = products
    mock_metadata.return_value = metadata
    await setup_platform(hass, [Platform.COVER])
    assert (hass.states.get("cover.test_tonneau") is not None) == expected


@pytest.mark.parametrize(
    ("firmware", "expected"),
    [
        pytest.param("2024.44.24", False, id="below_threshold"),
        pytest.param("2024.44.25", True, id="at_threshold"),
    ],
)
async def test_cover_tonneau_firmware_gate(
    hass: HomeAssistant,
    mock_products: AsyncMock,
    mock_metadata: AsyncMock,
    firmware: str,
    expected: bool,
) -> None:
    """Tests that the tonneau cover is only created on firmware >= 2024.44.25."""

    mock_products.return_value = PRODUCTS_CYBERTRUCK
    metadata = deepcopy(METADATA_CYBERTRUCK)
    metadata["vehicles"][CYBERTRUCK_VIN]["firmware"] = firmware
    mock_metadata.return_value = metadata

    await setup_platform(hass, [Platform.COVER])
    assert (hass.states.get("cover.test_tonneau") is not None) == expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cover_cybertruck(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_products: AsyncMock,
    mock_metadata: AsyncMock,
) -> None:
    """Tests that the cover entities are correct for a Cybertruck."""

    mock_products.return_value = PRODUCTS_CYBERTRUCK
    mock_metadata.return_value = METADATA_CYBERTRUCK
    entry = await setup_platform(hass, [Platform.COVER])
    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cover_tonneau_services(
    hass: HomeAssistant,
    mock_products: AsyncMock,
    mock_metadata: AsyncMock,
) -> None:
    """Tests that the tonneau cover commands work for a Cybertruck."""

    mock_products.return_value = PRODUCTS_CYBERTRUCK
    mock_metadata.return_value = METADATA_CYBERTRUCK
    await setup_platform(hass, [Platform.COVER])

    entity_id = "cover.test_tonneau"
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.open_tonneau",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once_with()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPEN

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.stop_tonneau",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.STOP,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once_with()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPEN

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.close_tonneau",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.CLOSE,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once_with()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.CLOSED


@pytest.mark.parametrize(("service", "command"), TONNEAU_SERVICES)
async def test_cover_tonneau_bluetooth(
    hass: HomeAssistant,
    ble_cybertruck: tuple[AsyncMock, MagicMock],
    service: str,
    command: str,
) -> None:
    """Tests that a Bluetooth-paired Cybertruck in range moves the tonneau locally."""
    bluetooth_vehicle, _ = ble_cybertruck
    getattr(bluetooth_vehicle, command).return_value = COMMAND_OK

    with patch(
        f"tesla_fleet_api.teslemetry.Vehicle.{command}", return_value=COMMAND_OK
    ) as cloud_command:
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: [TONNEAU_ENTITY_ID]},
            blocking=True,
        )

    getattr(bluetooth_vehicle, command).assert_awaited_once_with()
    cloud_command.assert_not_called()


@pytest.mark.parametrize(("service", "command"), TONNEAU_SERVICES)
async def test_cover_tonneau_bluetooth_out_of_range(
    hass: HomeAssistant,
    ble_cybertruck: tuple[AsyncMock, MagicMock],
    service: str,
    command: str,
) -> None:
    """Tests that a Bluetooth-paired Cybertruck out of range uses the cloud."""
    bluetooth_vehicle, ble_lookup = ble_cybertruck
    ble_lookup.return_value = None

    with patch(
        f"tesla_fleet_api.teslemetry.Vehicle.{command}", return_value=COMMAND_OK
    ) as cloud_command:
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: [TONNEAU_ENTITY_ID]},
            blocking=True,
        )

    cloud_command.assert_called_once_with()
    getattr(bluetooth_vehicle, command).assert_not_called()


@pytest.mark.parametrize(("service", "command"), TONNEAU_SERVICES)
async def test_cover_tonneau_bluetooth_failover(
    hass: HomeAssistant,
    ble_cybertruck: tuple[AsyncMock, MagicMock],
    service: str,
    command: str,
) -> None:
    """Tests that a failed Bluetooth tonneau command falls back to the cloud."""
    bluetooth_vehicle, _ = ble_cybertruck
    getattr(bluetooth_vehicle, command).side_effect = TimeoutError

    with patch(
        f"tesla_fleet_api.teslemetry.Vehicle.{command}", return_value=COMMAND_OK
    ) as cloud_command:
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: [TONNEAU_ENTITY_ID]},
            blocking=True,
        )

    getattr(bluetooth_vehicle, command).assert_awaited_once_with()
    cloud_command.assert_called_once_with()


async def test_cover_tonneau_streaming(
    hass: HomeAssistant,
    mock_products: AsyncMock,
    mock_metadata: AsyncMock,
    mock_add_listener: AsyncMock,
) -> None:
    """Tests that the tonneau cover reflects streamed position and percent."""

    mock_products.return_value = PRODUCTS_CYBERTRUCK
    mock_metadata.return_value = METADATA_CYBERTRUCK
    await setup_platform(hass, [Platform.COVER])

    entity_id = "cover.test_tonneau"
    mock_add_listener.send(
        {
            "vin": CYBERTRUCK_VIN,
            "data": {
                Signal.TONNEAU_POSITION: "TonneauPositionStateClosed",
                Signal.TONNEAU_OPEN_PERCENT: 0,
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    mock_add_listener.send(
        {
            "vin": CYBERTRUCK_VIN,
            "data": {
                Signal.TONNEAU_POSITION: "TonneauPositionStateFullyOpen",
                Signal.TONNEAU_OPEN_PERCENT: 100,
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_cover_services(
    hass: HomeAssistant,
    mock_legacy: AsyncMock,
) -> None:
    """Tests that the cover entities are correct."""

    await setup_platform(hass, [Platform.COVER])

    # Vent Windows
    entity_id = WINDOWS_ENTITY_ID
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.window_control",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPEN

        call.reset_mock()
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.CLOSE,
            {TargetKey.ENTITY_ID: [WINDOWS_ENTITY_ID]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.CLOSED

    # Charge Port Door
    entity_id = "cover.test_charge_port_door"
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.charge_port_door_open",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPEN

    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.charge_port_door_close",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.CLOSE,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.CLOSED

    # Frunk
    entity_id = "cover.test_frunk"
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.actuate_trunk",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPEN

    # Trunk
    entity_id = "cover.test_trunk"
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.actuate_trunk",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPEN

        call.reset_mock()
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.CLOSE,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.CLOSED

    # Sunroof
    entity_id = "cover.test_sunroof"
    with patch(
        "tesla_fleet_api.teslemetry.Vehicle.sun_roof_control",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPEN

        call.reset_mock()
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.STOP,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.OPEN

        call.reset_mock()
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.CLOSE,
            {TargetKey.ENTITY_ID: [entity_id]},
            blocking=True,
        )
        call.assert_called_once()
        state = hass.states.get(entity_id)
        assert state
        assert state.state == CoverState.CLOSED


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_legacy")
@pytest.mark.parametrize("response", COMMAND_ERRORS)
async def test_cover_command_errors(hass: HomeAssistant, response: dict) -> None:
    """Tests that vehicle command failures raise HomeAssistantError."""

    await setup_platform(hass, [Platform.COVER])

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.window_control",
            return_value=response,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [WINDOWS_ENTITY_ID]},
            blocking=True,
        )


@pytest.mark.usefixtures("mock_legacy")
@pytest.mark.parametrize("service", [CoverService.OPEN, CoverService.CLOSE])
async def test_cover_rear_trunk_unknown_polling(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    service: str,
) -> None:
    """Tests that a polled rear trunk in unknown state refuses to toggle."""

    mock_vehicle_data.return_value = VEHICLE_DATA_NONE
    await setup_platform(hass, [Platform.COVER])
    assert hass.states.get(TRUNK_ENTITY_ID).state == STATE_UNKNOWN

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.actuate_trunk",
            return_value=COMMAND_OK,
        ) as call,
        pytest.raises(ServiceValidationError) as error,
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: [TRUNK_ENTITY_ID]},
            blocking=True,
        )
    assert error.value.translation_key == "rear_trunk_state_unknown"
    call.assert_not_called()


@pytest.fixture
def mock_ble_vehicle() -> Generator[VehicleBluetooth]:
    """Back the paired vehicle with an in range VehicleBluetooth that never signs."""
    vehicle = VehicleBluetooth(MagicMock(), VIN, key=False, keepalive_interval=None)
    with (
        patch("homeassistant.components.teslemetry.helpers.TeslaBluetooth") as parent,
        # In range, so the router tries Bluetooth before the cloud.
        patch(
            "homeassistant.components.teslemetry.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
    ):
        parent.return_value.get_private_key = AsyncMock()
        parent.return_value.vehicles.createBluetooth.return_value = vehicle
        yield vehicle


@pytest.mark.parametrize(
    ("service", "closure_state", "expected"),
    [
        (CoverService.OPEN, ClosureState.OPEN, CoverState.OPEN),
        (CoverService.CLOSE, ClosureState.CLOSE, CoverState.CLOSED),
    ],
)
@pytest.mark.parametrize(
    "restored", [STATE_UNKNOWN, CoverState.OPEN, CoverState.CLOSED]
)
async def test_cover_rear_trunk_directional(
    hass: HomeAssistant,
    service: str,
    closure_state: ClosureState,
    expected: CoverState,
    restored: str,
) -> None:
    """Tests that a command protocol vehicle sends the directional closure in any state."""

    mock_restore_cache(hass, [State(TRUNK_ENTITY_ID, restored)])
    await setup_platform(hass, [Platform.COVER])
    assert hass.states.get(TRUNK_ENTITY_ID).state == restored

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.closure",
            return_value=COMMAND_OK,
        ) as closure,
        patch("tesla_fleet_api.teslemetry.Vehicle.actuate_trunk") as actuate_trunk,
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: [TRUNK_ENTITY_ID]},
            blocking=True,
        )
    closure.assert_called_once_with(rear_trunk=closure_state)
    actuate_trunk.assert_not_called()
    assert hass.states.get(TRUNK_ENTITY_ID).state == expected


@pytest.mark.usefixtures("enable_bluetooth", "mock_ble_vehicle")
@pytest.mark.parametrize(
    ("service", "command", "expected"),
    [
        (CoverService.OPEN, "open_rear_trunk", CoverState.OPEN),
        (CoverService.CLOSE, "close_rear_trunk", CoverState.CLOSED),
    ],
)
@pytest.mark.parametrize(
    "restored", [STATE_UNKNOWN, CoverState.OPEN, CoverState.CLOSED]
)
async def test_cover_rear_trunk_bluetooth(
    hass: HomeAssistant,
    restored: str,
    service: str,
    command: str,
    expected: CoverState,
) -> None:
    """Tests that a Bluetooth paired vehicle sends the directional command in any state."""

    mock_restore_cache(hass, [State(TRUNK_ENTITY_ID, restored)])
    await setup_ble_platform(hass, [Platform.COVER])

    with (
        patch(
            f"tesla_fleet_api.tesla.vehicle.bluetooth.VehicleBluetooth.{command}",
            return_value=COMMAND_OK,
        ) as call,
        patch("tesla_fleet_api.teslemetry.Vehicle.actuate_trunk") as actuate_trunk,
        patch("tesla_fleet_api.teslemetry.Vehicle.closure") as closure,
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: [TRUNK_ENTITY_ID]},
            blocking=True,
        )
    call.assert_called_once_with()
    actuate_trunk.assert_not_called()
    closure.assert_not_called()
    assert hass.states.get(TRUNK_ENTITY_ID).state == expected


@pytest.mark.usefixtures("enable_bluetooth", "mock_ble_vehicle")
@pytest.mark.parametrize(
    ("service", "command", "closure_state", "expected"),
    [
        (CoverService.OPEN, "open_rear_trunk", ClosureState.OPEN, CoverState.OPEN),
        (
            CoverService.CLOSE,
            "close_rear_trunk",
            ClosureState.CLOSE,
            CoverState.CLOSED,
        ),
    ],
)
async def test_cover_rear_trunk_bluetooth_cloud_failover(
    hass: HomeAssistant,
    service: str,
    command: str,
    closure_state: ClosureState,
    expected: CoverState,
) -> None:
    """Tests that a Bluetooth transport failure sends the directional closure over the cloud."""

    await setup_ble_platform(hass, [Platform.COVER])

    with (
        patch(
            f"tesla_fleet_api.tesla.vehicle.bluetooth.VehicleBluetooth.{command}",
            side_effect=BluetoothTransportError,
        ) as call,
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.closure",
            return_value=COMMAND_OK,
        ) as closure,
        patch("tesla_fleet_api.teslemetry.Vehicle.actuate_trunk") as actuate_trunk,
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: [TRUNK_ENTITY_ID]},
            blocking=True,
        )
    call.assert_called_once_with()
    closure.assert_called_once_with(rear_trunk=closure_state)
    actuate_trunk.assert_not_called()
    assert hass.states.get(TRUNK_ENTITY_ID).state == expected


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_legacy")
async def test_cover_command_exception(hass: HomeAssistant) -> None:
    """Tests that a command SDK exception raises HomeAssistantError."""

    await setup_platform(hass, [Platform.COVER])

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.window_control",
            side_effect=InvalidCommand,
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            COVER_DOMAIN,
            CoverService.OPEN,
            {TargetKey.ENTITY_ID: [WINDOWS_ENTITY_ID]},
            blocking=True,
        )


async def test_cover_streaming(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    mock_add_listener: AsyncMock,
) -> None:
    """Tests that the binary sensor entities with streaming are correct."""

    entry = await setup_platform(hass, [Platform.COVER])

    # Stream update
    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.FD_WINDOW: "WindowStateClosed",
                Signal.FP_WINDOW: "WindowStateClosed",
                Signal.RD_WINDOW: "WindowStateClosed",
                Signal.RP_WINDOW: "WindowStateClosed",
                Signal.CHARGE_PORT_DOOR_OPEN: False,
                Signal.DOOR_STATE: {
                    "DoorState": {
                        "DriverFront": False,
                        "DriverRear": False,
                        "PassengerFront": False,
                        "PassengerRear": False,
                        "TrunkFront": False,
                        "TrunkRear": False,
                    }
                },
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    # Reload the entry
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    # Assert the entities restored their values with concrete assertions
    assert hass.states.get(WINDOWS_ENTITY_ID).state == CoverState.CLOSED
    assert hass.states.get("cover.test_charge_port_door").state == CoverState.CLOSED
    # Frunk and trunk don't get closed state from stream, they show unknown
    assert hass.states.get("cover.test_frunk").state == "unknown"
    assert hass.states.get("cover.test_trunk").state == "unknown"

    # Send some alternative data with everything open
    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.FD_WINDOW: "WindowStateOpened",
                Signal.FP_WINDOW: "WindowStateOpened",
                Signal.RD_WINDOW: "WindowStateOpened",
                Signal.RP_WINDOW: "WindowStateOpened",
                Signal.CHARGE_PORT_DOOR_OPEN: False,
                Signal.DOOR_STATE: {
                    "DoorState": {
                        "DriverFront": True,
                        "DriverRear": True,
                        "PassengerFront": True,
                        "PassengerRear": True,
                        "TrunkFront": True,
                        "TrunkRear": True,
                    }
                },
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    # Assert the entities get new values with concrete assertions
    assert hass.states.get(WINDOWS_ENTITY_ID).state == CoverState.OPEN
    # Charge port door doesn't change with CHARGE_PORT_DOOR_OPEN: False
    assert hass.states.get("cover.test_charge_port_door").state == CoverState.CLOSED
    # Frunk and trunk still show unknown (DOOR_STATE doesn't contain trunk state info)
    assert hass.states.get("cover.test_frunk").state == "unknown"
    assert hass.states.get("cover.test_trunk").state == "unknown"

    # Send some alternative data with everything unknown
    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {
                Signal.FD_WINDOW: "WindowStateUnknown",
                Signal.FP_WINDOW: "WindowStateUnknown",
                Signal.RD_WINDOW: "WindowStateUnknown",
                Signal.RP_WINDOW: "WindowStateUnknown",
                Signal.CHARGE_PORT_DOOR_OPEN: None,
                Signal.DOOR_STATE: {
                    "DoorState": {
                        "DriverFront": None,
                        "DriverRear": None,
                        "PassengerFront": None,
                        "PassengerRear": None,
                        "TrunkFront": None,
                        "TrunkRear": None,
                    }
                },
            },
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    # Assert the entities get values with concrete assertions
    # Windows stay open when unknown because of previous state restoration
    assert hass.states.get(WINDOWS_ENTITY_ID).state == CoverState.OPEN
    assert hass.states.get("cover.test_charge_port_door").state == "unknown"
    assert hass.states.get("cover.test_frunk").state == "unknown"
    assert hass.states.get("cover.test_trunk").state == "unknown"


@pytest.mark.parametrize(
    ("restored_state", "extra_data", "expected_state", "expected_extra_data"),
    [
        pytest.param(
            CoverState.CLOSED,
            {"fd": True, "fp": True, "rd": True, "rp": True},
            CoverState.CLOSED,
            {"fd": True, "fp": True, "rd": True, "rp": True},
            id="closed",
        ),
        pytest.param(
            CoverState.OPEN,
            {"fd": False, "fp": True, "rd": True, "rp": True},
            CoverState.CLOSED,
            {"fd": True, "fp": True, "rd": True, "rp": True},
            id="open_window_closes",
        ),
        pytest.param(
            CoverState.OPEN,
            {"fd": False, "fp": False, "rd": True, "rp": True},
            CoverState.OPEN,
            {"fd": True, "fp": False, "rd": True, "rp": True},
            id="other_window_still_open",
        ),
        pytest.param(
            CoverState.CLOSED,
            None,
            CoverState.CLOSED,
            {"fd": True, "fp": True, "rd": True, "rp": True},
            id="no_extra_data_closed",
        ),
        pytest.param(
            CoverState.OPEN,
            None,
            STATE_UNKNOWN,
            {"fd": True, "fp": None, "rd": None, "rp": None},
            id="no_extra_data_open",
        ),
    ],
)
async def test_cover_streaming_windows_restore(
    hass: HomeAssistant,
    mock_add_listener: AsyncMock,
    restored_state: CoverState,
    extra_data: dict[str, bool] | None,
    expected_state: str,
    expected_extra_data: dict[str, bool | None],
) -> None:
    """Tests the windows cover restores its per-window state."""

    mock_restore_cache_with_extra_data(
        hass, ((State(WINDOWS_ENTITY_ID, restored_state), extra_data),)
    )

    await setup_platform(hass, [Platform.COVER])
    assert hass.states.get(WINDOWS_ENTITY_ID).state == restored_state

    mock_add_listener.send(
        {
            "vin": VEHICLE_DATA_ALT["response"]["vin"],
            "data": {Signal.FD_WINDOW: "WindowStateClosed"},
            "createdAt": "2024-10-04T10:45:17.537Z",
        }
    )
    await hass.async_block_till_done()

    assert hass.states.get(WINDOWS_ENTITY_ID).state == expected_state
    stored_states = {
        stored.state.entity_id: stored
        for stored in async_get_restore_state(hass).async_get_stored_states()
    }
    assert stored_states[WINDOWS_ENTITY_ID].extra_data.as_dict() == expected_extra_data
