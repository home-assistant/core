"""Test the Zeversolar config flow."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from zeversolar.exceptions import (
    ZeverSolarConnectionError,
    ZeverSolarHTTPError,
    ZeverSolarHTTPNotFound,
    ZeverSolarTimeout,
)

from homeassistant import config_entries
from homeassistant.components.zeversolar.const import DOMAIN
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


async def test_form(hass: HomeAssistant, mock_zeversolar_client: MagicMock) -> None:
    """Test we get the form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    await _set_up_zeversolar(
        hass=hass, flow_id=result["flow_id"], mock_client=mock_zeversolar_client
    )


@pytest.mark.parametrize(
    ("side_effect", "errors"),
    [
        (
            ZeverSolarHTTPNotFound,
            {"base": "invalid_host"},
        ),
        (
            ZeverSolarHTTPError,
            {"base": "cannot_connect"},
        ),
        (
            ZeverSolarConnectionError,
            {"base": "cannot_connect"},
        ),
        (
            ZeverSolarTimeout,
            {"base": "timeout_connect"},
        ),
        (
            RuntimeError,
            {"base": "unknown"},
        ),
    ],
)
async def test_form_errors(
    hass: HomeAssistant,
    mock_zeversolar_client: MagicMock,
    side_effect: Exception,
    errors: dict,
) -> None:
    """Test we handle errors."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    mock_zeversolar_client.get_data.side_effect = side_effect
    result2 = await hass.config_entries.flow.async_configure(
        flow_id=result["flow_id"],
        user_input={
            CONF_HOST: "test_ip",
        },
    )
    mock_zeversolar_client.get_data.side_effect = None

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == errors

    await _set_up_zeversolar(
        hass=hass, flow_id=result["flow_id"], mock_client=mock_zeversolar_client
    )


async def test_form_invalid_host(
    hass: HomeAssistant, mock_zeversolar_client: MagicMock
) -> None:
    """Test we handle a malformed host string when constructing the client."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    with patch(
        "homeassistant.components.zeversolar.config_flow.zeversolar.ZeverSolarClient",
        side_effect=ValueError("Invalid IPv6 URL"),
    ):
        result2 = await hass.config_entries.flow.async_configure(
            flow_id=result["flow_id"],
            user_input={
                CONF_HOST: "[::1",
            },
        )

    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == {"base": "invalid_host"}

    await _set_up_zeversolar(
        hass=hass, flow_id=result["flow_id"], mock_client=mock_zeversolar_client
    )


async def test_abort_already_configured(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_zeversolar_client: MagicMock,
) -> None:
    """Test we abort when the device is already configured."""
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("errors") is None
    assert "flow_id" in result

    with patch(
        "homeassistant.components.zeversolar.async_setup_entry",
    ) as mock_setup_entry:
        result2 = await hass.config_entries.flow.async_configure(
            flow_id=result["flow_id"],
            user_input={
                CONF_HOST: "test_ip",
            },
        )
        await hass.async_block_till_done()

    assert result2.get("type") is FlowResultType.ABORT
    assert result2.get("reason") == "already_configured"
    assert len(mock_setup_entry.mock_calls) == 0


async def _set_up_zeversolar(
    hass: HomeAssistant, flow_id: str, mock_client: MagicMock
) -> None:
    """Reusable successful setup of Zeversolar sensor."""
    mock_client.get_data.return_value.serial_number = "test_serial"
    with patch(
        "homeassistant.components.zeversolar.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        result2 = await hass.config_entries.flow.async_configure(
            flow_id=flow_id,
            user_input={
                CONF_HOST: "test_ip",
            },
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "Zeversolar"
    assert result2["data"] == {
        CONF_HOST: "test_ip",
    }
    assert len(mock_setup_entry.mock_calls) == 1


async def test_reconfigure(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_zeversolar_client: MagicMock,
) -> None:
    """Test reconfiguring the host of an existing entry."""
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert not result["errors"]

    with (
        patch(
            "homeassistant.components.zeversolar.config_flow.zeversolar.ZeverSolarClient",
            return_value=mock_zeversolar_client,
        ) as mock_client,
        patch(
            "homeassistant.components.zeversolar.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_configure(
            flow_id=result["flow_id"],
            user_input={CONF_HOST: "192.168.1.99"},
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "reconfigure_successful"
    assert config_entry.data == {CONF_HOST: "192.168.1.99"}
    mock_client.assert_called_once_with(host="192.168.1.99")
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("side_effect", "errors"),
    [
        (ZeverSolarHTTPNotFound, {"base": "invalid_host"}),
        (ZeverSolarHTTPError, {"base": "cannot_connect"}),
        (ZeverSolarConnectionError, {"base": "cannot_connect"}),
        (ZeverSolarTimeout, {"base": "timeout_connect"}),
        (RuntimeError, {"base": "unknown"}),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_zeversolar_client: MagicMock,
    side_effect: type[Exception],
    errors: dict[str, str],
) -> None:
    """Test errors during reconfigure flow and recovery."""
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    mock_zeversolar_client.get_data.side_effect = side_effect
    result2 = await hass.config_entries.flow.async_configure(
        flow_id=result["flow_id"],
        user_input={CONF_HOST: "192.168.1.99"},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["errors"] == errors

    mock_zeversolar_client.get_data.side_effect = None
    with patch(
        "homeassistant.components.zeversolar.async_setup_entry",
        return_value=None,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            flow_id=result["flow_id"],
            user_input={CONF_HOST: "192.168.1.99"},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.ABORT
    assert result3["reason"] == "reconfigure_successful"
    assert config_entry.data == {CONF_HOST: "192.168.1.99"}


async def test_reconfigure_unique_id_mismatch(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_zeversolar_client: MagicMock,
) -> None:
    """Test reconfigure aborts when the new host belongs to a different inverter."""
    original_host = config_entry.data[CONF_HOST]
    config_entry.add_to_hass(hass)
    mock_zeversolar_client.get_data.return_value.serial_number = "different_serial"

    result = await config_entry.start_reconfigure_flow(hass)
    result2 = await hass.config_entries.flow.async_configure(
        flow_id=result["flow_id"],
        user_input={CONF_HOST: "192.168.1.99"},
    )

    assert result2["type"] is FlowResultType.ABORT
    assert result2["reason"] == "unique_id_mismatch"
    assert config_entry.data == {CONF_HOST: original_host}
