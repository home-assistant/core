"""Tests for the USB Discovery LLM tools."""

from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockUser,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

from homeassistant.components.usb import DOMAIN
from homeassistant.components.usb.models import SerialDevice, USBDevice
from homeassistant.components.usb.utils import usb_service_info_from_device
from homeassistant.config_entries import (
    SOURCE_USB,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from homeassistant.helpers.service_info.usb import UsbServiceInfo
from homeassistant.loader import USBMatcher
from homeassistant.setup import async_setup_component

from . import patch_scanned_serial_ports

LIST_SERIAL_PORTS_TOOL = "usb__list_serial_ports"

TTY_USB0 = "/dev/ttyUSB0"
TTY_USB1 = "/dev/ttyUSB1"
ESPHOME_PORT = "esphome-hass://01JZ/uart0"

USB_STICK = USBDevice(
    device=TTY_USB0,
    vid="10C4",
    pid="EA60",
    serial_number="001234",
    manufacturer="Silicon Labs",
    description="CP2102 USB to UART",
)


@pytest.fixture
async def serial_ports(
    hass: HomeAssistant, force_usb_polling_watcher: None
) -> AsyncGenerator[MagicMock]:
    """Set up the integration with a USB stick and a serial port over the network."""
    with (
        patch(
            "homeassistant.components.usb.async_get_usb",
            return_value=[USBMatcher(domain="test_usb", vid="10C4", pid="EA60")],
        ),
        patch_scanned_serial_ports(
            return_value=[
                USB_STICK,
                SerialDevice(
                    device=ESPHOME_PORT,
                    serial_number="01JZ-uart0",
                    manufacturer="ESPHome",
                    description="Serial proxy",
                ),
            ]
        ) as mock_serial_ports,
    ):
        assert await async_setup_component(hass, DOMAIN, {"usb": {}})
        await hass.async_block_till_done()
        yield mock_serial_ports


async def _async_get_api(
    hass: HomeAssistant, hass_admin_user: MockUser, api_id: str
) -> llm.APIInstance:
    """Return an LLM API."""
    assert await async_setup_component(hass, "llm", {})
    llm_context = llm.LLMContext(
        platform="test",
        context=Context(user_id=hass_admin_user.id),
        language="*",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, api_id, llm_context)


async def _async_call_tool(
    hass: HomeAssistant, hass_admin_user: MockUser, name: str
) -> Any:
    """Call a tool of the Home Assistant API."""
    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    result = await llm_api.async_call_tool(llm.ToolInput(tool_name=name, tool_args={}))
    return result.data


@pytest.mark.usefixtures("serial_ports")
async def test_tool_exposure(hass: HomeAssistant, hass_admin_user: MockUser) -> None:
    """Test the tool is only exposed on the Home Assistant API."""
    assist_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_ASSIST)
    assert all(tool.integration != DOMAIN for tool in assist_api.tools)

    llm_api = await _async_get_api(hass, hass_admin_user, llm.LLM_API_HOME_ASSISTANT)
    tools = [tool for tool in llm_api.tools if tool.integration == DOMAIN]
    assert [tool.name for tool in tools] == [LIST_SERIAL_PORTS_TOOL]
    assert tools[0].annotations == llm.ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )


@pytest.mark.usefixtures("serial_ports")
async def test_list_serial_ports(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test the ports are listed with the integrations that use them."""
    mock_integration(hass, MockModule("test_usb", dependencies=["usb"]))
    loaded = MockConfigEntry(
        domain="test_usb",
        title="Zigbee stick",
        data={"device": TTY_USB0},
        state=ConfigEntryState.LOADED,
    )
    loaded.add_to_hass(hass)
    # The port of this entry is not connected
    missing = MockConfigEntry(
        domain="test_usb", title="Old stick", data={"device": TTY_USB1}
    )
    missing.add_to_hass(hass)

    result = await _async_call_tool(hass, hass_admin_user, LIST_SERIAL_PORTS_TOOL)

    assert result == {
        "serial_ports": [
            {
                "device": TTY_USB0,
                "manufacturer": "Silicon Labs",
                "description": "CP2102 USB to UART",
                "serial_number": "001234",
                "vid": "10C4",
                "pid": "EA60",
                "present": True,
                "matching_integrations": ["test_usb"],
                "used_by": [
                    {
                        "kind": "config_entry",
                        "title": "Zigbee stick",
                        "active": True,
                        "domain": "test_usb",
                        "config_entry_id": loaded.entry_id,
                    }
                ],
                "discovery_flows": [],
            },
            {
                "device": ESPHOME_PORT,
                "manufacturer": "ESPHome",
                "description": "Serial proxy",
                "serial_number": "01JZ-uart0",
                "present": True,
                "matching_integrations": [],
                "used_by": [],
                "discovery_flows": [],
            },
            {
                "device": TTY_USB1,
                "manufacturer": None,
                "description": None,
                "serial_number": None,
                "present": False,
                "matching_integrations": [],
                "used_by": [
                    {
                        "kind": "config_entry",
                        "title": "Old stick",
                        "active": False,
                        "domain": "test_usb",
                        "config_entry_id": missing.entry_id,
                    }
                ],
                "discovery_flows": [],
            },
        ]
    }


class MockUsbFlow(ConfigFlow):
    """Config flow that keeps a USB discovery in progress."""

    async def async_step_usb(self, discovery_info: UsbServiceInfo) -> ConfigFlowResult:
        """Show a form so the discovery flow stays in progress."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show a form so the discovery flow stays in progress."""
        return self.async_show_form(step_id="confirm")


@pytest.mark.usefixtures("serial_ports")
async def test_list_serial_ports_discovery_flow(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test an integration that waits to be set up is listed for its port."""
    mock_integration(hass, MockModule("test_usb", dependencies=["usb"]))
    mock_platform(hass, "test_usb.config_flow", None)

    with mock_config_flow("test_usb", MockUsbFlow):
        await hass.config_entries.flow.async_init(
            "test_usb",
            context={"source": SOURCE_USB},
            data=usb_service_info_from_device(USB_STICK),
        )
        result = await _async_call_tool(hass, hass_admin_user, LIST_SERIAL_PORTS_TOOL)

    assert [
        (port["device"], port["discovery_flows"]) for port in result["serial_ports"]
    ] == [(TTY_USB0, ["test_usb"]), (ESPHOME_PORT, [])]


async def test_list_serial_ports_os_error(
    hass: HomeAssistant, hass_admin_user: MockUser, serial_ports: MagicMock
) -> None:
    """Test a scan that fails is reported."""
    serial_ports.side_effect = OSError("Permission denied")

    with pytest.raises(
        HomeAssistantError, match="The serial ports could not be scanned"
    ):
        await _async_call_tool(hass, hass_admin_user, LIST_SERIAL_PORTS_TOOL)
