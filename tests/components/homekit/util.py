"""Test util for the homekit integration."""

from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.homekit.accessories import HomeAccessory
from homeassistant.components.homekit.const import DOMAIN
from homeassistant.components.homekit.manager import NOTIFY_COOLDOWN
from homeassistant.const import CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

PATH_HOMEKIT = "homeassistant.components.homekit"


async def async_init_integration(hass: HomeAssistant) -> MockConfigEntry:
    """Set up the homekit integration in Home Assistant."""

    with patch(f"{PATH_HOMEKIT}.HomeKit.async_start"):
        entry = MockConfigEntry(
            domain=DOMAIN, data={CONF_NAME: "mock_name", CONF_PORT: 12345}
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry


async def async_init_entry(hass: HomeAssistant, entry: MockConfigEntry):
    """Set up the homekit integration in Home Assistant."""

    with patch(f"{PATH_HOMEKIT}.HomeKit.async_start"):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry


async def async_setup_homekit(hass: HomeAssistant) -> None:
    """Set up the homekit integration without a bridge."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()


async def async_set_up_apple_home(hass: HomeAssistant, share: str) -> str:
    """Set up Apple Home through the config flow, returning the bridge."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"share": share}
    )
    await hass.async_block_till_done()
    return result["result"].entry_id


async def async_notify(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the debounced update of the Apple Home page go out."""
    freezer.tick(NOTIFY_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def async_reconcile(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the debounced reconcile run, and the page hear of it."""
    for _ in range(2):
        freezer.tick(2)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def bridged_entities(hass: HomeAssistant, entry_id: str) -> set[str]:
    """Return the entities the running bridge has as accessories."""
    entry = hass.config_entries.async_get_entry(entry_id)
    assert entry is not None
    bridge = entry.runtime_data.homekit.bridge
    assert bridge is not None
    return {
        acc.entity_id
        for acc in bridge.accessories.values()
        if isinstance(acc, HomeAccessory) and acc.entity_id
    }
