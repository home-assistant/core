"""Tests for YoLink cover."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components.cover import DOMAIN as COVER_DOMAIN, CoverService
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import setup_device

GARAGE_ENTITY_ID = "cover.garage"
UNPAIRED_GARAGE_ENTITY_ID = "cover.device"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    "action",
    [
        pytest.param(CoverService.OPEN, id="open"),
        pytest.param(CoverService.CLOSE, id="close"),
    ],
)
async def test_garage_door_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    action: CoverService,
) -> None:
    """The garage controller toggles while the paired sensor supplies its state."""
    garage_client = MagicMock(spec=YoLinkHttpClient)
    sensor_client = MagicMock(spec=YoLinkHttpClient)
    garage_client.execute.return_value = BRDP(
        code="000000",
        data={"state": {"state": "open"}, "reportAt": dt_util.utcnow().isoformat()},
    )
    sensor_client.execute.return_value = BRDP(
        code="000000",
        data={"state": {"state": "closed"}, "reportAt": dt_util.utcnow().isoformat()},
    )
    garage = create_device(
        YoLinkDeviceMode(
            deviceId="garage", name="Garage", token="token", type="GarageDoor"
        ),
        garage_client,
    )
    sensor = create_device(
        YoLinkDeviceMode(
            deviceId="sensor",
            name="Door",
            token="token",
            type="DoorSensor",
            parentDeviceId="garage",
        ),
        sensor_client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [garage, sensor]
    mock_yolink_home.return_value.get_device.return_value = sensor
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(GARAGE_ENTITY_ID).state == "closed"
    garage_client.execute.reset_mock()
    await hass.services.async_call(
        COVER_DOMAIN,
        action,
        target={TargetKey.ENTITY_ID: GARAGE_ENTITY_ID},
        blocking=True,
    )
    garage_client.execute.assert_awaited_once()
    assert (
        garage_client.execute.await_args.kwargs["bsdp"]["method"] == "GarageDoor.toggle"
    )
    assert hass.states.get(GARAGE_ENTITY_ID).state == "closed"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_garage_without_paired_sensor(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A garage door with no paired sensor has an unknown state."""
    await setup_device(
        hass, mock_config_entry, mock_yolink_home, "GarageDoor", {"state": "open"}
    )
    assert hass.states.get(UNPAIRED_GARAGE_ENTITY_ID).state == "unknown"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_garage_partial_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """A garage report without a door state keeps the previous state."""
    await setup_device(
        hass, mock_config_entry, mock_yolink_home, "GarageDoor", {"state": "open"}
    )
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"battery": 3})
    await hass.async_block_till_done()
    assert hass.states.get(UNPAIRED_GARAGE_ENTITY_ID).state == "unknown"
