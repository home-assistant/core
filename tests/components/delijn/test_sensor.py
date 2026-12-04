"""Tests for the De Lijn sensor platform."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pydelijn import (
    DeLijnAuthError,
    DeLijnConnectionError,
    DeLijnError,
    DeLijnNotFoundError,
    DeLijnResponseError,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.delijn.const import (
    CONF_NEXT_DEPARTURE,
    CONF_NUMBER_OF_DEPARTURES,
    CONF_STOP_ID,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_PLATFORM, STATE_UNAVAILABLE
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from .conftest import API_KEY, STOP_NUMBER

ENTITY_ID = "sensor.brugsepoort_begijnhoflaan_gent"

YAML_CONFIG = {
    "sensor": [
        {
            CONF_PLATFORM: DOMAIN,
            CONF_API_KEY: API_KEY,
            CONF_NEXT_DEPARTURE: [
                {CONF_STOP_ID: STOP_NUMBER, CONF_NUMBER_OF_DEPARTURES: 2}
            ],
        }
    ]
}


@pytest.mark.freeze_time("2026-12-02 13:30:00+00:00")
@pytest.mark.usefixtures("mock_client")
async def test_sensor(
    hass: HomeAssistant,
    mock_config_entry_with_stop: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the stop sensor and its device."""
    mock_config_entry_with_stop.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry_with_stop.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_config_entry_with_stop.entry_id
    )

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, STOP_NUMBER), mock_config_entry_with_stop.entry_id
    )
    assert device is not None
    assert device == snapshot(name="device")


@pytest.mark.parametrize(
    "exception",
    [
        DeLijnAuthError,
        DeLijnConnectionError,
        DeLijnNotFoundError,
        DeLijnResponseError,
        DeLijnError,
    ],
)
async def test_sensor_unavailable_on_error(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry_with_stop: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    exception: type[DeLijnError],
) -> None:
    """Test the sensor is unavailable on API errors and recovers."""
    mock_config_entry_with_stop.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry_with_stop.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE

    mock_client.get_passages.side_effect = exception("failure")
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert f"De Lijn error for stop {STOP_NUMBER}: failure" in caplog.text

    mock_client.get_passages.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE


async def test_sensor_unavailable_without_passages(
    hass: HomeAssistant,
    mock_client: MagicMock,
    mock_config_entry_with_stop: MockConfigEntry,
) -> None:
    """Test the sensor is unavailable when the stop has no passages."""
    mock_client.get_passages.return_value = []
    mock_config_entry_with_stop.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry_with_stop.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_client")
async def test_yaml_import(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test the YAML configuration is imported into an entry and entity."""
    assert await async_setup_component(hass, "sensor", YAML_CONFIG)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is not None
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, "deprecated_yaml_delijn"
    )


@pytest.mark.usefixtures("mock_client")
async def test_yaml_import_key_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the deprecation issue is still created for a configured key."""
    mock_config_entry.add_to_hass(hass)

    assert await async_setup_component(hass, "sensor", YAML_CONFIG)
    await hass.async_block_till_done()

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, "deprecated_yaml_delijn"
    )


@pytest.mark.parametrize(
    ("exception", "reason"),
    [
        (DeLijnAuthError, "invalid_auth"),
        (DeLijnConnectionError, "cannot_connect"),
        (DeLijnError, "unknown"),
    ],
)
async def test_yaml_import_aborts(
    hass: HomeAssistant,
    mock_client: MagicMock,
    issue_registry: ir.IssueRegistry,
    exception: type[DeLijnError],
    reason: str,
) -> None:
    """Test a failed import creates an issue for the abort reason."""
    mock_client.get_stop.side_effect = exception("failure")

    assert await async_setup_component(hass, "sensor", YAML_CONFIG)
    await hass.async_block_till_done()

    assert hass.config_entries.async_entries(DOMAIN) == []
    assert issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_{reason}"
    )
    assert (
        issue_registry.async_get_issue(HOMEASSISTANT_DOMAIN, "deprecated_yaml_delijn")
        is None
    )
