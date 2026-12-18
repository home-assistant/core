"""Tests for homekit_controller init."""

from collections.abc import Callable
from datetime import timedelta
import pathlib
from unittest.mock import patch

from aiohomekit import AccessoryNotFoundError
from aiohomekit.model import Accessory, Transport
from aiohomekit.model.characteristics import CharacteristicsTypes
from aiohomekit.model.services import Service, ServicesTypes
from aiohomekit.testing import FakeController, FakePairing
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.homekit_controller.const import (
    DEBOUNCE_COOLDOWN,
    ENTITY_MAP,
    KNOWN_DEVICES,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, STATE_OFF, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

from .common import (
    Helper,
    setup_accessories_from_file,
    setup_test_accessories,
    setup_test_accessories_with_controller,
    setup_test_component,
)

FIXTURES_DIR = pathlib.Path(__file__).parent / "fixtures"
FIXTURES = [path.relative_to(FIXTURES_DIR) for path in FIXTURES_DIR.glob("*.json")]

ALIVE_DEVICE_NAME = "testdevice"
ALIVE_DEVICE_ENTITY_ID = "light.testdevice"


def create_motion_sensor_service(accessory: Accessory) -> None:
    """Define motion characteristics as per page 225 of HAP spec."""
    service = accessory.add_service(ServicesTypes.MOTION_SENSOR)
    cur_state = service.add_char(CharacteristicsTypes.MOTION_DETECTED)
    cur_state.value = 0


async def test_unload_on_stop(
    hass: HomeAssistant, get_next_aid: Callable[[], int]
) -> None:
    """Test async_unload is called on stop."""
    await setup_test_component(hass, get_next_aid(), create_motion_sensor_service)
    with patch(
        "homeassistant.components.homekit_controller.HKDevice.async_unload"
    ) as async_unlock_mock:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()

    assert async_unlock_mock.called


async def test_async_remove_entry(
    hass: HomeAssistant, get_next_aid: Callable[[], int]
) -> None:
    """Test unpairing a component."""
    helper = await setup_test_component(
        hass, get_next_aid(), create_motion_sensor_service
    )
    controller = helper.pairing.controller

    hkid = "00:00:00:00:00:00"

    assert len(controller.pairings) == 1

    assert hkid in hass.data[ENTITY_MAP].storage_data

    # Remove it via config entry and number of pairings should go down
    await hass.config_entries.async_remove(helper.config_entry.entry_id)
    assert len(controller.pairings) == 0

    assert hkid not in hass.data[ENTITY_MAP].storage_data


def create_alive_service(accessory: Accessory) -> Service:
    """Create a service to validate we can only remove dead devices."""
    service = accessory.add_service(ServicesTypes.LIGHTBULB, name=ALIVE_DEVICE_NAME)
    service.add_char(CharacteristicsTypes.ON)
    return service


async def test_device_remove_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
    get_next_aid: Callable[[], int],
) -> None:
    """Test we can only remove a device that no longer exists."""
    assert await async_setup_component(hass, "config", {})
    helper: Helper = await setup_test_component(
        hass, get_next_aid(), create_alive_service
    )
    config_entry = helper.config_entry

    entity = entity_registry.entities[ALIVE_DEVICE_ENTITY_ID]

    live_device_entry = device_registry.async_get(entity.device_id)
    client = await hass_ws_client(hass)
    response = await client.remove_device(live_device_entry.id)
    assert not response["success"]

    dead_device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("homekit_controller:accessory-id", "E9:88:E7:B8:B4:40:aid:1")},
    )
    response = await client.remove_device(dead_device_entry.id)
    assert response["success"]


async def test_device_remove_child_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test we can't remove the child device of a service that still exists."""
    assert await async_setup_component(hass, "config", {})
    accessories = await setup_accessories_from_file(hass, "connectsense.json")
    config_entry, _ = await setup_test_accessories(hass, accessories)
    child_devices = dr.async_child_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )
    assert len(child_devices) == 2

    client = await hass_ws_client(hass)
    response = await client.remove_device(child_devices[0].id)

    assert not response["success"]
    assert entity_registry.async_get("switch.inwall_outlet_0394de_outlet_a")
    assert entity_registry.async_get("switch.inwall_outlet_0394de_outlet_b")


async def test_offline_device_raises(
    hass: HomeAssistant, get_next_aid: Callable[[], int], controller
) -> None:
    """Test an offline device raises ConfigEntryNotReady."""

    is_connected = False
    aid = get_next_aid()

    class OfflineFakePairing(FakePairing):
        """Fake pairing that can flip is_connected."""

        @property
        def is_connected(self):
            nonlocal is_connected
            return is_connected

        @property
        def is_available(self):
            return self.is_connected

        async def async_populate_accessories_state(self, *args, **kwargs):
            nonlocal is_connected
            if not is_connected:
                raise AccessoryNotFoundError("any")
            await super().async_populate_accessories_state(*args, **kwargs)

        async def get_characteristics(self, chars, *args, **kwargs):
            nonlocal is_connected
            if not is_connected:
                raise AccessoryNotFoundError("any")
            return {}

    accessory = Accessory.create_with_info(
        aid, "TestDevice", "example.com", "Test", "0001", "0.1"
    )
    create_alive_service(accessory)

    with patch("aiohomekit.testing.FakePairing", OfflineFakePairing):
        config_entry, _ = await setup_test_accessories_with_controller(
            hass, [accessory], controller
        )
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY

    is_connected = True

    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("light.testdevice").state == STATE_OFF


@pytest.mark.usefixtures("fake_ble_discovery")
async def test_ble_device_only_checks_is_available(
    hass: HomeAssistant, get_next_aid: Callable[[], int], controller
) -> None:
    """Test a BLE device only checks is_available."""

    is_available = False
    aid = get_next_aid()

    class FakeBLEPairing(FakePairing):
        """Fake BLE pairing that can flip is_available."""

        @property
        def transport(self):
            return Transport.BLE

        @property
        def is_connected(self):
            return False

        @property
        def is_available(self):
            nonlocal is_available
            return is_available

        async def async_populate_accessories_state(self, *args, **kwargs):
            nonlocal is_available
            if not is_available:
                raise AccessoryNotFoundError("any")
            await super().async_populate_accessories_state(*args, **kwargs)

        async def get_characteristics(self, chars, *args, **kwargs):
            nonlocal is_available
            if not is_available:
                raise AccessoryNotFoundError("any")
            return {}

    accessory = Accessory.create_with_info(
        aid, "TestDevice", "example.com", "Test", "0001", "0.1"
    )
    create_alive_service(accessory)

    with patch("aiohomekit.testing.FakePairing", FakeBLEPairing):
        config_entry, _ = await setup_test_accessories_with_controller(
            hass, [accessory], controller
        )
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY

    is_available = True

    async_fire_time_changed(hass, utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("light.testdevice").state == STATE_OFF

    is_available = False
    async_fire_time_changed(hass, utcnow() + timedelta(hours=1))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("light.testdevice").state == STATE_UNAVAILABLE

    is_available = True
    async_fire_time_changed(hass, utcnow() + timedelta(hours=1))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("light.testdevice").state == STATE_OFF


@pytest.mark.usefixtures("fake_ble_discovery", "fake_ble_pairing")
async def test_ble_device_populates_connections(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    get_next_aid: Callable[[], int],
    controller,
) -> None:
    """Test a BLE device populates connections in the device registry."""
    aid = get_next_aid()

    accessory = Accessory.create_with_info(
        aid, "TestDevice", "example.com", "Test", "0001", "0.1"
    )
    create_alive_service(accessory)

    config_entry, _ = await setup_test_accessories_with_controller(
        hass, [accessory], controller
    )
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert (
        device_registry.async_get_device_by_connection(
            ("bluetooth", "AA:BB:CC:DD:EE:FF"), config_entry.entry_id
        )
        is not None
    )


@pytest.mark.parametrize("example", FIXTURES, ids=lambda val: str(val.stem))
async def test_snapshots(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
    example: str,
) -> None:
    """Detect regressions in enumerating accessory DB and building entities."""
    accessories = await setup_accessories_from_file(hass, example)
    config_entry, _ = await setup_test_accessories(hass, accessories)

    registry_devices: list[dr.AnyDeviceEntry] = []
    for device in sorted(
        dr.async_entries_for_config_entry(device_registry, config_entry.entry_id),
        key=lambda device: device.name,
    ):
        registry_devices.append(device)
        registry_devices.extend(
            sorted(
                dr.async_entries_for_parent_device(device_registry, device.id),
                key=lambda child_device: child_device.name or "",
            )
        )

    devices = []

    for device in registry_devices:
        entities = []

        registry_entities = er.async_entries_for_device(
            entity_registry,
            device_id=device.id,
            include_disabled_entities=True,
        )
        registry_entities.sort(key=lambda entity: entity.entity_id)

        for entity_entry in registry_entities:
            state_dict = None
            if state := hass.states.get(entity_entry.entity_id):
                state_dict = dict(state.as_dict())
                state_dict.pop("context", None)
                state_dict.pop("last_changed", None)
                state_dict.pop("last_reported", None)
                state_dict.pop("last_updated", None)

                state_dict["attributes"] = dict(state_dict["attributes"])
                state_dict["attributes"].pop("access_token", None)
                state_dict["attributes"].pop("entity_picture", None)

            entities.append({"entry": entity_entry, "state": state_dict})

        devices.append({"device": device, "entities": entities})

    assert snapshot == devices


@pytest.mark.usefixtures("fake_ble_discovery", "fake_ble_pairing")
async def test_ble_device_polls_after_reload(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test a BLE device is polled again after its entry is reloaded."""
    accessory = Accessory.create_with_info(
        1, "TestDevice", "example.com", "Test", "0001", "0.1"
    )
    create_alive_service(accessory)
    config_entry, pairing = await setup_test_accessories_with_controller(
        hass, [accessory], controller
    )

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    with patch.object(
        pairing, "get_characteristics", wraps=pairing.get_characteristics
    ) as mock_get_characteristics:
        # The poll requests a debounced update, which runs after its cooldown
        async_fire_time_changed(hass, utcnow() + pairing.poll_interval)
        await hass.async_block_till_done()
        async_fire_time_changed(
            hass,
            utcnow() + pairing.poll_interval + timedelta(seconds=DEBOUNCE_COOLDOWN),
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_get_characteristics.assert_called()


async def test_connection_in_runtime_data_and_known_devices(
    hass: HomeAssistant, get_next_aid: Callable[[], int]
) -> None:
    """Test the connection is in runtime_data and still in KNOWN_DEVICES."""
    helper: Helper = await setup_test_component(
        hass, get_next_aid(), create_alive_service
    )
    config_entry = helper.config_entry
    hkid = config_entry.data["AccessoryPairingID"]

    assert hass.data[KNOWN_DEVICES][hkid] is config_entry.runtime_data


async def test_device_remove_refused_when_entry_not_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    get_next_aid: Callable[[], int],
) -> None:
    """Test removing a device is refused, not crashing, while the entry is unloaded."""
    assert await async_setup_component(hass, "config", {})
    helper: Helper = await setup_test_component(
        hass, get_next_aid(), create_alive_service
    )
    config_entry = helper.config_entry
    dead_device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("homekit_controller:accessory-id", "E9:88:E7:B8:B4:40:aid:1")},
    )

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    client = await hass_ws_client(hass)
    response = await client.remove_device(dead_device_entry.id)
    assert not response["success"]
