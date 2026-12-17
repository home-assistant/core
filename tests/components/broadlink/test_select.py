"""Tests for Broadlink select."""

import pytest
from pytest_homeassistant.common import mock_restore_cache

from homeassistant.components.broadlink.const import BROADLINK_DATA, DOMAIN
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import EntityCategory, Platform, TargetKey
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from . import get_device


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


async def test_rf_learn_frequency_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the RF learning frequency select on an RM4 pro, and only there."""
    mock_setup = await get_device("Garage").setup_entry(hass)
    selects = [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_setup.entry.entry_id
        )
        if entry.domain == Platform.SELECT
    ]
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
    device = hass.data[BROADLINK_DATA].devices[mock_setup.entry.entry_id]
    assert device.rf_learn_frequency is None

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
    assert device.rf_learn_frequency == 433.92
    # Choosing a frequency talks to nothing; it applies to the next learn.
    assert mock_setup.api.find_rf_packet.call_count == 0


@pytest.mark.parametrize("name", ["Office", "Entrance", "Living Room"])
async def test_rf_learn_frequency_select_not_on_other_remotes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    name: str,
) -> None:
    """Test remotes other than the RM4 pro have no RF learning frequency select."""
    mock_setup = await get_device(name).setup_entry(hass)
    assert not [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_setup.entry.entry_id
        )
        if entry.domain == Platform.SELECT
    ]


@pytest.mark.parametrize(
    ("restored", "option", "frequency"),
    [
        pytest.param("315", "315", 315.0, id="restored"),
        pytest.param("not_an_option", "sweep", None, id="unknown_falls_back"),
    ],
)
async def test_rf_learn_frequency_select_restored(
    hass: HomeAssistant,
    restored: str,
    option: str,
    frequency: float | None,
) -> None:
    """Test the chosen frequency survives a restart."""
    mock_restore_cache(hass, [State("select.garage_rf_learning_frequency", restored)])

    mock_setup = await get_device("Garage").setup_entry(hass)

    assert hass.states.get("select.garage_rf_learning_frequency").state == option
    device = hass.data[BROADLINK_DATA].devices[mock_setup.entry.entry_id]
    assert device.rf_learn_frequency == frequency
