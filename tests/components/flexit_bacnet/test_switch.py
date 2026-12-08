"""Tests for the Flexit Nordic (BACnet) switch entities."""

from unittest.mock import AsyncMock

from flexit_bacnet import DecodingError
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.flexit_bacnet.const import DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import STATE_OFF, STATE_ON, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_with_selected_platforms

ENTITY_ID = "switch.device_name_electric_heater"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_switches(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test switch states are correctly collected from library."""

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.SWITCH])

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_switches_implementation(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the switch can be turned on and off."""

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.SWITCH])
    assert hass.states.get(ENTITY_ID) == snapshot(name=f"{ENTITY_ID}-state")

    # Set to off
    mock_flexit_bacnet.electric_heater = False

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mocked_method = mock_flexit_bacnet.disable_electric_heater
    assert len(mocked_method.mock_calls) == 1
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    # Set to on
    mock_flexit_bacnet.electric_heater = True

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mocked_method = mock_flexit_bacnet.enable_electric_heater
    assert len(mocked_method.mock_calls) == 1
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    # Error recovery, when turning off
    mock_flexit_bacnet.disable_electric_heater.side_effect = DecodingError

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    mocked_method = mock_flexit_bacnet.disable_electric_heater
    assert len(mocked_method.mock_calls) == 2

    mock_flexit_bacnet.disable_electric_heater.side_effect = None
    mock_flexit_bacnet.electric_heater = False

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    # Error recovery, when turning on
    mock_flexit_bacnet.enable_electric_heater.side_effect = DecodingError

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    mocked_method = mock_flexit_bacnet.enable_electric_heater
    assert len(mocked_method.mock_calls) == 2

    mock_flexit_bacnet.enable_electric_heater.side_effect = None
    mock_flexit_bacnet.electric_heater = True

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    assert hass.states.get(ENTITY_ID).state == STATE_ON


@pytest.mark.parametrize(
    ("entity_id", "property_name", "enable_method", "disable_method"),
    [
        pytest.param(
            "switch.device_name_dehumidification_by_humidity_setpoint",
            "dehumidification_pid_control",
            "enable_dehumidification_pid_control",
            "disable_dehumidification_pid_control",
            id="dehumidification_setpoint_control",
        ),
        pytest.param(
            "switch.device_name_free_cooling",
            "free_cooling_enabled",
            "enable_free_cooling",
            "disable_free_cooling",
            id="free_cooling",
        ),
    ],
)
async def test_setting_switches(
    hass: HomeAssistant,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    property_name: str,
    enable_method: str,
    disable_method: str,
) -> None:
    """Test the setting switches call the matching library methods."""
    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.SWITCH])

    setattr(mock_flexit_bacnet, property_name, False)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    getattr(mock_flexit_bacnet, disable_method).assert_awaited_once_with()
    assert hass.states.get(entity_id).state == STATE_OFF

    setattr(mock_flexit_bacnet, property_name, True)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    getattr(mock_flexit_bacnet, enable_method).assert_awaited_once_with()
    assert hass.states.get(entity_id).state == STATE_ON


@pytest.mark.parametrize(
    ("property_name", "unique_id"),
    [
        pytest.param(
            "dehumidification_pid_control",
            "0000-0001-dehumidification_setpoint_control",
            id="dehumidification_setpoint_control",
        ),
        pytest.param(
            "free_cooling_enabled",
            "0000-0001-free_cooling",
            id="free_cooling",
        ),
    ],
)
async def test_switch_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_flexit_bacnet: AsyncMock,
    mock_config_entry: MockConfigEntry,
    property_name: str,
    unique_id: str,
) -> None:
    """Test setting switches are not created on units without the object."""
    setattr(mock_flexit_bacnet, property_name, None)

    await setup_with_selected_platforms(hass, mock_config_entry, [Platform.SWITCH])

    assert hass.states.get(ENTITY_ID)
    assert not entity_registry.async_get_entity_id(Platform.SWITCH, DOMAIN, unique_id)
