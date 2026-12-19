"""Test read-only HAVEN Controller relay state."""

from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from haveniaq import ControllerData, DeviceInfo, HavenApiError
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.haven_iaq.const import DOMAIN
from homeassistant.components.haven_iaq.coordinator import UPDATE_INTERVAL
from homeassistant.const import (
    CONF_HOST,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import TEST_CONTROLLER_INFO, TEST_HOST, setup_integration


async def test_controller_relay_states(
    hass: HomeAssistant,
    mock_haven_client: AsyncMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A controller polls its read endpoint and exposes no control entities."""
    info = DeviceInfo.from_dict(TEST_CONTROLLER_INFO)
    mock_haven_client.get_info.return_value = info
    mock_haven_client.get_controller.return_value = ControllerData.from_dict(
        {"relays": [{"id": 2, "state": False}, {"id": 1, "state": True}]}
    )
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: TEST_HOST}, unique_id=info.serial_number
    )
    await setup_integration(hass, entry)
    mock_haven_client.get_info.assert_awaited_once()
    mock_haven_client.get_controller.assert_awaited_once()
    mock_haven_client.get_sensors.assert_not_awaited()
    relay1 = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, f"{info.serial_number}_relay_1_state"
    )
    relay2 = entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, f"{info.serial_number}_relay_2_state"
    )
    assert hass.states.get(relay1).state == STATE_ON
    assert hass.states.get(relay2).state == STATE_OFF
    assert all(
        item.domain == Platform.BINARY_SENSOR
        for item in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    )
    mock_haven_client.get_controller.return_value = ControllerData.from_dict(
        {"relays": [{"id": 2, "state": True}]}
    )
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(relay1).state == STATE_UNKNOWN
    assert hass.states.get(relay2).state == STATE_ON
    mock_haven_client.get_controller.side_effect = HavenApiError("unreachable")
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(relay1).state == STATE_UNAVAILABLE
