"""Tests for the ESP-Weaver config flow."""

from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock

from aioespweaver.discovered_device import DiscoveredDevice
from aioespweaver.exceptions import DeviceConnectionError
from aioespweaver.specs.protocols import PROTOCOL_NEO
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.esp_weaver.config_flow import (
    CONF_DEVICE,
    CONF_PRODUCT,
    CONF_VENDOR,
)
from homeassistant.components.esp_weaver.const import (
    CONF_CUSTOM_POP,
    CONF_IDENTITY_ADVERTISED,
    CONF_NODE_ID,
    CONF_SECURITY_VERSION,
    DOMAIN,
)
from homeassistant.components.esp_weaver.profiles import OPTION_PROFILE
from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import HOST, NODE_CONFIG, NODE_ID, NODE_PARAMS, POP, PORT

LIGHTBULB = "builtin:espressif/classic/lightbulb.yaml"

pytestmark = pytest.mark.usefixtures(
    "mock_setup_entry", "mock_discovery", "mock_security", "mock_read_node"
)


async def _choose_product(hass: HomeAssistant) -> ConfigFlowResult:
    """Start a flow and answer it up to where it looks for devices."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_VENDOR: "espressif"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "product"

    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PRODUCT: LIGHTBULB}
    )


async def _choose_device(hass: HomeAssistant) -> ConfigFlowResult:
    """Start a flow and answer it up to where the device has been picked."""
    result = await _choose_product(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"

    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: NODE_ID}
    )


async def test_full_flow(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    """Test adding a device that asks for a proof of possession."""
    result = await _choose_device(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pop"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CUSTOM_POP: POP}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Desk lamp"
    assert result["data"] == {
        CONF_HOST: HOST,
        CONF_PORT: PORT,
        CONF_NODE_ID: NODE_ID,
        CONF_SECURITY_VERSION: 1,
        CONF_CUSTOM_POP: POP,
        CONF_IDENTITY_ADVERTISED: True,
    }
    assert result["options"] == {
        OPTION_PROFILE: {
            "id": "espressif/lightbulb",
            "source": "builtin",
            "hash": ANY,
        }
    }
    assert result["result"].unique_id == NODE_ID
    assert len(mock_setup_entry.mock_calls) == 1


async def test_only_products_with_supported_entities_are_offered(
    hass: HomeAssistant,
) -> None:
    """Test that a product whose entities could not be created is not listed."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_VENDOR: "espressif"}
    )

    assert result["data_schema"] is not None
    options = result["data_schema"].schema[CONF_PRODUCT].config["options"]
    assert [option["value"] for option in options] == [
        "builtin:espressif/classic/light.yaml",
        LIGHTBULB,
    ]


async def test_device_without_security(
    hass: HomeAssistant, mock_security: MagicMock
) -> None:
    """Test that a device with no security is added without asking anything."""
    mock_security.ask_device_security.return_value = 0

    result = await _choose_device(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == NODE_ID
    assert result["data"][CONF_SECURITY_VERSION] == 0
    assert CONF_CUSTOM_POP not in result["data"]


@pytest.mark.parametrize(
    ("found", "reason"),
    [
        ([], "no_devices_found"),
        (
            [
                DiscoveredDevice(
                    ip=HOST,
                    node_id=NODE_ID,
                    port=PORT,
                    model="*",
                    protocol=PROTOCOL_NEO,
                )
            ],
            "no_devices_found",
        ),
        (
            [DiscoveredDevice(ip=HOST, node_id="configured", port=PORT, model="*")],
            "no_new_devices_found",
        ),
        (
            [DiscoveredDevice(ip=HOST, node_id=NODE_ID, port=PORT, model="A1")],
            "no_fitting_devices",
        ),
    ],
)
async def test_nothing_to_add(
    hass: HomeAssistant,
    mock_discovery: AsyncMock,
    found: list[DiscoveredDevice],
    reason: str,
) -> None:
    """Test the aborts when no device found can be added as the product."""
    MockConfigEntry(domain=DOMAIN, unique_id="configured").add_to_hass(hass)
    mock_discovery.return_value = found

    result = await _choose_product(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


async def test_device_that_advertises_no_model(
    hass: HomeAssistant, mock_discovery: AsyncMock, mock_read_node: AsyncMock
) -> None:
    """Test older firmware: listed apart, and not held to the product's model."""
    mock_discovery.return_value = [
        DiscoveredDevice(ip=HOST, node_id="first", port=PORT, model="*"),
        DiscoveredDevice(ip=HOST, node_id=NODE_ID, port=PORT),
    ]
    mock_read_node.return_value = (
        NODE_CONFIG | {"info": {"name": "ESP Node", "model": "project"}},
        NODE_PARAMS,
    )

    result = await _choose_product(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"] is not None
    assert result["data_schema"].schema[CONF_DEVICE].config["options"] == [
        {"label": "Lightbulb-*-1", "value": "first"},
        {"label": "Other device-1", "value": NODE_ID},
    ]
    assert result["description_placeholders"] is not None
    assert result["description_placeholders"]["matched"] == "1"
    assert result["description_placeholders"]["silent"] == "1"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: NODE_ID}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CUSTOM_POP: POP}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == NODE_ID
    assert result["data"][CONF_IDENTITY_ADVERTISED] is False


async def test_device_that_answers_late(
    hass: HomeAssistant, mock_security: MagicMock
) -> None:
    """Test a device asked again once picked, having not answered the scan."""
    mock_security.ask_device_security.side_effect = [DeviceConnectionError, 1]

    result = await _choose_device(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pop"
    assert mock_security.ask_device_security.await_count == 2


async def test_device_that_never_answers(
    hass: HomeAssistant, mock_security: MagicMock
) -> None:
    """Test the abort when a device does not say how to talk to it."""
    mock_security.ask_device_security.side_effect = TimeoutError

    result = await _choose_device(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "security_unknown"


@pytest.mark.parametrize(
    ("outcome", "error"),
    [
        ({"return_value": False}, "invalid_pop"),
        ({"side_effect": DeviceConnectionError}, "cannot_connect"),
    ],
)
async def test_pop_errors(
    hass: HomeAssistant,
    mock_security: MagicMock,
    outcome: dict[str, Any],
    error: str,
) -> None:
    """Test that a proof of possession that fails can be typed again."""
    mock_security.test_pop_connection.configure_mock(**outcome)

    result = await _choose_device(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CUSTOM_POP: "wrong"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pop"
    assert result["errors"] == {"base": error}

    mock_security.test_pop_connection.configure_mock(
        return_value=True, side_effect=None
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CUSTOM_POP: POP}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == NODE_ID
    assert result["data"][CONF_CUSTOM_POP] == POP


@pytest.mark.parametrize(
    ("reported", "reason"),
    [
        (None, "node_unread"),
        (({}, {}), "node_unread"),
        (
            (NODE_CONFIG | {"info": {"name": "ESP Node", "model": "A1"}}, NODE_PARAMS),
            "device_mismatch",
        ),
    ],
)
async def test_device_that_cannot_be_added(
    hass: HomeAssistant,
    mock_read_node: AsyncMock,
    reported: tuple[dict[str, Any], dict[str, Any]] | None,
    reason: str,
) -> None:
    """Test the aborts when the device, once read, is not what was expected."""
    mock_read_node.return_value = reported

    result = await _choose_device(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CUSTOM_POP: POP}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


async def test_device_added_meanwhile(hass: HomeAssistant) -> None:
    """Test the abort when the device was added while the list was open."""
    result = await _choose_product(hass)
    MockConfigEntry(domain=DOMAIN, unique_id=NODE_ID).add_to_hass(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE: NODE_ID}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


_LIGHT = NODE_CONFIG["devices"][0]
_UNNAMED_LIGHT = _LIGHT | {"params": _LIGHT["params"][1:]}
_SECOND_LIGHT = _UNNAMED_LIGHT | {"name": "Second"}


@pytest.mark.parametrize(
    ("config", "params", "title"),
    [
        # One device: what it is called, or its own name where it has none.
        (NODE_CONFIG, {"Light": {"Name": " "}}, "Light"),
        (NODE_CONFIG | {"devices": [_UNNAMED_LIGHT]}, {}, "Light"),
        # Several devices: the node's name, or the first device's.
        (NODE_CONFIG | {"devices": [_LIGHT, _SECOND_LIGHT]}, NODE_PARAMS, "ESP Node"),
        (
            NODE_CONFIG | {"devices": [_LIGHT, _SECOND_LIGHT], "info": {"model": "*"}},
            NODE_PARAMS,
            "Desk lamp",
        ),
        # None that names itself: what the device advertised itself as.
        (NODE_CONFIG | {"devices": [{"type": "esp.device.lightbulb"}]}, {}, "ESP Node"),
        (
            NODE_CONFIG | {"devices": [], "info": {"model": "*"}},
            {},
            "ESP Node",
        ),
    ],
)
async def test_entry_title(
    hass: HomeAssistant,
    mock_read_node: AsyncMock,
    config: dict[str, Any],
    params: dict[str, Any],
    title: str,
) -> None:
    """Test what the entry is called for the names a node can report."""
    mock_read_node.return_value = (config, params)

    result = await _choose_device(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CUSTOM_POP: POP}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == NODE_ID
    assert result["title"] == title


async def test_entry_title_when_nothing_names_the_device(
    hass: HomeAssistant, mock_discovery: AsyncMock, mock_read_node: AsyncMock
) -> None:
    """Test the title of a device with no name anywhere."""
    mock_discovery.return_value = [
        DiscoveredDevice(ip=HOST, node_id=NODE_ID, port=PORT, model="*")
    ]
    mock_read_node.return_value = (NODE_CONFIG | {"devices": []}, {})

    result = await _choose_device(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CUSTOM_POP: POP}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == NODE_ID
    assert result["title"] == "ESP Node"
