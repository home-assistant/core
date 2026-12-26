"""Test the HomeKit config flow."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.climate import ClimateEntityCapabilityAttribute
from homeassistant.components.homekit.accessories import HomeDriver
from homeassistant.components.homekit.const import (
    CONF_ANALYZEDURATION,
    CONF_FFMPEG_ADVANCED,
    CONF_FILTER,
    CONF_FPSPROBESIZE,
    CONF_PROBESIZE,
    CONF_SCAN_ALL_PMTS,
    DOMAIN,
    SHORT_BRIDGE_NAME,
)
from homeassistant.components.homekit.util import (
    format_ffmpeg_analyzeduration,
    format_ffmpeg_probesize,
    parse_ffmpeg_analyzeduration,
    parse_ffmpeg_fpsprobesize,
    parse_ffmpeg_probesize,
)
from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_IMPORT, ConfigFlowResult
from homeassistant.const import CONF_NAME, CONF_PORT, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entityfilter import CONF_INCLUDE_DOMAINS
from homeassistant.setup import async_setup_component

from .util import PATH_HOMEKIT, async_init_entry


def _mock_config_entry_with_options_populated():
    """Create a mock config entry with options populated."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock_name", CONF_PORT: 12345},
        options={
            "filter": {
                "include_domains": [
                    "fan",
                    "humidifier",
                    "vacuum",
                    "media_player",
                    "climate",
                    "alarm_control_panel",
                ],
                "exclude_entities": ["climate.front_gate"],
            },
        },
    )


async def test_setup_in_bridge_mode(hass: HomeAssistant) -> None:
    """Test we can setup a new instance in bridge mode."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"include_domains": ["light"]},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "pairing"

    with (
        patch(
            "homeassistant.components.homekit.config_flow.async_find_next_available_port",
            return_value=12345,
        ),
        patch(
            "homeassistant.components.homekit.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.homekit.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    bridge_name = (result3["title"].split(":"))[0]
    assert bridge_name == SHORT_BRIDGE_NAME
    assert result3["data"] == {
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": ["light"],
            "include_entities": [],
        },
        "exclude_accessory_mode": True,
        "mode": "bridge",
        "name": bridge_name,
        "port": 12345,
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 1


async def test_setup_in_bridge_mode_name_taken(hass: HomeAssistant) -> None:
    """Test we can setup a new instance in bridge mode when the name is taken."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: SHORT_BRIDGE_NAME, CONF_PORT: 8000},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"include_domains": ["light"]},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "pairing"

    with (
        patch(
            "homeassistant.components.homekit.config_flow.async_find_next_available_port",
            return_value=12345,
        ),
        patch(
            "homeassistant.components.homekit.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.homekit.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"] != SHORT_BRIDGE_NAME
    assert result3["title"].startswith(SHORT_BRIDGE_NAME)
    bridge_name = (result3["title"].split(":"))[0]
    assert result3["data"] == {
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": ["light"],
            "include_entities": [],
        },
        "exclude_accessory_mode": True,
        "mode": "bridge",
        "name": bridge_name,
        "port": 12345,
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 2


async def test_setup_creates_entries_for_accessory_mode_devices(
    hass: HomeAssistant,
) -> None:
    """Test setup creates entries for accessory mode devices."""
    hass.states.async_set("camera.one", "on")
    hass.states.async_set("camera.existing", "on")
    hass.states.async_set("lock.new", "on")
    hass.states.async_set("media_player.two", "on", {"device_class": "tv"})
    hass.states.async_set("remote.standard", "on")
    hass.states.async_set("remote.activity", "on", {"supported_features": 4})

    bridge_mode_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "bridge", CONF_PORT: 8001},
        options={
            "mode": "bridge",
            "filter": {
                "include_entities": ["camera.existing"],
            },
        },
    )
    bridge_mode_entry.add_to_hass(hass)
    accessory_mode_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "accessory", CONF_PORT: 8000},
        options={
            "mode": "accessory",
            "filter": {
                "include_entities": ["camera.existing"],
            },
        },
    )
    accessory_mode_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"include_domains": ["camera", "media_player", "light", "lock", "remote"]},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "pairing"

    with (
        patch(
            "homeassistant.components.homekit.config_flow.async_find_next_available_port",
            return_value=12345,
        ),
        patch(
            "homeassistant.components.homekit.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.homekit.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"][:11] == "HASS Bridge"
    bridge_name = (result3["title"].split(":"))[0]
    assert result3["data"] == {
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": ["media_player", "light", "lock", "remote"],
            "include_entities": [],
        },
        "exclude_accessory_mode": True,
        "mode": "bridge",
        "name": bridge_name,
        "port": 12345,
    }
    assert len(mock_setup.mock_calls) == 1
    #
    # Existing accessory mode entries should get setup but not duplicated
    #
    # 1 - existing accessory for camera.existing
    # 2 - existing bridge for camera.one
    # 3 - new bridge
    # 4 - camera.one in accessory mode
    # 5 - media_player.two in accessory mode
    # 6 - remote.activity in accessory mode
    # 7 - lock.new in accessory mode
    assert len(mock_setup_entry.mock_calls) == 7


async def test_import(hass: HomeAssistant) -> None:
    """Test we can import instance."""

    ignored_entry = MockConfigEntry(domain=DOMAIN, data={}, source=SOURCE_IGNORE)
    ignored_entry.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_NAME: "mock_name", CONF_PORT: 12345}
    )
    entry.add_to_hass(hass)
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={CONF_NAME: "mock_name", CONF_PORT: 12345},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "port_name_in_use"

    with (
        patch(
            "homeassistant.components.homekit.async_setup", return_value=True
        ) as mock_setup,
        patch(
            "homeassistant.components.homekit.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
    ):
        result2 = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IMPORT},
            data={CONF_NAME: "othername", CONF_PORT: 56789},
        )
        await hass.async_block_till_done()

    assert result2["type"] is FlowResultType.CREATE_ENTRY
    assert result2["title"] == "othername:56789"
    assert result2["data"] == {
        "name": "othername",
        "port": 56789,
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 2


async def test_options_flow_exclude_mode(hass: HomeAssistant) -> None:
    """Test config flow options in exclude mode."""

    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)

    hass.states.async_set("climate.old", "off")
    hass.states.async_set("climate.front_gate", "off")
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["fan", "vacuum", "climate", "humidifier"],
            "include_exclude_mode": "exclude",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "exclude"
    entities = result["data_schema"]({})["entities"]
    assert entities == ["climate.front_gate"]

    # Inject garbage to ensure the options data
    # is being deep copied and we cannot mutate it in flight
    config_entry.options[CONF_FILTER][CONF_INCLUDE_DOMAINS].append("garbage")

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"entities": ["climate.old"]},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "climate"
    result2 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "bridged_device_triggers"

    with patch("homeassistant.components.homekit.async_setup_entry", return_value=None):
        result3 = await hass.config_entries.options.async_configure(
            result2["flow_id"],
            user_input={},
        )

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": ["climate.old"],
            "include_domains": ["fan", "vacuum", "climate", "humidifier"],
            "include_entities": [],
        },
    }


@patch(f"{PATH_HOMEKIT}.async_port_is_available", return_value=True)
@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_options_flow_devices(
    port_mock,
    hass: HomeAssistant,
    demo_cleanup,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test devices can be bridged."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock_name", CONF_PORT: 12345},
        options={
            "devices": ["notexist"],
            "filter": {
                "include_domains": [
                    "fan",
                    "humidifier",
                    "vacuum",
                    "media_player",
                    "climate",
                    "alarm_control_panel",
                ],
                "exclude_entities": ["climate.front_gate"],
            },
        },
    )
    config_entry.add_to_hass(hass)

    demo_config_entry = MockConfigEntry(domain="domain")
    demo_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.homekit.HomeKit") as mock_homekit:
        mock_homekit.return_value = homekit = Mock(bridge=None, driver=None)
        type(homekit).async_start = AsyncMock()
        type(homekit).async_stop = AsyncMock()
        assert await async_setup_component(hass, DOMAIN, {"homekit": {}})
        assert await async_setup_component(hass, "homeassistant", {})
        assert await async_setup_component(hass, "demo", {"demo": {}})
        assert await async_setup_component(hass, DOMAIN, {"homekit": {}})

        hass.states.async_set("climate.old", "off")
        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_init(config_entry.entry_id)

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "init"

        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "domains": ["fan", "vacuum", "climate"],
                "include_exclude_mode": "exclude",
            },
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "exclude"

        entry = entity_registry.async_get("light.ceiling_lights")
        assert entry is not None
        device_id = entry.device_id

        result2 = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "entities": ["climate.old"],
            },
        )

        assert result2["type"] is FlowResultType.FORM
        assert result2["step_id"] == "climate"
        result2 = await hass.config_entries.options.async_configure(
            result2["flow_id"],
            user_input={},
        )
        assert result2["type"] is FlowResultType.FORM
        assert result2["step_id"] == "bridged_device_triggers"
        # The stale "notexist" device must be stripped from the form
        # default, otherwise the UI errors on an unknown device id
        assert result2["data_schema"]({})["devices"] == []

        with patch(
            "homeassistant.components.homekit.async_setup_entry", return_value=None
        ):
            result3 = await hass.config_entries.options.async_configure(
                result2["flow_id"],
                user_input={"devices": [device_id]},
            )

        assert result3["type"] is FlowResultType.CREATE_ENTRY
        assert config_entry.options == {
            "devices": [device_id],
            "mode": "bridge",
            "filter": {
                "exclude_domains": [],
                "exclude_entities": ["climate.old"],
                "include_domains": ["fan", "vacuum", "climate"],
                "include_entities": [],
            },
        }

        # Reopen the flow and confirm the saved device is preselected
        result = await hass.config_entries.options.async_init(config_entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "domains": ["fan", "vacuum", "climate"],
                "include_exclude_mode": "exclude",
            },
        )
        result2 = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={"entities": ["climate.old"]},
        )
        assert result2["type"] is FlowResultType.FORM
        assert result2["step_id"] == "climate"
        result2 = await hass.config_entries.options.async_configure(
            result2["flow_id"],
            user_input={},
        )
        assert result2["step_id"] == "bridged_device_triggers"
        assert result2["data_schema"]({})["devices"] == [device_id]

        await hass.async_block_till_done()
        await hass.config_entries.async_unload(config_entry.entry_id)


async def test_options_flow_include_mode_with_non_existant_entity(
    hass: HomeAssistant,
) -> None:
    """Test config flow options in include mode with a non-existent entity."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock_name", CONF_PORT: 12345},
        options={
            "filter": {
                "include_entities": ["climate.not_exist", "climate.front_gate"],
            },
        },
    )
    config_entry.add_to_hass(hass)
    hass.states.async_set("climate.front_gate", "off")
    hass.states.async_set("climate.new", "off")

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["fan", "vacuum", "climate"],
            "include_exclude_mode": "include",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "include"

    entities = result["data_schema"]({})["entities"]
    assert "climate.not_exist" not in entities

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "entities": ["climate.new", "climate.front_gate"],
        },
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "climate"
    result2 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "bridged_device_triggers"

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": ["fan", "vacuum"],
            "include_entities": ["climate.new", "climate.front_gate"],
        },
    }
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_options_flow_exclude_mode_with_non_existant_entity(
    hass: HomeAssistant,
) -> None:
    """Test config flow options in exclude mode with a non-existent entity."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock_name", CONF_PORT: 12345},
        options={
            "filter": {
                "include_domains": ["climate"],
                "exclude_entities": ["climate.not_exist", "climate.front_gate"],
            },
        },
    )
    config_entry.add_to_hass(hass)
    hass.states.async_set("climate.front_gate", "off")
    hass.states.async_set("climate.new", "off")

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["climate"],
            "include_exclude_mode": "exclude",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "exclude"

    entities = result["data_schema"]({})["entities"]
    assert "climate.not_exist" not in entities

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "entities": ["climate.new", "climate.front_gate"],
        },
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "bridged_device_triggers"

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": ["climate.new", "climate.front_gate"],
            "include_domains": ["climate"],
            "include_entities": [],
        },
    }
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_options_flow_include_mode_basic(hass: HomeAssistant) -> None:
    """Test config flow options in include mode."""

    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)

    hass.states.async_set("climate.old", "off")
    hass.states.async_set("climate.new", "off")

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["fan", "vacuum", "climate"],
            "include_exclude_mode": "include",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "include"

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"entities": ["climate.new"]},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "climate"
    result2 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "bridged_device_triggers"

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": ["fan", "vacuum"],
            "include_entities": ["climate.new"],
        },
    }
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_options_flow_exclude_mode_with_cameras(hass: HomeAssistant) -> None:
    """Test config flow options in exclude mode with cameras."""

    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)

    hass.states.async_set("climate.old", "off")
    hass.states.async_set("camera.native_h264", "off")
    hass.states.async_set("camera.transcode_h264", "off")
    hass.states.async_set("camera.excluded", "off")

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["fan", "vacuum", "climate", "camera"],
            "include_exclude_mode": "exclude",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "exclude"

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "entities": ["climate.old", "camera.excluded"],
        },
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "cameras"

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={"camera_copy": ["camera.native_h264"]},
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "bridged_device_triggers"

    result4 = await hass.config_entries.options.async_configure(
        result3["flow_id"],
        user_input={},
    )
    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": ["climate.old", "camera.excluded"],
            "include_domains": ["fan", "vacuum", "climate", "camera"],
            "include_entities": [],
        },
        "entity_config": {"camera.native_h264": {"video_codec": "copy"}},
    }

    # Now run though again and verify we can turn off copy

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["fan", "vacuum", "climate", "camera"],
            "include_exclude_mode": "exclude",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "exclude"

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "entities": ["climate.old", "camera.excluded"],
        },
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "cameras"

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={"camera_copy": ["camera.native_h264"]},
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "bridged_device_triggers"

    result4 = await hass.config_entries.options.async_configure(
        result3["flow_id"],
        user_input={},
    )
    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": ["climate.old", "camera.excluded"],
            "include_domains": ["fan", "vacuum", "climate", "camera"],
            "include_entities": [],
        },
        "entity_config": {"camera.native_h264": {"video_codec": "copy"}},
    }
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_options_flow_include_mode_with_cameras(hass: HomeAssistant) -> None:
    """Test config flow options in include mode with cameras."""

    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)

    hass.states.async_set("climate.old", "off")
    hass.states.async_set("camera.native_h264", "off")
    hass.states.async_set("camera.transcode_h264", "off")
    hass.states.async_set("camera.excluded", "off")

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["fan", "vacuum", "climate", "camera"],
            "include_exclude_mode": "include",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "include"

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "entities": ["camera.native_h264", "camera.transcode_h264"],
        },
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "cameras"
    # Bridged cameras cannot record to HomeKit Secure Video.
    assert "camera_mode" not in {str(key) for key in result2["data_schema"].schema}

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={"camera_copy": ["camera.native_h264"]},
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "climate"

    result3 = await hass.config_entries.options.async_configure(
        result3["flow_id"],
        user_input={},
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "bridged_device_triggers"

    result4 = await hass.config_entries.options.async_configure(
        result3["flow_id"],
        user_input={},
    )
    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": ["climate", "fan", "vacuum"],
            "include_entities": ["camera.native_h264", "camera.transcode_h264"],
        },
        "entity_config": {"camera.native_h264": {"video_codec": "copy"}},
    }

    # Now run though again and verify we can turn off copy

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["data_schema"]({}) == {
        "domains": ["climate", "fan", "vacuum", "camera"],
        "mode": "bridge",
        "include_exclude_mode": "include",
    }
    schema = result["data_schema"].schema
    assert _get_schema_default(schema, "domains") == [
        "climate",
        "fan",
        "vacuum",
        "camera",
    ]
    assert _get_schema_default(schema, "mode") == "bridge"
    assert _get_schema_default(schema, "include_exclude_mode") == "include"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["climate", "fan", "vacuum", "camera"],
            "include_exclude_mode": "exclude",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "exclude"
    assert result["data_schema"]({}) == {
        "entities": ["camera.native_h264", "camera.transcode_h264"],
    }
    schema = result["data_schema"].schema
    assert _get_schema_default(schema, "entities") == [
        "camera.native_h264",
        "camera.transcode_h264",
    ]

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "entities": ["climate.old", "camera.excluded"],
        },
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "cameras"
    assert result2["data_schema"]({}) == {
        "camera_copy": ["camera.native_h264"],
        "camera_audio": [],
        "ffmpeg_advanced_setup": False,
    }
    schema = result2["data_schema"].schema
    assert _get_schema_default(schema, "camera_copy") == ["camera.native_h264"]

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={"camera_copy": []},
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "bridged_device_triggers"

    result4 = await hass.config_entries.options.async_configure(
        result3["flow_id"],
        user_input={},
    )
    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "entity_config": {},
        "filter": {
            "exclude_domains": [],
            "exclude_entities": ["climate.old", "camera.excluded"],
            "include_domains": ["climate", "fan", "vacuum", "camera"],
            "include_entities": [],
        },
        "mode": "bridge",
    }
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


async def _async_options_flow_to_cameras(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> ConfigFlowResult:
    """Walk the options flow up to the camera step."""
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"domains": ["camera"], "mode": "accessory"},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"entities": "camera.front"}
    )
    assert result["step_id"] == "cameras"
    return result


async def test_options_flow_with_camera_secure_video(hass: HomeAssistant) -> None:
    """Test cameras in accessory mode can record to HomeKit Secure Video."""
    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)
    hass.states.async_set("camera.front", "idle")

    result = await _async_options_flow_to_cameras(hass, config_entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"camera_mode": "secure_video"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options["entity_config"] == {
        "camera.front": {"camera_mode": "secure_video"}
    }

    result = await _async_options_flow_to_cameras(hass, config_entry)
    assert (
        _get_schema_default(result["data_schema"].schema, "camera_mode")
        == "secure_video"
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"camera_mode": "standard"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options["entity_config"] == {}


async def test_options_flow_with_camera_advanced_ffmpeg(hass: HomeAssistant) -> None:
    """Test per-camera advanced ffmpeg input options in accessory mode."""
    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)
    hass.states.async_set("camera.front", "idle")

    result = await _async_options_flow_to_cameras(hass, config_entry)
    schema_keys = [str(key) for key in result["data_schema"].schema]
    assert schema_keys.index("camera_mode") < schema_keys.index("ffmpeg_advanced_setup")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"camera_mode": "standard", "ffmpeg_advanced_setup": True},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "camera_advanced"
    assert {str(key) for key in result["data_schema"].schema} == {
        "scan_all_pmts",
        "fpsprobesize",
        "analyzeduration",
        "probesize",
    }
    assert _get_schema_default(result["data_schema"].schema, "probesize") == "5M"
    assert _get_schema_default(result["data_schema"].schema, "analyzeduration") == "0"
    assert (
        result["description_placeholders"]["name"]
        == hass.states.get("camera.front").name
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "scan_all_pmts": "enabled",
            "fpsprobesize": 100,
            "analyzeduration": "5s",
            "probesize": "128KiB",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options["entity_config"] == {
        "camera.front": {
            CONF_FFMPEG_ADVANCED: True,
            CONF_SCAN_ALL_PMTS: "enabled",
            CONF_FPSPROBESIZE: 100,
            CONF_ANALYZEDURATION: 5000000,
            CONF_PROBESIZE: 131072,
        }
    }
    assert "ffmpeg_advanced_setup" not in config_entry.options

    # Re-open: the master toggle follows the stored per-camera configuration.
    result = await _async_options_flow_to_cameras(hass, config_entry)
    assert (
        _get_schema_default(result["data_schema"].schema, "ffmpeg_advanced_setup")
        is True
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"camera_mode": "standard", "ffmpeg_advanced_setup": False},
    )
    while result["type"] is FlowResultType.FORM:
        assert result["step_id"] in ("climate", "bridged_device_triggers")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input={}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options["entity_config"] == {}
    assert "ffmpeg_advanced_setup" not in config_entry.options

    # Re-open: no advanced configuration remains, so the toggle defaults off.
    result = await _async_options_flow_to_cameras(hass, config_entry)
    assert (
        _get_schema_default(result["data_schema"].schema, "ffmpeg_advanced_setup")
        is False
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"camera_mode": "standard"}
    )
    while result["type"] is FlowResultType.FORM:
        assert result["step_id"] in ("climate", "bridged_device_triggers")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input={}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_options_flow_advanced_setup_off_clears_config(
    hass: HomeAssistant,
) -> None:
    """Test turning the setup toggle off clears existing advanced options."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock_name", CONF_PORT: 12345},
        options={
            "mode": "accessory",
            "filter": {"include_entities": ["camera.front"]},
            "entity_config": {
                "camera.front": {
                    CONF_FFMPEG_ADVANCED: True,
                    CONF_SCAN_ALL_PMTS: "enabled",
                    CONF_FPSPROBESIZE: 100,
                    CONF_ANALYZEDURATION: 5000000,
                    CONF_PROBESIZE: 131072,
                }
            },
        },
    )
    config_entry.add_to_hass(hass)
    hass.states.async_set("camera.front", "idle")

    result = await _async_options_flow_to_cameras(hass, config_entry)
    assert (
        _get_schema_default(result["data_schema"].schema, "ffmpeg_advanced_setup")
        is True
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"camera_mode": "standard", "ffmpeg_advanced_setup": False},
    )
    while result["type"] is FlowResultType.FORM:
        assert result["step_id"] in ("climate", "bridged_device_triggers")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input={}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options["entity_config"] == {}
    assert "ffmpeg_advanced_setup" not in config_entry.options


async def test_options_flow_camera_advanced_per_camera(
    hass: HomeAssistant,
) -> None:
    """Test advanced ffmpeg options are stored per camera in bridge mode."""
    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)
    hass.states.async_set("camera.native_h264", "off")
    hass.states.async_set("camera.transcode_h264", "off")

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"domains": ["camera"], "include_exclude_mode": "include"},
    )
    assert result["step_id"] == "include"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "entities": ["camera.native_h264", "camera.transcode_h264"],
        },
    )
    assert result["step_id"] == "cameras"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"camera_copy": [], "ffmpeg_advanced_setup": True},
    )
    assert result["step_id"] == "camera_advanced"
    assert (
        result["description_placeholders"]["name"]
        == hass.states.get("camera.native_h264").name
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "scan_all_pmts": "disabled",
            "fpsprobesize": 1,
            "analyzeduration": "2ms",
            "probesize": "32KiB",
        },
    )
    assert result["step_id"] == "camera_advanced"
    assert (
        result["description_placeholders"]["name"]
        == hass.states.get("camera.transcode_h264").name
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "scan_all_pmts": "enabled",
            "fpsprobesize": 3,
            "analyzeduration": "4ms",
            "probesize": "64KiB",
        },
    )
    assert result["step_id"] == "bridged_device_triggers"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options["entity_config"] == {
        "camera.native_h264": {
            CONF_FFMPEG_ADVANCED: True,
            CONF_SCAN_ALL_PMTS: "disabled",
            CONF_FPSPROBESIZE: 1,
            CONF_ANALYZEDURATION: 2000,
            CONF_PROBESIZE: 32768,
        },
        "camera.transcode_h264": {
            CONF_FFMPEG_ADVANCED: True,
            CONF_SCAN_ALL_PMTS: "enabled",
            CONF_FPSPROBESIZE: 3,
            CONF_ANALYZEDURATION: 4000,
            CONF_PROBESIZE: 65536,
        },
    }


async def test_options_flow_with_camera_audio(hass: HomeAssistant) -> None:
    """Test config flow options with cameras that support audio."""

    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)

    hass.states.async_set("climate.old", "off")
    hass.states.async_set("camera.audio", "off")
    hass.states.async_set("camera.no_audio", "off")
    hass.states.async_set("camera.excluded", "off")

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["fan", "vacuum", "climate", "camera"],
            "include_exclude_mode": "include",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "include"

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "entities": ["camera.audio", "camera.no_audio"],
        },
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "cameras"

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={"camera_audio": ["camera.audio"]},
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "climate"

    result3 = await hass.config_entries.options.async_configure(
        result3["flow_id"],
        user_input={},
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "bridged_device_triggers"

    result4 = await hass.config_entries.options.async_configure(
        result3["flow_id"],
        user_input={},
    )
    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": ["climate", "fan", "vacuum"],
            "include_entities": ["camera.audio", "camera.no_audio"],
        },
        "entity_config": {"camera.audio": {"support_audio": True}},
    }

    # Now run though again and verify we can turn off audio

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["data_schema"]({}) == {
        "domains": ["climate", "fan", "vacuum", "camera"],
        "mode": "bridge",
        "include_exclude_mode": "include",
    }
    schema = result["data_schema"].schema
    assert _get_schema_default(schema, "domains") == [
        "climate",
        "fan",
        "vacuum",
        "camera",
    ]
    assert _get_schema_default(schema, "mode") == "bridge"
    assert _get_schema_default(schema, "include_exclude_mode") == "include"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "include_exclude_mode": "exclude",
            "domains": ["climate", "fan", "vacuum", "camera"],
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "exclude"
    assert result["data_schema"]({}) == {
        "entities": ["camera.audio", "camera.no_audio"],
    }
    schema = result["data_schema"].schema
    assert _get_schema_default(schema, "entities") == [
        "camera.audio",
        "camera.no_audio",
    ]

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "entities": ["climate.old", "camera.excluded"],
        },
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "cameras"
    assert result2["data_schema"]({}) == {
        "camera_copy": [],
        "camera_audio": ["camera.audio"],
        "ffmpeg_advanced_setup": False,
    }
    schema = result2["data_schema"].schema
    assert _get_schema_default(schema, "camera_audio") == ["camera.audio"]

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={"camera_audio": []},
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "bridged_device_triggers"

    result4 = await hass.config_entries.options.async_configure(
        result3["flow_id"],
        user_input={},
    )
    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "entity_config": {},
        "filter": {
            "exclude_domains": [],
            "exclude_entities": ["climate.old", "camera.excluded"],
            "include_domains": ["climate", "fan", "vacuum", "camera"],
            "include_entities": [],
        },
        "mode": "bridge",
    }
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_options_flow_blocked_when_from_yaml(hass: HomeAssistant) -> None:
    """Test config flow options."""

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock_name", CONF_PORT: 12345},
        options={
            "devices": [],
            "filter": {
                "include_domains": [
                    "fan",
                    "humidifier",
                    "vacuum",
                    "media_player",
                    "climate",
                    "alarm_control_panel",
                ],
                "exclude_entities": ["climate.front_gate"],
            },
        },
        source=SOURCE_IMPORT,
    )
    config_entry.add_to_hass(hass)

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "yaml"

    with patch("homeassistant.components.homekit.async_setup_entry", return_value=None):
        result2 = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={},
        )
        assert result2["type"] is FlowResultType.CREATE_ENTRY
    await hass.config_entries.async_unload(config_entry.entry_id)


@patch(f"{PATH_HOMEKIT}.async_port_is_available", return_value=True)
@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_options_flow_include_mode_basic_accessory(
    port_mock,
    hass: HomeAssistant,
    hk_driver,
) -> None:
    """Test config flow options in include mode with a single accessory."""
    config_entry = _mock_config_entry_with_options_populated()
    await async_init_entry(hass, config_entry)

    hass.states.async_set("media_player.tv", "off")
    hass.states.async_set("media_player.sonos", "off")

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["data_schema"]({}) == {
        "domains": [
            "fan",
            "humidifier",
            "vacuum",
            "media_player",
            "climate",
            "alarm_control_panel",
        ],
        "mode": "bridge",
        "include_exclude_mode": "exclude",
    }

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"domains": ["media_player"], "mode": "accessory"},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "accessory"
    assert _get_schema_default(result2["data_schema"].schema, "entities") is None

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={"entities": "media_player.tv"},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "mode": "accessory",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": [],
            "include_entities": ["media_player.tv"],
        },
    }

    # Now we check again to make sure the single entity is still
    # preselected

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["data_schema"]({}) == {
        "domains": ["media_player"],
        "mode": "accessory",
        "include_exclude_mode": "include",
    }

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"domains": ["media_player"], "mode": "accessory"},
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "accessory"
    assert (
        _get_schema_default(result2["data_schema"].schema, "entities")
        == "media_player.tv"
    )

    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={"entities": "media_player.tv"},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "mode": "accessory",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": [],
            "include_entities": ["media_player.tv"],
        },
    }
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_converting_bridge_to_accessory_mode(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test we can convert a bridge to accessory mode."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] is None

    result2 = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"include_domains": ["light"]},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "pairing"

    # We need to actually setup the config entry or the data
    # will not get migrated to options
    with (
        patch(
            "homeassistant.components.homekit.config_flow.async_find_next_available_port",
            return_value=12345,
        ),
        patch(
            "homeassistant.components.homekit.HomeKit.async_start",
            return_value=True,
        ) as mock_async_start,
    ):
        result3 = await hass.config_entries.flow.async_configure(
            result2["flow_id"],
            {},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert result3["title"][:11] == "HASS Bridge"
    bridge_name = (result3["title"].split(":"))[0]
    assert result3["data"] == {
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": ["light"],
            "include_entities": [],
        },
        "exclude_accessory_mode": True,
        "mode": "bridge",
        "name": bridge_name,
        "port": 12345,
    }
    assert len(mock_async_start.mock_calls) == 1

    config_entry = result3["result"]

    hass.states.async_set("camera.tv", "off")
    hass.states.async_set("camera.sonos", "off")

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    schema = result["data_schema"].schema
    assert _get_schema_default(schema, "mode") == "bridge"
    assert _get_schema_default(schema, "domains") == ["light"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"domains": ["camera"], "mode": "accessory"},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "accessory"

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"entities": "camera.tv"},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "cameras"

    with (
        patch(
            "homeassistant.components.homekit.async_setup_entry",
            return_value=None,
        ) as mock_setup_entry,
        patch("homeassistant.components.homekit.async_port_is_available"),
    ):
        result3 = await hass.config_entries.options.async_configure(
            result2["flow_id"],
            user_input={"camera_copy": ["camera.tv"]},
        )
        await hass.async_block_till_done()

    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "entity_config": {"camera.tv": {"video_codec": "copy"}},
        "mode": "accessory",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": [],
            "include_entities": ["camera.tv"],
        },
    }
    assert len(mock_setup_entry.mock_calls) == 1
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


def _get_schema_default(schema, key_name):
    """Iterate schema to find a key."""
    for schema_key in schema:
        if schema_key == key_name:
            return schema_key.default()
    raise KeyError(f"{key_name} not found in schema")


@patch(f"{PATH_HOMEKIT}.async_port_is_available", return_value=True)
@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_options_flow_exclude_mode_skips_category_entities(
    port_mock,
    hass: HomeAssistant,
    hk_driver,
    entity_registry: er.EntityRegistry,
) -> None:
    """Ensure exclude mode does not offer category entities."""
    config_entry = _mock_config_entry_with_options_populated()
    await async_init_entry(hass, config_entry)

    hass.states.async_set("media_player.tv", "off")
    hass.states.async_set("media_player.sonos", "off")
    hass.states.async_set("switch.other", "off")

    sonos_config_switch = entity_registry.async_get_or_create(
        "switch",
        "sonos",
        "config",
        entity_category=EntityCategory.CONFIG,
    )
    hass.states.async_set(sonos_config_switch.entity_id, "off")

    sonos_notconfig_switch = entity_registry.async_get_or_create(
        "switch",
        "sonos",
        "notconfig",
        entity_category=None,
    )
    hass.states.async_set(sonos_notconfig_switch.entity_id, "off")

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["data_schema"]({}) == {
        "domains": [
            "fan",
            "humidifier",
            "vacuum",
            "media_player",
            "climate",
            "alarm_control_panel",
        ],
        "mode": "bridge",
        "include_exclude_mode": "exclude",
    }

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["media_player", "switch"],
            "mode": "bridge",
            "include_exclude_mode": "exclude",
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "exclude"
    assert _get_schema_default(result2["data_schema"].schema, "entities") == []

    # sonos_config_switch.entity_id is a config category entity
    # so it should not be selectable since it will always be excluded
    with pytest.raises(probatio.error.Invalid):
        await hass.config_entries.options.async_configure(
            result2["flow_id"],
            user_input={"entities": [sonos_config_switch.entity_id]},
        )

    result4 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={
            "entities": [
                "media_player.tv",
                "switch.other",
                sonos_notconfig_switch.entity_id,
            ]
        },
    )
    assert result4["type"] is FlowResultType.FORM
    assert result4["step_id"] == "bridged_device_triggers"

    result5 = await hass.config_entries.options.async_configure(
        result4["flow_id"],
        user_input={},
    )
    assert result5["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [
                "media_player.tv",
                "switch.other",
                sonos_notconfig_switch.entity_id,
            ],
            "include_domains": ["media_player", "switch"],
            "include_entities": [],
        },
    }
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


@patch(f"{PATH_HOMEKIT}.async_port_is_available", return_value=True)
@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_options_flow_exclude_mode_skips_hidden_entities(
    port_mock,
    hass: HomeAssistant,
    hk_driver,
    entity_registry: er.EntityRegistry,
) -> None:
    """Ensure exclude mode does not offer hidden entities."""
    config_entry = _mock_config_entry_with_options_populated()
    await async_init_entry(hass, config_entry)

    hass.states.async_set("media_player.tv", "off")
    hass.states.async_set("media_player.sonos", "off")
    hass.states.async_set("switch.other", "off")

    sonos_hidden_switch = entity_registry.async_get_or_create(
        "switch",
        "sonos",
        "config",
        hidden_by=er.RegistryEntryHider.INTEGRATION,
    )
    hass.states.async_set(sonos_hidden_switch.entity_id, "off")
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["data_schema"]({}) == {
        "domains": [
            "fan",
            "humidifier",
            "vacuum",
            "media_player",
            "climate",
            "alarm_control_panel",
        ],
        "mode": "bridge",
        "include_exclude_mode": "exclude",
    }

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["media_player", "switch"],
            "mode": "bridge",
            "include_exclude_mode": "exclude",
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "exclude"
    assert _get_schema_default(result2["data_schema"].schema, "entities") == []

    # sonos_hidden_switch.entity_id is a hidden entity
    # so it should not be selectable since it will always be excluded
    with pytest.raises(probatio.error.Invalid):
        await hass.config_entries.options.async_configure(
            result2["flow_id"],
            user_input={"entities": [sonos_hidden_switch.entity_id]},
        )

    result4 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={"entities": ["media_player.tv", "switch.other"]},
    )
    assert result4["type"] is FlowResultType.FORM
    assert result4["step_id"] == "bridged_device_triggers"

    result5 = await hass.config_entries.options.async_configure(
        result4["flow_id"],
        user_input={},
    )
    assert result5["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": ["media_player.tv", "switch.other"],
            "include_domains": ["media_player", "switch"],
            "include_entities": [],
        },
    }
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


@patch(f"{PATH_HOMEKIT}.async_port_is_available", return_value=True)
@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_options_flow_include_mode_allows_hidden_entities(
    port_mock,
    hass: HomeAssistant,
    hk_driver,
    entity_registry: er.EntityRegistry,
) -> None:
    """Ensure include mode does not offer hidden entities."""
    config_entry = _mock_config_entry_with_options_populated()
    await async_init_entry(hass, config_entry)

    hass.states.async_set("media_player.tv", "off")
    hass.states.async_set("media_player.sonos", "off")
    hass.states.async_set("switch.other", "off")

    sonos_hidden_switch = entity_registry.async_get_or_create(
        "switch",
        "sonos",
        "config",
        hidden_by=er.RegistryEntryHider.INTEGRATION,
    )
    hass.states.async_set(sonos_hidden_switch.entity_id, "off")
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["data_schema"]({}) == {
        "domains": [
            "fan",
            "humidifier",
            "vacuum",
            "media_player",
            "climate",
            "alarm_control_panel",
        ],
        "mode": "bridge",
        "include_exclude_mode": "exclude",
    }

    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["media_player", "switch"],
            "mode": "bridge",
            "include_exclude_mode": "include",
        },
    )

    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "include"
    assert _get_schema_default(result2["data_schema"].schema, "entities") == []

    # sonos_hidden_switch.entity_id is a hidden entity
    # we allow it to be selected in include mode only
    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={
            "entities": [
                sonos_hidden_switch.entity_id,
                "media_player.tv",
                "switch.other",
            ]
        },
    )
    assert result3["type"] is FlowResultType.FORM
    assert result3["step_id"] == "bridged_device_triggers"

    result4 = await hass.config_entries.options.async_configure(
        result3["flow_id"],
        user_input={},
    )
    assert result4["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": [],
            "include_entities": [
                sonos_hidden_switch.entity_id,
                "media_player.tv",
                "switch.other",
            ],
        },
    }
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_options_flow_climate_accessory_type_round_trip(
    hass: HomeAssistant,
) -> None:
    """Test setting and clearing the climate accessory type."""
    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)

    hass.states.async_set("climate.new", "off")
    await hass.async_block_till_done()

    async def _configure(choice: str) -> None:
        result = await hass.config_entries.options.async_init(config_entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                "domains": ["climate"],
                "include_exclude_mode": "include",
            },
        )
        result2 = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={"entities": ["climate.new"]},
        )
        assert result2["step_id"] == "climate"
        result2 = await hass.config_entries.options.async_configure(
            result2["flow_id"],
            user_input={"new (climate.new)": choice},
        )
        assert result2["step_id"] == "bridged_device_triggers"
        with patch(
            "homeassistant.components.homekit.async_setup_entry", return_value=None
        ):
            result3 = await hass.config_entries.options.async_configure(
                result2["flow_id"],
                user_input={},
            )
        assert result3["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

    await _configure("heater_cooler")
    assert config_entry.options["entity_config"]["climate.new"]["type"] == (
        "heater_cooler"
    )

    await _configure("thermostat")
    assert config_entry.options["entity_config"]["climate.new"]["type"] == "thermostat"

    await _configure("automatic")
    assert "entity_config" not in config_entry.options


async def test_options_flow_cameras_step_with_whole_domain_included(
    hass: HomeAssistant,
) -> None:
    """Test the cameras step is offered for a whole camera domain include."""
    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)

    hass.states.async_set("camera.native_h264", "off")
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["fan", "camera"],
            "include_exclude_mode": "include",
        },
    )
    assert result["step_id"] == "include"

    # No camera is selected explicitly, so the whole domain is included
    # and the camera options are still offered
    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"entities": []},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "cameras"
    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize(
    (
        "mode_options",
        "init_input",
        "entities_step",
        "entities_input",
        "extra_submits",
    ),
    [
        pytest.param(
            {},
            {"domains": ["climate"], "include_exclude_mode": "include"},
            "include",
            {"entities": ["climate.new"]},
            [{}],
            id="bridge",
        ),
        pytest.param(
            {"mode": "accessory"},
            {
                "domains": ["climate"],
                "include_exclude_mode": "include",
                "mode": "accessory",
            },
            "accessory",
            {"entities": "climate.new"},
            [],
            id="accessory",
        ),
    ],
)
@patch(f"{PATH_HOMEKIT}.async_port_is_available", return_value=True)
@pytest.mark.usefixtures("mock_async_zeroconf")
async def test_options_flow_climate_step_shows_current_accessory(
    port_mock: MagicMock,
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    mode_options: dict[str, str],
    init_input: dict[str, Any],
    entities_step: str,
    entities_input: dict[str, Any],
    extra_submits: list[dict[str, Any]],
) -> None:
    """Test the climate labels show the accessory the entity uses now."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "mock_name", CONF_PORT: 12345},
        options={
            **mode_options,
            "filter": {
                "include_domains": [],
                "include_entities": ["climate.new"],
                "exclude_domains": [],
                "exclude_entities": [],
            },
        },
    )
    config_entry.add_to_hass(hass)

    # A basic climate entity bridges as a Thermostat
    hass.states.async_set(
        "climate.new",
        "off",
        {ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()

    with (
        patch(f"{PATH_HOMEKIT}.HomeDriver", return_value=hk_driver),
        patch("pyhap.util.get_local_address", return_value="10.10.10.10"),
    ):
        hk_driver.async_start = AsyncMock()
        hk_driver.async_stop = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_init(config_entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input=init_input
        )
        assert result["step_id"] == entities_step
        result2 = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input=entities_input
        )
        assert result2["step_id"] == "climate"
        assert [str(key) for key in result2["data_schema"].schema] == [
            "new (climate.new) [Thermostat]"
        ]

        # The annotated label still round trips to the entity id
        result3 = await hass.config_entries.options.async_configure(
            result2["flow_id"],
            user_input={"new (climate.new) [Thermostat]": "heater_cooler"},
        )
        for submit_input in extra_submits:
            result3 = await hass.config_entries.options.async_configure(
                result3["flow_id"], user_input=submit_input
            )
        assert result3["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert config_entry.options["entity_config"]["climate.new"]["type"] == (
            "heater_cooler"
        )
        await hass.config_entries.async_unload(config_entry.entry_id)


async def test_options_flow_climate_step_with_whole_domain_included(
    hass: HomeAssistant,
) -> None:
    """Test the climate step lists all climate entities for a domain include."""
    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)

    hass.states.async_set("climate.new", "off")
    hass.states.async_set("climate.old", "off")
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "domains": ["fan", "climate"],
            "include_exclude_mode": "include",
        },
    )
    assert result["step_id"] == "include"

    # No climate entity is selected explicitly, so the whole domain is
    # included and every climate entity is offered in the climate step.
    result2 = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"entities": []},
    )
    assert result2["type"] is FlowResultType.FORM
    assert result2["step_id"] == "climate"
    assert [str(key) for key in result2["data_schema"].schema] == [
        "new (climate.new)",
        "old (climate.old)",
    ]

    result2 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={
            "new (climate.new)": "heater_cooler",
            "old (climate.old)": "automatic",
        },
    )
    assert result2["step_id"] == "bridged_device_triggers"
    result3 = await hass.config_entries.options.async_configure(
        result2["flow_id"],
        user_input={},
    )
    assert result3["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        "devices": [],
        "mode": "bridge",
        "filter": {
            "exclude_domains": [],
            "exclude_entities": [],
            "include_domains": ["climate", "fan"],
            "include_entities": [],
        },
        "entity_config": {"climate.new": {"type": "heater_cooler"}},
    }
    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("131072", 131072),
        ("32B", 32),
        ("128K", 128000),
        ("5M", 5000000),
        ("128KiB", 131072),
        ("1MiB", 1048576),
        ("1.5KiB", 1536),
    ],
)
def test_parse_ffmpeg_probesize(value: str, expected: int) -> None:
    """Test probe sizes with byte units are converted to bytes."""
    assert parse_ffmpeg_probesize(value) == expected


@pytest.mark.parametrize("value", ["31", "1", "101M", "abc", "12XiB", "-1"])
def test_parse_ffmpeg_probesize_invalid(value: str) -> None:
    """Test invalid probe sizes are rejected."""
    with pytest.raises(ValueError):
        parse_ffmpeg_probesize(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (-1, -1),
        (0, 0),
        (100, 100),
        (100.0, 100),
        ("100", 100),
    ],
)
def test_parse_ffmpeg_fpsprobesize(value: object, expected: int) -> None:
    """Test FPS probe sizes accept whole frame counts and -1 for auto."""
    assert parse_ffmpeg_fpsprobesize(value) == expected


@pytest.mark.parametrize("value", ["1.5", 1.5, -2, 10001, "abc", True, None])
def test_parse_ffmpeg_fpsprobesize_invalid(value: object) -> None:
    """Test fractional or out-of-range FPS probe sizes are rejected."""
    with pytest.raises(ValueError):
        parse_ffmpeg_fpsprobesize(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0", 0),
        ("1000000", 1000000),
        ("1000ms", 1000000),
        ("1s", 1000000),
        ("2ms", 2000),
        ("1.5s", 1500000),
        ("500us", 500),
    ],
)
def test_parse_ffmpeg_analyzeduration(value: str, expected: int) -> None:
    """Test durations with time units are converted to microseconds."""
    assert parse_ffmpeg_analyzeduration(value) == expected


@pytest.mark.parametrize("value", ["61s", "abc", "1m", "-1"])
def test_parse_ffmpeg_analyzeduration_invalid(value: str) -> None:
    """Test invalid durations are rejected."""
    with pytest.raises(ValueError):
        parse_ffmpeg_analyzeduration(value)


def test_format_ffmpeg_quantities() -> None:
    """Test stored values are shown with the largest exact unit."""
    assert format_ffmpeg_probesize(5000000) == "5M"
    assert format_ffmpeg_probesize(131072) == "128KiB"
    assert format_ffmpeg_probesize(1024) == "1KiB"
    assert format_ffmpeg_probesize(32) == "32"
    assert format_ffmpeg_analyzeduration(0) == "0"
    assert format_ffmpeg_analyzeduration(5000000) == "5s"
    assert format_ffmpeg_analyzeduration(2000) == "2ms"
    assert format_ffmpeg_analyzeduration(1500) == "1500"


async def test_options_flow_camera_advanced_unit_error(
    hass: HomeAssistant,
) -> None:
    """Test invalid units keep the form open with an error."""
    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)
    hass.states.async_set("camera.front", "idle")

    result = await _async_options_flow_to_cameras(hass, config_entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"camera_mode": "standard", "ffmpeg_advanced_setup": True},
    )
    assert result["step_id"] == "camera_advanced"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "scan_all_pmts": "auto",
            "fpsprobesize": 0,
            "analyzeduration": "soon",
            "probesize": "128KiB",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "camera_advanced"
    assert result["errors"] == {"analyzeduration": "invalid_analyzeduration"}
    assert _get_schema_default(result["data_schema"].schema, "probesize") == "128KiB"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "scan_all_pmts": "auto",
            "fpsprobesize": 1.5,
            "analyzeduration": "1s",
            "probesize": "1MiB",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "camera_advanced"
    assert result["errors"] == {"fpsprobesize": "invalid_fpsprobesize"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "scan_all_pmts": "auto",
            "fpsprobesize": 0,
            "analyzeduration": "1s",
            "probesize": "soon",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "camera_advanced"
    assert result["errors"] == {"probesize": "invalid_probesize"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "scan_all_pmts": "auto",
            "fpsprobesize": 0,
            "analyzeduration": "1s",
            "probesize": "1MiB",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options["entity_config"] == {
        "camera.front": {
            CONF_FFMPEG_ADVANCED: True,
            CONF_SCAN_ALL_PMTS: "auto",
            CONF_FPSPROBESIZE: 0,
            CONF_ANALYZEDURATION: 1000000,
            CONF_PROBESIZE: 1048576,
        }
    }
