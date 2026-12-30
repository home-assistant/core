"""Test the devolo Home Network integration setup."""

from unittest.mock import patch

from devolo_plc_api.exceptions.device import DeviceNotFound
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.devolo_home_network.const import DOMAIN
from homeassistant.components.image import DOMAIN as IMAGE_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.update import DOMAIN as UPDATE_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import async_get_platforms

from . import configure_integration
from .const import IP
from .mock import MockDevice


@pytest.mark.usefixtures("mock_device")
async def test_setup_entry(hass: HomeAssistant) -> None:
    """Test setup entry."""
    entry = configure_integration(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_setup_device_not_found(hass: HomeAssistant) -> None:
    """Test setup entry."""
    entry = configure_integration(hass)
    with patch(
        "homeassistant.components.devolo_home_network.Device.async_connect",
        side_effect=DeviceNotFound(IP),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize("serial_number", ["0", "", "9999999999"])
async def test_setup_invalid_or_mismatched_serial_number(
    hass: HomeAssistant,
    mock_device: MockDevice,
    device_registry: dr.DeviceRegistry,
    serial_number: str,
) -> None:
    """Test setup retries instead of registering a fallback or wrong serial number."""
    entry = configure_integration(hass)

    async def partial_connect(session_instance=None) -> None:
        mock_device.device = None
        mock_device.serial_number = serial_number

    with patch.object(mock_device, "async_connect", side_effect=partial_connect):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    mock_device.async_disconnect.assert_called_once()
    assert (
        device_registry.async_get_device_by_identifier((DOMAIN, "0"), entry.entry_id)
        is None
    )
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, serial_number), entry.entry_id
        )
        is None
    )


@pytest.mark.usefixtures("mock_device")
async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test unload entry."""
    entry = configure_integration(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_hass_stop(hass: HomeAssistant, mock_device: MockDevice) -> None:
    """Test homeassistant stop event."""
    entry = configure_integration(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    mock_device.async_disconnect.assert_called_once()


@pytest.mark.parametrize(
    "device", ["mock_device", "mock_repeater_device", "mock_ipv6_device"]
)
async def test_device(
    hass: HomeAssistant,
    device: str,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
    request: pytest.FixtureRequest,
) -> None:
    """Test device setup."""
    mock_device: MockDevice = request.getfixturevalue(device)
    entry = configure_integration(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    device_info = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_device.serial_number), entry.entry_id
    )
    assert device_info == snapshot


@pytest.mark.parametrize(
    ("device", "expected_platforms"),
    [
        (
            "mock_device",
            (
                BINARY_SENSOR_DOMAIN,
                BUTTON_DOMAIN,
                DEVICE_TRACKER_DOMAIN,
                IMAGE_DOMAIN,
                SENSOR_DOMAIN,
                SWITCH_DOMAIN,
                UPDATE_DOMAIN,
            ),
        ),
        (
            "mock_repeater_device",
            (
                BUTTON_DOMAIN,
                DEVICE_TRACKER_DOMAIN,
                IMAGE_DOMAIN,
                SENSOR_DOMAIN,
                SWITCH_DOMAIN,
                UPDATE_DOMAIN,
            ),
        ),
        (
            "mock_nonwifi_device",
            (
                BINARY_SENSOR_DOMAIN,
                BUTTON_DOMAIN,
                SENSOR_DOMAIN,
                SWITCH_DOMAIN,
                UPDATE_DOMAIN,
            ),
        ),
    ],
)
async def test_platforms(
    hass: HomeAssistant,
    device: str,
    expected_platforms: set[str],
    request: pytest.FixtureRequest,
) -> None:
    """Test platform assembly."""
    request.getfixturevalue(device)
    entry = configure_integration(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    platforms = [platform.domain for platform in async_get_platforms(hass, DOMAIN)]
    assert len(platforms) == len(expected_platforms)
    assert all(platform in platforms for platform in expected_platforms)
