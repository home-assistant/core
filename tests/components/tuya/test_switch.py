"""Test Tuya switch platform."""

import json
import re
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
import requests
from syrupy.assertion import SnapshotAssertion
from tuya_sharing import CustomerDevice, Manager
from tuya_sharing.exceptions import ApiRequestException, TuyaSDKException

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.tuya.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from . import (
    TuyaNotificationHelper,
    add_indexed_switches,
    check_selective_state_update,
    initialize_entry,
)


@pytest.fixture(autouse=True)
def platform_autouse():
    """Platform fixture."""
    with patch("homeassistant.components.tuya.PLATFORMS", [Platform.SWITCH]):
        yield


@pytest.mark.usefixtures("no_quirk")
async def test_platform_setup_and_discovery(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_devices: list[CustomerDevice],
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test platform setup and discovery."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_devices)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("no_quirk")
@pytest.mark.parametrize("mock_device_code", ["kg_zqq3cipq"])
@pytest.mark.parametrize("product_id", ["zqq3cipq", "another_product"])
@pytest.mark.parametrize(
    "code", ["switch_1", *(f"switch_{index}" for index in range(7, 23))]
)
@pytest.mark.parametrize(
    ("service", "value"),
    [(SwitchService.TURN_ON, True), (SwitchService.TURN_OFF, False)],
)
async def test_kg_switch_commands(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    entity_registry: er.EntityRegistry,
    product_id: str,
    code: str,
    service: str,
    value: bool,
) -> None:
    """KG switch commands preserve DP codes regardless of the product ID."""
    mock_device.product_id = product_id
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, "tuya", f"tuya.{mock_device.id}{code}"
    )
    assert entity_id is not None

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id}, blocking=True
    )

    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, [{"code": code, "value": value}]
    )


@pytest.mark.usefixtures("no_quirk")
@pytest.mark.parametrize("mock_device_code", ["kg_zqq3cipq"])
@pytest.mark.parametrize("product_id", ["zqq3cipq", "another_product"])
@pytest.mark.parametrize(
    "code", ["switch_1", *(f"switch_{index}" for index in range(7, 23))]
)
async def test_kg_switch_reports(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
    entity_registry: er.EntityRegistry,
    product_id: str,
    code: str,
) -> None:
    """KG reports update only the corresponding switch for any product ID."""
    mock_device.product_id = product_id
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    entity_id = entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, "tuya", f"tuya.{mock_device.id}{code}"
    )
    assert entity_id is not None

    await notification_helper.async_send_device_update(mock_device, {code: True})

    assert {
        state.entity_id
        for state in hass.states.async_all(SWITCH_DOMAIN)
        if state.state == "on"
    } == {entity_id}


@pytest.mark.parametrize(
    "mock_device_code",
    ["cz_PGEkBctAbtzKOZng"],
)
@pytest.mark.parametrize(
    ("updates", "expected_state", "last_reported"),
    [
        # Update without dpcode - state should not change, last_reported stays
        # at available_reported
        ({"countdown_1": 50}, "off", "2024-01-01T00:00:20+00:00"),
        # Update with dpcode - state should change, last_reported advances
        ({"switch": True}, "on", "2024-01-01T00:01:00+00:00"),
        # Update with multiple properties including dpcode - state should change
        (
            {"countdown_1": 50, "switch": True},
            "on",
            "2024-01-01T00:01:00+00:00",
        ),
    ],
)
@pytest.mark.freeze_time("2024-01-01")
async def test_selective_state_update(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
    freezer: FrozenDateTimeFactory,
    updates: dict[str, Any],
    expected_state: str,
    last_reported: str,
) -> None:
    """Test skip_update/last_reported."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    await check_selective_state_update(
        hass,
        mock_device,
        notification_helper,
        freezer,
        entity_id="switch.din_socket",
        dpcode="switch",
        initial_state="off",
        updates=updates,
        expected_state=expected_state,
        last_reported=last_reported,
    )


@pytest.mark.parametrize(
    "mock_device_code",
    ["cz_PGEkBctAbtzKOZng"],
)
@pytest.mark.parametrize(
    ("service", "expected_commands"),
    [
        (
            SwitchService.TURN_ON,
            [{"code": "switch", "value": True}],
        ),
        (
            SwitchService.TURN_OFF,
            [{"code": "switch", "value": False}],
        ),
    ],
)
async def test_action(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    service: str,
    expected_commands: list[dict[str, Any]],
) -> None:
    """Test switch action."""
    entity_id = "switch.din_socket"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: entity_id,
        },
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, expected_commands
    )


@pytest.mark.usefixtures("no_quirk")
@pytest.mark.parametrize("mock_device_code", ["cz_PGEkBctAbtzKOZng"])
@pytest.mark.parametrize(
    ("side_effect", "expected_message"),
    [
        pytest.param(
            ApiRequestException(
                error_code=2008, error_message="command or value not support"
            ),
            "The Tuya cloud does not accept this command or value for this device (error 2008)",
            id="not_accepted",
        ),
        pytest.param(
            ApiRequestException(error_code="-9999999", error_message="sign invalid"),
            "The Tuya cloud rejected the command because the request signature is invalid",
            id="sign_invalid",
        ),
        pytest.param(
            ApiRequestException(
                error_code="-9999999", error_message="API_QPS_LIMIT_OR_DEGRADE"
            ),
            "The Tuya cloud is limiting requests, try again later",
            id="rate_limited",
        ),
        pytest.param(
            ApiRequestException(
                error_code="-9999999", error_message="Remote api run unknown failed"
            ),
            "The Tuya cloud rejected the command (error -9999999)",
            id="rejected_with_reason",
        ),
        pytest.param(
            TuyaSDKException(),
            "The Tuya cloud rejected the command",
            id="rejected",
        ),
        pytest.param(
            requests.exceptions.ConnectionError,
            "Failed to send the command to the Tuya cloud",
            id="connection_error",
        ),
        pytest.param(
            requests.exceptions.Timeout,
            "Failed to send the command to the Tuya cloud",
            id="timeout",
        ),
    ],
)
async def test_action_error(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    side_effect: Exception,
    expected_message: str,
) -> None:
    """Test errors while sending a command are raised as Home Assistant errors."""
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    mock_manager.send_commands.side_effect = side_effect

    with pytest.raises(HomeAssistantError, match=re.escape(expected_message)):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.din_socket"},
            blocking=True,
        )


@pytest.mark.parametrize(
    "mock_device_code",
    ["cz_PGEkBctAbtzKOZng"],
)
@pytest.mark.parametrize(
    ("initial_status", "expected_state"),
    [
        (True, "on"),
        (False, "off"),
        (None, STATE_UNKNOWN),
        ("some string", STATE_UNKNOWN),
    ],
)
async def test_state(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    initial_status: Any,
    expected_state: str,
) -> None:
    """Test switch state."""
    entity_id = "switch.din_socket"
    mock_device.status["switch"] = initial_status
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} does not exist"
    assert state.state == expected_state


@pytest.mark.parametrize("mock_device_code", ["hwsb_ircs2n82vgrozoew"])
async def test_hwsb_switch_with_quirk(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
) -> None:
    """Test HWSB outdoor equipment switch with quirk applied."""
    mock_device.status["switch"] = True
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    entity_id = "switch.inverflow"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "on"

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, [{"code": "switch", "value": False}]
    )


@pytest.fixture
def ggq_indexed_switch(mock_device: CustomerDevice) -> None:
    """Add an indexed switch DP, as the fixture only exposes the single "switch"."""
    add_indexed_switches(mock_device, 1)


@pytest.mark.usefixtures("ggq_indexed_switch")
@pytest.mark.parametrize("mock_device_code", ["ggq_7ytb3h8u"])
async def test_ggq_deprecated_switch_enabled(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    issue_registry: ir.IssueRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test enabled deprecated indexed switches are kept with a repair issue."""
    unique_id = f"tuya.{mock_device.id}switch_1"
    # Set up manually, as linking the entity requires the entry to be added first
    mock_config_entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        unique_id,
        config_entry=mock_config_entry,
        suggested_object_id="giex_watering_timer_switch_1",
    )
    mock_manager.device_map = {mock_device.id: mock_device}
    with patch(
        "homeassistant.components.tuya.coordinator.Manager", return_value=mock_manager
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert entity_registry.async_get("switch.giex_watering_timer_switch_1")
    issue = issue_registry.async_get_issue(DOMAIN, f"deprecated_entity_{unique_id}")
    assert issue
    assert issue.config_entry_id == mock_config_entry.entry_id


@pytest.mark.usefixtures("ggq_indexed_switch")
@pytest.mark.parametrize("mock_device_code", ["ggq_7ytb3h8u"])
async def test_ggq_deprecated_switch_disabled(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    issue_registry: ir.IssueRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test disabled deprecated indexed switches are removed."""
    unique_id = f"tuya.{mock_device.id}switch_1"
    entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        unique_id,
        suggested_object_id="giex_watering_timer_switch_1",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    assert not entity_registry.async_get("switch.giex_watering_timer_switch_1")
    assert not issue_registry.async_get_issue(DOMAIN, f"deprecated_entity_{unique_id}")


@pytest.mark.usefixtures("ggq_indexed_switch")
@pytest.mark.parametrize("mock_device_code", ["ggq_7ytb3h8u"])
async def test_ggq_deprecated_switch_not_created(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    issue_registry: ir.IssueRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test deprecated indexed switches are not created without a registry entry."""
    unique_id = f"tuya.{mock_device.id}switch_1"
    # A repair left over from a removed entity is cleared
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"deprecated_entity_{unique_id}",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_entity_new_valve",
        translation_placeholders={
            "name": "GIEX Watering Timer Switch 1",
            "entity": "switch.giex_watering_timer_switch_1",
        },
    )

    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)

    assert not entity_registry.async_get_entity_id(SWITCH_DOMAIN, DOMAIN, unique_id)
    assert not issue_registry.async_get_issue(DOMAIN, f"deprecated_entity_{unique_id}")


@pytest.mark.parametrize("mock_device_code", ["qccdz_tpxwc9j5cmqnv5cm"])
@pytest.mark.parametrize("product_id", ["tpxwc9j5cmqnv5cm", "another_product"])
@pytest.mark.parametrize(
    ("initial", "before", "service", "command", "state"),
    [
        ("disabled", "off", SwitchService.TURN_ON, "charge", "on"),
        ("charge", "on", SwitchService.TURN_OFF, "disabled", "off"),
    ],
)
async def test_charging_request(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
    product_id: str,
    initial: str,
    before: str,
    service: str,
    command: str,
    state: str,
) -> None:
    """Request charging without operating the cloud recording switch."""
    entity_id = "switch.dian_jie_ce_shi_ban_charging_request"
    mock_device.product_id = product_id
    mock_device.status["charge_discharge"] = initial
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    assert hass.states.is_state("switch.dian_jie_ce_shi_ban_switch", "off")
    assert hass.states.is_state(entity_id, before)
    await hass.services.async_call(
        SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id}, blocking=True
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, [{"code": "charge_discharge", "value": command}]
    )
    assert hass.states.is_state(entity_id, before)
    await notification_helper.async_send_device_update(
        mock_device, {"charge_discharge": command}
    )
    assert hass.states.is_state(entity_id, state)
    assert hass.states.is_state("switch.dian_jie_ce_shi_ban_switch", "off")
    await notification_helper.async_send_device_update(mock_device, {"switch": True})
    assert hass.states.is_state("switch.dian_jie_ce_shi_ban_switch", "on")
    assert hass.states.is_state(entity_id, state)


@pytest.mark.parametrize("mock_device_code", ["qccdz_tpxwc9j5cmqnv5cm"])
async def test_charging_request_during_discharge(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    notification_helper: TuyaNotificationHelper,
) -> None:
    """Charging controls must not override a discharge request."""
    entity_id = "switch.dian_jie_ce_shi_ban_charging_request"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    await notification_helper.async_send_device_update(
        mock_device, {"charge_discharge": "discharge"}
    )
    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
    assert hass.states.is_state("switch.dian_jie_ce_shi_ban_switch", "off")
    for service in (
        SwitchService.TURN_ON,
        SwitchService.TURN_OFF,
        SwitchService.TOGGLE,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id}, blocking=True
        )
    mock_manager.send_commands.assert_not_called()

    await notification_helper.async_send_device_update(
        mock_device, {"charge_discharge": "disabled"}
    )
    assert hass.states.is_state(entity_id, "off")
    await notification_helper.async_mock_offline(mock_device)
    assert hass.states.is_state(entity_id, STATE_UNAVAILABLE)
    await notification_helper.async_mock_online(mock_device)
    assert hass.states.is_state(entity_id, "off")
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TOGGLE,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_manager.send_commands.assert_called_once_with(
        mock_device.id, [{"code": "charge_discharge", "value": "charge"}]
    )


@pytest.mark.parametrize("mock_device_code", ["qccdz_tpxwc9j5cmqnv5cm"])
@pytest.mark.parametrize("missing", ["function", "status_range"])
async def test_charger_incomplete_request(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    missing: str,
) -> None:
    """Charging requests require both a command and a reported state."""
    del getattr(mock_device, missing)["charge_discharge"]
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    assert hass.states.get("switch.dian_jie_ce_shi_ban_charging_request") is None
    assert hass.states.is_state("switch.dian_jie_ce_shi_ban_switch", "off")


@pytest.mark.parametrize("mock_device_code", ["qccdz_tpxwc9j5cmqnv5cm"])
@pytest.mark.parametrize("definition", ["function", "status_range"])
async def test_charger_mismatched_request_type(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    definition: str,
) -> None:
    """A charging request requires enum support in both directions."""
    dp = getattr(mock_device, definition)["charge_discharge"]
    dp.type = "Boolean"
    dp.values = "{}"
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    assert hass.states.get("switch.dian_jie_ce_shi_ban_charging_request") is None
    assert hass.states.is_state("switch.dian_jie_ce_shi_ban_switch", "off")


@pytest.mark.parametrize("mock_device_code", ["qccdz_tpxwc9j5cmqnv5cm"])
@pytest.mark.parametrize("missing", ["charge", "disabled"])
async def test_charger_incomplete_commands(
    hass: HomeAssistant,
    mock_manager: Manager,
    mock_config_entry: MockConfigEntry,
    mock_device: CustomerDevice,
    missing: str,
) -> None:
    """Both charging commands must be supported."""
    command = mock_device.function["charge_discharge"]
    options = json.loads(command.values)
    options["range"].remove(missing)
    command.values = json.dumps(options)
    await initialize_entry(hass, mock_manager, mock_config_entry, mock_device)
    assert hass.states.get("switch.dian_jie_ce_shi_ban_charging_request") is None
    assert hass.states.is_state("switch.dian_jie_ce_shi_ban_switch", "off")
