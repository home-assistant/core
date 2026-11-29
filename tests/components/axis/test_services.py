"""Test Axis actions."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.axis.const import DOMAIN
from homeassistant.components.axis.services import AxisService, AxisServiceArgument
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .const import DEFAULT_HOST, PROPERTIES_RESPONSE

VIRTUAL_INPUT_PROPERTIES = (
    PROPERTIES_RESPONSE + "root.Properties.VirtualInput.VirtualInput=yes\n"
)

BASE_URL = f"http://{DEFAULT_HOST}:80/axis-cgi/virtualinput"


def _response(body: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<VirtualInputResponse xmlns="http://www.axis.com/vapix/http_cgi/virtualinput1"'
        f' SchemaVersion="1.0">{body}</VirtualInputResponse>'
    )


def _device_id(
    device_registry: dr.DeviceRegistry, config_entry: MockConfigEntry
) -> str:
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, config_entry.unique_id), config_entry.entry_id
    )
    assert device
    return device.id


@pytest.mark.parametrize("param_properties_payload", [VIRTUAL_INPUT_PROPERTIES])
@pytest.mark.parametrize(
    ("service", "action"),
    [
        (AxisService.ACTIVATE_VIRTUAL_INPUT, "activate"),
        (AxisService.DEACTIVATE_VIRTUAL_INPUT, "deactivate"),
    ],
)
async def test_virtual_input(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
    service: str,
    action: str,
) -> None:
    """Test activating and deactivating a virtual input."""
    aioclient_mock.get(
        f"{BASE_URL}/{action}.cgi",
        text=_response(
            f"<Success><{action.capitalize()}Success><StateChanged>true"
            f"</StateChanged></{action.capitalize()}Success></Success>"
        ),
        headers={"Content-Type": "text/xml"},
    )

    await hass.services.async_call(
        DOMAIN,
        service,
        {
            ATTR_DEVICE_ID: _device_id(device_registry, config_entry_setup),
            AxisServiceArgument.PORT: 3,
        },
        blocking=True,
    )

    url = aioclient_mock.mock_calls[-1][1]
    assert url.path == f"/axis-cgi/virtualinput/{action}.cgi"
    assert dict(url.query) == {"schemaversion": "1", "port": "3"}


async def test_virtual_input_not_supported(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Test devices without virtual input support raise a validation error."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            AxisService.ACTIVATE_VIRTUAL_INPUT,
            {
                ATTR_DEVICE_ID: _device_id(device_registry, config_entry_setup),
                AxisServiceArgument.PORT: 1,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "virtual_input_not_supported"


@pytest.mark.parametrize("param_properties_payload", [VIRTUAL_INPUT_PROPERTIES])
async def test_virtual_input_device_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Test errors reported by the device raise a Home Assistant error."""
    aioclient_mock.get(
        f"{BASE_URL}/activate.cgi",
        text=_response(
            "<Error><GeneralError><ErrorCode>20</ErrorCode>"
            "<ErrorDescription>Port must be an integer in the range [1..32]"
            "</ErrorDescription></GeneralError></Error>"
        ),
        headers={"Content-Type": "text/xml"},
    )

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            AxisService.ACTIVATE_VIRTUAL_INPUT,
            {
                ATTR_DEVICE_ID: _device_id(device_registry, config_entry_setup),
                AxisServiceArgument.PORT: 40,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "virtual_input_failed"
    assert exc_info.value.translation_placeholders == {"port": "40"}


@pytest.mark.usefixtures("config_entry_setup")
async def test_virtual_input_unknown_device(hass: HomeAssistant) -> None:
    """Test an unknown device raises a validation error."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            AxisService.ACTIVATE_VIRTUAL_INPUT,
            {ATTR_DEVICE_ID: "unknown", AxisServiceArgument.PORT: 1},
            blocking=True,
        )
