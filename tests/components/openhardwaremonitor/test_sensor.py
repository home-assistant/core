"""The tests for the Open Hardware Monitor platform."""

from datetime import timedelta
import json
import logging
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyopenhwmon import OHMConnectionError, OHMNotFoundError
from pyopenhwmon.parsing import parse_data
import pytest
from pytest_homeassistant.common import async_load_fixture

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_component
from homeassistant.setup import async_setup_component

CONFIG = {
    "sensor": {
        "platform": "openhardwaremonitor",
        "host": "localhost",
        "port": 8085,
    }
}


async def test_setup(hass: HomeAssistant) -> None:
    """Test for successfully setting up the platform."""
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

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


async def test_setup_sensor_without_reading(hass: HomeAssistant) -> None:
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

    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.test_pc_no_reading")

    assert state is not None
    assert state.state == "unknown"
    assert state.attributes["minimal_value"] is None
    assert state.attributes["maximum_value"] is None


async def test_setup_name_with_slash(hass: HomeAssistant) -> None:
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

    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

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


async def test_setup_platform_not_ready(hass: HomeAssistant) -> None:
    """Test that the platform is not ready when the client errors during setup."""
    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=AsyncMock(side_effect=OHMConnectionError("Connection error")),
    ):
        assert await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

    assert not hass.states.async_entity_ids("sensor")


async def test_setup_non_transient_error_fails(hass: HomeAssistant) -> None:
    """Test that a non-transient error during setup fails the platform."""
    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=AsyncMock(
            side_effect=OHMNotFoundError(404, "http://localhost:8085/data.json")
        ),
    ):
        assert await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

    assert not hass.states.async_entity_ids("sensor")


async def test_keep_last_good_data_on_error(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the last good data is kept when a refresh fails."""
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    get_data = AsyncMock(return_value=ohm_data)
    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=get_data,
    ):
        await async_setup_component(hass, "sensor", CONFIG)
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
) -> None:
    """Test that a non-transient error during a periodic update fails the update."""
    entity_id = "sensor.test_pc_intel_core_i7_7700_temperatures_cpu_core_1"
    fixture = await async_load_fixture(
        hass, "openhardwaremonitor.json", "openhardwaremonitor"
    )
    ohm_data = parse_data(json.loads(fixture))

    get_data = AsyncMock(return_value=ohm_data)
    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=get_data,
    ):
        await async_setup_component(hass, "sensor", CONFIG)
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
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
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
    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=get_data,
    ):
        await async_setup_component(hass, "sensor", CONFIG)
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


async def test_trailing_zero_dropped(hass: HomeAssistant) -> None:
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

    with patch(
        "homeassistant.components.openhardwaremonitor.sensor.OHMClient.get_data",
        new=AsyncMock(return_value=ohm_data),
    ):
        await async_setup_component(hass, "sensor", CONFIG)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.test_pc_trailing_zero")

    assert state is not None
    assert state.state == "45.5"
