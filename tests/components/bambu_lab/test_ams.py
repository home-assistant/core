"""Tests for the AMS units of a Bambu Lab printer."""

from dataclasses import replace
from unittest.mock import MagicMock, patch

from aiobambulab import Ams, AmsFeature, AmsInfo, AmsModel
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.bambu_lab.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import push_update, setup_integration

AMS_SERIAL = "19C0000000001"
AMS_HT_SERIAL = "19F0000000001"
HUMIDITY = "sensor.ams_a_humidity"
TEMPERATURE = "sensor.ams_a_temperature"
HT_HUMIDITY = "sensor.ht_a_humidity"
HT_TEMPERATURE = "sensor.ht_a_temperature"


@pytest.fixture
def mock_ams(mock_bambu_lab_client: MagicMock) -> MagicMock:
    """Return the client of a printer with an AMS 2 Pro and an AMS HT."""
    mock_bambu_lab_client.info = replace(
        mock_bambu_lab_client.info,
        ams=(
            AmsInfo(
                id=0,
                model=AmsModel.AMS_2_PRO,
                serial=AMS_SERIAL,
                firmware_version="04.00.22.04",
                hardware_version="N3F05",
            ),
            AmsInfo(
                id=128,
                model=AmsModel.AMS_HT,
                serial=AMS_HT_SERIAL,
                firmware_version="04.00.21.94",
                hardware_version="N3S05",
            ),
        ),
    )
    mock_bambu_lab_client.ams_features.return_value = (
        AmsFeature.HUMIDITY | AmsFeature.TEMPERATURE
    )
    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state,
        ams=(
            Ams(id=0, model=AmsModel.AMS_2_PRO, humidity=17, temperature=20.6),
            Ams(id=128, model=AmsModel.AMS_HT, humidity=15, temperature=18.5),
        ),
    )
    return mock_bambu_lab_client


@pytest.mark.freeze_time("2026-11-15 12:00:00+00:00")
@pytest.mark.usefixtures("mock_ams")
async def test_ams_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors of a printer with AMS units."""
    with patch("homeassistant.components.bambu_lab._PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_ams")
@pytest.mark.parametrize("serial", [AMS_SERIAL, AMS_HT_SERIAL])
async def test_ams_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
    serial: str,
) -> None:
    """Test each AMS is a device connected through the printer."""
    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, serial), mock_config_entry.entry_id
    )
    assert device == snapshot


async def test_ams_without_serial(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an AMS the printer gives no serial number for still gets a device."""
    mock_ams.info = replace(mock_ams.info, ams=())

    await setup_integration(hass, mock_config_entry)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_ams.serial}_ams_128"), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "HT-A"
    assert device.serial_number is None


async def test_ams_without_sensors(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an AMS only gets the sensors of what it measures."""
    mock_ams.ams_features.side_effect = {
        0: AmsFeature.TEMPERATURE,
        128: AmsFeature.HUMIDITY,
    }.__getitem__

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(HUMIDITY) is None
    assert hass.states.get(TEMPERATURE) is not None
    assert hass.states.get(HT_HUMIDITY) is not None
    assert hass.states.get(HT_TEMPERATURE) is None


async def test_update(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors of an AMS follow the printer."""
    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get(HUMIDITY)) is not None
    assert state.state == "17"

    ams, ams_ht = mock_ams.state.ams
    mock_ams.state = replace(mock_ams.state, ams=(replace(ams, humidity=21), ams_ht))
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (state := hass.states.get(HUMIDITY)) is not None
    assert state.state == "21"


async def test_ams_removed(
    hass: HomeAssistant,
    mock_ams: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors of an AMS are unavailable once the printer no longer has it."""
    await setup_integration(hass, mock_config_entry)

    mock_ams.state = replace(mock_ams.state, ams=mock_ams.state.ams[1:])
    push_update(mock_ams)
    await hass.async_block_till_done()

    assert (state := hass.states.get(HUMIDITY)) is not None
    assert state.state == STATE_UNAVAILABLE
    assert (state := hass.states.get(HT_HUMIDITY)) is not None
    assert state.state == "15"
