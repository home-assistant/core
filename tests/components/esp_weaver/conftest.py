"""Fixtures for the ESP-Weaver tests."""

from collections.abc import Generator
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aioespweaver.client.security_validator import ESPSecurityManager
from aioespweaver.discovered_device import DiscoveredDevice
from aioespweaver.profiles.loader import scan_directory
from aioespweaver.profiles.product import SOURCE_BUILTIN
import esp_weaver_profiles
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.esp_weaver.const import (
    CONF_CUSTOM_POP,
    CONF_IDENTITY_ADVERTISED,
    CONF_NODE_ID,
    CONF_SECURITY_VERSION,
    DOMAIN,
)
from homeassistant.components.esp_weaver.profiles import (
    async_keep,
    options_with_binding,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

NODE_ID = "node123"
HOST = "192.168.1.100"
PORT = 8080
POP = "abcd1234"

# What a node answers a read with: one colour light, switched on.
NODE_CONFIG: dict[str, Any] = {
    "node_id": NODE_ID,
    "info": {"name": "ESP Node", "fw_version": "1.0.0", "model": "*"},
    "devices": [
        {
            "name": "Light",
            "type": "esp.device.lightbulb",
            "primary": "Power",
            "params": [
                {
                    "name": "Name",
                    "type": "esp.param.name",
                    "data_type": "string",
                    "properties": ["read", "write"],
                },
                {
                    "name": "Power",
                    "type": "esp.param.power",
                    "data_type": "bool",
                    "properties": ["read", "write"],
                    "ui_type": "esp.ui.toggle",
                },
                {
                    "name": "Brightness",
                    "type": "esp.param.brightness",
                    "data_type": "int",
                    "properties": ["read", "write"],
                    "ui_type": "esp.ui.slider",
                    "bounds": {"min": 0, "max": 100, "step": 1},
                },
                {
                    "name": "Hue",
                    "type": "esp.param.hue",
                    "data_type": "int",
                    "properties": ["read", "write"],
                    "ui_type": "esp.ui.hue-slider",
                    "bounds": {"min": 0, "max": 360, "step": 1},
                },
                {
                    "name": "Saturation",
                    "type": "esp.param.saturation",
                    "data_type": "int",
                    "properties": ["read", "write"],
                    "ui_type": "esp.ui.slider",
                    "bounds": {"min": 0, "max": 100, "step": 1},
                },
            ],
        }
    ],
}
NODE_PARAMS: dict[str, Any] = {
    "Light": {
        "Name": "Desk lamp",
        "Power": True,
        "Brightness": 80,
        "Hue": 120,
        "Saturation": 50,
    }
}


def node_properties(
    config: dict[str, Any] | None = None, params: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Return what a read of the node's two properties answers."""
    return [
        {
            "name": "config",
            "type": 1,
            "flags": 0,
            "value": json.dumps(NODE_CONFIG if config is None else config).encode(),
        },
        {
            "name": "params",
            "type": 1,
            "flags": 0,
            "value": json.dumps(NODE_PARAMS if params is None else params).encode(),
        },
    ]


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Keep the entry a flow creates from being set up."""
    with patch(
        "homeassistant.components.esp_weaver.async_setup_entry", return_value=None
    ) as setup_entry:
        yield setup_entry


@pytest.fixture
def mock_discovery() -> Generator[AsyncMock]:
    """What a look around the local network finds: the node, as a lightbulb."""
    with patch(
        "homeassistant.components.esp_weaver.config_flow.async_discover_devices",
        return_value=[
            DiscoveredDevice(
                ip=HOST, node_id=NODE_ID, port=PORT, device_name="ESP Node", model="*"
            )
        ],
    ) as discover:
        yield discover


@pytest.fixture
def mock_security() -> Generator[MagicMock]:
    """A node that asks for a proof of possession, and accepts the one given."""
    with (
        patch.object(
            ESPSecurityManager, "ask_device_security", return_value=1
        ) as ask_device_security,
        patch.object(
            ESPSecurityManager, "test_pop_connection", return_value=True
        ) as test_pop_connection,
    ):
        security = MagicMock()
        security.ask_device_security = ask_device_security
        security.test_pop_connection = test_pop_connection
        yield security


@pytest.fixture
def mock_read_node() -> Generator[AsyncMock]:
    """What the node reports when the flow reads it."""
    with patch(
        "homeassistant.components.esp_weaver.config_flow.read_node",
        return_value=(NODE_CONFIG, NODE_PARAMS),
    ) as read_node:
        yield read_node


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """The local control client of a node that answers."""
    with patch(
        "aioespweaver.managers.connection_manager.ESPLocalCtrlClient", autospec=True
    ) as client_class:
        client = client_class.return_value
        client.connect.return_value = True
        client.is_connected.return_value = True
        client.has_session = True
        client.get_property_values.return_value = node_properties()
        client.set_property_values.return_value = True
        yield client


@pytest.fixture(autouse=True)
def mock_browser(mock_async_zeroconf: MagicMock) -> Generator[MagicMock]:
    """The mDNS browser the library keeps for the nodes that are set up."""
    with patch("aioespweaver.client.device_api.ServiceBrowser") as browser:
        yield browser


@pytest.fixture(autouse=True)
def mock_find_node() -> Generator[AsyncMock]:
    """Where the node announces itself on mDNS: nowhere, until a test says."""
    with patch(
        "aioespweaver.client.device_api.ESPWeaverApi.find_node", return_value=None
    ) as find_node:
        yield find_node


@pytest.fixture(autouse=True)
def mock_mdns_available() -> Generator[AsyncMock]:
    """Whether the node answers for its mDNS record: not until a test says."""
    with patch(
        "aioespweaver.client.device_api.ESPWeaverApi.is_mdns_available",
        return_value=False,
    ) as is_mdns_available:
        yield is_mdns_available


@pytest.fixture
async def mock_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """An entry for the node, bound to the lightbulb product."""
    products, _ = await hass.async_add_executor_job(
        scan_directory, esp_weaver_profiles.VENDORS_DIR, SOURCE_BUILTIN
    )
    product = next(p for p in products if p.id == "espressif/lightbulb")
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=NODE_ID,
        title="Desk lamp",
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_NODE_ID: NODE_ID,
            CONF_SECURITY_VERSION: 1,
            CONF_CUSTOM_POP: POP,
            CONF_IDENTITY_ADVERTISED: True,
        },
        options=options_with_binding(None, await async_keep(hass, product)),
    )
