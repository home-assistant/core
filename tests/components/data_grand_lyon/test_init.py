"""Tests for the Data Grand Lyon integration setup."""

from dataclasses import replace
from datetime import timedelta
from types import MappingProxyType
from unittest.mock import AsyncMock

from aiohttp import ClientConnectionError, ClientResponseError
from data_grand_lyon_ha import TclAlertSeverityType, TclAlertType
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.data_grand_lyon.const import (
    CONF_LINE,
    CONF_STOP_ID,
    DOMAIN,
    SUBENTRY_TYPE_STOP,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState, ConfigSubentry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from .conftest import MOCK_TCL_ALERTS


async def test_subentry_added_reloads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_tcl_client: AsyncMock,
) -> None:
    """Test that adding a subentry reloads the entry and creates new entities."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.c3_stop_100_next_departure_1") is not None
    assert hass.states.get("sensor.t1_stop_200_next_departure_1") is None

    initial_call_count = mock_tcl_client.get_tcl_passages.call_count

    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data=MappingProxyType({CONF_LINE: "T1", CONF_STOP_ID: 200}),
            subentry_type=SUBENTRY_TYPE_STOP,
            title="T1 - Stop 200",
            unique_id="T1_200",
        ),
    )
    await hass.async_block_till_done()

    assert mock_tcl_client.get_tcl_passages.call_count > initial_call_count
    assert hass.states.get("sensor.t1_stop_200_next_departure_1") is not None


@pytest.mark.parametrize(
    ("entry_fixture", "client_method"),
    [
        pytest.param("mock_config_entry", "get_tcl_passages", id="passages"),
        pytest.param("mock_line_config_entry", "get_tcl_alerts", id="alerts"),
    ],
)
async def test_setup_triggers_reauth_on_auth_failure(
    hass: HomeAssistant,
    mock_tcl_client: AsyncMock,
    request: pytest.FixtureRequest,
    entry_fixture: str,
    client_method: str,
) -> None:
    """Test that an auth failure during setup triggers a reauth flow."""
    getattr(mock_tcl_client, client_method).side_effect = ClientResponseError(
        None, None, status=401
    )
    config_entry: MockConfigEntry = request.getfixturevalue(entry_fixture)

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(flow["context"].get("source") == SOURCE_REAUTH for flow in flows)


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(ClientResponseError(None, None, status=500), id="http_error"),
        pytest.param(ClientConnectionError("boom"), id="connection_error"),
        pytest.param(TimeoutError, id="timeout"),
    ],
)
async def test_alerts_fetch_failure_retries_setup(
    hass: HomeAssistant,
    mock_line_config_entry: MockConfigEntry,
    mock_tcl_client: AsyncMock,
    side_effect: Exception,
) -> None:
    """Test a failed alerts fetch leaves the entry retrying, not errored."""
    mock_tcl_client.get_tcl_alerts.side_effect = side_effect
    mock_line_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_line_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_line_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    ("alert_changes", "raw_value"),
    [
        pytest.param(
            {"type": TclAlertType.UNKNOWN, "type_raw": "Perturbation majeure inopinée"},
            "Perturbation majeure inopinée",
            id="unknown_type",
        ),
        pytest.param(
            {
                "type_severite": TclAlertSeverityType.UNKNOWN,
                "type_severite_raw": "NEW_SEVERITY",
            },
            "NEW_SEVERITY",
            id="unknown_severity_type",
        ),
    ],
)
async def test_unknown_alert_type_logged_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_line_config_entry: MockConfigEntry,
    mock_tcl_client: AsyncMock,
    alert_changes: dict[str, object],
    raw_value: str,
) -> None:
    """Test an unknown alert type is logged once, not at every refresh."""
    mock_tcl_client.get_tcl_alerts.return_value = [
        replace(MOCK_TCL_ALERTS[0], ligne_com="OTHER", **alert_changes)
    ]
    mock_line_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_line_config_entry.entry_id)
    await hass.async_block_till_done()

    assert caplog.text.count(f"'{raw_value}'") == 1

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_tcl_client.get_tcl_alerts.await_count == 2
    assert caplog.text.count(f"'{raw_value}'") == 1


@pytest.mark.parametrize("side_effect", [ValueError, KeyError])
async def test_alerts_malformed_data_makes_entities_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_line_config_entry: MockConfigEntry,
    mock_tcl_client: AsyncMock,
    side_effect: type[Exception],
) -> None:
    """Test malformed alerts data fails the update instead of crashing it."""
    mock_line_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_line_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_tcl_client.get_tcl_alerts.side_effect = side_effect
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("calendar.line_c3_alerts")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "Unexpected error fetching" not in caplog.text
