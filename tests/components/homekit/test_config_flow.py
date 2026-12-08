"""Test the HomeKit config flow."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.homekit.const import DOMAIN, FIRST_BRIDGE_NAME
from homeassistant.components.homekit.rules import Rules
from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.const import CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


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
