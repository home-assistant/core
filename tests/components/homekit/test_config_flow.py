"""Test the HomeKit config flow."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.climate import ClimateEntityCapabilityAttribute
from homeassistant.components.homekit.accessories import HomeDriver
from homeassistant.components.homekit.const import (
    CONF_FILTER,
    CONF_UNIQUE_LINKED_SENSORS,
    DATA_MANAGER,
    DEFAULT_PORT,
    DOMAIN,
    FIRST_BRIDGE_NAME,
)
from homeassistant.components.homekit.rules import Rules
from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_IMPORT, ConfigFlowResult
from homeassistant.const import (
    ATTR_FRIENDLY_NAME,
    CONF_ENTITY_ID,
    CONF_NAME,
    CONF_PORT,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entityfilter import CONF_INCLUDE_DOMAINS

from .util import PATH_HOMEKIT, mock_device_triggers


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


@pytest.mark.parametrize(
    "network",
    [
        pytest.param({}, id="default_network"),
        pytest.param(
            {"ip_address": "192.168.1.5", "advertise_ip": ["10.0.0.9"]},
            id="network_of_the_main_bridge",
        ),
    ],
)
async def test_bridge_step_stores_rules(
    hass: HomeAssistant, network: dict[str, Any]
) -> None:
    """Test a bridge from the Apple Home page keeps its rules and network settings."""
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
            data={CONF_NAME: "Tower", "rules": {"domains": []}, **network},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "name": "Tower",
        "port": 21064,
        "mode": "bridge",
        "unique_linked_sensors": True,
        **network,
    }
    assert result["options"] == {"rules": Rules(domains=frozenset()).as_dict()}


async def test_bridge_step_avoids_the_name_of_a_yaml_bridge(
    hass: HomeAssistant,
) -> None:
    """Test a new bridge does not take the default name a YAML bridge still uses.

    One disabled since before the migration has no name stored yet.
    """
    MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        data={},
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    ).add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.homekit.config_flow.async_find_next_available_port",
            return_value=21064,
        ),
        patch("homeassistant.components.homekit.async_setup", return_value=True),
        patch("homeassistant.components.homekit.async_setup_entry", return_value=None),
        patch("random.choices", return_value=["A", "B"]),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "bridge"},
            data={CONF_NAME: "Home Assistant Bridge", "rules": {"domains": []}},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["name"] == "Home Assistant Bridge AB"


DRIVEWAY = "camera.driveway"


@pytest.mark.parametrize(
    (
        "existing_names",
        "friendly_name",
        "flow_data",
        "title",
        "name",
        "unique_linked_sensors",
    ),
    [
        pytest.param([], "Driveway", {}, "Driveway", "Driveway", True, id="new"),
        # mDNS names take no characters of other scripts
        pytest.param(
            [], "車庫", {}, "車庫", "camera driveway", True, id="name_in_another_script"
        ),
        # Also when an entry from before has the name that leaves
        pytest.param(
            [" "],
            "車庫",
            {},
            "車庫",
            "camera driveway",
            True,
            id="name_in_another_script_taken",
        ),
        # It links its sensors as the bridge it came from did
        pytest.param(
            [],
            "Driveway",
            {CONF_UNIQUE_LINKED_SENSORS: False},
            "Driveway",
            "Driveway",
            False,
            id="from_a_bridge",
        ),
    ],
)
async def test_accessory_step(
    hass: HomeAssistant,
    existing_names: list[str],
    friendly_name: str,
    flow_data: dict[str, Any],
    title: str,
    name: str,
    unique_linked_sensors: bool,
) -> None:
    """Test pairing an entity on its own, named after it, on a free port."""
    for port, existing_name in enumerate(existing_names, 21100):
        MockConfigEntry(
            domain=DOMAIN, data={CONF_NAME: existing_name, CONF_PORT: port}
        ).add_to_hass(hass)
    hass.states.async_set(DRIVEWAY, "idle", {ATTR_FRIENDLY_NAME: friendly_name})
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
            data={CONF_ENTITY_ID: DRIVEWAY, **flow_data},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == title
    assert result["data"] == {
        CONF_NAME: name,
        CONF_PORT: 21070,
        "mode": "accessory",
        CONF_UNIQUE_LINKED_SENSORS: unique_linked_sensors,
        "filter": {
            "include_domains": [],
            "include_entities": [DRIVEWAY],
            "exclude_domains": [],
            "exclude_entities": [],
        },
    }


async def test_accessory_step_for_an_entity_gone(hass: HomeAssistant) -> None:
    """Test pairing an entity on its own that is gone aborts."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "accessory"}, data={CONF_ENTITY_ID: DRIVEWAY}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_found"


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
        version=2,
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
        version=2,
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
        version=2,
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
        version=2,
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
        entity_config = hass.data[DATA_MANAGER].entity_config_for(config_entry.entry_id)
        assert entity_config["climate.new"]["type"] == "heater_cooler"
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


async def test_import_next_to_an_entry_without_data(hass: HomeAssistant) -> None:
    """Test importing next to an entry from before, disabled since, with no data.

    Its name and port are the defaults.
    """
    MockConfigEntry(
        domain=DOMAIN,
        source=config_entries.SOURCE_IMPORT,
        data={},
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={CONF_NAME: "Other", CONF_PORT: DEFAULT_PORT},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "port_name_in_use"


async def test_options_flow_offers_devices_the_bridge_adds(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test the options flow offers the buttons and doorbells the page does.

    A device without a trigger HomeKit supports, and a child device, are left
    out, as the bridge skips them.
    """
    device_entry = MockConfigEntry(domain="test")
    device_entry.add_to_hass(hass)
    hass.config.components.add("test")
    doorbell, dial = (
        device_registry.async_get_or_create(
            config_entry_id=device_entry.entry_id,
            identifiers={("test", name)},
            name=name,
        )
        for name in ("doorbell", "dial")
    )
    chime = device_registry.async_get_or_create_child(
        config_entry_id=device_entry.entry_id,
        identifiers={("test", "chime")},
        parent_device_id=doorbell.id,
    )
    mock_device_triggers(
        hass,
        {
            doorbell.id: [{"event_type": "ring"}],
            dial.id: [{}],
            chime.id: [{"event_type": "ring"}],
        },
    )
    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)
    hass.states.async_set("light.kitchen", "on")
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"domains": ["light"], "include_exclude_mode": "exclude"},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"entities": []}
    )

    assert result["step_id"] == "bridged_device_triggers"
    assert result["data_schema"].schema["devices"].options == {doorbell.id: "doorbell"}


async def test_options_flow_keeps_a_chosen_device_without_triggers(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test a button whose triggers are not there now stays chosen.

    Saving another change keeps it, so its button comes back with them.
    """
    device_entry = MockConfigEntry(domain="test")
    device_entry.add_to_hass(hass)
    hass.config.components.add("test")
    dial = device_registry.async_get_or_create(
        config_entry_id=device_entry.entry_id,
        identifiers={("test", "dial")},
        name="dial",
    )
    # The bridge skips a child device, so it is not offered again
    chime = device_registry.async_get_or_create_child(
        config_entry_id=device_entry.entry_id,
        identifiers={("test", "chime")},
        parent_device_id=dial.id,
    )
    mock_device_triggers(hass, {dial.id: [{}]})
    config_entry = _mock_config_entry_with_options_populated()
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "devices": [dial.id, chime.id]}
    )
    hass.states.async_set("light.kitchen", "on")
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"domains": ["light"], "include_exclude_mode": "exclude"},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"entities": []}
    )

    assert result["step_id"] == "bridged_device_triggers"
    assert result["data_schema"].schema["devices"].options == {dial.id: "dial"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"devices": [dial.id]}
    )
    assert config_entry.options["devices"] == [dial.id]
