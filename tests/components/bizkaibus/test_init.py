"""Tests for the Bizkaibus integration setup."""

from operator import attrgetter
from typing import Any
from unittest.mock import MagicMock

from bizkaibus import (
    BizkaibusConnectionError,
    BizkaibusLanguages,
    BizkaibusParseError,
    BizkaibusStopNotFoundError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bizkaibus.const import CONF_LINE_IDS, DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.setup import async_setup_component

from .conftest import STOP_ID

SENSOR_A = "sensor.1234_central_station_a_route_a"
SENSOR_B = "sensor.1234_central_station_b_route_b"


def _yaml_config(*routes: str) -> dict[str, Any]:
    """Return a legacy YAML configuration with one sensor per route."""
    return {
        SENSOR_DOMAIN: [
            {"platform": DOMAIN, "stopid": STOP_ID, "route": route} for route in routes
        ]
    }


async def test_setup_and_unload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_bizkaibus_api_class: MagicMock,
) -> None:
    """Test setting up and unloading a config entry."""
    assert init_integration.state is ConfigEntryState.LOADED
    mock_bizkaibus_api_class.create.assert_awaited_once_with(
        BizkaibusLanguages.ES,
        STOP_ID,
        session=async_get_clientsession(hass),
    )

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    assert init_integration.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("side_effect", "state"),
    [
        pytest.param(
            BizkaibusStopNotFoundError(STOP_ID),
            ConfigEntryState.SETUP_ERROR,
            id="stop-not-found",
        ),
        pytest.param(
            BizkaibusConnectionError(), ConfigEntryState.SETUP_RETRY, id="connection"
        ),
        pytest.param(BizkaibusParseError(), ConfigEntryState.SETUP_RETRY, id="parse"),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_bizkaibus_api_class: MagicMock,
    side_effect: Exception,
    state: ConfigEntryState,
) -> None:
    """Test API errors during setup set the matching config entry state."""
    mock_bizkaibus_api_class.create.side_effect = side_effect
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is state


@pytest.mark.usefixtures("mock_bizkaibus_api")
async def test_yaml_import(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test YAML sensors on the same stop are imported into one config entry."""
    assert await async_setup_component(hass, SENSOR_DOMAIN, _yaml_config("A", "B"))
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.LOADED
    assert entries[0].options[CONF_LINE_IDS] == ["A", "B"]
    assert hass.states.get(SENSOR_A)
    assert hass.states.get(SENSOR_B)
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert len(issue_registry.issues) == 1


@pytest.mark.parametrize(
    ("target", "side_effect", "route", "reason"),
    [
        pytest.param(
            "create",
            BizkaibusStopNotFoundError(STOP_ID),
            "A",
            "stop_not_found",
            id="stop-not-found",
        ),
        pytest.param(
            "create",
            BizkaibusConnectionError(),
            "A",
            "cannot_connect",
            id="cannot-connect",
        ),
        pytest.param(
            "create",
            BizkaibusParseError(),
            "A",
            "api_parse_error",
            id="parse-error",
        ),
        pytest.param(
            "create.return_value.get_lines_on_stop",
            [[]],
            "A",
            "no_lines",
            id="no-lines",
        ),
    ],
)
async def test_yaml_import_failure(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_bizkaibus_api_class: MagicMock,
    target: str,
    side_effect: Exception | list[Any],
    route: str,
    reason: str,
) -> None:
    """Test a failed YAML import raises an issue for that sensor."""
    attrgetter(target)(mock_bizkaibus_api_class).side_effect = side_effect

    assert await async_setup_component(hass, SENSOR_DOMAIN, _yaml_config(route))
    await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_{STOP_ID}_{route}"
    )
    assert issue
    assert issue.translation_key == f"deprecated_yaml_import_issue_{reason}"
    assert issue.translation_placeholders == {"stop_id": STOP_ID, "line_id": route}
    assert len(issue_registry.issues) == 1


@pytest.mark.parametrize(
    "routes",
    [
        pytest.param(("A", "UNKNOWN"), id="success-then-failure"),
        pytest.param(("UNKNOWN", "A"), id="failure-then-success"),
    ],
)
@pytest.mark.usefixtures("mock_bizkaibus_api")
async def test_yaml_partial_import(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, routes: tuple[str, str]
) -> None:
    """Test the YAML removal issue is not raised when a sensor fails to import."""
    assert await async_setup_component(hass, SENSOR_DOMAIN, _yaml_config(*routes))
    await hass.async_block_till_done()

    assert hass.states.get(SENSOR_A)
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_{STOP_ID}_UNKNOWN"
    )
    assert issue
    assert issue.translation_key == "deprecated_yaml_import_issue_invalid_line_id"
    assert not issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
    assert len(issue_registry.issues) == 1
