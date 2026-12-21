"""Test the Litter-Robot update entity."""

from unittest.mock import AsyncMock, MagicMock

from pylitterbot import LitterRobot4
from pylitterbot.exceptions import InvalidCommandException
import pytest

from homeassistant.components.litterrobot.update import RELEASE_URL
from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateDeviceClass,
    UpdateEntityStateAttribute,
    UpdateService,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import setup_integration

ENTITY_ID = "update.test_firmware"
OLD_FIRMWARE = "ESP: 1.1.50 / PIC: 10512.2560.2.53 / TOF: 4.0.65.4"
NEW_FIRMWARE = "ESP: 1.1.51 / PIC: 10512.2560.2.53 / TOF: 4.0.65.4"


async def test_robot_with_no_update(
    hass: HomeAssistant, mock_account_with_litterrobot_4: MagicMock
) -> None:
    """Tests the update entity was set up."""
    robot: LitterRobot4 = mock_account_with_litterrobot_4.robots[0]
    robot.has_firmware_update = AsyncMock(return_value=False)
    robot.get_latest_firmware = AsyncMock(return_value=None)

    entry = await setup_integration(
        hass, mock_account_with_litterrobot_4, UPDATE_DOMAIN
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == UpdateDeviceClass.FIRMWARE
    )
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == OLD_FIRMWARE
    )
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == OLD_FIRMWARE
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] == RELEASE_URL

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_robot_with_update(
    hass: HomeAssistant, mock_account_with_litterrobot_4: MagicMock
) -> None:
    """Tests the update entity was set up."""
    robot: LitterRobot4 = mock_account_with_litterrobot_4.robots[0]
    robot.has_firmware_update = AsyncMock(return_value=True)
    robot.get_latest_firmware = AsyncMock(return_value=NEW_FIRMWARE)

    await setup_integration(hass, mock_account_with_litterrobot_4, UPDATE_DOMAIN)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_ON
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == UpdateDeviceClass.FIRMWARE
    )
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == OLD_FIRMWARE
    )
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == NEW_FIRMWARE
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] == RELEASE_URL

    robot.update_firmware = AsyncMock(return_value=False)

    with pytest.raises(HomeAssistantError, match="Unable to start firmware update"):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    await hass.async_block_till_done()
    assert robot.update_firmware.call_count == 1

    robot.update_firmware = AsyncMock(return_value=True)
    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert robot.update_firmware.call_count == 1


async def test_robot_with_update_already_in_progress(
    hass: HomeAssistant, mock_account_with_litterrobot_4: MagicMock
) -> None:
    """Tests the update entity was set up."""
    robot: LitterRobot4 = mock_account_with_litterrobot_4.robots[0]
    robot._update_data({"isFirmwareUpdateTriggered": True}, partial=True)

    entry = await setup_integration(
        hass, mock_account_with_litterrobot_4, UPDATE_DOMAIN
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNKNOWN
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == UpdateDeviceClass.FIRMWARE
    )
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == OLD_FIRMWARE
    )
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] is None
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] == RELEASE_URL

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_update_command_exception(
    hass: HomeAssistant, mock_account_with_litterrobot_4: MagicMock
) -> None:
    """Test that LitterRobotException is wrapped in HomeAssistantError."""
    robot: LitterRobot4 = mock_account_with_litterrobot_4.robots[0]
    robot.has_firmware_update = AsyncMock(return_value=True)
    robot.get_latest_firmware = AsyncMock(return_value=NEW_FIRMWARE)

    await setup_integration(hass, mock_account_with_litterrobot_4, UPDATE_DOMAIN)

    robot.has_firmware_update = AsyncMock(
        side_effect=InvalidCommandException("Invalid command: oops")
    )

    with pytest.raises(HomeAssistantError, match="Invalid command: oops"):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
