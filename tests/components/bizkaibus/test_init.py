"""Tests for the Bizkaibus integration setup."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from bizkaibus import (
    BizkaibusConnectionError,
    BizkaibusLanguages,
    BizkaibusParseError,
    BizkaibusStopNotFoundError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bizkaibus import sensor
from homeassistant.components.bizkaibus.const import (
    CONF_LINE_IDS,
    CONF_LINES,
    CONF_STOP_ID,
    DOMAIN,
)
from homeassistant.components.bizkaibus.coordinator import BizkaibusUpdateCoordinator
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, UnitOfTime
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType


def _create_coordinator(
    hass: HomeAssistant, entry: MockConfigEntry
) -> BizkaibusUpdateCoordinator:
    """Create a coordinator for sensor tests."""
    return BizkaibusUpdateCoordinator(hass, Mock(), entry)


YAML_CONFIG: ConfigType = {"stopid": "1234", "route": "A"}


async def test_setup_platform_imports_yaml(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test importing the legacy YAML configuration."""
    with patch.object(
        hass.config_entries.flow,
        "async_init",
        return_value={"type": FlowResultType.CREATE_ENTRY},
    ) as mock_async_init:
        await sensor.async_setup_platform(hass, YAML_CONFIG, Mock())

    mock_async_init.assert_awaited_once_with(
        DOMAIN,
        context={"source": "import"},
        data=YAML_CONFIG,
    )
    issue = issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, "deprecated_yaml_bizkaibus"
    )
    assert issue is not None
    assert issue.translation_key == "deprecated_yaml"
    assert issue.translation_placeholders == {
        "domain": DOMAIN,
        "integration_title": "Bizkaibus",
    }


@pytest.mark.parametrize(
    "reason",
    [
        "api_parse_error",
        "cannot_connect",
        "invalid_line_id",
        "no_lines",
        "stop_not_found",
    ],
)
async def test_setup_platform_failed_import_creates_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, reason: str
) -> None:
    """Test a failed YAML import creates a repair issue for that sensor."""
    with patch.object(
        hass.config_entries.flow,
        "async_init",
        return_value={"type": FlowResultType.ABORT, "reason": reason},
    ):
        await sensor.async_setup_platform(hass, YAML_CONFIG, Mock())

    issue = issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_1234_A"
    )
    assert issue is not None
    assert issue.translation_key == f"deprecated_yaml_import_issue_{reason}"
    assert issue.translation_placeholders == {"stop_id": "1234", "line_id": "A"}
    assert (
        issue_registry.async_get_issue(
            HOMEASSISTANT_DOMAIN, "deprecated_yaml_bizkaibus"
        )
        is None
    )


CREATED: dict[str, Any] = {"type": FlowResultType.CREATE_ENTRY}
FAILED: dict[str, Any] = {"type": FlowResultType.ABORT, "reason": "cannot_connect"}


@pytest.mark.parametrize(
    ("first_result", "second_result"),
    [
        pytest.param(CREATED, FAILED, id="success-then-failure"),
        pytest.param(FAILED, CREATED, id="failure-then-success"),
    ],
)
async def test_setup_platform_partial_import_keeps_yaml(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    first_result: dict[str, Any],
    second_result: dict[str, Any],
) -> None:
    """Test the YAML removal issue is not shown when any sensor failed to import."""
    with patch.object(
        hass.config_entries.flow,
        "async_init",
        side_effect=[first_result, second_result],
    ):
        await sensor.async_setup_platform(hass, YAML_CONFIG, Mock())
        await sensor.async_setup_platform(
            hass, {"stopid": "1234", "route": "B"}, Mock()
        )

    assert (
        issue_registry.async_get_issue(
            HOMEASSISTANT_DOMAIN, "deprecated_yaml_bizkaibus"
        )
        is None
    )
    assert len(issue_registry.issues) == 1


@pytest.mark.parametrize(
    "reason",
    [
        pytest.param("already_configured", id="already-configured"),
        pytest.param("import_updated", id="import-updated"),
    ],
)
async def test_setup_platform_successful_abort_creates_deprecation_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, reason: str
) -> None:
    """Test successful import aborts create the deprecation repair issue."""
    with patch.object(
        hass.config_entries.flow,
        "async_init",
        return_value={"type": FlowResultType.ABORT, "reason": reason},
    ):
        await sensor.async_setup_platform(hass, YAML_CONFIG, Mock())

    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, "deprecated_yaml_bizkaibus"
    )


async def test_sensor_without_data_is_unavailable(hass: HomeAssistant) -> None:
    """Test a sensor with no coordinator data."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_STOP_ID: "1234"})
    entry.add_to_hass(hass)
    coordinator = _create_coordinator(hass, entry)
    coordinator.data = []
    description = sensor.BizkaibusSensorEntityDescription(
        key="nearest_arrival",
        value_fn=lambda arrival: arrival.nearest_arrival,
    )
    entity = sensor.BizkaibusSensor(coordinator, description, "A", "Route A")

    assert entity.native_value is None
    assert entity.extra_state_attributes == {}


async def test_sensor_ignores_unmatched_data(hass: HomeAssistant) -> None:
    """Test a sensor with no matching line data."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_STOP_ID: "1234"})
    entry.add_to_hass(hass)
    coordinator = _create_coordinator(hass, entry)
    coordinator.data = [
        SimpleNamespace(bus_id="B", nearest_arrival=None, next_arrival=None)
    ]
    description = sensor.BizkaibusSensorEntityDescription(
        key="nearest_arrival",
        value_fn=lambda arrival: arrival.nearest_arrival,
    )
    entity = sensor.BizkaibusSensor(coordinator, description, "A", "Route A")

    assert entity.native_value is None
    assert entity.extra_state_attributes == {}


async def test_setup_entry_creates_sensors(
    hass: HomeAssistant,
) -> None:
    """Test setting up an entry creates one sensor per selected line."""
    timetable = SimpleNamespace(
        name="Central Station",
        arrivals={
            "A": SimpleNamespace(
                line=SimpleNamespace(id="A", route="Route A"),
                nearest_arrival=SimpleNamespace(time=3),
                next_arrival=SimpleNamespace(time=18),
            ),
            "B": SimpleNamespace(
                line=SimpleNamespace(id="B", route="Route B"),
                nearest_arrival=SimpleNamespace(time=10),
                next_arrival=None,
            ),
        },
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_STOP_ID: "1234"},
        options={
            CONF_LINE_IDS: ["A", "B"],
            CONF_LINES: {"A": "Route A", "B": "Route B"},
        },
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    with patch("homeassistant.components.bizkaibus.BizkaibusAPI") as mock_api_class:
        mock_api = mock_api_class.return_value
        mock_api_class.create = AsyncMock(return_value=mock_api)
        mock_api_class.return_value.get_timetable = AsyncMock(return_value=timetable)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get("sensor.mock_title_a_route_a")
    assert state.state == "3"
    assert state.attributes["unit_of_measurement"] == UnitOfTime.MINUTES
    assert hass.states.get("sensor.mock_title_b_route_b").state == "10"
    assert hass.states.get("sensor.mock_title_a_route_a").attributes["attribution"] == (
        "Data provided by Bizkaibus."
    )
    assert (
        hass.states.get("sensor.mock_title_a_route_a").attributes["next_arrival"] == 18
    )


@pytest.mark.parametrize(
    ("exception", "expected_state"),
    [
        pytest.param(
            BizkaibusStopNotFoundError("1234"),
            ConfigEntryState.SETUP_ERROR,
            id="stop-not-found",
        ),
        pytest.param(
            BizkaibusConnectionError(),
            ConfigEntryState.SETUP_RETRY,
            id="connection",
        ),
        pytest.param(
            BizkaibusParseError(),
            ConfigEntryState.SETUP_RETRY,
            id="invalid-response",
        ),
    ],
)
async def test_setup_entry_handles_api_errors(
    hass: HomeAssistant,
    exception: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test API setup errors use the appropriate config entry state."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_STOP_ID: "1234"})
    entry.add_to_hass(hass)

    with patch("homeassistant.components.bizkaibus.BizkaibusAPI") as mock_api_class:
        mock_api_class.create = AsyncMock(side_effect=exception)
        await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is expected_state


async def test_setup_entry_without_lines_creates_no_sensors(
    hass: HomeAssistant,
) -> None:
    """Test setting up an entry without selected lines creates no entities."""
    timetable = SimpleNamespace(name=None, arrivals={})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_STOP_ID: "1234"},
        options={CONF_LINE_IDS: [], CONF_LINES: {}},
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    with patch("homeassistant.components.bizkaibus.BizkaibusAPI") as mock_api_class:
        mock_api = mock_api_class.return_value
        mock_api_class.create = AsyncMock(return_value=mock_api)
        mock_api_class.return_value.get_timetable = AsyncMock(return_value=timetable)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert not [state for state in hass.states.async_all() if state.domain == "sensor"]


async def test_unload_entry(
    hass: HomeAssistant,
) -> None:
    """Test unloading an entry removes its sensors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_STOP_ID: "1234"},
        options={CONF_LINE_IDS: ["A"], CONF_LINES: {"A": "Route A"}},
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    with patch("homeassistant.components.bizkaibus.BizkaibusAPI") as mock_api_class:
        mock_api = mock_api_class.return_value
        mock_api_class.create = AsyncMock(return_value=mock_api)
        mock_api.get_timetable = AsyncMock(
            return_value=SimpleNamespace(
                name=None,
                arrivals={
                    "A": SimpleNamespace(
                        line=SimpleNamespace(id="A", route="Route A"),
                        nearest_arrival=None,
                        next_arrival=None,
                    )
                },
            )
        )
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get("sensor.mock_title_a_route_a") is not None
        assert await hass.config_entries.async_unload(entry.entry_id)
        mock_api_class.create.assert_awaited_once_with(
            BizkaibusLanguages.ES,
            "1234",
            session=async_get_clientsession(hass),
        )
        mock_api.close.assert_not_called()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get("sensor.mock_title_a_route_a").state == STATE_UNAVAILABLE
