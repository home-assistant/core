"""Tests for YoLink lock."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import ATTR_DEVICE_LOCK, ATTR_DEVICE_LOCK_V2

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN, LockService
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import setup_device

ENTITY_ID = "lock.device"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_type", "initial", "report"),
    [
        pytest.param(ATTR_DEVICE_LOCK, "unlocked", "locked", id="lock"),
        pytest.param(
            ATTR_DEVICE_LOCK_V2, {"lock": "unlocked"}, {"lock": "locked"}, id="lock-v2"
        ),
    ],
)
async def test_lock_report(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    initial: str | dict[str, str],
    report: str | dict[str, str],
) -> None:
    """Update the lock entity from a device report."""
    await setup_device(
        hass, mock_config_entry, mock_yolink_home, device_type, {"state": initial}
    )
    assert hass.states.get(ENTITY_ID).state == "unlocked"

    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"state": report})
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == "locked"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("initial", "action", "expected_state"),
    [
        pytest.param("unlocked", LockService.LOCK, "locked", id="lock"),
        pytest.param("locked", LockService.UNLOCK, "unlocked", id="unlock"),
    ],
)
async def test_lock_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    initial: str,
    action: LockService,
    expected_state: str,
) -> None:
    """Send a lock command and update the entity state."""
    client, _ = await setup_device(
        hass, mock_config_entry, mock_yolink_home, ATTR_DEVICE_LOCK, {"state": initial}
    )
    assert hass.states.get(ENTITY_ID) is not None

    await hass.services.async_call(
        LOCK_DOMAIN, action, target={TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )

    client.execute.assert_awaited_once()
    assert client.execute.await_args.kwargs["bsdp"]["method"] == "Lock.setState"
    assert hass.states.get(ENTITY_ID).state == expected_state
