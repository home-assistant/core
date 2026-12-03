"""Tests for YoLink internal defensive and currently unused paths."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import ATTR_DEVICE_MULTI_CAPS_LEAK_SENSOR
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.devices.thermostat import YoLinkThermostat
from yolink.http_client import YoLinkHttpClient

from homeassistant.components.climate import HVACMode
from homeassistant.components.yolink.climate import YoLinkClimateEntity
from homeassistant.components.yolink.coordinator import YoLinkCoordinator
from homeassistant.components.yolink.sensor import parse_data_humidity
from homeassistant.core import HomeAssistant


@pytest.fixture
def thermostat_entity(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> YoLinkClimateEntity:
    """Create an entity to exercise internal methods outside the service schema."""
    device = YoLinkThermostat(
        YoLinkDeviceMode(
            deviceId="thermostat", name="Thermostat", token="token", type="Thermostat"
        ),
        MagicMock(spec=YoLinkHttpClient),
    )
    return YoLinkClimateEntity(
        mock_config_entry, YoLinkCoordinator(hass, mock_config_entry, device), device
    )


async def test_reject_unsupported_hvac_mode(
    thermostat_entity: YoLinkClimateEntity,
) -> None:
    """Reject an unsupported mode when the method is called directly."""
    with pytest.raises(ValueError, match="invalid hvac mode"):
        await thermostat_entity.async_set_hvac_mode(HVACMode.DRY)


def test_entity_device_id(thermostat_entity: YoLinkClimateEntity) -> None:
    """The internal device ID property exposes the YoLink ID."""
    assert thermostat_entity.device_id == "thermostat"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param({"state": {"humidity": 65}}, 65, id="humidity"),
        pytest.param({"state": {}}, None, id="missing-humidity"),
        pytest.param({}, None, id="missing-state"),
    ],
)
def test_multicaps_humidity_parser(data: dict[str, Any], expected: int | None) -> None:
    """Parse nested humidity if a multi-capability leak device exposes it."""
    device = create_device(
        YoLinkDeviceMode(
            deviceId="leak",
            name="Leak",
            token="token",
            type=ATTR_DEVICE_MULTI_CAPS_LEAK_SENSOR,
        ),
        MagicMock(spec=YoLinkHttpClient),
    )
    assert parse_data_humidity(device, data) == expected
