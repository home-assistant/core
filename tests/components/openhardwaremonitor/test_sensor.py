"""The tests for the Open Hardware Monitor platform."""

import asyncio
from datetime import timedelta
import json
import logging
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyopenhwmon import OHMConnectionError, OHMNotFoundError
from pyopenhwmon.parsing import parse_data
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_load_fixture

from homeassistant.components.openhardwaremonitor.const import DOMAIN, INTEGRATION_TITLE
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ENTITY_NAMESPACE, CONF_HOST, CONF_PORT
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.helpers import entity_component, issue_registry as ir
from homeassistant.setup import async_setup_component

CONFIG = {
    "sensor": {
        "platform": "openhardwaremonitor",
        "host": "localhost",
        "port": 8085,
    }
}


async def _async_setup_entry(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    get_data: AsyncMock,
) -> None:
    """Set up a config entry with a mocked get_data."""
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=get_data,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test for successfully setting up the platform."""
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    await _async_setup_entry(hass, mock_config_entry, AsyncMock(return_value=ohm_data))

    entities = hass.states.async_entity_ids("sensor")
    assert len(entities) == 38

    state = hass.states.get("sensor.test_pc_intel_core_i7_7700_temperatures_cpu_core_1")

    assert state is not None
    assert state.state == "31.0"

    state = hass.states.get("sensor.test_pc_intel_core_i7_7700_temperatures_cpu_core_2")

    assert state is not None
    assert state.state == "30.0"

    state = hass.states.get("sensor.test_pc_intel_core_i7_7700_clocks_cpu_core_1")

    assert state is not None
    assert state.state == "800.0"
    assert state.attributes["minimal_value"] == "800.0"
    assert state.attributes["maximum_value"] == "4200.0"
    assert state.attributes["level_0"] == "TEST-PC"
    assert state.attributes["level_1"] == "Intel Core i7-7700"
    assert state.attributes["level_2"] == "Clocks"


async def test_setup_sensor_without_reading(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a sensor with no reading ('-') is created with unknown state."""
    payload = {
        "Text": "root",
        "Children": [
            {
                "Text": "TEST-PC",
                "Children": [
                    {
                        "Text": "No Reading",
                        "Value": "-",
                        "Min": "",
                        "Max": "",
                        "Children": [],
                    }
                ],
            }
        ],
    }

    ohm_data = parse_data(payload)

    await _async_setup_entry(hass, mock_config_entry, AsyncMock(return_value=ohm_data))

    state = hass.states.get("sensor.test_pc_no_reading")

    assert state is not None
    assert state.state == "unknown"
    assert state.attributes["minimal_value"] is None
    assert state.attributes["maximum_value"] is None


async def test_setup_name_with_slash(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that node names containing a slash are handled correctly."""
    payload = {
        "Text": "root",
        "Children": [
            {
                "Text": "PC/Server",
                "Children": [
                    {
                        "Text": "Temperatures",
                        "Children": [
                            {
                                "Text": "CPU Core 1",
                                "Value": "31.0 °C",
                                "Min": "0.0 °C",
                                "Max": "100.0 °C",
                                "Children": [],
                            }
                        ],
                    }
                ],
            }
        ],
    }

    ohm_data = parse_data(payload)

    await _async_setup_entry(hass, mock_config_entry, AsyncMock(return_value=ohm_data))

    state = hass.states.get("sensor.pc_server_temperatures_cpu_core_1")

    assert state is not None
    assert state.state == "31.0"
    assert state.attributes["level_0"] == "PC/Server"
    assert state.attributes["level_1"] == "Temperatures"

    component: entity_component.EntityComponent = hass.data["sensor"]
    entity = next(
        e
        for e in component.entities
        if e.entity_id == "sensor.pc_server_temperatures_cpu_core_1"
    )
    assert entity.name == "PC/Server Temperatures CPU Core 1"


async def test_setup_entry_not_ready(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a transient error during setup leaves the entry not ready."""
    await _async_setup_entry(
        hass,
        mock_config_entry,
        AsyncMock(side_effect=OHMConnectionError("Connection error")),
    )

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.states.async_entity_ids("sensor")


async def test_setup_entry_non_transient_error_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a non-transient error during setup fails the entry."""
    await _async_setup_entry(
        hass,
        mock_config_entry,
        AsyncMock(side_effect=OHMNotFoundError(404, "http://localhost:8085/data.json")),
    )

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason == "Error communicating with localhost:8085"
    assert not hass.states.async_entity_ids("sensor")


async def test_keep_last_good_data_on_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the last good data is kept when a refresh fails."""
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    get_data = AsyncMock(return_value=ohm_data)
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=get_data,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        state = hass.states.get(
            "sensor.test_pc_intel_core_i7_7700_temperatures_cpu_core_1"
        )

        assert state is not None
        assert state.state == "31.0"

        # Make the next refresh fail
        get_data.side_effect = OHMConnectionError("Connection error")

        # Advance past the throttle interval so the refresh actually runs
        freezer.tick(timedelta(seconds=16))

        component: entity_component.EntityComponent = hass.data["sensor"]
        for entity in component.entities:
            await entity.async_update_ha_state(force_refresh=True)
        await hass.async_block_till_done()

        state = hass.states.get(
            "sensor.test_pc_intel_core_i7_7700_temperatures_cpu_core_1"
        )

        assert state is not None
        assert state.state == "31.0"


async def test_non_transient_error_during_update_fails(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a non-transient error during a periodic update fails the update."""
    entity_id = "sensor.test_pc_intel_core_i7_7700_temperatures_cpu_core_1"
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    get_data = AsyncMock(return_value=ohm_data)
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=get_data,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        state = hass.states.get(entity_id)

        assert state is not None
        assert state.state == "31.0"

        # Make the next refresh fail with a non-transient error
        get_data.side_effect = OHMNotFoundError(404, "http://localhost:8085/data.json")

        # Advance past the throttle interval so the refresh actually runs
        freezer.tick(timedelta(seconds=16))

        component: entity_component.EntityComponent = hass.data["sensor"]
        entity = next(e for e in component.entities if e.entity_id == entity_id)

        with caplog.at_level(logging.ERROR):
            await entity.async_update_ha_state(force_refresh=True)

        assert any(
            record.levelno == logging.ERROR
            and f"Update for {entity_id} fails" in record.getMessage()
            for record in caplog.records
        )

        # The entity keeps its last good state
        state = hass.states.get(entity_id)

        assert state is not None
        assert state.state == "31.0"


async def test_sensor_removed_from_data(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a sensor removed from the data is reset to unknown."""
    entity_id = "sensor.test_pc_cpu_core_2"
    initial_payload = {
        "Text": "root",
        "Children": [
            {
                "Text": "TEST-PC",
                "Children": [
                    {
                        "Text": "CPU Core 1",
                        "Value": "31.0 °C",
                        "Min": "0.0 °C",
                        "Max": "100.0 °C",
                        "Children": [],
                    },
                    {
                        "Text": "CPU Core 2",
                        "Value": "30.0 °C",
                        "Min": "0.0 °C",
                        "Max": "100.0 °C",
                        "Children": [],
                    },
                ],
            }
        ],
    }
    reduced_payload = {
        "Text": "root",
        "Children": [
            {
                "Text": "TEST-PC",
                "Children": [
                    {
                        "Text": "CPU Core 1",
                        "Value": "32.0 °C",
                        "Min": "0.0 °C",
                        "Max": "100.0 °C",
                        "Children": [],
                    },
                ],
            }
        ],
    }

    get_data = AsyncMock(
        side_effect=[parse_data(initial_payload), parse_data(reduced_payload)]
    )
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=get_data,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        state = hass.states.get(entity_id)

        assert state is not None
        assert state.state == "30.0"

        # Advance past the throttle interval so the refresh actually runs
        freezer.tick(timedelta(seconds=16))

        component: entity_component.EntityComponent = hass.data["sensor"]
        entity = next(e for e in component.entities if e.entity_id == entity_id)
        await entity.async_update_ha_state(force_refresh=True)
        await hass.async_block_till_done()

        # The removed sensor is reset to unknown
        state = hass.states.get(entity_id)

        assert state is not None
        assert state.state == "unknown"


async def test_trailing_zero_dropped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that trailing zeros are dropped from sensor values."""
    payload = {
        "Text": "root",
        "Children": [
            {
                "Text": "TEST-PC",
                "Children": [
                    {
                        "Text": "Trailing Zero",
                        "Value": "45.50 °C",
                        "Min": "0 °C",
                        "Max": "100 °C",
                        "Children": [],
                    }
                ],
            }
        ],
    }

    ohm_data = parse_data(payload)

    await _async_setup_entry(hass, mock_config_entry, AsyncMock(return_value=ohm_data))

    state = hass.states.get("sensor.test_pc_trailing_zero")

    assert state is not None
    assert state.state == "45.5"


async def test_yaml_deprecated(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that YAML setup imports the config and creates a deprecation issue."""
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

    # A config entry was created from the YAML
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {CONF_HOST: "localhost", CONF_PORT: 8085}
    assert entries[0].title == "localhost"

    # The sensor entities were created from the imported entry
    assert len(hass.states.async_entity_ids("sensor")) == 38

    # The deprecated_yaml issue was created
    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue is not None


async def test_yaml_import_entity_namespace(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that YAML setup with an entity namespace preserves it."""
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        await async_setup_component(
            hass,
            "sensor",
            {
                "sensor": {
                    "platform": "openhardwaremonitor",
                    "host": "localhost",
                    "port": 8085,
                    "entity_namespace": "ns",
                }
            },
        )
        await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data[CONF_ENTITY_NAMESPACE] == "ns"

    entity_id = "sensor.ns_test_pc_intel_core_i7_7700_temperatures_cpu_core_1"
    assert entity_id in hass.states.async_entity_ids("sensor")


async def test_yaml_import_failure(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that a non-retryable YAML import error creates an import issue."""
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(
            side_effect=OHMNotFoundError(404, "http://localhost:8085/data.json")
        ),
    ):
        await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

    # No config entry was created
    assert not hass.config_entries.async_entries(DOMAIN)

    # The import issue was created
    issue = issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_not_an_ohm_server"
    )
    assert issue is not None


async def test_yaml_import_failure_clears_shared_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that a failed YAML import removes the shared deprecation issue."""
    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": INTEGRATION_TITLE,
        },
    )

    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(
            side_effect=OHMNotFoundError(404, "http://localhost:8085/data.json")
        ),
    ):
        await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

    # The import issue was created
    issue = issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_not_an_ohm_server"
    )
    assert issue is not None

    # The shared issue was removed because this YAML cannot be imported
    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue is None


async def test_yaml_import_success_suppressed_when_other_failed(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that a successful import skips the shared issue if another failed."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        "deprecated_yaml_import_issue_not_an_ohm_server",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml_import_issue_not_an_ohm_server",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": INTEGRATION_TITLE,
        },
    )

    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

    # The entry was created
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1

    # The shared issue was not created because another import failed
    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue is None


async def test_yaml_import_retryable(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that a retryable YAML import error still creates the entry."""
    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=AsyncMock(side_effect=OHMConnectionError("Connection error")),
    ):
        await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

    # A config entry was created (setup will retry)
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {CONF_HOST: "localhost", CONF_PORT: 8085}

    # The deprecated_yaml issue was created (not an import issue)
    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue is not None


async def test_yaml_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that YAML setup with an existing entry creates only the deprecation issue."""
    mock_config_entry.add_to_hass(hass)
    await async_setup_component(hass, "sensor", CONFIG)
    await hass.async_block_till_done()

    # No second entry was created
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].entry_id == mock_config_entry.entry_id

    # The deprecated_yaml issue was created (not an import issue)
    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue is not None


async def test_yaml_import_shared_issue_waits_for_all(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that the shared removal repair waits for all YAML imports to finish."""
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    hold_second_import = asyncio.Event()

    async def mock_get_data(self):
        if self._host == "192.168.1.2":
            await hold_second_import.wait()
        return ohm_data

    config = {
        "sensor": [
            {
                "platform": "openhardwaremonitor",
                "host": "192.168.1.1",
                "port": 8085,
            },
            {
                "platform": "openhardwaremonitor",
                "host": "192.168.1.2",
                "port": 8085,
            },
        ]
    }

    with patch(
        "homeassistant.components.openhardwaremonitor.config_flow.OHMClient.get_data",
        new=mock_get_data,
    ):
        await async_setup_component(hass, "sensor", config)

        # Wait for the first (fast) import to create its entry
        for _ in range(100):
            if hass.config_entries.async_entries(DOMAIN):
                break
            await asyncio.sleep(0)

        # The shared repair is not visible while the second import is in flight
        issue = issue_registry.async_get_issue(
            HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
        )
        assert issue is None

        # Release the held import and let both finish
        hold_second_import.set()
        await hass.async_block_till_done()

    # Both imports succeeded, so the shared repair is now visible
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 2
    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert issue is not None
