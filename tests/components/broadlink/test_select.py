"""Tests for Broadlink select."""

from unittest.mock import patch

from broadlink_async.exceptions import NetworkTimeoutError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache,
)

from homeassistant.components.broadlink.const import DOMAIN
from homeassistant.components.broadlink.updater import BroadlinkRMUpdateManager
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, EntityCategory, Platform, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from . import MockSetup, get_device


async def test_select(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Broadlink select."""
    await hass.config.async_set_time_zone("UTC")

    device = get_device("Guest room")
    mock_setup = await device.setup_entry(hass)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_setup.entry.unique_id), mock_setup.entry.entry_id
    )
    entries = er.async_entries_for_device(entity_registry, device_entry.id)
    selects = [entry for entry in entries if entry.domain == Platform.SELECT]
    assert len(selects) == 1

    select = selects[0]

    mock_setup.api.get_full_status.return_value = {
        "active": 0,
        "dayofweek": 3,
        "hour": 2,
        "min": 3,
        "sec": 4,
    }
    await async_update_entity(hass, select.entity_id)
    assert mock_setup.api.get_full_status.call_count == 2
    state = hass.states.get(select.entity_id)
    assert state.state == "wednesday"

    # set value
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: select.entity_id,
            SelectServiceArgument.OPTION: "tuesday",
        },
        blocking=True,
    )
    state = hass.states.get(select.entity_id)
    assert state.state == "tuesday"
    assert mock_setup.api.set_time.call_count == 1
    call_args = mock_setup.api.set_time.call_args.kwargs
    assert call_args == {
        "hour": 2,
        "minute": 3,
        "second": 4,
        "day": 2,
    }


async def _async_rf_selects(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, name: str
) -> tuple[MockSetup, list[er.RegistryEntry]]:
    """Set up a device and return its select entities."""
    mock_setup = await get_device(name).setup_entry(hass)
    return mock_setup, [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_setup.entry.entry_id
        )
        if entry.domain == Platform.SELECT
    ]


async def test_rf_learn_frequency_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the RF learning frequency select of an RM4 pro."""
    mock_setup, selects = await _async_rf_selects(hass, entity_registry, "Garage")
    assert len(selects) == 1
    select = selects[0]
    assert select.entity_category is EntityCategory.CONFIG
    assert select.translation_key == "rf_learn_frequency"

    state = hass.states.get(select.entity_id)
    assert state.state == "sweep"
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "sweep",
        "433_92",
        "315",
        "custom",
    ]

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: select.entity_id,
            SelectServiceArgument.OPTION: "433_92",
        },
        blocking=True,
    )
    assert hass.states.get(select.entity_id).state == "433_92"
    # Choosing a frequency talks to nothing; it applies to the next learn.
    assert mock_setup.api.find_rf_packet.call_count == 0
    assert mock_setup.api.sweep_frequency.call_count == 0


@pytest.mark.parametrize("name", ["Office", "Entrance", "Living Room"])
async def test_rf_learn_frequency_select_not_on_other_remotes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    name: str,
) -> None:
    """Test remotes other than the RM4 pro have no RF learning frequency select."""
    _, selects = await _async_rf_selects(hass, entity_registry, name)
    assert not selects


@pytest.mark.parametrize(
    ("restored", "option"),
    [
        pytest.param("315", "315", id="restored"),
        pytest.param("custom", "custom", id="custom"),
        pytest.param("not_an_option", "sweep", id="unknown_falls_back"),
    ],
)
async def test_rf_learn_frequency_select_restored(
    hass: HomeAssistant, restored: str, option: str
) -> None:
    """Test the chosen frequency survives a restart."""
    mock_restore_cache(hass, [State("select.garage_rf_learning_frequency", restored)])

    await get_device("Garage").setup_entry(hass)

    assert hass.states.get("select.garage_rf_learning_frequency").state == option


async def test_rf_learn_frequency_select_kept_while_device_is_offline(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the choice outlives a reload while the remote does not answer.

    The choice lives in Home Assistant, so the select stays available. If it
    followed the device, "unavailable" would be saved in its place and the
    next start would fall back to sweeping.
    """
    mock_setup, selects = await _async_rf_selects(hass, entity_registry, "Garage")
    entity_id = selects[0].entity_id
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: entity_id, SelectServiceArgument.OPTION: "315"},
        blocking=True,
    )

    mock_setup.api.check_sensors.side_effect = NetworkTimeoutError("No response")
    for _ in range(5):
        freezer.tick(BroadlinkRMUpdateManager.SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    remote = next(
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_setup.entry.entry_id
        )
        if entry.domain == Platform.REMOTE
    )
    assert hass.states.get(remote.entity_id).state == STATE_UNAVAILABLE
    assert hass.states.get(entity_id).state == "315"

    # Restart while it still does not answer: the entry waits for the remote.
    await async_mock_restore_state_shutdown_restart(hass)
    with patch(
        "homeassistant.components.broadlink.device.blk.gendevice",
        return_value=mock_setup.api,
    ):
        await hass.config_entries.async_reload(mock_setup.entry.entry_id)
        await hass.async_block_till_done()
        assert mock_setup.entry.state is ConfigEntryState.SETUP_RETRY

        # The remote is back.
        mock_setup.api.check_sensors.side_effect = None
        await hass.config_entries.async_reload(mock_setup.entry.entry_id)
        await hass.async_block_till_done()

    assert mock_setup.entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id).state == "315"
