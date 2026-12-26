"""Test the Kostal Plenticore Solar Inverter select platform."""

from datetime import timedelta
from unittest.mock import Mock, _Call, call

from pykoplenti import SettingsData
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

pytestmark = [
    pytest.mark.usefixtures("mock_plenticore_client"),
]

ENTITY_ID = "select.scb_battery_usage"
SMART_BATTERY_CONTROL = "Battery:SmartBatteryControl:Enable"
TIME_CONTROL = "Battery:TimeControl:Enable"


async def _setup_select(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_settings: dict[str, list[SettingsData]],
    mock_get_setting_values: dict[str, dict[str, str]],
    smart_battery_control: str,
    time_control: str,
) -> None:
    """Set up the integration with both battery charging settings available."""
    mock_get_settings["devices:local"].extend(
        SettingsData(
            min=None,
            max=None,
            default=None,
            access="readwrite",
            unit=None,
            id=data_id,
            type="string",
        )
        for data_id in (SMART_BATTERY_CONTROL, TIME_CONTROL)
    )
    mock_get_setting_values["devices:local"].update(
        {SMART_BATTERY_CONTROL: smart_battery_control, TIME_CONTROL: time_control}
    )

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=300))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_select_battery_charging_usage_available(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_get_settings: dict[str, list[SettingsData]],
) -> None:
    """Test battery charging usage select is added when settings available."""

    mock_get_settings["devices:local"].extend(
        [
            SettingsData(
                min=None,
                max=None,
                default=None,
                access="readwrite",
                unit=None,
                id="Battery:SmartBatteryControl:Enable",
                type="string",
            ),
            SettingsData(
                min=None,
                max=None,
                default=None,
                access="readwrite",
                unit=None,
                id="Battery:TimeControl:Enable",
                type="string",
            ),
        ]
    )

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_is_registered("select.scb_battery_usage")

    entity = entity_registry.async_get("select.scb_battery_usage")
    assert entity.capabilities.get("options") == [
        "none",
        "smart_battery_control",
        "time_control",
    ]


async def test_select_battery_charging_usage_excess_energy_available(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_get_settings: dict[str, list[SettingsData]],
    mock_get_setting_values: dict[str, dict[str, str]],
) -> None:
    """Test battery charging usage select contains excess AC energy option."""

    mock_get_settings["devices:local"].extend(
        [
            SettingsData(
                min=None,
                max=None,
                default=None,
                access="readwrite",
                unit=None,
                id="Battery:SmartBatteryControl:Enable",
                type="string",
            ),
            SettingsData(
                min=None,
                max=None,
                default=None,
                access="readwrite",
                unit=None,
                id="Battery:TimeControl:Enable",
                type="string",
            ),
        ]
    )

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_is_registered("select.scb_battery_usage")

    entity = entity_registry.async_get("select.scb_battery_usage")
    assert entity.capabilities.get("options") == [
        "none",
        "smart_battery_control",
        "time_control",
    ]


async def test_select_battery_charging_usage_not_available(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test battery charging usage select is not added when settings unavailable."""

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not entity_registry.async_is_registered("select.scb_battery_usage")


@pytest.mark.parametrize(
    ("smart_battery_control", "time_control", "expected_option"),
    [
        ("0", "0", "none"),
        ("1", "0", "smart_battery_control"),
        ("0", "1", "time_control"),
    ],
)
async def test_select_current_option(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_settings: dict[str, list[SettingsData]],
    mock_get_setting_values: dict[str, dict[str, str]],
    smart_battery_control: str,
    time_control: str,
    expected_option: str,
) -> None:
    """Test the current option is mapped from the enabled setting."""
    await _setup_select(
        hass,
        mock_config_entry,
        mock_get_settings,
        mock_get_setting_values,
        smart_battery_control,
        time_control,
    )

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == expected_option


@pytest.mark.parametrize(
    ("option", "expected_calls"),
    [
        (
            "none",
            [
                call("devices:local", {SMART_BATTERY_CONTROL: "0"}),
                call("devices:local", {TIME_CONTROL: "0"}),
            ],
        ),
        (
            "smart_battery_control",
            [
                call("devices:local", {SMART_BATTERY_CONTROL: "0"}),
                call("devices:local", {TIME_CONTROL: "0"}),
                call("devices:local", {SMART_BATTERY_CONTROL: "1"}),
            ],
        ),
        (
            "time_control",
            [
                call("devices:local", {SMART_BATTERY_CONTROL: "0"}),
                call("devices:local", {TIME_CONTROL: "0"}),
                call("devices:local", {TIME_CONTROL: "1"}),
            ],
        ),
    ],
)
async def test_select_option(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_settings: dict[str, list[SettingsData]],
    mock_get_setting_values: dict[str, dict[str, str]],
    mock_plenticore_client: Mock,
    option: str,
    expected_calls: list[_Call],
) -> None:
    """Test selecting an option disables all settings and enables its setting."""
    await _setup_select(
        hass,
        mock_config_entry,
        mock_get_settings,
        mock_get_setting_values,
        "0",
        "0",
    )

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: ENTITY_ID, SelectServiceArgument.OPTION: option},
        blocking=True,
    )

    assert mock_plenticore_client.set_setting_values.call_args_list == expected_calls
