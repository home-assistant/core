"""Test the Motionblinds config flow."""

import logging
from unittest.mock import AsyncMock, Mock, patch

from motionblinds import DEVICE_TYPES_WIFI, BlindType
import pytest

from homeassistant.components.motion_blinds.gateway import (
    ConnectMotionGateway,
    device_name,
)
from homeassistant.core import HomeAssistant

TEST_BLIND_MAC = "abcdefghujkl0001"
TEST_HOST = "1.2.3.4"
TEST_API_KEY = "12ab345c-d67e-8f"


async def test_device_name(hass: HomeAssistant) -> None:
    """test_device_name."""
    blind = Mock()
    blind.blind_type = BlindType.RollerBlind.name
    blind.mac = TEST_BLIND_MAC
    assert device_name(blind) == "RollerBlind 0001"

    blind.device_type = DEVICE_TYPES_WIFI[0]
    assert device_name(blind) == "RollerBlind"


async def test_connect_gateway_timeout_no_error_spam(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed connect attempt cleans up and does not log an error.

    Regression test for https://github.com/home-assistant/core/issues/188448 .
    Retried setup attempts must not spam ERROR logs, and a previous multicast
    callback for the host must be unregistered before a new gateway registers.
    """
    multicast = Mock()
    connect = ConnectMotionGateway(hass, multicast=multicast)

    gateway = Mock()
    gateway.GetDeviceList.side_effect = TimeoutError

    with (
        patch(
            "homeassistant.components.motion_blinds.gateway.MotionGateway",
            return_value=gateway,
        ),
    ):
        assert await connect.async_connect_gateway(TEST_HOST, TEST_API_KEY) is False

    multicast.Unregister_motion_gateway.assert_called_once_with(TEST_HOST)
    assert "Timeout trying to connect" in caplog.text
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_check_interface_listener_not_bound(hass: HomeAssistant) -> None:
    """Test the interface check joins on the interface without binding to it.

    A socket bound to a unicast interface address receives no multicast on
    Linux, so the check would fail on every interface but the wildcard one.
    """
    connect = ConnectMotionGateway(hass, interface="192.168.20.2")

    with (
        patch.object(
            connect,
            "async_get_interfaces",
            AsyncMock(return_value=["192.168.20.2"]),
        ),
        patch(
            "homeassistant.components.motion_blinds.gateway.AsyncMotionMulticast"
        ) as multicast_class,
        patch("homeassistant.components.motion_blinds.gateway.MotionGateway"),
        patch.object(connect, "check_interface", return_value=True),
    ):
        multicast_class.return_value.Start_listen = AsyncMock()
        assert (
            await connect.async_check_interface(TEST_HOST, TEST_API_KEY)
            == "192.168.20.2"
        )

    multicast_class.assert_called_once_with(
        interface="192.168.20.2", bind_interface=False
    )
