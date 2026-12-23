"""Test the Reolink sensor platform."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import TEST_CAM_NAME, TEST_NVR_NAME


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "reolink_host")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch(
        "homeassistant.components.reolink.PLATFORMS",
        [Platform.SENSOR],
    ):
        await setup_integration(hass, config_entry)
        await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
) -> None:
    """Test sensor entities."""
    reolink_host.ptz_pan_position.return_value = 1200
    reolink_host.wifi_connection.return_value = True
    reolink_host.wifi_signal.return_value = -55
    reolink_host.hdd_list = [0]
    reolink_host.hdd_type.return_value = "SD"
    reolink_host.hdd_storage.return_value = 95

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = f"{Platform.SENSOR}.{TEST_CAM_NAME}_ptz_pan_position"
    assert hass.states.get(entity_id).state == "1200"

    entity_id = f"{Platform.SENSOR}.{TEST_CAM_NAME}_wi_fi_signal"
    assert hass.states.get(entity_id).state == "-55"

    entity_id = f"{Platform.SENSOR}.{TEST_NVR_NAME}_sd_0_storage"
    assert hass.states.get(entity_id).state == "95"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sub_channel_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
) -> None:
    """Test PTZ position sensor entities on a sub channel."""

    def mock_supported(ch, capability, sub_channel=None, any_sub=False):
        if capability in {"ptz_pan_position", "ptz_tilt_position"}:
            return sub_channel == 1
        return sub_channel is None

    reolink_host.sub_channels.return_value = {None, 0, 1}
    reolink_host.supported = mock_supported
    reolink_host.ptz_pan_position.side_effect = lambda ch, sub=None: (
        1200 if sub == 1 else None
    )
    reolink_host.ptz_tilt_position.side_effect = lambda ch, sub=None: (
        300 if sub == 1 else None
    )

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    position_ids = [
        eid for eid in hass.states.async_entity_ids(SENSOR_DOMAIN) if "_position" in eid
    ]
    assert sorted(position_ids) == [
        f"{Platform.SENSOR}.{TEST_CAM_NAME}_lens_1_ptz_pan_position",
        f"{Platform.SENSOR}.{TEST_CAM_NAME}_lens_1_ptz_tilt_position",
    ]
    assert (
        hass.states.get(
            f"{Platform.SENSOR}.{TEST_CAM_NAME}_lens_1_ptz_pan_position"
        ).state
        == "1200"
    )
    assert (
        hass.states.get(
            f"{Platform.SENSOR}.{TEST_CAM_NAME}_lens_1_ptz_tilt_position"
        ).state
        == "300"
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_hdd_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
) -> None:
    """Test hdd sensor entity."""
    reolink_host.hdd_list = [0]
    reolink_host.hdd_type.return_value = "HDD"
    reolink_host.hdd_storage.return_value = 85
    reolink_host.hdd_available.return_value = False

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SENSOR]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = f"{Platform.SENSOR}.{TEST_NVR_NAME}_hdd_0_storage"
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
