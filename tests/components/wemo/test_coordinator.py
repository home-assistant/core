"""Tests for wemo_device.py."""

import asyncio
from collections.abc import Generator
from dataclasses import asdict
from datetime import timedelta
from unittest.mock import _Call, call, create_autospec, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_get_device_automations,
)
from pytest_homeassistant.typing import WebSocketGenerator
import pywemo
from pywemo.exceptions import ActionException, PyWeMoException
from pywemo.subscribe import EVENT_TYPE_LONG_PRESS

from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.wemo import CONF_DISCOVERY, CONF_STATIC
from homeassistant.components.wemo.const import DOMAIN, WEMO_SUBSCRIPTION_EVENT
from homeassistant.components.wemo.coordinator import Options, async_get_coordinator
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import utcnow

from .conftest import MOCK_FIRMWARE_VERSION, MOCK_HOST, MOCK_SERIAL_NUMBER

DLI_HOST = "pwr01.example.com"
DLI_SERIAL_PREFIX = "22a8a2a9"


@pytest.fixture
def pywemo_model():
    """Pywemo LightSwitch models use the switch platform."""
    return "LightSwitchLongPress"


async def test_async_register_device_longpress_fails(
    hass: HomeAssistant, pywemo_device, device_registry: dr.DeviceRegistry
) -> None:
    """Device is still registered if ensure_long_press_virtual_device fails."""
    with patch.object(pywemo_device, "ensure_long_press_virtual_device") as elp:
        elp.side_effect = PyWeMoException
        assert await async_setup_component(
            hass,
            DOMAIN,
            {
                DOMAIN: {
                    CONF_DISCOVERY: False,
                    CONF_STATIC: [MOCK_HOST],
                },
            },
        )
        await hass.async_block_till_done()
    device_entries = list(device_registry.devices)
    assert len(device_entries) == 1
    device = async_get_coordinator(hass, device_entries[0].id)
    assert device.supports_long_press is False


async def test_long_press_event(
    hass: HomeAssistant, pywemo_registry, wemo_entity
) -> None:
    """Device fires a long press event."""
    device = async_get_coordinator(hass, wemo_entity.device_id)
    got_event = asyncio.Event()
    event_data = {}

    @callback
    def async_event_received(event):
        nonlocal event_data
        event_data = event.data
        got_event.set()

    hass.bus.async_listen_once(WEMO_SUBSCRIPTION_EVENT, async_event_received)

    await hass.async_add_executor_job(
        pywemo_registry.callbacks[device.wemo.name],
        device.wemo,
        EVENT_TYPE_LONG_PRESS,
        "testing_params",
    )

    async with asyncio.timeout(8):
        await got_event.wait()

    assert event_data == {
        "device_id": wemo_entity.device_id,
        "name": device.wemo.name,
        "params": "testing_params",
        "type": EVENT_TYPE_LONG_PRESS,
        "unique_id": device.wemo.serial_number,
    }


async def test_subscription_callback(
    hass: HomeAssistant, pywemo_registry, wemo_entity
) -> None:
    """Device processes a registry subscription callback."""
    device = async_get_coordinator(hass, wemo_entity.device_id)
    device.last_update_success = False

    got_callback = asyncio.Event()

    @callback
    def async_received_callback():
        got_callback.set()

    device.async_add_listener(async_received_callback)

    await hass.async_add_executor_job(
        pywemo_registry.callbacks[device.wemo.name], device.wemo, "", ""
    )

    async with asyncio.timeout(8):
        await got_callback.wait()
    assert device.last_update_success


async def test_subscription_update_action_exception(
    hass: HomeAssistant, pywemo_device, wemo_entity
) -> None:
    """Device handles ActionException on get_state properly."""
    device = async_get_coordinator(hass, wemo_entity.device_id)
    device.last_update_success = True

    pywemo_device.subscription_update.return_value = False
    pywemo_device.get_state.reset_mock()
    pywemo_device.get_state.side_effect = ActionException
    await hass.async_add_executor_job(
        device.subscription_callback, pywemo_device, "", ""
    )
    await hass.async_block_till_done()

    pywemo_device.get_state.assert_called_once_with(True)
    assert device.last_update_success is False
    assert isinstance(device.last_exception, UpdateFailed)


async def test_subscription_update_exception(
    hass: HomeAssistant, pywemo_device, wemo_entity
) -> None:
    """Device handles Exception on get_state properly."""
    device = async_get_coordinator(hass, wemo_entity.device_id)
    device.last_update_success = True

    pywemo_device.subscription_update.return_value = False
    pywemo_device.get_state.reset_mock()
    pywemo_device.get_state.side_effect = Exception
    await hass.async_add_executor_job(
        device.subscription_callback, pywemo_device, "", ""
    )
    await hass.async_block_till_done()

    pywemo_device.get_state.assert_called_once_with(True)
    assert device.last_update_success is False
    assert isinstance(device.last_exception, Exception)


async def test_async_update_data_subscribed(
    hass: HomeAssistant, pywemo_registry, pywemo_device, wemo_entity
) -> None:
    """No update happens when the device is subscribed."""
    device = async_get_coordinator(hass, wemo_entity.device_id)
    pywemo_registry.is_subscribed.return_value = True
    pywemo_device.get_state.reset_mock()
    await device._async_update_data()
    pywemo_device.get_state.assert_not_called()


async def test_device_info(
    hass: HomeAssistant, wemo_entity, device_registry: dr.DeviceRegistry
) -> None:
    """Verify the DeviceInfo data is set properly."""
    device_entries = list(device_registry.devices)

    assert len(device_entries) == 1
    assert device_entries[0].connections == {
        ("upnp", f"uuid:LightSwitch-1_0-{MOCK_SERIAL_NUMBER}")
    }
    assert device_entries[0].manufacturer == "Belkin"
    assert device_entries[0].model == "LightSwitch"
    assert device_entries[0].model_id == "LightSwitch"
    assert device_entries[0].sw_version == MOCK_FIRMWARE_VERSION


@pytest.fixture
def pywemo_dli_sockets() -> Generator[list[pywemo.WeMoDevice]]:
    """Fixture for the emulated sockets of a Digital Loggers power switch."""
    sockets = []
    for index in range(8):
        socket = create_autospec(pywemo.Switch, instance=True)
        socket.host = DLI_HOST
        socket.port = 49153 + index
        socket.name = f"Outlet {index + 1}"
        socket.serial_number = f"{DLI_SERIAL_PREFIX}{index}"
        socket.model_name = "DLI emulated Belkin Socket"
        socket.model = ""
        socket.udn = f"uuid:Socket-1_0-{socket.serial_number}"
        socket.firmware_version = ""
        socket.get_state.return_value = 0
        socket.supports_long_press.return_value = False
        sockets.append(socket)
    by_url = {
        f"http://{DLI_HOST}:{socket.port}/setup.xml": socket for socket in sockets
    }
    with (
        patch(
            "pywemo.setup_url_for_address",
            side_effect=lambda host, port: f"http://{host}:{port}/setup.xml",
        ),
        patch("pywemo.discovery.device_from_description", side_effect=by_url.get),
    ):
        yield sockets


async def _async_setup_dli_sockets(
    hass: HomeAssistant, sockets: list[pywemo.WeMoDevice]
) -> None:
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                CONF_DISCOVERY: False,
                CONF_STATIC: [f"{DLI_HOST}:{socket.port}" for socket in sockets],
            },
        },
    )
    await hass.async_block_till_done()


def _assert_dli_socket_devices(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    sockets: list[pywemo.WeMoDevice],
    power_switch: dr.DeviceEntry,
) -> None:
    for socket in sockets:
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, socket.serial_number), power_switch.config_entry_id
        )
        assert device is not None
        assert device.name == socket.name
        assert device.via_device_id == power_switch.id
        assert device.connections == {(dr.CONNECTION_UPNP, socket.udn)}
        assert device.configuration_url == f"http://{DLI_HOST}"
        entity_id = entity_registry.async_get_entity_id(
            Platform.SWITCH, DOMAIN, socket.serial_number
        )
        assert entity_id is not None
        assert entity_registry.async_get(entity_id).device_id == device.id
        assert async_get_coordinator(hass, device.id).wemo is socket


async def test_dli_device_per_socket(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    pywemo_dli_sockets: list[pywemo.WeMoDevice],
) -> None:
    """Each emulated socket gets a device below its Digital Loggers power switch."""
    await _async_setup_dli_sockets(hass, pywemo_dli_sockets)

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    power_switch = device_registry.async_get_device_by_identifier(
        (DOMAIN, DLI_SERIAL_PREFIX), entry.entry_id
    )
    assert power_switch is not None
    assert power_switch.name == DLI_HOST
    assert power_switch.configuration_url == f"http://{DLI_HOST}"
    assert power_switch.connections == set()
    assert len(device_registry.devices) == len(pywemo_dli_sockets) + 1
    _assert_dli_socket_devices(
        hass, device_registry, entity_registry, pywemo_dli_sockets, power_switch
    )

    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "old_identifiers",
    [
        pytest.param({(DOMAIN, DLI_SERIAL_PREFIX)}, id="power_switch"),
        pytest.param(
            {(DOMAIN, DLI_SERIAL_PREFIX), (DOMAIN, f"{DLI_SERIAL_PREFIX}0")},
            id="merged_into_socket_device",
        ),
    ],
)
async def test_dli_sockets_moved_off_power_switch(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    pywemo_dli_sockets: list[pywemo.WeMoDevice],
    old_identifiers: set[tuple[str, str]],
) -> None:
    """Sockets registered on a shared power switch device get their own devices."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    old_device = device_registry.async_get_or_create_from_info(
        config_entry_id=entry.entry_id,
        device_info=DeviceInfo(
            connections={
                (dr.CONNECTION_UPNP, socket.udn) for socket in pywemo_dli_sockets
            },
            identifiers=old_identifiers,
            name=pywemo_dli_sockets[-1].name,
        ),
    )
    device_registry.async_update_device(old_device.id, name_by_user="pwr01")
    for socket in pywemo_dli_sockets:
        entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            socket.serial_number,
            config_entry=entry,
            device_id=old_device.id,
            original_name=socket.name,
        )

    await _async_setup_dli_sockets(hass, pywemo_dli_sockets)

    power_switch = device_registry.async_get(old_device.id)
    assert power_switch is not None
    assert power_switch.name_by_user == "pwr01"
    assert power_switch.connections == set()
    assert power_switch.identifiers == {(DOMAIN, DLI_SERIAL_PREFIX)}
    _assert_dli_socket_devices(
        hass, device_registry, entity_registry, pywemo_dli_sockets, power_switch
    )


async def test_dli_sockets_moved_off_power_switch_keep_settings(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    label_registry: lr.LabelRegistry,
    pywemo_dli_sockets: list[pywemo.WeMoDevice],
) -> None:
    """New socket devices get the area and labels of the shared device."""
    office = area_registry.async_create("Office")
    garage = area_registry.async_create("Garage")
    label = label_registry.async_create("Rack")
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    old_device = device_registry.async_get_or_create_from_info(
        config_entry_id=entry.entry_id,
        device_info=DeviceInfo(
            connections={
                (dr.CONNECTION_UPNP, socket.udn) for socket in pywemo_dli_sockets
            },
            identifiers={(DOMAIN, DLI_SERIAL_PREFIX)},
        ),
    )
    device_registry.async_update_device(
        old_device.id, area_id=office.id, labels={label.label_id}
    )
    existing_socket = pywemo_dli_sockets[1]
    existing_device = device_registry.async_get_or_create_from_info(
        config_entry_id=entry.entry_id,
        device_info=DeviceInfo(identifiers={(DOMAIN, existing_socket.serial_number)}),
    )
    device_registry.async_update_device(existing_device.id, area_id=garage.id)

    await _async_setup_dli_sockets(hass, pywemo_dli_sockets)

    for socket in (
        socket for socket in pywemo_dli_sockets if socket is not existing_socket
    ):
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, socket.serial_number), entry.entry_id
        )
        assert device.area_id == office.id
        assert device.labels == {label.label_id}
    existing_device = device_registry.async_get(existing_device.id)
    assert existing_device.area_id == garage.id
    assert existing_device.labels == set()


async def test_dli_sockets_moved_off_disabled_power_switch(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    pywemo_dli_sockets: list[pywemo.WeMoDevice],
) -> None:
    """New socket devices stay disabled when the shared device was disabled."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    old_device = device_registry.async_get_or_create_from_info(
        config_entry_id=entry.entry_id,
        device_info=DeviceInfo(
            connections={
                (dr.CONNECTION_UPNP, socket.udn) for socket in pywemo_dli_sockets
            },
            identifiers={(DOMAIN, DLI_SERIAL_PREFIX)},
        ),
    )
    for socket in pywemo_dli_sockets:
        entity_registry.async_get_or_create(
            Platform.SWITCH,
            DOMAIN,
            socket.serial_number,
            config_entry=entry,
            device_id=old_device.id,
            original_name=socket.name,
        )
    device_registry.async_update_device(
        old_device.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()

    await _async_setup_dli_sockets(hass, pywemo_dli_sockets)

    for socket in pywemo_dli_sockets:
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, socket.serial_number), entry.entry_id
        )
        assert device.disabled_by is dr.DeviceEntryDisabler.USER
        entity_id = entity_registry.async_get_entity_id(
            Platform.SWITCH, DOMAIN, socket.serial_number
        )
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry.device_id == device.id
        assert entity_entry.disabled_by is er.RegistryEntryDisabler.DEVICE


async def test_dli_power_switch_device_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    pywemo_dli_sockets: list[pywemo.WeMoDevice],
) -> None:
    """The power switch device has no triggers."""
    await _async_setup_dli_sockets(hass, pywemo_dli_sockets)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    power_switch = device_registry.async_get_device_by_identifier(
        (DOMAIN, DLI_SERIAL_PREFIX), entry.entry_id
    )

    assert (
        await async_get_device_automations(
            hass, DeviceAutomationType.TRIGGER, power_switch.id
        )
        == []
    )


async def test_remove_stale_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    pywemo_dli_sockets: list[pywemo.WeMoDevice],
) -> None:
    """Only devices no discovered WeMo device uses can be removed."""
    assert await async_setup_component(hass, "config", {})
    await _async_setup_dli_sockets(hass, pywemo_dli_sockets)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    power_switch = device_registry.async_get_device_by_identifier(
        (DOMAIN, DLI_SERIAL_PREFIX), entry.entry_id
    )
    socket_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, pywemo_dli_sockets[0].serial_number), entry.entry_id
    )
    stale_device = device_registry.async_get_or_create_from_info(
        config_entry_id=entry.entry_id,
        device_info=DeviceInfo(identifiers={(DOMAIN, "stale")}),
    )
    client = await hass_ws_client(hass)

    assert not (await client.remove_device(power_switch.id))["success"]
    assert not (await client.remove_device(socket_device.id))["success"]
    assert (await client.remove_device(stale_device.id))["success"]
    assert device_registry.async_get(stale_device.id) is None


async def test_remove_device_unloaded_entry(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    pywemo_dli_sockets: list[pywemo.WeMoDevice],
) -> None:
    """Devices can be removed while the config entry is unloaded."""
    assert await async_setup_component(hass, "config", {})
    await _async_setup_dli_sockets(hass, pywemo_dli_sockets)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    socket_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, pywemo_dli_sockets[0].serial_number), entry.entry_id
    )
    assert await hass.config_entries.async_unload(entry.entry_id)
    client = await hass_ws_client(hass)

    assert (await client.remove_device(socket_device.id))["success"]


@pytest.mark.parametrize(
    "state",
    [ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.UNLOAD_IN_PROGRESS],
)
async def test_remove_device_in_use_while_entry_in_transition(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    pywemo_dli_sockets: list[pywemo.WeMoDevice],
    state: ConfigEntryState,
) -> None:
    """Devices with a coordinator can't be removed while the entry sets up or unloads."""
    assert await async_setup_component(hass, "config", {})
    await _async_setup_dli_sockets(hass, pywemo_dli_sockets)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    socket_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, pywemo_dli_sockets[0].serial_number), entry.entry_id
    )
    entry._async_set_state(hass, state, None)
    client = await hass_ws_client(hass)

    assert not (await client.remove_device(socket_device.id))["success"]
    assert device_registry.async_get(socket_device.id) is not None


async def test_options_enable_subscription_false(
    hass: HomeAssistant, pywemo_registry, pywemo_device, wemo_entity
) -> None:
    """Test setting Options.enable_subscription = False."""
    config_entry = hass.config_entries.async_get_entry(wemo_entity.config_entry_id)
    assert hass.config_entries.async_update_entry(
        config_entry,
        options=asdict(Options(enable_subscription=False, enable_long_press=False)),
    )
    await hass.async_block_till_done()
    pywemo_registry.unregister.assert_called_once_with(pywemo_device)


async def test_options_enable_long_press_false(
    hass: HomeAssistant, pywemo_device, wemo_entity
) -> None:
    """Test setting Options.enable_long_press = False."""
    config_entry = hass.config_entries.async_get_entry(wemo_entity.config_entry_id)
    assert hass.config_entries.async_update_entry(
        config_entry, options=asdict(Options(enable_long_press=False))
    )
    await hass.async_block_till_done()
    pywemo_device.remove_long_press_virtual_device.assert_called_once_with()


class TestInsight:
    """Tests specific to the WeMo Insight device."""

    @pytest.fixture
    def pywemo_model(self):
        """Pywemo Dimmer models use the light platform (WemoDimmer class)."""
        return "Insight"

    @pytest.fixture(name="pywemo_device")
    def pywemo_device_fixture(self, pywemo_device):
        """Fixture for WeMoDevice instances."""
        pywemo_device.insight_params = {
            "currentpower": 1.0,
            "todaymw": 200000000.0,
            "state": 0,
            "onfor": 0,
            "ontoday": 0,
            "ontotal": 0,
            "powerthreshold": 0,
        }
        return pywemo_device

    @pytest.mark.parametrize(
        ("subscribed", "state", "expected_calls"),
        [
            (False, 0, [call(), call(True), call(), call()]),
            (False, 1, [call(), call(True), call(), call()]),
            (True, 0, [call(), call(True), call(), call()]),
            (True, 1, [call(), call(), call()]),
        ],
    )
    async def test_should_poll(
        self,
        hass: HomeAssistant,
        subscribed: bool,
        state: int,
        expected_calls: list[_Call],
        wemo_entity: er.RegistryEntry,
        pywemo_device: pywemo.WeMoDevice,
        pywemo_registry: pywemo.SubscriptionRegistry,
    ) -> None:
        """Validate the should_poll returns the correct value."""
        pywemo_registry.is_subscribed.return_value = subscribed
        pywemo_device.get_state.reset_mock()
        pywemo_device.get_state.return_value = state
        async_fire_time_changed(hass, utcnow() + timedelta(seconds=31))
        await hass.async_block_till_done()
        pywemo_device.get_state.assert_has_calls(expected_calls)
