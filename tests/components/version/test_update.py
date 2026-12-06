"""Test read-only Home Assistant Core updates on Container."""

from unittest.mock import patch

from awesomeversion import AwesomeVersion
from pyhaversion import HaVersion
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.update.const import DATA_COMPONENT
from homeassistant.components.version.const import (
    CONF_CHANNEL,
    CONF_VERSION_SOURCE,
    DEFAULT_CONFIGURATION,
    DOMAIN,
    VERSION_SOURCE_VERSIONS,
)
from homeassistant.config_entries import SOURCE_SYSTEM, ConfigEntryState
from homeassistant.const import CONF_SOURCE, __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def test_container_core_update(hass: HomeAssistant) -> None:
    """A system-managed Version entry supplies only a non-installable update."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home Assistant Core",
        source=SOURCE_SYSTEM,
        data={
            **DEFAULT_CONFIGURATION,
            CONF_SOURCE: "supervisor",
            CONF_VERSION_SOURCE: VERSION_SOURCE_VERSIONS,
            CONF_CHANNEL: "stable",
        },
    )
    entry.add_to_hass(hass)
    latest = "2027.1.0"

    with (
        patch("homeassistant.components.version.const.HA_VERSION", "2026.12.0b1"),
        patch(
            "homeassistant.components.version.HaVersion", wraps=HaVersion
        ) as create_api,
        patch(
            "pyhaversion.HaVersion.get_version",
            return_value=(AwesomeVersion(latest), {}),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert create_api.call_args.kwargs["channel"] == "beta"
    assert type(create_api.call_args.kwargs["channel"]) is str
    assert entry.state is ConfigEntryState.LOADED
    updates = [
        state
        for state in hass.states.async_all("update")
        if state.attributes.get("title") == "Home Assistant Core"
    ]
    assert len(updates) == 1
    update = updates[0]
    assert update.entity_id == "update.home_assistant_core_update"
    assert update.state == "on"
    device_id = er.async_get(hass).async_get(update.entity_id).device_id
    assert dr.async_get(hass).async_get(device_id).name == "Home Assistant Core"
    assert update.attributes["installed_version"] == HA_VERSION
    assert update.attributes["latest_version"] == latest
    assert update.attributes["supported_features"] == 0
    assert update.attributes["release_url"] == (
        "https://www.home-assistant.io/latest-release-notes/"
    )
    assert "common-tasks/container/#update" in update.attributes["release_summary"]

    entity = hass.data[DATA_COMPONENT].get_entity(update.entity_id)
    await entity.async_skip()
    assert hass.states.get(update.entity_id).state == "off"

    with patch(
        "pyhaversion.HaVersion.get_version",
        return_value=(AwesomeVersion("2027.1.1"), {}),
    ):
        await entry.runtime_data.async_refresh()
    assert hass.states.get(update.entity_id).state == "on"
