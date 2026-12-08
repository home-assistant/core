"""Test the HomeKit config flow."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.homekit.const import (
    CONF_FILTER,
    DOMAIN,
    FIRST_BRIDGE_NAME,
)
from homeassistant.components.homekit.rules import Rules
from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_IMPORT, ConfigFlowResult
from homeassistant.const import CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.entityfilter import CONF_INCLUDE_DOMAINS


async def test_user_adds_bridge(hass: HomeAssistant) -> None:
    """Test the user step adds a bridge without a filter, next to an accessory."""
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: FIRST_BRIDGE_NAME, CONF_PORT: 21063},
        options={"mode": "accessory"},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with (
        patch(
            "homeassistant.components.homekit.config_flow.async_find_next_available_port",
            return_value=21064,
        ),
        patch("homeassistant.components.homekit.async_setup", return_value=True),
        patch("homeassistant.components.homekit.async_setup_entry", return_value=None),
        patch("random.choices", return_value=["A", "B"]),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"share": "empty"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"{FIRST_BRIDGE_NAME} AB"
    assert result["data"] == {
        "name": f"{FIRST_BRIDGE_NAME} AB",
        "port": 21064,
        "mode": "bridge",
        "unique_linked_sensors": True,
    }
    assert result["options"] == {"rules": Rules.empty().as_dict()}


async def test_user_aborts_when_set_up(hass: HomeAssistant) -> None:
    """Test the user step adds no second bridge, which the Apple Home page manages."""
    MockConfigEntry(
        domain=DOMAIN, data={CONF_NAME: FIRST_BRIDGE_NAME, CONF_PORT: 21063}
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_set_up"


async def test_bridge_step_stores_rules(hass: HomeAssistant) -> None:
    """Test a bridge from the Apple Home page keeps its rules in its options."""
    with (
        patch(
            "homeassistant.components.homekit.config_flow.async_find_next_available_port",
            return_value=21064,
        ),
        patch("homeassistant.components.homekit.async_setup", return_value=True),
        patch("homeassistant.components.homekit.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "bridge"},
            data={CONF_NAME: "Tower", "rules": {"domains": []}},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "name": "Tower",
        "port": 21064,
        "mode": "bridge",
        "unique_linked_sensors": True,
    }
    assert result["options"] == {"rules": Rules(domains=frozenset()).as_dict()}


@pytest.mark.parametrize(
    ("bridged", "expected"),
    [
        pytest.param(
            {},
            {"entity_config": {"camera.driveway": {"video_codec": "copy"}}},
            id="new",
        ),
        # It keeps the stream it had on its bridge
        pytest.param({"entity_config": {}}, {}, id="bridged_without_options"),
        pytest.param(
            {"entity_config": {"name": "Front", "video_codec": "libx264"}},
            {
                "entity_config": {
                    "camera.driveway": {"name": "Front", "video_codec": "libx264"}
                }
            },
            id="options_from_bridge",
        ),
    ],
)
async def test_accessory_step(
    hass: HomeAssistant, bridged: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Test pairing a camera on its own uses its native stream, unless it was bridged."""
    hass.states.async_set("camera.driveway", "idle", {"friendly_name": "Driveway"})
    with (
        patch(
            "homeassistant.components.homekit.config_flow.async_find_next_available_port",
            return_value=21070,
        ),
        patch("homeassistant.components.homekit.async_setup", return_value=True),
        patch("homeassistant.components.homekit.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "accessory"},
            data={"entity_id": "camera.driveway", **bridged},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Driveway"
    assert result["data"] == {
        "name": "Driveway",
        "port": 21070,
        "mode": "accessory",
        "unique_linked_sensors": True,
        "filter": {
            "include_domains": [],
            "include_entities": ["camera.driveway"],
            "exclude_domains": [],
            "exclude_entities": [],
        },
        **expected,
    }


@pytest.mark.parametrize(
    ("bridged", "expected"),
    [
        pytest.param(
            {},
            {
                "camera.driveway": {
                    "video_codec": "copy",
                    "linked_motion_sensor": "binary_sensor.driveway_motion",
                    "camera_mode": "secure_video",
                }
            },
            id="new_camera",
        ),
        # Standard mode is stored by leaving it out, so it is not detected
        pytest.param(
            {"entity_config": {"name": "Front"}},
            {"camera.driveway": {"name": "Front"}},
            id="options_from_bridge",
        ),
        pytest.param({"entity_config": {}}, {}, id="bridged_without_options"),
    ],
)
async def test_accessory_step_camera_mode(
    hass: HomeAssistant, bridged: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Test a camera with a motion sensor records only if it did not run before."""
    hass.states.async_set("camera.driveway", "idle", {"friendly_name": "Driveway"})
    with (
        patch(
            "homeassistant.components.homekit.config_flow.async_find_next_available_port",
            return_value=21070,
        ),
        patch(
            "homeassistant.components.homekit.config_flow.async_detect_linked_sensors",
            return_value={"linked_motion_sensor": "binary_sensor.driveway_motion"},
        ),
        patch("homeassistant.components.homekit.async_setup", return_value=True),
        patch("homeassistant.components.homekit.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "accessory"},
            data={"entity_id": "camera.driveway", **bridged},
        )
        await hass.async_block_till_done()

    assert result["data"].get("entity_config", {}) == expected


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
        "unique_linked_sensors": False,
        "yaml_name": "othername",
        "yaml_port": 56789,
    }
    assert len(mock_setup.mock_calls) == 1
    assert len(mock_setup_entry.mock_calls) == 2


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


def _get_schema_default(schema, key_name):
    """Iterate schema to find a key."""
    for schema_key in schema:
        if schema_key == key_name:
            return schema_key.default()
    raise KeyError(f"{key_name} not found in schema")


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
