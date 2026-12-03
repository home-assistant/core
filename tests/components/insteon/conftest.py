"""Fixtures for the Insteon tests."""

from collections.abc import AsyncGenerator, Generator
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from pubsub import pub
from pyinsteon.address import Address
from pyinsteon.constants import DeviceAction, ResponseStatus
from pyinsteon.device_types.device_base import Device
from pyinsteon.device_types.ipdb import DimmableLightingControl_KeypadLinc_8
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_load_json_object_fixture

from homeassistant.components import insteon
from homeassistant.components.insteon import (
    DOMAIN,
    entity as insteon_entity,
    services as insteon_services,
    utils as insteon_utils,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant

from .const import MOCK_USER_INPUT_PLM
from .mock_devices import MockDevices

KEYPADLINC_ADDRESS = "33.33.33"
NEW_KEYPADLINC_ADDRESS = "66.66.66"


@contextmanager
def publish_to_property_subscribers() -> Generator[None]:
    """Deliver a property's new value to the subscribers of that property only.

    pyinsteon publishes a property change on a topic below the device address,
    where the device's status handler listens as well. In tests that leaves a
    pending acknowledgement task behind, so only the listeners of the exact
    topic are notified.
    """

    def _publish(topic: str, **kwargs) -> None:
        topic_obj = pub.getDefaultTopicMgr().getTopic(topic, okIfNone=True)
        if topic_obj is None:
            return
        for listener in topic_obj.getListeners():
            listener.getCallable()(**kwargs)

    with patch("pyinsteon.subscriber_base.publish_topic", _publish):
        yield


async def async_add_new_keypadlinc(hass: HomeAssistant, devices: MockDevices) -> Device:
    """Add a KeypadLinc the way pyinsteon does after the start.

    The properties of the new device have not been read from the device.
    """
    address = Address(NEW_KEYPADLINC_ADDRESS)
    device = DimmableLightingControl_KeypadLinc_8(
        address, 0x02, 0x00, 0x00, f"Device {NEW_KEYPADLINC_ADDRESS}", "6"
    )
    device.async_status = AsyncMock()
    devices._devices[address] = device
    for subscription in devices.subscribe.call_args_list:
        subscription.args[0](address=address, action=DeviceAction.ADDED)
    await hass.async_block_till_done()
    return device


@pytest.fixture
def platforms() -> list[Platform]:
    """Return the platforms to set up."""
    return []


@pytest.fixture
def devices() -> MockDevices:
    """Return mock Insteon devices."""
    return MockDevices()


@pytest.fixture
async def property_devices(
    hass: HomeAssistant, devices: MockDevices, platforms: list[Platform]
) -> AsyncGenerator[MockDevices]:
    """Set up Insteon with a KeypadLinc whose properties are loaded.

    A write to the KeypadLinc succeeds and applies the new values, the way
    pyinsteon does it after the device confirms the write.
    The listeners for new devices are kept in the calls of devices.subscribe.
    """
    await devices.async_load()
    devices.fill_properties(
        KEYPADLINC_ADDRESS,
        await async_load_json_object_fixture(hass, "kpl_properties.json", DOMAIN),
    )
    device = devices[KEYPADLINC_ADDRESS]

    async def write_config() -> ResponseStatus:
        with publish_to_property_subscribers():
            for prop in (
                *device.operating_flags.values(),
                *device.properties.values(),
            ):
                if prop.is_dirty:
                    prop.set_value(prop.new_value)
        return ResponseStatus.SUCCESS

    device.async_write_config = AsyncMock(side_effect=write_config)
    devices.subscribe = MagicMock()

    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_USER_INPUT_PLM)
    config_entry.add_to_hass(hass)

    with (
        patch.object(insteon, "INSTEON_PLATFORMS", platforms),
        patch.object(insteon, "async_connect", new=AsyncMock(return_value=True)),
        patch.object(insteon, "async_close"),
        patch.object(insteon, "devices", devices),
        patch.object(insteon, "async_load_scene_states"),
        patch.object(insteon_utils, "devices", devices),
        patch.object(insteon_entity, "devices", devices),
        patch.object(insteon_services, "devices", devices),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        devices.async_save.reset_mock()
        yield devices
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
