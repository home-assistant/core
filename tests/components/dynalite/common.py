"""Common functions for tests."""

from unittest.mock import AsyncMock, Mock, call, patch

from dynalite_devices_lib.dynalitebase import DynaliteBaseDevice
from dynalite_devices_lib.network import Area
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import dynalite
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

ATTR_METHOD = "method"
ATTR_ARGS = "args"
ATTR_SERVICE = "service"


def create_mock_area(number: int, name: str) -> Mock:
    """Create the library's object for a Dynet area."""
    area = Mock(spec=Area)
    area.number = number
    area.name = name
    return area


def create_mock_device(platform, spec):
    """Create a dynalite mock device for a platform according to a spec."""
    device = Mock(spec=spec)
    device.category = platform
    device.unique_id = "dynalite_area_1_UNIQUE"
    device.name = "NAME"
    device.item_name = None
    device.parent = create_mock_area(1, "NAME")
    device.device_class = "Device Class"
    return device


async def get_entry_id_from_hass(hass: HomeAssistant) -> str:
    """Get the config entry id from hass."""
    conf_entries = hass.config_entries.async_entries(dynalite.DOMAIN)
    assert len(conf_entries) == 1
    return conf_entries[0].entry_id


async def create_entity_from_device(hass: HomeAssistant, device: DynaliteBaseDevice):
    """Set up the component and platform and create a light based on the device."""
    host = "1.2.3.4"
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        entry_id="network1",
        version=2,
        data={CONF_HOST: host},
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices"
    ) as mock_dyn_dev:
        mock_dyn_dev().async_setup = AsyncMock(return_value=True)
        mock_dyn_dev.return_value.async_reset = AsyncMock()
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        new_device_func = mock_dyn_dev.mock_calls[1][2]["new_device_func"]
        new_device_func([device])
    await hass.async_block_till_done()
    return mock_dyn_dev.mock_calls[1][2]["update_device_func"]


async def run_service_tests(hass: HomeAssistant, device, domain, services):
    """Run a series of service calls and check entity and device behave correctly."""
    for cur_item in services:
        service = cur_item[ATTR_SERVICE]
        args = cur_item.get(ATTR_ARGS, {})
        service_data = {"entity_id": f"{domain}.mock_title_name", **args}
        await hass.services.async_call(domain, service, service_data, blocking=True)
        await hass.async_block_till_done()
        for check_item in services:
            check_method = getattr(device, check_item[ATTR_METHOD])
            if check_item[ATTR_SERVICE] == service:
                check_method.assert_called_once()
                assert check_method.mock_calls == [call(**args)]
                check_method.reset_mock()
            else:
                check_method.assert_not_called()
