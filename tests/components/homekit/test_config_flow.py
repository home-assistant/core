"""Test the HomeKit config flow."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.homekit.const import (
    CONF_UNIQUE_LINKED_SENSORS,
    DEFAULT_PORT,
    DOMAIN,
    FIRST_BRIDGE_NAME,
)
from homeassistant.components.homekit.rules import Rules
from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_IMPORT
from homeassistant.const import ATTR_FRIENDLY_NAME, CONF_ENTITY_ID, CONF_NAME, CONF_PORT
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
