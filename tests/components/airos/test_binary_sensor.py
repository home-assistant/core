"""Test the Ubiquiti airOS binary sensors."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration


@pytest.mark.parametrize(
    ("ap_status_fixture"),
    [
        "airos_loco5ac_ap-ptp.json",  # v8 ptp
        "airos_liteapgps_ap_ptmp_40mhz.json",  # v8 ptmp
        "airos_NanoStation_loco_M5_v6.3.16_XM_sta.json",  # v6 XM
        "airos_NanoStation_M5_sta_v6.3.16.json",  # v6 XW
        "airos_GigaBeam_ap-ptp_v1.4.5.json",  # GigaBeam AP
        "airos_GigaBeam_sta-ptp_v1.5.1.json",  # GigaBeam station
        "airos_wave_nano_ap-ptp.json",  # Wave AP
        "airos_wave_nano_sta-ptp.json",  # Wave station
    ],
    indirect=True,
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_airos_client: AsyncMock,
    mock_async_get_firmware_data: AsyncMock,
) -> None:
    """Test all entities."""
    await setup_integration(hass, mock_config_entry, [Platform.BINARY_SENSOR])

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
