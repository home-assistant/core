"""Test the Xiaomi Miio config flow."""

import asyncio
from collections.abc import Generator
from dataclasses import replace
from ipaddress import ip_address
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from construct.core import ChecksumError
from micloud.micloudexception import MiCloudAccessDenied
from miio import DeviceException
import pytest
from pytest_homeassistant.common import MockConfigEntry
from xiaomi_cloud_qr import (
    Account,
    CannotConnect,
    Device,
    QrCode,
    QrExpired,
    QrRejected,
    QrUnavailable,
    XiaomiCloudError,
)

from homeassistant import config_entries
from homeassistant.components.xiaomi_miio import const
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_MAC, CONF_MODEL, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from . import TEST_MAC

ZEROCONF_NAME = "name"
ZEROCONF_PROP = "properties"
ZEROCONF_MAC = "mac"

TEST_HOST = "1.2.3.4"
TEST_HOST2 = "5.6.7.8"
TEST_CLOUD_USER = "username"
TEST_CLOUD_PASS = "password"
TEST_CLOUD_COUNTRY = "cn"
TEST_TOKEN = "12345678901234567890123456789012"
TEST_NAME = "Test_Gateway"
TEST_NAME2 = "Test_Gateway_2"
TEST_MODEL = const.MODELS_GATEWAY[0]
TEST_MAC2 = "mn:op:qr:st:uv:wx"
TEST_MAC_DEVICE = "abcdefghijkl"
TEST_MAC_DEVICE2 = "mnopqrstuvwx"
TEST_GATEWAY_ID = TEST_MAC
TEST_HARDWARE_VERSION = "AB123"
TEST_FIRMWARE_VERSION = "1.2.3_456"
TEST_ZEROCONF_NAME = "lumi-gateway-v3_miio12345678._miio._udp.local."
TEST_CLOUD_DEVICES_1 = [
    {
        "parent_id": None,
        "name": TEST_NAME,
        "model": TEST_MODEL,
        "localip": TEST_HOST,
        "mac": TEST_MAC_DEVICE,
        "token": TEST_TOKEN,
    }
]
TEST_CLOUD_DEVICES_2 = [
    {
        "parent_id": None,
        "name": TEST_NAME,
        "model": TEST_MODEL,
        "localip": TEST_HOST,
        "mac": TEST_MAC_DEVICE,
        "token": TEST_TOKEN,
    },
    {
        "parent_id": None,
        "name": TEST_NAME2,
        "model": TEST_MODEL,
        "localip": TEST_HOST2,
        "mac": TEST_MAC_DEVICE2,
        "token": TEST_TOKEN,
    },
]


@pytest.fixture(name="xiaomi_miio_connect", autouse=True)
def xiaomi_miio_connect_fixture():
    """Mock miio connection and entry setup."""
    mock_info = get_mock_info()

    with (
        patch(
            "homeassistant.components.xiaomi_miio.device.Device.info",
            return_value=mock_info,
        ),
        patch(
            "homeassistant.components.xiaomi_miio.config_flow.MiCloud.login",
            return_value=True,
        ),
        patch(
            "homeassistant.components.xiaomi_miio.config_flow.MiCloud.get_devices",
            return_value=TEST_CLOUD_DEVICES_1,
        ),
        patch(
            "homeassistant.components.xiaomi_miio.async_setup_entry", return_value=None
        ),
        patch(
            "homeassistant.components.xiaomi_miio.async_unload_entry", return_value=None
        ),
    ):
        yield


def get_mock_info(
    model=TEST_MODEL,
    mac_address=TEST_MAC,
    hardware_version=TEST_HARDWARE_VERSION,
    firmware_version=TEST_FIRMWARE_VERSION,
):
    """Return a mock gateway info instance."""
    gateway_info = Mock()
    gateway_info.model = model
    gateway_info.mac_address = mac_address
    gateway_info.hardware_version = hardware_version
    gateway_info.firmware_version = firmware_version

    return gateway_info


async def async_choose_credentials(
    hass: HomeAssistant, result: ConfigFlowResult
) -> ConfigFlowResult:
    """Choose the credentials in the menu of login methods."""
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "login_method"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cloud"}
    )


async def test_config_flow_step_gateway_connect_error(hass: HomeAssistant) -> None:
    """Test config flow, gateway connection error."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {const.CONF_MANUAL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        side_effect=DeviceException({}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: TEST_HOST, CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connect"
    assert result["errors"] == {"base": "cannot_connect"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_MODEL: TEST_MODEL},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_config_flow_gateway_success(hass: HomeAssistant) -> None:
    """Test a successful config flow."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {const.CONF_MANUAL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: TEST_HOST, CONF_TOKEN: TEST_TOKEN},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_MODEL
    assert result["data"] == {
        const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
        const.CONF_CLOUD_USERNAME: None,
        const.CONF_CLOUD_PASSWORD: None,
        const.CONF_CLOUD_COUNTRY: None,
        CONF_HOST: TEST_HOST,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: TEST_MODEL,
        CONF_MAC: TEST_MAC,
    }
    assert result["result"].unique_id == TEST_MAC


async def test_config_flow_gateway_cloud_success(hass: HomeAssistant) -> None:
    """Test a successful config flow using cloud."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
            const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
            const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_NAME
    assert result["data"] == {
        const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
        const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
        const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
        const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
        CONF_HOST: TEST_HOST,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: TEST_MODEL,
        CONF_MAC: TEST_MAC,
    }
    assert result["result"].unique_id == TEST_MAC


async def test_config_flow_gateway_cloud_multiple_success(hass: HomeAssistant) -> None:
    """Test a successful config flow using cloud with multiple devices."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.xiaomi_miio.config_flow.MiCloud.get_devices",
        return_value=TEST_CLOUD_DEVICES_2,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
                const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
                const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"select_device": f"{TEST_NAME2} - {TEST_MODEL}"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_NAME2
    assert result["data"] == {
        const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
        const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
        const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
        const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
        CONF_HOST: TEST_HOST2,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: TEST_MODEL,
        CONF_MAC: TEST_MAC2,
    }
    assert result["result"].unique_id == TEST_MAC2


async def test_config_flow_gateway_cloud_incomplete(hass: HomeAssistant) -> None:
    """Test a failed config flow using incomplete cloud credentials."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
            const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {"base": "cloud_credentials_incomplete"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
            const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
            const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_config_flow_gateway_cloud_login_error(hass: HomeAssistant) -> None:
    """Test a failed config flow using cloud login error."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.xiaomi_miio.config_flow.MiCloud.login",
        return_value=False,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
                const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
                const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {"base": "cloud_login_error"}

    with patch(
        "homeassistant.components.xiaomi_miio.config_flow.MiCloud.login",
        side_effect=MiCloudAccessDenied({}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
                const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
                const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    # pylint: disable-next=home-assistant-tests-config-flow-error-recovery
    assert result["errors"] == {"base": "cloud_login_error"}

    with patch(
        "homeassistant.components.xiaomi_miio.config_flow.MiCloud.login",
        side_effect=Exception({}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
                const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
                const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


async def test_config_flow_gateway_cloud_no_devices(hass: HomeAssistant) -> None:
    """Test a failed config flow using cloud with no devices."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.xiaomi_miio.config_flow.MiCloud.get_devices",
        return_value=[],
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
                const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
                const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    # pylint: disable-next=home-assistant-tests-config-flow-error-recovery
    assert result["errors"] == {"base": "cloud_no_devices"}

    with patch(
        "homeassistant.components.xiaomi_miio.config_flow.MiCloud.get_devices",
        side_effect=Exception({}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
                const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
                const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


async def test_config_flow_gateway_cloud_missing_token(hass: HomeAssistant) -> None:
    """Test a failed config flow using cloud with a missing token."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    cloud_device = [
        {
            "parent_id": None,
            "name": TEST_NAME,
            "model": TEST_MODEL,
            "localip": TEST_HOST,
            "mac": TEST_MAC_DEVICE,
            "token": None,
        }
    ]

    with patch(
        "homeassistant.components.xiaomi_miio.config_flow.MiCloud.get_devices",
        return_value=cloud_device,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
                const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
                const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
            },
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "incomplete_info"


async def test_zeroconf_gateway_success(hass: HomeAssistant) -> None:
    """Test a successful zeroconf discovery of a gateway."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address(TEST_HOST),
            ip_addresses=[ip_address(TEST_HOST)],
            hostname="mock_hostname",
            name=TEST_ZEROCONF_NAME,
            port=None,
            properties={ZEROCONF_MAC: TEST_MAC},
            type="mock_type",
        ),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
            const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
            const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TEST_NAME
    assert result["data"] == {
        const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
        const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
        const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
        const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
        CONF_HOST: TEST_HOST,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: TEST_MODEL,
        CONF_MAC: TEST_MAC,
    }
    assert result["result"].unique_id == TEST_MAC


async def test_zeroconf_unknown_device(hass: HomeAssistant) -> None:
    """Test a failed zeroconf discovery because of a unknown device."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address(TEST_HOST),
            ip_addresses=[ip_address(TEST_HOST)],
            hostname="mock_hostname",
            name="not-a-xiaomi-miio-device",
            port=None,
            properties={ZEROCONF_MAC: TEST_MAC},
            type="mock_type",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_xiaomi_miio"


async def test_zeroconf_no_data(hass: HomeAssistant) -> None:
    """Test a failed zeroconf discovery because of no data."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=None,
            ip_addresses=[],
            hostname="mock_hostname",
            name=None,
            port=None,
            properties={},
            type="mock_type",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_xiaomi_miio"


async def test_zeroconf_missing_data(hass: HomeAssistant) -> None:
    """Test a failed zeroconf discovery because of missing data."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address(TEST_HOST),
            ip_addresses=[ip_address(TEST_HOST)],
            hostname="mock_hostname",
            name=TEST_ZEROCONF_NAME,
            port=None,
            properties={},
            type="mock_type",
        ),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_xiaomi_miio"


async def test_config_flow_step_device_connect_error(hass: HomeAssistant) -> None:
    """Test config flow, device connection error."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {const.CONF_MANUAL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        side_effect=DeviceException({}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: TEST_HOST, CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connect"
    assert result["errors"] == {"base": "cannot_connect"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_MODEL: TEST_MODEL},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_config_flow_step_unknown_device(hass: HomeAssistant) -> None:
    """Test config flow, unknown device error."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {const.CONF_MANUAL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    mock_info = get_mock_info(model="UNKNOWN")

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        return_value=mock_info,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: TEST_HOST, CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connect"
    assert result["errors"] == {"base": "unknown_device"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_MODEL: TEST_MODEL},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_config_flow_step_device_manual_model_error(hass: HomeAssistant) -> None:
    """Test config flow, device connection error, model None."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {const.CONF_MANUAL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        return_value=get_mock_info(model=None),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: TEST_HOST, CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connect"
    # pylint: disable-next=home-assistant-tests-config-flow-error-recovery
    assert result["errors"] == {"base": "cannot_connect"}

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        side_effect=Exception({}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_MODEL: TEST_MODEL},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


async def test_config_flow_step_device_manual_model_succes(hass: HomeAssistant) -> None:
    """Test config flow, device connection error, manual model."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {const.CONF_MANUAL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    error = DeviceException({})
    error.__cause__ = ChecksumError({})
    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        side_effect=error,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: TEST_HOST, CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "connect"
    assert result["errors"] == {"base": "wrong_token"}

    overwrite_model = const.MODELS_VACUUM[0]

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        side_effect=DeviceException({}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_MODEL: overwrite_model},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == overwrite_model
    assert result["data"] == {
        const.CONF_FLOW_TYPE: CONF_DEVICE,
        const.CONF_CLOUD_USERNAME: None,
        const.CONF_CLOUD_PASSWORD: None,
        const.CONF_CLOUD_COUNTRY: None,
        CONF_HOST: TEST_HOST,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: overwrite_model,
        CONF_MAC: None,
    }


async def config_flow_device_success(hass: HomeAssistant, model_to_test: str) -> None:
    """Test a successful config flow for a device (base class)."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {const.CONF_MANUAL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    mock_info = get_mock_info(model=model_to_test)

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        return_value=mock_info,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: TEST_HOST, CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == model_to_test
    assert result["data"] == {
        const.CONF_FLOW_TYPE: CONF_DEVICE,
        const.CONF_CLOUD_USERNAME: None,
        const.CONF_CLOUD_PASSWORD: None,
        const.CONF_CLOUD_COUNTRY: None,
        CONF_HOST: TEST_HOST,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: model_to_test,
        CONF_MAC: TEST_MAC,
    }


async def config_flow_generic_roborock(hass: HomeAssistant) -> None:
    """Test a successful config flow for a generic roborock vacuum."""
    dummy_model = "roborock.vacuum.dummy"

    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {const.CONF_MANUAL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    mock_info = get_mock_info(model=dummy_model)

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        return_value=mock_info,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: TEST_HOST, CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == dummy_model
    assert result["data"] == {
        const.CONF_FLOW_TYPE: CONF_DEVICE,
        const.CONF_CLOUD_USERNAME: None,
        const.CONF_CLOUD_PASSWORD: None,
        const.CONF_CLOUD_COUNTRY: None,
        CONF_HOST: TEST_HOST,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: dummy_model,
        CONF_MAC: TEST_MAC,
    }


async def zeroconf_device_success(
    hass: HomeAssistant, zeroconf_name_to_test: str, model_to_test: str
) -> None:
    """Test a successful zeroconf discovery of a device  (base class)."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN,
        context={"source": config_entries.SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address(TEST_HOST),
            ip_addresses=[ip_address(TEST_HOST)],
            hostname="mock_hostname",
            name=zeroconf_name_to_test,
            port=None,
            properties={"poch": f"0:mac={TEST_MAC_DEVICE}\x00"},
            type="mock_type",
        ),
    )

    result = await async_choose_credentials(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {const.CONF_MANUAL: True},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    mock_info = get_mock_info(model=model_to_test)

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        return_value=mock_info,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == model_to_test
    assert result["data"] == {
        const.CONF_FLOW_TYPE: CONF_DEVICE,
        const.CONF_CLOUD_USERNAME: None,
        const.CONF_CLOUD_PASSWORD: None,
        const.CONF_CLOUD_COUNTRY: None,
        CONF_HOST: TEST_HOST,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: model_to_test,
        CONF_MAC: TEST_MAC,
    }


async def test_config_flow_plug_success(hass: HomeAssistant) -> None:
    """Test a successful config flow for a plug."""
    test_plug_model = const.MODELS_SWITCH[0]
    await config_flow_device_success(hass, test_plug_model)


async def test_zeroconf_plug_success(hass: HomeAssistant) -> None:
    """Test a successful zeroconf discovery of a plug."""
    test_plug_model = const.MODELS_SWITCH[0]
    test_zeroconf_name = const.MODELS_SWITCH[0].replace(".", "-")
    await zeroconf_device_success(hass, test_zeroconf_name, test_plug_model)


async def test_config_flow_vacuum_success(hass: HomeAssistant) -> None:
    """Test a successful config flow for a vacuum."""
    test_vacuum_model = const.MODELS_VACUUM[0]
    await config_flow_device_success(hass, test_vacuum_model)


async def test_zeroconf_vacuum_success(hass: HomeAssistant) -> None:
    """Test a successful zeroconf discovery of a vacuum."""
    test_vacuum_model = const.MODELS_VACUUM[0]
    test_zeroconf_name = const.MODELS_VACUUM[0].replace(".", "-")
    await zeroconf_device_success(hass, test_zeroconf_name, test_vacuum_model)


async def test_options_flow(hass: HomeAssistant) -> None:
    """Test specifying non default settings using options flow."""
    config_entry = MockConfigEntry(
        domain=const.DOMAIN,
        unique_id=TEST_GATEWAY_ID,
        data={
            const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
            const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
            const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
            const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
            CONF_HOST: TEST_HOST,
            CONF_TOKEN: TEST_TOKEN,
            CONF_MODEL: TEST_MODEL,
            CONF_MAC: TEST_MAC,
        },
        title=TEST_NAME,
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            const.CONF_CLOUD_SUBDEVICES: True,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        const.CONF_CLOUD_SUBDEVICES: True,
    }


async def test_options_flow_incomplete(hass: HomeAssistant) -> None:
    """Test specifying incomplete settings using options flow."""
    config_entry = MockConfigEntry(
        domain=const.DOMAIN,
        unique_id=TEST_GATEWAY_ID,
        data={
            const.CONF_CLOUD_USERNAME: None,
            const.CONF_CLOUD_PASSWORD: None,
            const.CONF_CLOUD_COUNTRY: None,
            const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
            CONF_HOST: TEST_HOST,
            CONF_TOKEN: TEST_TOKEN,
            CONF_MODEL: TEST_MODEL,
            CONF_MAC: TEST_MAC,
        },
        title=TEST_NAME,
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            const.CONF_CLOUD_SUBDEVICES: True,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["errors"] == {"base": "cloud_credentials_incomplete"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            const.CONF_CLOUD_SUBDEVICES: False,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reauth(hass: HomeAssistant) -> None:
    """Test a reauth flow."""
    config_entry = MockConfigEntry(
        domain=const.DOMAIN,
        unique_id=TEST_GATEWAY_ID,
        data={
            const.CONF_CLOUD_USERNAME: None,
            const.CONF_CLOUD_PASSWORD: None,
            const.CONF_CLOUD_COUNTRY: None,
            const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
            CONF_HOST: TEST_HOST,
            CONF_TOKEN: TEST_TOKEN,
            CONF_MODEL: TEST_MODEL,
            CONF_MAC: TEST_MAC,
        },
        title=TEST_NAME,
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await config_entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
            const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
            const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"

    config_data = config_entry.data.copy()
    assert config_data == {
        const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
        const.CONF_CLOUD_USERNAME: TEST_CLOUD_USER,
        const.CONF_CLOUD_PASSWORD: TEST_CLOUD_PASS,
        const.CONF_CLOUD_COUNTRY: TEST_CLOUD_COUNTRY,
        CONF_HOST: TEST_HOST,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: TEST_MODEL,
        CONF_MAC: TEST_MAC,
    }


def _checksum_error() -> DeviceException:
    """Return a device exception caused by a wrong token."""
    error = DeviceException({})
    error.__cause__ = ChecksumError({})
    return error


@pytest.fixture
def mock_reconfigure_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry to reconfigure."""
    config_entry = MockConfigEntry(
        domain=const.DOMAIN,
        unique_id=TEST_GATEWAY_ID,
        data={
            const.CONF_CLOUD_USERNAME: None,
            const.CONF_CLOUD_PASSWORD: None,
            const.CONF_CLOUD_COUNTRY: None,
            const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
            CONF_HOST: TEST_HOST,
            CONF_TOKEN: TEST_TOKEN,
            CONF_MODEL: TEST_MODEL,
            CONF_MAC: TEST_MAC,
        },
        title=TEST_NAME,
    )
    config_entry.add_to_hass(hass)
    return config_entry


async def test_reconfigure(
    hass: HomeAssistant, mock_reconfigure_entry: MockConfigEntry
) -> None:
    """Test reconfiguring the host and token."""
    new_token = "abcdefabcdefabcdefabcdefabcdefab"
    result = await mock_reconfigure_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: TEST_HOST2, CONF_TOKEN: new_token},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_reconfigure_entry.data == {
        const.CONF_CLOUD_USERNAME: None,
        const.CONF_CLOUD_PASSWORD: None,
        const.CONF_CLOUD_COUNTRY: None,
        const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
        CONF_HOST: TEST_HOST2,
        CONF_TOKEN: new_token,
        CONF_MODEL: TEST_MODEL,
        CONF_MAC: TEST_MAC,
    }


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(DeviceException({}), "cannot_connect", id="cannot_connect"),
        pytest.param(_checksum_error(), "wrong_token", id="wrong_token"),
        pytest.param(Exception({}), "unknown", id="unknown"),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant,
    mock_reconfigure_entry: MockConfigEntry,
    side_effect: Exception,
    error: str,
) -> None:
    """Test errors during reconfigure and recovery."""
    result = await mock_reconfigure_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        side_effect=side_effect,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: TEST_HOST2, CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: TEST_HOST2, CONF_TOKEN: TEST_TOKEN},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_reconfigure_entry.data[CONF_HOST] == TEST_HOST2


async def test_reconfigure_unique_id_mismatch(
    hass: HomeAssistant, mock_reconfigure_entry: MockConfigEntry
) -> None:
    """Test reconfigure aborts when the host points to another device."""
    result = await mock_reconfigure_entry.start_reconfigure_flow(hass)

    with patch(
        "homeassistant.components.xiaomi_miio.device.Device.info",
        return_value=get_mock_info(mac_address=TEST_MAC2),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: TEST_HOST2, CONF_TOKEN: TEST_TOKEN},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_reconfigure_entry.data[CONF_HOST] == TEST_HOST


async def test_reconfigure_entry_without_unique_id(hass: HomeAssistant) -> None:
    """Test reconfiguring an entry set up with a manual model keeps its ID."""
    config_entry = MockConfigEntry(
        domain=const.DOMAIN,
        unique_id=None,
        data={
            const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
            CONF_HOST: TEST_HOST,
            CONF_TOKEN: TEST_TOKEN,
            CONF_MODEL: TEST_MODEL,
            CONF_MAC: None,
        },
        title=TEST_NAME,
    )
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: TEST_HOST2, CONF_TOKEN: TEST_TOKEN},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_HOST] == TEST_HOST2
    assert config_entry.unique_id is None


async def test_reconfigure_entry_without_unique_id_already_configured(
    hass: HomeAssistant, mock_reconfigure_entry: MockConfigEntry
) -> None:
    """Test reconfiguring an entry without unique ID to another entry's device."""
    config_entry = MockConfigEntry(
        domain=const.DOMAIN,
        unique_id=None,
        data={
            const.CONF_FLOW_TYPE: const.CONF_GATEWAY,
            CONF_HOST: TEST_HOST2,
            CONF_TOKEN: TEST_TOKEN,
            CONF_MODEL: TEST_MODEL,
            CONF_MAC: None,
        },
        title=TEST_NAME,
    )
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: TEST_HOST, CONF_TOKEN: TEST_TOKEN},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_HOST] == TEST_HOST2
    assert config_entry.unique_id is None


TEST_QR_ACCOUNT = Account("user", "ssecurity", "token")
TEST_QR_DEVICE = Device(
    did="1",
    name=TEST_NAME,
    model=const.MODELS_VACUUM[0],
    host=TEST_HOST,
    mac=TEST_MAC_DEVICE,
    token=TEST_TOKEN,
    parent_id=None,
    is_online=True,
    region="de",
)


@pytest.fixture(name="qr_login")
def qr_login_fixture() -> Generator[Mock]:
    """Mock the QR code login; the code is approved from the start."""
    sessions: list[Mock] = []

    def create_session(*args: Any, **kwargs: Any) -> Mock:
        sessions.append(Mock())
        return sessions[-1]

    with (
        patch(
            "homeassistant.components.xiaomi_miio.config_flow.async_create_clientsession",
            side_effect=create_session,
        ),
        patch("homeassistant.components.xiaomi_miio.config_flow.QrLogin") as mock_login,
        patch(
            "homeassistant.components.xiaomi_miio.config_flow.get_devices",
            return_value=[TEST_QR_DEVICE],
        ) as mock_devices,
        patch(
            "homeassistant.components.xiaomi_miio.config_flow.QR_APPROVAL_TIMEOUT", 0.01
        ),
    ):
        login = mock_login.return_value
        login.get_code = AsyncMock(
            return_value=QrCode("https://qr", b"", "https://login", 300)
        )
        login.wait = AsyncMock(return_value=TEST_QR_ACCOUNT)
        login.get_devices = mock_devices
        yield login
        # Every test ends its flow
        assert sessions
        for session in sessions:
            session.detach.assert_called_once()


async def async_start_qr(hass: HomeAssistant) -> ConfigFlowResult:
    """Start a flow and choose the QR code."""
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "qr"}
    )


async def async_submit_qr(hass: HomeAssistant, flow_id: str) -> ConfigFlowResult:
    """Submit an approved QR code and select the only device."""
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select"
    [option] = result["data_schema"].schema["select_device"].container
    return await hass.config_entries.flow.async_configure(
        flow_id, {"select_device": option}
    )


async def test_qr_login(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test a device is set up with a QR code, without storing credentials."""
    result = await async_start_qr(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "qr"
    assert result["errors"] == {}
    assert result["description_placeholders"] == {"login_url": "https://login"}
    assert result["data_schema"].schema["qr_code"].config["data"] == "https://qr"

    result = await async_submit_qr(hass, result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(TEST_MAC_DEVICE)
    assert result["title"] == TEST_NAME
    assert result["data"] == {
        const.CONF_FLOW_TYPE: CONF_DEVICE,
        const.CONF_CLOUD_USERNAME: None,
        const.CONF_CLOUD_PASSWORD: None,
        const.CONF_CLOUD_COUNTRY: None,
        CONF_HOST: TEST_HOST,
        CONF_TOKEN: TEST_TOKEN,
        CONF_MODEL: const.MODELS_VACUUM[0],
        CONF_MAC: format_mac(TEST_MAC_DEVICE),
    }


async def test_qr_login_select_device(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test only usable devices are offered."""
    qr_login.get_devices.return_value = [
        TEST_QR_DEVICE,
        replace(TEST_QR_DEVICE, did="2", name=TEST_NAME2, host=TEST_HOST2),
        replace(TEST_QR_DEVICE, did="3", name="No token", token=None),
        replace(TEST_QR_DEVICE, did="4", name="No address", host=None),
        replace(TEST_QR_DEVICE, did="5", name="Unsupported", model="other.device"),
        replace(TEST_QR_DEVICE, did="6", name="Subdevice", parent_id="1"),
        replace(TEST_QR_DEVICE, did="7", name="Gateway", model=TEST_MODEL),
    ]
    result = await async_start_qr(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["step_id"] == "select"
    options = result["data_schema"].schema["select_device"].container
    assert options == [
        f"{name} - {const.MODELS_VACUUM[0]}" for name in (TEST_NAME, TEST_NAME2)
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"select_device": options[1]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(TEST_MAC_DEVICE)
    assert result["data"][CONF_HOST] == TEST_HOST2


async def test_qr_login_not_approved_yet(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test the same QR code stays until it is approved."""
    approved = asyncio.Event()

    async def wait() -> Account:
        await approved.wait()
        return TEST_QR_ACCOUNT

    qr_login.wait.side_effect = wait
    result = await async_start_qr(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["step_id"] == "qr"
    assert result["errors"] == {"base": "qr_not_approved"}
    qr_login.get_code.assert_awaited_once()

    approved.set()
    result = await async_submit_qr(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(TEST_MAC_DEVICE)


@pytest.mark.parametrize(
    ("login_error", "devices", "error"),
    [
        (QrExpired, None, "qr_expired"),
        (QrRejected, None, "qr_login_error"),
        (CannotConnect, None, "cannot_connect"),
        (None, [], "cloud_no_devices"),
        (None, CannotConnect, "cannot_connect"),
    ],
)
async def test_qr_login_errors(
    hass: HomeAssistant,
    qr_login: Mock,
    login_error: type[XiaomiCloudError] | None,
    devices: list[Device] | type[XiaomiCloudError] | None,
    error: str,
) -> None:
    """Test a new QR code is offered after an error."""
    # The new code is waited for right away
    qr_login.wait.side_effect = [login_error or TEST_QR_ACCOUNT, TEST_QR_ACCOUNT]
    qr_login.get_devices.side_effect = [devices]
    result = await async_start_qr(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["step_id"] == "qr"
    assert result["errors"] == {"base": error}
    assert qr_login.get_code.await_count == 2

    qr_login.get_devices.side_effect = None
    result = await async_submit_qr(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(TEST_MAC_DEVICE)


async def test_qr_login_unexpected_error(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test the flow is aborted on an unexpected error."""
    qr_login.get_devices.side_effect = ValueError
    result = await async_start_qr(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


async def test_qr_code_unavailable(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test a QR code can be requested again."""
    qr_login.get_code.side_effect = QrUnavailable
    result = await async_start_qr(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "qr_unavailable"
    assert result["errors"] == {"base": "cannot_connect"}

    qr_login.get_code.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "qr"
    assert result["errors"] == {}
    result = await async_submit_qr(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(TEST_MAC_DEVICE)


async def async_start_qr_reauth(
    hass: HomeAssistant, mac: str | None
) -> tuple[MockConfigEntry, ConfigFlowResult]:
    """Start the reauthentication of a device and choose the QR code."""
    entry = MockConfigEntry(
        domain=const.DOMAIN,
        unique_id=mac,
        data={
            const.CONF_FLOW_TYPE: CONF_DEVICE,
            CONF_HOST: TEST_HOST,
            CONF_TOKEN: "0" * 32,
            CONF_MODEL: const.MODELS_VACUUM[0],
            CONF_MAC: mac,
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "login_method"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "qr"}
    )
    return entry, result


async def test_qr_login_reauth(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test the device is found by its MAC address, not by its IP address."""
    qr_login.get_devices.return_value = [
        replace(TEST_QR_DEVICE, did="2", mac=TEST_MAC_DEVICE2, token="1" * 32),
        replace(TEST_QR_DEVICE, host=TEST_HOST2),
    ]
    entry, result = await async_start_qr_reauth(hass, format_mac(TEST_MAC_DEVICE))
    result = await async_submit_qr(hass, result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_TOKEN] == TEST_TOKEN
    assert entry.data[CONF_HOST] == TEST_HOST


async def test_qr_login_reauth_other_account(
    hass: HomeAssistant, qr_login: Mock
) -> None:
    """Test the token of another device is not used."""
    entry, result = await async_start_qr_reauth(hass, format_mac(TEST_MAC_DEVICE2))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "qr"
    assert result["errors"] == {"base": "qr_device_not_found"}
    assert entry.data[CONF_TOKEN] == "0" * 32

    qr_login.get_devices.return_value = [replace(TEST_QR_DEVICE, mac=TEST_MAC_DEVICE2)]
    result = await async_submit_qr(hass, result["flow_id"])
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_TOKEN] == TEST_TOKEN


@pytest.mark.parametrize(
    ("flow_type", "model", "mac"),
    [
        (const.CONF_GATEWAY, TEST_MODEL, TEST_MAC),
        (CONF_DEVICE, const.MODELS_VACUUM[0], None),
    ],
)
async def test_qr_login_reauth_not_offered(
    hass: HomeAssistant, flow_type: str, model: str, mac: str | None
) -> None:
    """Test gateways and devices without a MAC address use the credentials."""
    entry = MockConfigEntry(
        domain=const.DOMAIN,
        unique_id=mac,
        data={
            const.CONF_FLOW_TYPE: flow_type,
            CONF_HOST: TEST_HOST,
            CONF_TOKEN: TEST_TOKEN,
            CONF_MODEL: model,
            CONF_MAC: mac,
        },
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "cloud"


async def test_qr_login_stops_with_flow(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test closing the flow stops waiting for the approval."""
    cancelled = asyncio.Event()

    async def wait() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    qr_login.wait.side_effect = wait
    result = await async_start_qr(hass)
    submission = hass.async_create_task(
        hass.config_entries.flow.async_configure(result["flow_id"], {})
    )
    await asyncio.sleep(0)
    hass.config_entries.flow.async_abort(result["flow_id"])
    async with asyncio.timeout(1):
        await cancelled.wait()
        result = await submission

    assert result["type"] is FlowResultType.ABORT
    qr_login.get_devices.assert_not_called()


@pytest.mark.parametrize("devices", [[TEST_QR_DEVICE], CannotConnect])
async def test_qr_login_flow_ended_during_lookup(
    hass: HomeAssistant,
    qr_login: Mock,
    devices: list[Device] | type[XiaomiCloudError],
) -> None:
    """Test nothing is set up or requested when the flow ended meanwhile."""
    requested = asyncio.Event()
    answer = asyncio.Event()

    async def get_devices(*args: Any) -> list[Device]:
        requested.set()
        await answer.wait()
        if isinstance(devices, list):
            return devices
        raise devices

    qr_login.get_devices.side_effect = get_devices
    result = await async_start_qr(hass)
    submission = hass.async_create_task(
        hass.config_entries.flow.async_configure(result["flow_id"], {})
    )
    async with asyncio.timeout(1):
        await requested.wait()
        hass.config_entries.flow.async_abort(result["flow_id"])
        answer.set()
        result = await submission

    assert result["type"] is FlowResultType.ABORT
    qr_login.get_code.assert_awaited_once()
    assert not hass.config_entries.async_entries(const.DOMAIN)


async def test_qr_code_requested_after_flow_ended(
    hass: HomeAssistant, qr_login: Mock
) -> None:
    """Test the approval is not waited for when the flow ended meanwhile."""
    requested = asyncio.Event()
    code = asyncio.Event()

    async def get_code() -> QrCode:
        requested.set()
        await code.wait()
        return QrCode("https://qr", b"", "https://login", 300)

    qr_login.get_code.side_effect = get_code
    start = hass.async_create_task(async_start_qr(hass))
    async with asyncio.timeout(1):
        await requested.wait()
        [flow] = hass.config_entries.flow.async_progress()
        hass.config_entries.flow.async_abort(flow["flow_id"])
        code.set()
        result = await start

    assert result["type"] is FlowResultType.ABORT
    qr_login.wait.assert_not_called()


@pytest.mark.parametrize(
    "devices",
    [
        [TEST_QR_DEVICE],
        [
            TEST_QR_DEVICE,
            replace(TEST_QR_DEVICE, did="2", name=TEST_NAME2, mac=TEST_MAC_DEVICE2),
        ],
    ],
)
async def test_qr_login_concurrent_submissions(
    hass: HomeAssistant, qr_login: Mock, devices: list[Device]
) -> None:
    """Test only one submission uses the QR code."""
    qr_login.get_devices.return_value = devices
    result = await async_start_qr(hass)
    flow_id = result["flow_id"]
    result, error = await asyncio.gather(
        hass.config_entries.flow.async_configure(flow_id, {}),
        hass.config_entries.flow.async_configure(flow_id, {}),
        return_exceptions=True,
    )

    assert result["step_id"] == "select"
    assert isinstance(error, UnknownFlow)
    qr_login.get_devices.assert_awaited_once()
    qr_login.get_code.assert_awaited_once()

    result = await hass.config_entries.flow.async_configure(
        flow_id, {"select_device": f"{TEST_NAME} - {const.MODELS_VACUUM[0]}"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(TEST_MAC_DEVICE)


async def test_qr_login_lookup_cancelled(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test a new QR code is offered after the client disconnected."""
    requested = asyncio.Event()

    async def get_devices(*args: Any) -> None:
        requested.set()
        await asyncio.Event().wait()

    qr_login.get_devices.side_effect = get_devices
    result = await async_start_qr(hass)
    submission = hass.async_create_task(
        hass.config_entries.flow.async_configure(result["flow_id"], {})
    )
    async with asyncio.timeout(1):
        await requested.wait()
        submission.cancel()
        with pytest.raises(asyncio.CancelledError):
            await submission

    qr_login.get_devices.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "qr"
    assert qr_login.get_code.await_count == 2

    result = await async_submit_qr(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(TEST_MAC_DEVICE)


async def test_qr_login_select_cancelled(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test the device can be selected again after the client disconnected."""
    adding = asyncio.Event()

    async def async_add(*args: Any) -> None:
        adding.set()
        await asyncio.Event().wait()

    result = await async_start_qr(hass)
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "select"
    [option] = result["data_schema"].schema["select_device"].container

    with patch.object(hass.config_entries, "async_add", side_effect=async_add):
        submission = hass.async_create_task(
            hass.config_entries.flow.async_configure(flow_id, {"select_device": option})
        )
        async with asyncio.timeout(1):
            await adding.wait()
            submission.cancel()
            with pytest.raises(asyncio.CancelledError):
                await submission

    result = await hass.config_entries.flow.async_configure(
        flow_id, {"select_device": option}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(TEST_MAC_DEVICE)
    qr_login.get_code.assert_awaited_once()


async def test_qr_code_request_cancelled(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test the session is released when the client disconnected."""
    requested = asyncio.Event()

    async def get_code() -> None:
        requested.set()
        await asyncio.Event().wait()

    qr_login.get_code.side_effect = get_code
    start = hass.async_create_task(async_start_qr(hass))
    async with asyncio.timeout(1):
        await requested.wait()
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await start

    # The fixture checks that the session was released
    qr_login.wait.assert_not_called()


async def test_qr_login_same_name(hass: HomeAssistant, qr_login: Mock) -> None:
    """Test devices with the same name and model can be told apart."""
    qr_login.get_devices.return_value = [
        TEST_QR_DEVICE,
        replace(TEST_QR_DEVICE, did="2", host=TEST_HOST2, mac=TEST_MAC_DEVICE2),
    ]
    result = await async_start_qr(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    options = result["data_schema"].schema["select_device"].container
    assert options == [
        f"{TEST_NAME} - {const.MODELS_VACUUM[0]} ({mac})"
        for mac in (TEST_MAC_DEVICE, TEST_MAC_DEVICE2)
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"select_device": options[1]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == format_mac(TEST_MAC_DEVICE2)
    assert result["data"][CONF_HOST] == TEST_HOST2
