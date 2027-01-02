"""Tests for the Roth Touchline SL operating mode select."""

from collections.abc import Iterable
from datetime import timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytouchlinesl import OperatingMode
from pytouchlinesl.client import RothAPIError

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.touchline_sl.const import DOMAIN
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    ATTR_FRIENDLY_NAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import make_mock_module, make_mock_zone

ENTITY_ID = "select.foobar_operating_mode"
OPTIONS = ["normal", "holiday", "economy", "comfort"]


@pytest.fixture
def module(mock_touchlinesl_client: MagicMock) -> MagicMock:
    """Set up a controller with one zone and an operating mode."""
    zone = make_mock_zone()
    zone.battery_level = 85
    module = make_mock_module([zone])
    module.writable_operating_modes.return_value = tuple(OperatingMode)
    module.operating_mode.return_value = OperatingMode.NORMAL
    mock_touchlinesl_client.modules.return_value = [module]
    return module


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _set_mode(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {SelectServiceArgument.OPTION: option},
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("mode", "option"),
    [
        (OperatingMode.NORMAL, "normal"),
        (OperatingMode.HOLIDAY, "holiday"),
        (OperatingMode.ECONOMY, "economy"),
        (OperatingMode.COMFORT, "comfort"),
        (None, STATE_UNKNOWN),
    ],
)
async def test_state_and_registry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    mode: OperatingMode | None,
    option: str,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Expose the mode on the existing controller without changing the zone entities."""
    module.operating_mode.return_value = mode
    await _setup(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == option
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == OPTIONS
    assert state.attributes[ATTR_FRIENDLY_NAME] == "Foobar Operating mode"
    entity = entity_registry.async_get(ENTITY_ID)
    assert entity is not None
    assert entity.unique_id == "deadbeef-operating-mode"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "deadbeef"), mock_config_entry.entry_id
    )
    assert device is not None
    assert entity.device_id == device.id
    assert hass.states.get("climate.zone_1_zone_1") is not None
    assert hass.states.get("sensor.zone_1_zone_1_battery") is not None


@pytest.mark.parametrize(
    ("option", "mode"),
    [
        ("normal", OperatingMode.NORMAL),
        ("holiday", OperatingMode.HOLIDAY),
        ("economy", OperatingMode.ECONOMY),
        ("comfort", OperatingMode.COMFORT),
    ],
)
async def test_select_option(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    option: str,
    mode: OperatingMode,
) -> None:
    """Send each option and refresh state from the library."""
    module.operating_mode.return_value = None
    module.set_operating_mode.side_effect = lambda value: setattr(
        module.operating_mode, "return_value", value
    )
    await _setup(hass, mock_config_entry)
    await _set_mode(hass, option)
    module.set_operating_mode.assert_awaited_once_with(mode)
    assert module.operating_mode.await_count == 2
    assert hass.states.is_state(ENTITY_ID, option)


@pytest.mark.parametrize("error", [RothAPIError(503), NotImplementedError()])
async def test_failed_selection_keeps_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    error: Exception,
) -> None:
    """Do not change or refresh the displayed state on a failed write."""
    module.set_operating_mode.side_effect = error
    await _setup(hass, mock_config_entry)
    with pytest.raises(HomeAssistantError, match="Could not set the operating mode"):
        await _set_mode(hass, "holiday")
    assert module.operating_mode.await_count == 1
    assert hass.states.is_state(ENTITY_ID, "normal")


async def test_external_change_and_poll_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Use the existing poll for external changes and coordinator availability."""
    await _setup(hass, mock_config_entry)
    module.operating_mode.return_value = OperatingMode.HOLIDAY
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(ENTITY_ID, "holiday")
    module.zones.side_effect = RothAPIError(503)
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(ENTITY_ID, STATE_UNAVAILABLE)


async def test_delayed_controller_change(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Keep showing the reported mode until the controller updates."""
    await _setup(hass, mock_config_entry)
    await _set_mode(hass, "holiday")
    assert hass.states.is_state(ENTITY_ID, "normal")
    module.operating_mode.return_value = OperatingMode.HOLIDAY
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(ENTITY_ID, "holiday")


async def test_locked_mode_does_not_hide_heating(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Keep the zone available without exposing a read-only control."""
    module.writable_operating_modes.return_value = ()
    await _setup(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID) is None
    assert hass.states.get("climate.zone_1_zone_1") is not None

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert module.writable_operating_modes.await_count == 2
    assert hass.states.get(ENTITY_ID) is None


async def test_select_added_after_installer_menu_recovers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Add the select once when a later poll finds writable modes."""
    module.writable_operating_modes.side_effect = RothAPIError(503)
    await _setup(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID) is None
    assert hass.states.get("climate.zone_1_zone_1") is not None

    module.writable_operating_modes.side_effect = None
    for _ in range(2):
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.is_state(ENTITY_ID, "normal")
        assert hass.states.async_entity_ids(SELECT_DOMAIN) == [ENTITY_ID]

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert hass.states.is_state(ENTITY_ID, STATE_UNAVAILABLE)


async def test_select_not_added_during_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ignore the first writable modes if they arrive during unload."""
    module.writable_operating_modes.side_effect = RothAPIError(503)
    await _setup(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID) is None

    unload_platforms = hass.config_entries.async_unload_platforms_or_raise

    async def unload_with_recovering_poll(
        entry: ConfigEntry, platforms: Iterable[Platform | str]
    ) -> None:
        await unload_platforms(entry, platforms)
        assert entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
        module.writable_operating_modes.side_effect = None
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    with patch.object(
        hass.config_entries,
        "async_unload_platforms_or_raise",
        side_effect=unload_with_recovering_poll,
    ):
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)

    assert module.writable_operating_modes.await_count == 2
    assert hass.states.get(ENTITY_ID) is None
    assert entity_registry.async_get(ENTITY_ID) is None


async def test_only_writable_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Expose the offered subset and disable the select if access is lost."""
    module.writable_operating_modes.return_value = (
        OperatingMode.NORMAL,
        OperatingMode.COMFORT,
    )
    await _setup(hass, mock_config_entry)
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "normal",
        "comfort",
    ]

    module.writable_operating_modes.side_effect = RothAPIError(503)
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(ENTITY_ID, STATE_UNAVAILABLE)
    assert not hass.states.is_state("climate.zone_1_zone_1", STATE_UNAVAILABLE)


async def test_multiple_modules_and_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    module: MagicMock,
    mock_touchlinesl_client: MagicMock,
) -> None:
    """Create one select per supported module and none on unsupported modules."""
    other = make_mock_module([])
    other.name, other.id = "Other", "other"
    other.writable_operating_modes.return_value = tuple(OperatingMode)
    other.operating_mode.return_value = OperatingMode.ECONOMY
    unsupported = make_mock_module([make_mock_zone(2, "Unsupported zone")])
    unsupported.name, unsupported.id = "Unsupported", "unsupported"
    mock_touchlinesl_client.modules.return_value = [module, other, unsupported]
    await _setup(hass, mock_config_entry)
    assert set(hass.states.async_entity_ids(SELECT_DOMAIN)) == {
        ENTITY_ID,
        "select.other_operating_mode",
    }
    assert hass.states.get("climate.unsupported_zone_unsupported_zone") is not None
    await _set_mode(hass, "comfort")
    module.set_operating_mode.assert_awaited_once_with(OperatingMode.COMFORT)
    other.set_operating_mode.assert_not_awaited()
    assert hass.states.is_state("select.other_operating_mode", "economy")
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert hass.states.is_state(ENTITY_ID, STATE_UNAVAILABLE)
    assert hass.states.is_state("select.other_operating_mode", STATE_UNAVAILABLE)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.is_state(ENTITY_ID, "normal")
    assert hass.states.is_state("select.other_operating_mode", "economy")
    assert len(hass.states.async_entity_ids(SELECT_DOMAIN)) == 2
