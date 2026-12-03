"""Tests for the Bizkaibus integration setup."""

from types import SimpleNamespace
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
    CONF_LEGACY_ENTITY_IDS,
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
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component


def _create_coordinator(
    hass: HomeAssistant, entry: MockConfigEntry
) -> BizkaibusUpdateCoordinator:
    """Create a coordinator for sensor tests."""
    return BizkaibusUpdateCoordinator(hass, Mock(), entry)


async def test_setup_platform_imports_yaml(hass: HomeAssistant) -> None:
    """Test importing the legacy YAML configuration."""
    config: ConfigType = {"stopid": "1234", "route": "A"}

    with (
        patch.object(
            hass.config_entries.flow,
            "async_init",
            return_value={"type": FlowResultType.CREATE_ENTRY},
        ) as mock_async_init,
        patch(
            "homeassistant.components.bizkaibus.sensor.ir.async_create_issue"
        ) as mock_create_issue,
    ):
        await sensor.async_setup_platform(hass, config, Mock())

    mock_async_init.assert_awaited_once_with(
        DOMAIN,
        context={"source": "import"},
        data=config,
    )
    mock_create_issue.assert_called_once_with(
        hass,
        HOMEASSISTANT_DOMAIN,
        "deprecated_yaml_bizkaibus",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=sensor.ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={"domain": DOMAIN, "integration_title": "Bizkaibus"},
    )


async def test_setup_platform_failed_import_creates_issue(hass: HomeAssistant) -> None:
    """Test a failed YAML import creates a repair issue."""
    with (
        patch.object(
            hass.config_entries.flow,
            "async_init",
            return_value={
                "type": FlowResultType.ABORT,
                "reason": "cannot_connect",
            },
        ),
        patch(
            "homeassistant.components.bizkaibus.sensor.ir.async_create_issue"
        ) as mock_create_issue,
    ):
        await sensor.async_setup_platform(hass, {}, Mock())

    assert mock_create_issue.call_args.args == (
        hass,
        DOMAIN,
        "deprecated_yaml_import_issue_cannot_connect",
    )
    assert mock_create_issue.call_args.kwargs["translation_key"] == (
        "deprecated_yaml_import_issue"
    )


@pytest.mark.parametrize(
    "reason",
    [
        pytest.param("already_configured", id="already-configured"),
        pytest.param("import_updated", id="import-updated"),
    ],
)
async def test_setup_platform_successful_abort_creates_deprecation_issue(
    hass: HomeAssistant, reason: str
) -> None:
    """Test successful import aborts create the deprecation repair issue."""
    with (
        patch.object(
            hass.config_entries.flow,
            "async_init",
            return_value={"type": FlowResultType.ABORT, "reason": reason},
        ),
        patch(
            "homeassistant.components.bizkaibus.sensor.ir.async_create_issue"
        ) as mock_create_issue,
    ):
        await sensor.async_setup_platform(hass, {}, Mock())

    mock_create_issue.assert_called_once_with(
        hass,
        HOMEASSISTANT_DOMAIN,
        "deprecated_yaml_bizkaibus",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=sensor.ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={"domain": DOMAIN, "integration_title": "Bizkaibus"},
    )


async def test_sensor_without_config_entry_raises(hass: HomeAssistant) -> None:
    """Test that a sensor requires config entry data."""
    coordinator = Mock(config_entry=None)
    description = sensor.BizkaibusSensorEntityDescription(
        key="nearest_arrival",
        value_fn=lambda arrival: arrival.nearest_arrival,
    )

    with pytest.raises(ValueError, match="Config entry data is empty"):
        sensor.BizkaibusSensor(coordinator, description, "A", "Route A")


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


async def test_sensor_without_config_entry_in_find_index_returns_none() -> None:
    """Test finding a bus without config entry data."""
    entity = object.__new__(sensor.BizkaibusSensor)
    entity.coordinator = Mock(config_entry=None)

    assert entity._find_index_by_bus_id() is None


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
    ("yaml_extra", "expected_entity_id"),
    [
        pytest.param({}, "sensor.next_bus", id="default-name"),
        pytest.param(
            {"name": "Bus to Bilbao"}, "sensor.bus_to_bilbao", id="custom-name"
        ),
    ],
)
async def test_yaml_import_keeps_entity_id(
    hass: HomeAssistant, yaml_extra: dict[str, str], expected_entity_id: str
) -> None:
    """Test upgrading from YAML keeps the entity ID the YAML sensor had."""
    timetable = SimpleNamespace(
        id="1234",
        name="Central Station",
        arrivals={
            "A": SimpleNamespace(
                line=SimpleNamespace(id="A", route="Route A"),
                nearest_arrival=SimpleNamespace(time=3),
                next_arrival=None,
            ),
        },
    )
    yaml_config = {"platform": DOMAIN, "stopid": "1234", "route": "A", **yaml_extra}

    with (
        patch(
            "homeassistant.components.bizkaibus.config_flow.BizkaibusAPI"
        ) as mock_flow_api_class,
        patch("homeassistant.components.bizkaibus.BizkaibusAPI") as mock_api_class,
    ):
        for api_class in (mock_flow_api_class, mock_api_class):
            mock_api = api_class.return_value
            api_class.create = AsyncMock(return_value=mock_api)
            mock_api.test_connection = AsyncMock(return_value=True)
            mock_api.get_lines_on_stop = AsyncMock(
                return_value=[SimpleNamespace(id="A", route="Route A")]
            )
            mock_api.get_timetable = AsyncMock(return_value=timetable)
        assert await async_setup_component(hass, "sensor", {"sensor": [yaml_config]})
        await hass.async_block_till_done()

    assert hass.states.get(expected_entity_id).state == "3"


async def test_setup_entry_keeps_legacy_entity_ids(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test sensors imported from YAML keep their previous entity IDs."""
    timetable = SimpleNamespace(
        name="Central Station",
        arrivals={
            "A": SimpleNamespace(
                line=SimpleNamespace(id="A", route="Route A"),
                nearest_arrival=SimpleNamespace(time=3),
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
            CONF_LEGACY_ENTITY_IDS: {"A": "sensor.bus_to_bilbao"},
        },
        unique_id="1234",
    )
    entry.add_to_hass(hass)

    with patch("homeassistant.components.bizkaibus.BizkaibusAPI") as mock_api_class:
        mock_api = mock_api_class.return_value
        mock_api_class.create = AsyncMock(return_value=mock_api)
        mock_api.get_timetable = AsyncMock(return_value=timetable)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get("sensor.bus_to_bilbao").state == "3"
        assert hass.states.get("sensor.mock_title_b_route_b")

        # The user renaming the entity later must win over the legacy ID
        entity_registry.async_update_entity(
            "sensor.bus_to_bilbao", new_entity_id="sensor.renamed"
        )
        await hass.async_block_till_done()
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("sensor.renamed").state == "3"
    assert hass.states.get("sensor.bus_to_bilbao") is None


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
