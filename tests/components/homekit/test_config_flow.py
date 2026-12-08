"""Test the HomeKit config flow."""

from unittest.mock import patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.homekit.const import (
    DEFAULT_PORT,
    DOMAIN,
    FIRST_BRIDGE_NAME,
)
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


async def test_accessory_step(hass: HomeAssistant) -> None:
    """Test pairing an entity on its own, named after it, on a free port."""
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
            data={"entity_id": "camera.driveway"},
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
    }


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
