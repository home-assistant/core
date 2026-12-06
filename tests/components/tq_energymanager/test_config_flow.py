"""Test the tq_energymanager config flow."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from tqenergymanager300 import (
    TqEnergyManagerAuthenticationError,
    TqEnergyManagerConnectionError,
    TqEnergyManagerResponseError,
)

from homeassistant.components.tq_energymanager.const import CONF_SERIALNUMBER, DOMAIN
from homeassistant.config_entries import SOURCE_SSDP, SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_DEVICE_TYPE,
    ATTR_UPNP_FRIENDLY_NAME,
    ATTR_UPNP_MANUFACTURER,
    ATTR_UPNP_MODEL_NAME,
    ATTR_UPNP_SERIAL,
    ATTR_UPNP_UDN,
    SsdpServiceInfo,
)

from .conftest import MOCK_DATA

# Discovery data as sent by a real Energy Manager 300 (firmware 2.04).
# Its description XML is non-standard: <deviceType> is "upnp:rootdevice"
# instead of a "urn:...:device:..." URN. The SSDP matcher in manifest.json
# relies on this and matches deviceType, manufacturer and modelName.
SSDP_INFO = SsdpServiceInfo(
    ssdp_usn="uuid:00000000-0000-0000-0000-000000000000::upnp:rootdevice",
    ssdp_st="upnp:rootdevice",
    ssdp_location="http://192.168.1.20:49152/description.xml",
    upnp={
        ATTR_UPNP_DEVICE_TYPE: "upnp:rootdevice",
        ATTR_UPNP_UDN: "uuid:00000000-0000-0000-0000-000000000000",
        ATTR_UPNP_FRIENDLY_NAME: "B-control-EM 12345678",
        ATTR_UPNP_MANUFACTURER: "B-control",
        ATTR_UPNP_MODEL_NAME: "Energy Manager 300",
        ATTR_UPNP_SERIAL: "12345678",
    },
)


async def test_user_flow(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test a successful user flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_DATA
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Energy Manager 300"
    assert result["data"] == MOCK_DATA
    assert result["result"].unique_id == MOCK_DATA[CONF_SERIALNUMBER]


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (TqEnergyManagerConnectionError, "cannot_connect"),
        (TqEnergyManagerResponseError, "cannot_connect"),
        (TqEnergyManagerAuthenticationError, "invalid_auth"),
        (RuntimeError, "unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_client: MagicMock,
    side_effect: type[Exception],
    error: str,
) -> None:
    """Test errors in the user flow and recovery afterwards."""
    mock_client.login.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_DATA
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_client.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_DATA
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MOCK_DATA[CONF_SERIALNUMBER]


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the user flow aborts for an already configured device."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], MOCK_DATA
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_ssdp_flow(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test a successful discovery flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ssdp_user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PASSWORD: "secret"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MOCK_DATA[CONF_SERIALNUMBER]
    assert result["data"] == {
        CONF_HOST: "192.168.1.20",
        CONF_SERIALNUMBER: "12345678",
        CONF_PASSWORD: "secret",
    }


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (TqEnergyManagerConnectionError, "cannot_connect"),
        (TqEnergyManagerResponseError, "cannot_connect"),
        (TqEnergyManagerAuthenticationError, "invalid_auth"),
        (RuntimeError, "unknown"),
    ],
)
async def test_ssdp_flow_error_and_recovery(
    hass: HomeAssistant,
    mock_client: MagicMock,
    side_effect: type[Exception],
    error: str,
) -> None:
    """Test errors in the discovery flow and recovery afterwards."""
    mock_client.login.side_effect = side_effect

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PASSWORD: "wrong"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "ssdp_user"
    assert result["errors"] == {"base": error}

    mock_client.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_PASSWORD: "secret"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == MOCK_DATA[CONF_SERIALNUMBER]


async def test_ssdp_flow_missing_information(hass: HomeAssistant) -> None:
    """Test the discovery flow aborts without serial number."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_SSDP},
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="upnp:rootdevice",
            ssdp_location="http://192.168.1.20:80/description.xml",
            upnp={},
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_ssdp_flow_updates_host(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test discovery of a configured device updates its host."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_SSDP}, data=SSDP_INFO
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.20"
