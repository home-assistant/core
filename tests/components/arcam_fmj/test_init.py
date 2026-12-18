"""Tests for the Arcam FMJ config entry setup."""

from unittest.mock import Mock, patch

from arcam.fmj.packets import AmxDuetResponse
from arcam.fmj.state import State
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.arcam_fmj.const import CONF_AMXDUET, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .conftest import MOCK_CONFIG_ENTRY, MOCK_HOST, MOCK_NAME, MOCK_PORT, MOCK_UUID


@pytest.mark.usefixtures("player_setup")
async def test_device_via_device_links(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the zone 2 device links to the zone 1 device via via_device_id."""
    zone1_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_UUID), mock_config_entry.entry_id
    )
    assert zone1_device is not None

    zone2_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_UUID}-2"), mock_config_entry.entry_id
    )
    assert zone2_device is not None
    assert zone2_device.via_device_id == zone1_device.id


MOCK_AMXDUET = {
    "Device-Make": "ARCAM",
    "Device-Model": "AVR30",
    "Device-Revision": "1.0",
}


async def _setup_entry(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    client: Mock,
    state_1: State,
    state_2: State,
) -> Mock:
    """Set up the entry and return the patched Client class."""
    states = {1: state_1, 2: state_2}
    with (
        patch(
            "homeassistant.components.arcam_fmj.Client", return_value=client
        ) as client_cls,
        patch(
            "homeassistant.components.arcam_fmj.coordinator.State",
            side_effect=lambda cli, zone: states[zone],
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return client_cls


async def test_amxduet_passed_to_client(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    state_2: State,
) -> None:
    """Test that stored AMX data is passed to the client as a fallback."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG_ENTRY, CONF_AMXDUET: MOCK_AMXDUET},
        title=MOCK_NAME,
        unique_id=MOCK_UUID,
    )
    entry.add_to_hass(hass)

    client_cls = await _setup_entry(hass, entry, client, state_1, state_2)

    client_cls.assert_called_once_with(MOCK_HOST, MOCK_PORT, amxduet=MOCK_AMXDUET)


async def test_amxduet_not_stored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: Mock,
    state_1: State,
    state_2: State,
) -> None:
    """Test that setup without stored AMX data passes none to the client."""
    client_cls = await _setup_entry(hass, mock_config_entry, client, state_1, state_2)

    client_cls.assert_called_once_with(MOCK_HOST, MOCK_PORT, amxduet=None)
    assert CONF_AMXDUET not in mock_config_entry.data


async def test_amxduet_stored_after_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: Mock,
    state_1: State,
    state_2: State,
) -> None:
    """Test that the device's AMX data is stored once it has been identified."""
    client.amxduet = AmxDuetResponse(dict(MOCK_AMXDUET))

    await _setup_entry(hass, mock_config_entry, client, state_1, state_2)

    assert mock_config_entry.data == {
        **MOCK_CONFIG_ENTRY,
        CONF_AMXDUET: MOCK_AMXDUET,
    }

    # A changed answer from the device replaces the stored data.
    client.amxduet = AmxDuetResponse({**MOCK_AMXDUET, "Device-Revision": "2.0"})
    await mock_config_entry.runtime_data.coordinators[1].async_refresh()

    assert mock_config_entry.data[CONF_AMXDUET] == {
        **MOCK_AMXDUET,
        "Device-Revision": "2.0",
    }


def _zone_devices(
    device_registry: dr.DeviceRegistry, entry: MockConfigEntry
) -> list[dr.DeviceEntry]:
    """Return the devices of both zones."""
    devices = [
        device_registry.async_get_device_by_identifier((DOMAIN, uid), entry.entry_id)
        for uid in (MOCK_UUID, f"{MOCK_UUID}-2")
    ]
    assert all(devices)
    return devices


async def test_device_model_from_stored_amxduet(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    client: Mock,
    state_1: State,
    state_2: State,
) -> None:
    """Test that the devices get their model from stored AMX data at setup."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG_ENTRY, CONF_AMXDUET: MOCK_AMXDUET},
        title=MOCK_NAME,
        unique_id=MOCK_UUID,
    )
    entry.add_to_hass(hass)
    # The client holds the seed until the device answers.
    client.amxduet = AmxDuetResponse(dict(MOCK_AMXDUET))

    await _setup_entry(hass, entry, client, state_1, state_2)

    for device in _zone_devices(device_registry, entry):
        assert device.model == "AVR30"
        assert device.sw_version == "1.0"


async def test_device_model_updated_from_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    client: Mock,
    state_1: State,
    state_2: State,
) -> None:
    """Test that the devices get the model the device reports."""
    await _setup_entry(hass, mock_config_entry, client, state_1, state_2)

    for device in _zone_devices(device_registry, mock_config_entry):
        assert device.model == "Arcam FMJ AVR"
        assert device.sw_version is None

    client.amxduet = AmxDuetResponse(dict(MOCK_AMXDUET))
    await mock_config_entry.runtime_data.coordinators[1].async_refresh()

    for device in _zone_devices(device_registry, mock_config_entry):
        assert device.model == "AVR30"
        assert device.sw_version == "1.0"

    client.amxduet = AmxDuetResponse({**MOCK_AMXDUET, "Device-Revision": "2.0"})
    await mock_config_entry.runtime_data.coordinators[2].async_refresh()

    for device in _zone_devices(device_registry, mock_config_entry):
        assert device.sw_version == "2.0"


async def test_device_info_updated_from_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    client: Mock,
    state_1: State,
    state_2: State,
) -> None:
    """Test that a device registered after an update keeps the reported model."""
    await _setup_entry(hass, mock_config_entry, client, state_1, state_2)

    client.amxduet = AmxDuetResponse(dict(MOCK_AMXDUET))
    await mock_config_entry.runtime_data.coordinators[1].async_refresh()

    # Entities added later register their device from the coordinator's device_info.
    for coordinator in mock_config_entry.runtime_data.coordinators.values():
        device_registry.async_get_or_create_from_info(
            config_entry_id=mock_config_entry.entry_id,
            device_info=coordinator.device_info,
        )

    for device in _zone_devices(device_registry, mock_config_entry):
        assert device.model == "AVR30"
        assert device.sw_version == "1.0"
