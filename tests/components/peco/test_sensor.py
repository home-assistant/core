"""Test the PECO Outage Counter sensors."""

from datetime import timedelta
import logging
from unittest.mock import patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
from peco import AlertResults, BadJSONError, HttpError, OutageResults
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.peco.const import DOMAIN, OUTAGE_SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

MOCK_ENTRY_DATA = {"county": "TOTAL"}
COUNTY_ENTRY_DATA = {"county": "BUCKS"}
INVALID_COUNTY_DATA = {"county": "INVALID"}


@pytest.mark.parametrize(
    ("sensor", "expected"),
    [
        ("customers_out", "123"),
        ("percent_customers_out", "15"),
        ("outage_count", "456"),
        ("customers_served", "789"),
    ],
)
async def test_sensor_available(
    hass: HomeAssistant, sensor: str, expected: str
) -> None:
    """Test that the sensors are working."""
    # Totals Test

    config_entry = MockConfigEntry(domain=DOMAIN, data=MOCK_ENTRY_DATA)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "peco.PecoOutageApi.get_outage_totals",
            return_value=OutageResults(
                customers_out=123,
                percent_customers_out=15,
                outage_count=456,
                customers_served=789,
            ),
        ),
        patch(
            "peco.PecoOutageApi.get_map_alerts",
            return_value=AlertResults(
                alert_content="Testing 1234", alert_title="Testing 4321"
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert config_entry.state is ConfigEntryState.LOADED

    sensor_entity = hass.states.get(f"sensor.total_{sensor}")
    assert sensor_entity is not None
    assert sensor_entity.state != "unavailable"
    assert sensor_entity.state == expected

    # County Test

    config_entry = MockConfigEntry(domain=DOMAIN, data=COUNTY_ENTRY_DATA)
    config_entry.add_to_hass(hass)

    with (
        patch(
            "peco.PecoOutageApi.get_outage_count",
            return_value=OutageResults(
                customers_out=123,
                percent_customers_out=15,
                outage_count=456,
                customers_served=789,
            ),
        ),
        patch(
            "peco.PecoOutageApi.get_map_alerts",
            return_value=AlertResults(
                alert_content="Testing 1234", alert_title="Testing 4321"
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 2
    assert config_entry.state is ConfigEntryState.LOADED

    sensor_entity = hass.states.get(f"sensor.bucks_{sensor}")
    assert sensor_entity is not None
    assert sensor_entity.state != "unavailable"
    assert sensor_entity.state == expected


@pytest.mark.parametrize("error", [HttpError, BadJSONError, TimeoutError, ClientError])
async def test_map_alert_error_keeps_outage_sensors(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    error: type[Exception],
) -> None:
    """Test that a failed map alert fetch only makes the map alert unavailable."""
    caplog.set_level(logging.INFO)
    config_entry = MockConfigEntry(domain=DOMAIN, data=COUNTY_ENTRY_DATA)
    config_entry.add_to_hass(hass)
    outages = OutageResults(
        customers_out=123,
        percent_customers_out=15,
        outage_count=456,
        customers_served=789,
    )

    with (
        patch("peco.PecoOutageApi.get_outage_count", return_value=outages),
        patch("peco.PecoOutageApi.get_map_alerts", side_effect=error()),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        # A second failed update must not log the failure again.
        freezer.tick(timedelta(minutes=OUTAGE_SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    for sensor, expected in (
        ("customers_out", "123"),
        ("percent_customers_out", "15"),
        ("outage_count", "456"),
        ("customers_served", "789"),
    ):
        state = hass.states.get(f"sensor.bucks_{sensor}")
        assert state is not None
        assert state.state == expected
    state = hass.states.get("sensor.bucks_map_alert")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert caplog.text.count("The PECO map alert is unavailable") == 1

    with (
        patch("peco.PecoOutageApi.get_outage_count", return_value=outages),
        patch(
            "peco.PecoOutageApi.get_map_alerts",
            return_value=AlertResults(
                alert_content="Testing 1234", alert_title="Testing 4321"
            ),
        ),
    ):
        freezer.tick(timedelta(minutes=OUTAGE_SCAN_INTERVAL))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.bucks_map_alert")
    assert state is not None
    assert state.state == "Testing 4321"
    assert state.attributes["content"] == "Testing 1234"
    assert "The PECO map alert is available again" in caplog.text
