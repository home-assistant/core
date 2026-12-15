"""Test the Z-Wave JS button entities."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from zwave_js_server.model.node import Node

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.zwave_js.const import DOMAIN, ZWaveJSService
from homeassistant.components.zwave_js.helpers import get_valueless_base_unique_id
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
from homeassistant.const import (
    CommonServiceArgument,
    EntityCategory,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


@pytest.fixture
def platforms() -> list[str]:
    """Fixture to specify platforms to test."""
    return [Platform.BUTTON]


async def test_ping_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    climate_radio_thermostat_ct100_plus_different_endpoints,
    integration,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test ping entity."""
    client.async_send_command.return_value = {"responded": True}

    # Test successful ping call
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {
            TargetKey.ENTITY_ID: "button.z_wave_thermostat_ping",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args_list[0][0][0]
    assert args["command"] == "node.ping"
    assert (
        args["nodeId"]
        == climate_radio_thermostat_ct100_plus_different_endpoints.node_id
    )

    client.async_send_command.reset_mock()

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.REFRESH_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: "button.z_wave_thermostat_ping",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert (
        "There is no value to refresh for button.z_wave_thermostat_ping" in caplog.text
    )

    # Assert a node ping button entity is not created for the controller
    driver = client.driver
    node = driver.controller.nodes[1]
    assert node.is_controller_node
    assert (
        entity_registry.async_get_entity_id(
            BUTTON_DOMAIN, DOMAIN, f"{get_valueless_base_unique_id(driver, node)}.ping"
        )
        is None
    )


async def test_notification_idle_button(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    multisensor_6: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Notification idle button."""
    node = multisensor_6
    entity_id = "button.multisensor_6_idle_home_security_cover_status"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.CONFIG
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None  # disabled by default

    entity_registry.async_update_entity(
        entity_id,
        disabled_by=None,
    )
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"
    assert (
        state.attributes["friendly_name"]
        == "Multisensor 6 Idle Home Security Cover status"
    )

    # Test successful idle call
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {
            TargetKey.ENTITY_ID: entity_id,
        },
        blocking=True,
    )

    assert client.async_send_command_no_wait.call_count == 1
    args = client.async_send_command_no_wait.call_args[0][0]
    assert args["command"] == "node.manually_idle_notification_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "commandClass": 113,
        "endpoint": 0,
        "property": "Home Security",
        "propertyKey": "Cover status",
    }


async def test_notification_idle_buttons_same_value_different_endpoints(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    shelly_qnsh_001P10_shutter: Node,
    integration: MockConfigEntry,
    platforms: list[Platform],
) -> None:
    """Test enabled idle buttons keep their unique IDs after a reload.

    The node has the same Notification value on endpoints 1 and 2, so the
    idle buttons must not be moved between the endpoints.
    """
    base_unique_id = (
        f"{client.driver.controller.home_id}.{shelly_qnsh_001P10_shutter.node_id}-113"
    )
    unique_id_1 = f"{base_unique_id}-1-Heat Alarm-Heat sensor status.notification_idle"
    unique_id_2 = f"{base_unique_id}-2-Heat Alarm-Heat sensor status.notification_idle"
    entity_id_1 = entity_registry.async_get_entity_id(
        BUTTON_DOMAIN, DOMAIN, unique_id_1
    )
    entity_id_2 = entity_registry.async_get_entity_id(
        BUTTON_DOMAIN, DOMAIN, unique_id_2
    )
    assert entity_id_1
    assert entity_id_2
    unique_ids = {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, integration.entry_id
        )
    }

    entity_registry.async_update_entity(entity_id_1, disabled_by=None)
    entity_registry.async_update_entity(entity_id_2, disabled_by=None)
    with patch("homeassistant.components.zwave_js.PLATFORMS", platforms):
        async_fire_time_changed(
            hass,
            dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
        )
        await hass.async_block_till_done()

    entity_entry_1 = entity_registry.async_get(entity_id_1)
    assert entity_entry_1
    assert entity_entry_1.unique_id == unique_id_1
    entity_entry_2 = entity_registry.async_get(entity_id_2)
    assert entity_entry_2
    assert entity_entry_2.unique_id == unique_id_2
    assert {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, integration.entry_id
        )
    } == unique_ids


@pytest.mark.usefixtures("wallmote_central_scene", "integration")
async def test_power_management_notification_idle_button(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the idle button derived from the Power Management value still exists.

    The battery charging binary sensor is derived from the same Notification value,
    so this guards against the idle button being silently dropped in discovery.
    """
    entity_id = "button.mbr_wallmote_quad_idle_power_management_battery_load_status"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.CONFIG
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
