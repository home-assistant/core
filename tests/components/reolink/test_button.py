"""Test the Reolink button platform."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from reolink_aio.exceptions import ReolinkError
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.reolink.const import DOMAIN
from homeassistant.components.reolink.services import (
    ReolinkService,
    ReolinkServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration
from .conftest import TEST_CAM_NAME, TEST_NVR_NAME, TEST_UID, TEST_UID_CAM


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "reolink_host")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    reolink_host: MagicMock,
) -> None:
    """Test all entities."""

    def mock_supported(ch, capability, sub_channel=None):
        if capability in {"ptz_stop", "pan", "tilt", "ptz_speed"}:
            return sub_channel == 1
        if sub_channel is not None:
            return False
        return True

    reolink_host.sub_channels.return_value = {None, 1}
    reolink_host.supported = mock_supported

    with patch(
        "homeassistant.components.reolink.PLATFORMS",
        [Platform.BUTTON],
    ):
        await setup_integration(hass, config_entry)
        await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_sub_channel_devices(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sub channel entities use a child device per sub channel."""

    def mock_supported(ch, capability, sub_channel=None):
        if capability == "ptz_guard":
            return sub_channel is not None
        if capability in {"ptz_stop", "pan", "tilt"}:
            return sub_channel == 1
        return sub_channel is None

    reolink_host.sub_channels.return_value = {None, 0, 1}
    reolink_host.supported = mock_supported

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.BUTTON]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    host_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_UID), config_entry.entry_id
    )
    assert host_device is not None
    camera_dev_id = f"{TEST_UID}_{TEST_UID_CAM}"
    camera_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, camera_dev_id), config_entry.entry_id
    )
    assert camera_device is not None
    assert camera_device.via_device_id == host_device.id

    for sub_channel, key in ((0, "guard_go_to"), (1, "ptz_up")):
        sub_device = device_registry.async_get_child_device_by_identifier(
            (DOMAIN, f"{camera_dev_id}_lens{sub_channel}"), config_entry.entry_id
        )
        assert sub_device is not None
        assert sub_device.name == f"Lens {sub_channel}"
        assert sub_device.parent_device_id == camera_device.id

        entity = entity_registry.async_get(
            f"{Platform.BUTTON}.{TEST_CAM_NAME}_lens_{sub_channel}_{key}"
        )
        assert entity is not None
        assert entity.device_id == sub_device.id

    # entities without a sub channel should stay on the camera device
    entity = entity_registry.async_get(f"{Platform.BUTTON}.{TEST_CAM_NAME}_restart")
    assert entity is not None
    assert entity.device_id == camera_device.id


async def test_button(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
) -> None:
    """Test button entity with ptz up."""
    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.BUTTON]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = f"{Platform.BUTTON}.{TEST_CAM_NAME}_ptz_up"

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    reolink_host.set_ptz_command.assert_called_once()

    reolink_host.set_ptz_command.side_effect = ReolinkError("Test error")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("sub_channel", "entity_id"),
    [
        (None, f"{Platform.BUTTON}.{TEST_CAM_NAME}_ptz_up"),
        (1, f"{Platform.BUTTON}.{TEST_CAM_NAME}_lens_1_ptz_up"),
    ],
)
async def test_ptz_move_service(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    sub_channel: int | None,
    entity_id: str,
) -> None:
    """Test ptz_move entity service using PTZ button entity."""
    reolink_host.sub_channels.return_value = {sub_channel}

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.BUTTON]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        DOMAIN,
        ReolinkService.PTZ_MOVE,
        {TargetKey.ENTITY_ID: entity_id, ReolinkServiceArgument.SPEED: 5},
        blocking=True,
    )
    reolink_host.set_ptz_command.assert_called_with(
        0, sub_channel, command="Up", speed=5
    )

    reolink_host.set_ptz_command.side_effect = ReolinkError("Test error")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            ReolinkService.PTZ_MOVE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ReolinkServiceArgument.SPEED: 5,
            },
            blocking=True,
        )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_host_button(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
) -> None:
    """Test host button entity with reboot."""
    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.BUTTON]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = f"{Platform.BUTTON}.{TEST_NVR_NAME}_restart"

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    reolink_host.reboot.assert_called_once()

    reolink_host.reboot.side_effect = ReolinkError("Test error")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
