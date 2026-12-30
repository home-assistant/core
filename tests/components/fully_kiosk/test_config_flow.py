"""Test the Fully Kiosk Browser config flow."""

import json
from unittest.mock import AsyncMock, MagicMock, Mock

from aiohttp.client_exceptions import ClientConnectorError
from fullykiosk import FullyKioskError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_load_fixture

from homeassistant.components.fully_kiosk.const import DOMAIN
from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_IGNORE,
    SOURCE_MQTT,
    SOURCE_USER,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.mqtt import MqttServiceInfo


async def test_user_flow(
    hass: HomeAssistant,
    mock_fully_kiosk_config_flow: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test the full user initiated config flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "user"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "1.1.1.1",
            CONF_PASSWORD: "test-password",
            CONF_SSL: False,
            CONF_VERIFY_SSL: False,
        },
    )

    assert result2.get("type") is FlowResultType.CREATE_ENTRY
    assert result2.get("title") == "Test device"
    assert result2.get("data") == {
        CONF_HOST: "1.1.1.1",
        CONF_PASSWORD: "test-password",
        CONF_MAC: "aa:bb:cc:dd:ee:ff",
        CONF_SSL: False,
        CONF_VERIFY_SSL: False,
    }
    assert "result" in result2
    assert result2["result"].unique_id == "12345"

    assert len(mock_setup_entry.mock_calls) == 1
    assert len(mock_fully_kiosk_config_flow.getDeviceInfo.mock_calls) == 1


@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        (FullyKioskError("error", "status"), "cannot_connect"),
        (ClientConnectorError(None, Mock()), "cannot_connect"),
        (TimeoutError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
async def test_errors(
    hass: HomeAssistant,
    mock_fully_kiosk_config_flow: MagicMock,
    mock_setup_entry: AsyncMock,
    side_effect: Exception,
    reason: str,
) -> None:
    """Test errors raised during flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    flow_id = result["flow_id"]

    mock_fully_kiosk_config_flow.getDeviceInfo.side_effect = side_effect
    result2 = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={
            CONF_HOST: "1.1.1.1",
            CONF_PASSWORD: "test-password",
            CONF_SSL: False,
            CONF_VERIFY_SSL: False,
        },
    )

    assert result2.get("type") is FlowResultType.FORM
    assert result2.get("step_id") == "user"
    assert result2.get("errors") == {"base": reason}

    assert len(mock_fully_kiosk_config_flow.getDeviceInfo.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 0

    mock_fully_kiosk_config_flow.getDeviceInfo.side_effect = None
    result3 = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={
            CONF_HOST: "1.1.1.1",
            CONF_PASSWORD: "test-password",
            CONF_SSL: True,
            CONF_VERIFY_SSL: False,
        },
    )

    assert result3.get("type") is FlowResultType.CREATE_ENTRY
    assert result3.get("title") == "Test device"
    assert result3.get("data") == {
        CONF_HOST: "1.1.1.1",
        CONF_PASSWORD: "test-password",
        CONF_MAC: "aa:bb:cc:dd:ee:ff",
        CONF_SSL: True,
        CONF_VERIFY_SSL: False,
    }
    assert "result" in result3
    assert result3["result"].unique_id == "12345"

    assert len(mock_fully_kiosk_config_flow.getDeviceInfo.mock_calls) == 2
    assert len(mock_setup_entry.mock_calls) == 1


async def test_duplicate_updates_existing_entry(
    hass: HomeAssistant,
    mock_fully_kiosk_config_flow: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test adding existing device updates existing entry."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "user"

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: "1.1.1.1",
            CONF_PASSWORD: "test-password",
            CONF_SSL: True,
            CONF_VERIFY_SSL: True,
        },
    )

    assert result2.get("type") is FlowResultType.ABORT
    assert result2.get("reason") == "already_configured"
    assert mock_config_entry.data == {
        CONF_HOST: "1.1.1.1",
        CONF_PASSWORD: "test-password",
        CONF_MAC: "aa:bb:cc:dd:ee:ff",
        CONF_SSL: True,
        CONF_VERIFY_SSL: True,
    }

    assert len(mock_fully_kiosk_config_flow.getDeviceInfo.mock_calls) == 1


@pytest.mark.usefixtures("mock_setup_entry")
async def test_dhcp_discovery_with_ignored_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test DHCP discovery updates the entry when another device is ignored."""
    MockConfigEntry(
        domain=DOMAIN, unique_id="ignored", source=SOURCE_IGNORE, data={}
    ).add_to_hass(hass)
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            hostname="tablet",
            ip="127.0.0.2",
            macaddress="aabbccddeeff",
        ),
    )

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"
    assert mock_config_entry.data[CONF_HOST] == "127.0.0.2"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_dhcp_discovery_updates_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test DHCP discovery updates config entries."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            hostname="tablet",
            ip="127.0.0.2",
            macaddress="aabbccddeeff",
        ),
    )

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"
    assert mock_config_entry.data == {
        CONF_HOST: "127.0.0.2",
        CONF_PASSWORD: "mocked-password",
        CONF_MAC: "aa:bb:cc:dd:ee:ff",
        CONF_SSL: False,
        CONF_VERIFY_SSL: False,
    }


async def test_dhcp_unknown_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unknown DHCP discovery aborts flow."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            hostname="tablet",
            ip="127.0.0.2",
            macaddress="aabbccddee00",
        ),
    )

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "unknown"


@pytest.mark.parametrize(
    ("payload_file", "host"),
    [
        pytest.param("mqtt-discovery-deviceinfo.json", "192.168.1.234", id="deviceId"),
        pytest.param(
            "mqtt-discovery-deviceinfo-compact.json", "192.0.2.10", id="deviceID"
        ),
    ],
)
async def test_mqtt_discovery_flow(
    hass: HomeAssistant,
    mock_fully_kiosk_config_flow: MagicMock,
    mock_setup_entry: AsyncMock,
    payload_file: str,
    host: str,
) -> None:
    """Test MQTT discovery configuration flow."""
    payload = await async_load_fixture(hass, payload_file, DOMAIN)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_MQTT},
        data=MqttServiceInfo(
            topic="fully/deviceInfo/e1c9bb1-df31b345",
            payload=payload,
            qos=0,
            retain=False,
            subscribed_topic="fully/deviceInfo/+",
            timestamp=None,
        ),
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "discovery_confirm"

    confirmResult = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PASSWORD: "test-password",
            CONF_SSL: False,
            CONF_VERIFY_SSL: False,
        },
    )

    assert confirmResult
    assert confirmResult.get("type") is FlowResultType.CREATE_ENTRY
    assert confirmResult.get("title") == "Test device"
    assert confirmResult.get("data") == {
        CONF_HOST: host,
        CONF_PASSWORD: "test-password",
        CONF_MAC: "aa:bb:cc:dd:ee:ff",
        CONF_SSL: False,
        CONF_VERIFY_SSL: False,
    }
    assert "result" in confirmResult
    assert confirmResult["result"].unique_id == "12345"

    assert len(mock_setup_entry.mock_calls) == 1
    assert len(mock_fully_kiosk_config_flow.getDeviceInfo.mock_calls) == 1


async def test_mqtt_discovery_flow_no_device_id(hass: HomeAssistant) -> None:
    """Test MQTT discovery flow aborts when the payload has no device ID."""
    payload = json.dumps(
        {
            "deviceName": "Test device",
            "ip4": "192.0.2.10",
            "hostname4": "192.0.2.10",
        }
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_MQTT},
        data=MqttServiceInfo(
            topic="fully/deviceInfo/e1c9bb1-df31b345",
            payload=payload,
            qos=0,
            retain=False,
            subscribed_topic="fully/deviceInfo/+",
            timestamp=None,
        ),
    )
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "invalid_discovery_info"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure(
    hass: HomeAssistant,
    mock_fully_kiosk_config_flow: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the reconfigure flow."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "2.2.2.2",
            CONF_PASSWORD: "new-password",
            CONF_SSL: True,
            CONF_VERIFY_SSL: True,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "2.2.2.2"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"
    assert mock_config_entry.data[CONF_SSL] is True
    assert mock_config_entry.data[CONF_VERIFY_SSL] is True
    assert len(mock_fully_kiosk_config_flow.getDeviceInfo.mock_calls) == 1


async def test_reconfigure_unique_id_mismatch(
    hass: HomeAssistant,
    mock_fully_kiosk_config_flow: MagicMock,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure aborts when device returns a different unique ID."""
    mock_config_entry.add_to_hass(hass)

    mock_fully_kiosk_config_flow.getDeviceInfo.return_value = {
        "deviceName": "Other device",
        "deviceID": "67890",
        "Mac": "FF:EE:DD:CC:BB:AA",
    }

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "3.3.3.3",
            CONF_PASSWORD: "other-password",
            CONF_SSL: False,
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert len(mock_setup_entry.mock_calls) == 0


@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        (FullyKioskError("error", "status"), "cannot_connect"),
        (ClientConnectorError(None, Mock()), "cannot_connect"),
        (TimeoutError, "cannot_connect"),
        (RuntimeError, "unknown"),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    mock_fully_kiosk_config_flow: MagicMock,
    mock_setup_entry: AsyncMock,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    reason: str,
) -> None:
    """Test error handling during reconfigure flow."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    mock_fully_kiosk_config_flow.getDeviceInfo.side_effect = side_effect
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "2.2.2.2",
            CONF_PASSWORD: "new-password",
            CONF_SSL: True,
            CONF_VERIFY_SSL: True,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}

    # Verify we can recover from this disaster
    mock_fully_kiosk_config_flow.getDeviceInfo.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_HOST: "2.2.2.2",
            CONF_PASSWORD: "new-password",
            CONF_SSL: True,
            CONF_VERIFY_SSL: True,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_HOST] == "2.2.2.2"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"
    assert mock_config_entry.data[CONF_SSL] is True
    assert mock_config_entry.data[CONF_VERIFY_SSL] is True
    assert len(mock_setup_entry.mock_calls) == 1
