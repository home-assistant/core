"""Test the myStrom init."""

from unittest.mock import AsyncMock, PropertyMock, patch

from pymystrom.exceptions import MyStromConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.mystrom.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import (
    MyStromBulbMock,
    MyStromPirMock,
    MyStromSwitchMock,
    get_default_bulb_state,
    get_default_device_response,
    get_default_pir_state,
    get_default_switch_state,
)
from .conftest import DEVICE_MAC


async def init_integration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_type: int | str | None,
) -> None:
    """Initialize integration for testing."""
    with (
        patch(
            "pymystrom.get_device_info",
            side_effect=AsyncMock(
                return_value=get_default_device_response(device_type)
            ),
        ),
        patch(
            "homeassistant.components.mystrom._get_mystrom_bulb",
            return_value=MyStromBulbMock("6001940376EB", get_default_bulb_state()),
        ),
        patch(
            "homeassistant.components.mystrom._get_mystrom_pir",
            return_value=MyStromPirMock(get_default_pir_state()),
        ),
        patch(
            "homeassistant.components.mystrom._get_mystrom_switch",
            return_value=MyStromSwitchMock(get_default_switch_state()),
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


async def test_init_pir_and_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the initialization of a myStrom pir motion sensor."""
    await init_integration(hass, config_entry, 110)
    for sensor in ("illuminance", "temperature"):
        state = hass.states.get(f"sensor.mystrom_device_{sensor}")
        assert state is not None
    assert config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_device_registry_bulb(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the bulb device registry entry, including the network MAC connection."""
    await init_integration(hass, config_entry, 102)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, DEVICE_MAC), config_entry.entry_id
    )
    assert device_entry == snapshot


@pytest.mark.parametrize(
    "device_type", [101, 106, 107, 120, "WSW", "WS2", "WSE", "LCS"]
)
async def test_init_switch_and_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry, device_type: int | str
) -> None:
    """Test the initialization of a myStrom switch."""
    await init_integration(hass, config_entry, device_type)
    state = hass.states.get("switch.mystrom_device")
    assert state is not None
    assert config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.data.get(DOMAIN)


@pytest.mark.parametrize(
    ("device_type", "platform", "entry_state", "entity_state_none"),
    [
        (None, "switch", ConfigEntryState.LOADED, False),
        (102, "light", ConfigEntryState.LOADED, False),
        (103, "button", ConfigEntryState.SETUP_ERROR, True),
        (104, "button", ConfigEntryState.SETUP_ERROR, True),
        (105, "light", ConfigEntryState.LOADED, False),
        (106, "switch", ConfigEntryState.LOADED, False),
        (107, "switch", ConfigEntryState.LOADED, False),
        (110, "sensor", ConfigEntryState.LOADED, True),
        (113, "switch", ConfigEntryState.SETUP_ERROR, True),
        (118, "button", ConfigEntryState.SETUP_ERROR, True),
        (120, "switch", ConfigEntryState.LOADED, False),
        ("WRB", "light", ConfigEntryState.LOADED, False),
        ("Bulb", "light", ConfigEntryState.LOADED, False),
        ("WRS", "light", ConfigEntryState.LOADED, False),
        ("WMS", "sensor", ConfigEntryState.LOADED, True),
        ("Button", "button", ConfigEntryState.SETUP_ERROR, True),
    ],
)
async def test_init_bulb(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_type: int | str | None,
    platform: str,
    entry_state: ConfigEntryState,
    entity_state_none: bool,
) -> None:
    """Test the initialization of a myStrom bulb."""
    await init_integration(hass, config_entry, device_type)
    state = hass.states.get(f"{platform}.mystrom_device")
    assert (state is None) == entity_state_none
    assert config_entry.state is entry_state


async def test_init_of_unknown_bulb(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the initialization of a unknown myStrom bulb."""
    with (
        patch(
            "pymystrom.get_device_info",
            side_effect=AsyncMock(
                return_value={"type": 102, "mac": DEVICE_MAC, "ip": "1.1.1.1"}
            ),
        ),
        patch("pymystrom.bulb.MyStromBulb.get_state", return_value={}),
        patch("pymystrom.bulb.MyStromBulb.bulb_type", "new_type"),
        patch(
            "pymystrom.bulb.MyStromBulb.mac",
            new_callable=PropertyMock,
            return_value=DEVICE_MAC,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.reason == (
        "Device 1.1.1.1 (6001940376EB) is not a myStrom bulb nor myStrom LED Strip"
    )


async def test_init_of_unknown_device(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the initialization of a unsupported myStrom device."""
    with patch(
        "pymystrom.get_device_info",
        side_effect=AsyncMock(return_value={"type": 103, "mac": DEVICE_MAC}),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.reason == "Unsupported myStrom device type: 103"


async def test_init_cannot_connect_because_of_device_info(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test error handling for failing get_device_info."""
    with (
        patch(
            "pymystrom.get_device_info",
            side_effect=MyStromConnectionError(),
        ),
        patch("pymystrom.switch.MyStromSwitch.get_state", return_value={}),
        patch("pymystrom.bulb.MyStromBulb.get_state", return_value={}),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_init_cannot_connect_because_of_get_state(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test error handling for failing get_state."""
    with (
        patch(
            "pymystrom.get_device_info",
            side_effect=AsyncMock(return_value=get_default_device_response(101)),
        ),
        patch(
            "pymystrom.switch.MyStromSwitch.get_state",
            side_effect=MyStromConnectionError(),
        ),
        patch(
            "pymystrom.bulb.MyStromBulb.get_state", side_effect=MyStromConnectionError()
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
