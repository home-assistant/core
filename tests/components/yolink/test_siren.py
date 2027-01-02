"""Tests for YoLink siren."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import ATTR_DEVICE_SIREN

from homeassistant.components.siren import DOMAIN as SIREN_DOMAIN, SirenService
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import setup_device

ENTITY_ID = "siren.device"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_siren_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Update the siren entity from a device report."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SIREN,
        {"state": "normal"},
    )
    assert hass.states.get(ENTITY_ID).state == "off"

    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"state": "alert"})
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == "on"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("initial", "action", "expected_state"),
    [
        pytest.param("normal", SirenService.TURN_ON, "on", id="turn-on"),
        pytest.param("alert", SirenService.TURN_OFF, "off", id="turn-off"),
    ],
)
async def test_siren_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    initial: str,
    action: SirenService,
    expected_state: str,
) -> None:
    """Send a siren command and update the entity state."""
    client, _ = await setup_device(
        hass, mock_config_entry, mock_yolink_home, ATTR_DEVICE_SIREN, {"state": initial}
    )
    assert hass.states.get(ENTITY_ID) is not None

    await hass.services.async_call(
        SIREN_DOMAIN, action, target={TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )

    client.execute.assert_awaited_once()
    assert client.execute.await_args.kwargs["bsdp"]["method"] == "Siren.setState"
    assert hass.states.get(ENTITY_ID).state == expected_state
