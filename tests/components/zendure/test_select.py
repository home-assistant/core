"""Tests for the Zendure select platform."""

from collections.abc import Generator
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from zendure import (
    PropertyValue,
    UnsupportedPropertyError,
    ValidationError,
    WriteNotConfirmedError,
    WriteRejectedError,
    ZendureConnectionError,
    ZendureError,
)

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.zendure.const import DOMAIN
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import build_snapshot

AC_MODE = "select.solarflow_2400_ac_ac_mode"
OFF_GRID_MODE = "select.solarflow_2400_ac_off_grid_mode"
GRID_FEED_IN = "select.solarflow_2400_ac_grid_feed_in"


@pytest.fixture(autouse=True)
def only_select_platform() -> Generator[None]:
    """Load only the select platform so the snapshot covers one platform."""
    with patch("homeassistant.components.zendure.PLATFORMS", [Platform.SELECT]):
        yield


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the select entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("entity_id", "option", "key", "raw"),
    [
        pytest.param(AC_MODE, "input", "acMode", 1, id="ac_mode"),
        pytest.param(OFF_GRID_MODE, "eco", "gridOffMode", 1, id="off_grid_mode"),
        pytest.param(GRID_FEED_IN, "allow", "gridReverse", 1, id="grid_feed_in"),
    ],
)
async def test_select_option(
    hass: HomeAssistant,
    mock_zendure: MagicMock,
    entity_id: str,
    option: str,
    key: str,
    raw: int,
) -> None:
    """Test selecting an option writes its raw code and updates state."""
    snapshot = build_snapshot()
    mock_zendure.async_set.return_value = replace(
        snapshot, properties={**snapshot.properties, key: raw}
    )

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: entity_id, SelectServiceArgument.OPTION: option},
        blocking=True,
    )

    mock_zendure.async_set.assert_awaited_once_with(key, raw)
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == option


@pytest.mark.usefixtures("init_integration")
async def test_invalid_option(
    hass: HomeAssistant,
    mock_zendure: MagicMock,
) -> None:
    """Test selecting an invalid option raises a validation error without writing."""
    with pytest.raises(ServiceValidationError) as excinfo:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {TargetKey.ENTITY_ID: AC_MODE, SelectServiceArgument.OPTION: "invalid"},
            blocking=True,
        )

    assert excinfo.value.translation_domain == SELECT_DOMAIN
    assert excinfo.value.translation_key == "not_valid_option"
    mock_zendure.async_set.assert_not_called()


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    "reported_value",
    [
        pytest.param(7, id="unknown_code"),
        pytest.param(None, id="missing_value"),
        pytest.param(True, id="bool_value"),
        pytest.param("output", id="wrong_type"),
    ],
)
async def test_unknown_values(
    hass: HomeAssistant,
    mock_read: AsyncMock,
    freezer: FrozenDateTimeFactory,
    reported_value: PropertyValue,
) -> None:
    """Test unrecognized, missing, or invalid reported values show as unknown."""
    snapshot = build_snapshot()
    mock_read.return_value = replace(
        snapshot, properties={**snapshot.properties, "acMode": reported_value}
    )
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(AC_MODE)) is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("mock_zendure")
async def test_missing_key_creates_no_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_read: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a property the device does not report creates no entity."""
    snapshot = build_snapshot()
    properties = dict(snapshot.properties)
    del properties["gridReverse"]
    mock_read.return_value = replace(snapshot, properties=properties)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            "select", DOMAIN, "TESTDEV00000001_gridReverse"
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id("select", DOMAIN, "TESTDEV00000001_acMode")
        == AC_MODE
    )
    assert (
        entity_registry.async_get_entity_id(
            "select", DOMAIN, "TESTDEV00000001_gridOffMode"
        )
        == OFF_GRID_MODE
    )


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("side_effect", "expected", "translation_key"),
    [
        pytest.param(
            ValidationError("invalid option"),
            ServiceValidationError,
            "invalid_value",
            id="validation_error",
        ),
        pytest.param(
            UnsupportedPropertyError("acMode"),
            ServiceValidationError,
            "invalid_value",
            id="unsupported_property",
        ),
        pytest.param(
            WriteRejectedError("rejected", code=500),
            HomeAssistantError,
            "write_rejected",
            id="write_rejected",
        ),
        pytest.param(
            WriteNotConfirmedError("no"),
            HomeAssistantError,
            "write_not_confirmed",
            id="write_not_confirmed",
        ),
        pytest.param(
            ZendureConnectionError("down"),
            HomeAssistantError,
            "communication_error",
            id="communication_error",
        ),
        pytest.param(
            ZendureError("odd"),
            HomeAssistantError,
            "unknown_error",
            id="unknown_error",
        ),
    ],
)
async def test_select_option_errors(
    hass: HomeAssistant,
    mock_zendure: MagicMock,
    side_effect: Exception,
    expected: type[HomeAssistantError],
    translation_key: str,
) -> None:
    """Test a failed write raises a translated error."""
    mock_zendure.async_set.side_effect = side_effect

    with pytest.raises(expected) as excinfo:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {TargetKey.ENTITY_ID: AC_MODE, SelectServiceArgument.OPTION: "input"},
            blocking=True,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == translation_key
