"""Tests for the Zendure switch platform."""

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

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.zendure.const import DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import build_snapshot

INDICATOR_LIGHT = "switch.solarflow_2400_ac_indicator_light"
TEMPORARY_SETTINGS = "switch.solarflow_2400_ac_temporary_settings"


@pytest.fixture(autouse=True)
def only_switch_platform() -> Generator[None]:
    """Load only the switch platform so the snapshot covers one platform."""
    with patch("homeassistant.components.zendure.PLATFORMS", [Platform.SWITCH]):
        yield


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the switch entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("init_integration")
async def test_temporary_settings_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test temporary settings is disabled by default while indicator light is enabled."""
    indicator_entry = entity_registry.async_get(INDICATOR_LIGHT)
    assert indicator_entry is not None
    assert indicator_entry.disabled_by is None
    assert (state := hass.states.get(INDICATOR_LIGHT)) is not None
    assert state.state == STATE_ON

    temporary_entry = entity_registry.async_get(TEMPORARY_SETTINGS)
    assert temporary_entry is not None
    assert temporary_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(TEMPORARY_SETTINGS) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
@pytest.mark.parametrize(
    ("entity_id", "service", "key", "raw", "expected_state"),
    [
        pytest.param(
            INDICATOR_LIGHT,
            SwitchService.TURN_OFF,
            "lampSwitch",
            0,
            STATE_OFF,
            id="indicator_light_off",
        ),
        pytest.param(
            INDICATOR_LIGHT,
            SwitchService.TURN_ON,
            "lampSwitch",
            1,
            STATE_ON,
            id="indicator_light_on",
        ),
        pytest.param(
            TEMPORARY_SETTINGS,
            SwitchService.TURN_OFF,
            "smartMode",
            0,
            STATE_OFF,
            id="temporary_settings_off",
        ),
        pytest.param(
            TEMPORARY_SETTINGS,
            SwitchService.TURN_ON,
            "smartMode",
            1,
            STATE_ON,
            id="temporary_settings_on",
        ),
    ],
)
async def test_turn_on_off(
    hass: HomeAssistant,
    mock_zendure: MagicMock,
    entity_id: str,
    service: SwitchService,
    key: str,
    raw: int,
    expected_state: str,
) -> None:
    """Test turning a switch on or off writes the raw value and updates state."""
    snapshot = build_snapshot()
    mock_zendure.async_set.return_value = replace(
        snapshot, properties={**snapshot.properties, key: raw}
    )

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_zendure.async_set.assert_awaited_once_with(key, raw)
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == expected_state


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("reported_value", "expected_state"),
    [
        pytest.param(True, STATE_ON, id="bool_true"),
        pytest.param(False, STATE_OFF, id="bool_false"),
        pytest.param(1, STATE_ON, id="int_one"),
        pytest.param(0, STATE_OFF, id="int_zero"),
        pytest.param(None, STATE_UNKNOWN, id="missing_value"),
        pytest.param(2, STATE_UNKNOWN, id="out_of_range_positive"),
        pytest.param(-1, STATE_UNKNOWN, id="out_of_range_negative"),
        pytest.param(1.0, STATE_UNKNOWN, id="float_value"),
        pytest.param("on", STATE_UNKNOWN, id="string_value"),
    ],
)
async def test_reported_states(
    hass: HomeAssistant,
    mock_read: AsyncMock,
    freezer: FrozenDateTimeFactory,
    reported_value: PropertyValue,
    expected_state: str,
) -> None:
    """Test valid binary values and invalid or missing values map to expected states."""
    snapshot = build_snapshot()
    mock_read.return_value = replace(
        snapshot, properties={**snapshot.properties, "lampSwitch": reported_value}
    )
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(INDICATOR_LIGHT)) is not None
    assert state.state == expected_state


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
    del properties["lampSwitch"]
    mock_read.return_value = replace(snapshot, properties=properties)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(
            "switch", DOMAIN, "TESTDEV00000001_lampSwitch"
        )
        is None
    )
    assert (
        entity_registry.async_get_entity_id(
            "switch", DOMAIN, "TESTDEV00000001_smartMode"
        )
        == TEMPORARY_SETTINGS
    )


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("side_effect", "expected", "translation_key"),
    [
        pytest.param(
            ValidationError("invalid value"),
            ServiceValidationError,
            "invalid_value",
            id="validation_error",
        ),
        pytest.param(
            UnsupportedPropertyError("lampSwitch"),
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
async def test_switch_errors(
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
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: INDICATOR_LIGHT},
            blocking=True,
        )

    assert excinfo.value.translation_domain == DOMAIN
    assert excinfo.value.translation_key == translation_key
