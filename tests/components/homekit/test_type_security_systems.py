"""Test different accessory types: Security Systems."""

from collections.abc import Callable
from unittest.mock import patch

from pyhap.loader import get_loader
import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components.alarm_control_panel import (
    DOMAIN as ALARM_CONTROL_PANEL_DOMAIN,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelServiceArgument,
    AlarmControlPanelState,
)
from homeassistant.components.homekit.accessories import HomeBridge, HomeDriver
from homeassistant.components.homekit.const import ATTR_VALUE, PROP_VALID_VALUES
from homeassistant.components.homekit.type_security_systems import SecuritySystem
from homeassistant.const import (
    ATTR_CODE,
    ATTR_ENTITY_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, HomeAssistant, State

PANEL_ENTITY_ID = "alarm_control_panel.test"
HOME_AND_AWAY = (
    AlarmControlPanelEntityFeature.ARM_HOME | AlarmControlPanelEntityFeature.ARM_AWAY
)


async def test_switch_set_state(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory and HA are updated accordingly."""
    code = "1234"
    config = {ATTR_CODE: code}
    entity_id = "alarm_control_panel.test"

    hass.states.async_set(entity_id, None)
    await hass.async_block_till_done()
    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", entity_id, 2, config)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 11  # AlarmSystem

    assert acc.char_current_state.value == 3
    assert acc.char_target_state.value == 3

    hass.states.async_set(entity_id, AlarmControlPanelState.ARMED_AWAY)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 1
    assert acc.char_current_state.value == 1

    hass.states.async_set(entity_id, AlarmControlPanelState.ARMED_HOME)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 0
    assert acc.char_current_state.value == 0

    hass.states.async_set(entity_id, AlarmControlPanelState.ARMED_NIGHT)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 2
    assert acc.char_current_state.value == 2

    hass.states.async_set(entity_id, AlarmControlPanelState.DISARMED)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 3
    assert acc.char_current_state.value == 3

    hass.states.async_set(entity_id, AlarmControlPanelState.TRIGGERED)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 3
    assert acc.char_current_state.value == 4

    hass.states.async_set(entity_id, STATE_UNKNOWN)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 3
    assert acc.char_current_state.value == 4

    # Set from HomeKit
    call_arm_home = async_mock_service(
        hass, ALARM_CONTROL_PANEL_DOMAIN, "alarm_arm_home"
    )
    call_arm_away = async_mock_service(
        hass, ALARM_CONTROL_PANEL_DOMAIN, "alarm_arm_away"
    )
    call_arm_night = async_mock_service(
        hass, ALARM_CONTROL_PANEL_DOMAIN, "alarm_arm_night"
    )
    call_disarm = async_mock_service(hass, ALARM_CONTROL_PANEL_DOMAIN, "alarm_disarm")

    acc.char_target_state.client_update_value(0)
    await hass.async_block_till_done()
    assert call_arm_home
    assert call_arm_home[0].data[ATTR_ENTITY_ID] == entity_id
    assert call_arm_home[0].data[AlarmControlPanelServiceArgument.CODE] == code
    assert acc.char_target_state.value == 0
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_target_state.client_update_value(1)
    await hass.async_block_till_done()
    assert call_arm_away
    assert call_arm_away[0].data[ATTR_ENTITY_ID] == entity_id
    assert call_arm_away[0].data[AlarmControlPanelServiceArgument.CODE] == code
    assert acc.char_target_state.value == 1
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_target_state.client_update_value(2)
    await hass.async_block_till_done()
    assert call_arm_night
    assert call_arm_night[0].data[ATTR_ENTITY_ID] == entity_id
    assert call_arm_night[0].data[AlarmControlPanelServiceArgument.CODE] == code
    assert acc.char_target_state.value == 2
    assert len(events) == 3
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_target_state.client_update_value(3)
    await hass.async_block_till_done()
    assert call_disarm
    assert call_disarm[0].data[ATTR_ENTITY_ID] == entity_id
    assert call_disarm[0].data[AlarmControlPanelServiceArgument.CODE] == code
    assert acc.char_target_state.value == 3
    assert len(events) == 4
    assert events[-1].data[ATTR_VALUE] is None


@pytest.mark.parametrize("config", [{}, {ATTR_CODE: None}])
async def test_no_alarm_code(
    hass: HomeAssistant, hk_driver, config, events: list[Event]
) -> None:
    """Test accessory if security_system doesn't require an alarm_code."""
    entity_id = "alarm_control_panel.test"

    hass.states.async_set(entity_id, None)
    await hass.async_block_till_done()
    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", entity_id, 2, config)

    # Set from HomeKit
    call_arm_home = async_mock_service(
        hass, ALARM_CONTROL_PANEL_DOMAIN, "alarm_arm_home"
    )

    acc.char_target_state.client_update_value(0)
    await hass.async_block_till_done()
    assert call_arm_home
    assert call_arm_home[0].data[ATTR_ENTITY_ID] == entity_id
    assert AlarmControlPanelServiceArgument.CODE not in call_arm_home[0].data
    assert acc.char_target_state.value == 0
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None


async def test_arming(hass: HomeAssistant, hk_driver) -> None:
    """Test to make sure arming sets the right state."""
    entity_id = "alarm_control_panel.test"

    hass.states.async_set(entity_id, None)

    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", entity_id, 2, {})
    acc.run()
    await hass.async_block_till_done()

    hass.states.async_set(entity_id, AlarmControlPanelState.ARMED_AWAY)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 1
    assert acc.char_current_state.value == 1

    hass.states.async_set(entity_id, AlarmControlPanelState.ARMED_HOME)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 0
    assert acc.char_current_state.value == 0

    hass.states.async_set(entity_id, AlarmControlPanelState.ARMED_VACATION)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 1
    assert acc.char_current_state.value == 1

    hass.states.async_set(entity_id, AlarmControlPanelState.ARMED_NIGHT)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 2
    assert acc.char_current_state.value == 2

    hass.states.async_set(entity_id, AlarmControlPanelState.ARMING)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 1
    assert acc.char_current_state.value == 3

    hass.states.async_set(entity_id, AlarmControlPanelState.DISARMED)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 3
    assert acc.char_current_state.value == 3

    hass.states.async_set(entity_id, AlarmControlPanelState.ARMED_AWAY)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 1
    assert acc.char_current_state.value == 1

    hass.states.async_set(entity_id, AlarmControlPanelState.TRIGGERED)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == 1
    assert acc.char_current_state.value == 4


@pytest.mark.parametrize(
    ("features", "target", "service", "armed_state"),
    [
        pytest.param(
            AlarmControlPanelEntityFeature.ARM_HOME,
            0,
            "alarm_arm_home",
            AlarmControlPanelState.ARMED_HOME,
            id="home",
        ),
        pytest.param(
            AlarmControlPanelEntityFeature.ARM_NIGHT,
            2,
            "alarm_arm_night",
            AlarmControlPanelState.ARMED_NIGHT,
            id="night",
        ),
        pytest.param(
            AlarmControlPanelEntityFeature.ARM_HOME
            | AlarmControlPanelEntityFeature.ARM_NIGHT,
            2,
            "alarm_arm_night",
            AlarmControlPanelState.ARMED_NIGHT,
            id="home_night",
        ),
    ],
)
async def test_arming_without_away_keeps_target(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    hk_driver: HomeDriver,
    features: AlarmControlPanelEntityFeature,
    target: int,
    service: str,
    armed_state: AlarmControlPanelState,
) -> None:
    """Test arming a panel without away keeps the target requested from HomeKit."""
    entity_id = "alarm_control_panel.test"

    hass.states.async_set(
        entity_id,
        AlarmControlPanelState.DISARMED,
        attributes={"supported_features": features},
    )
    await hass.async_block_till_done()
    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()
    async_mock_service(hass, ALARM_CONTROL_PANEL_DOMAIN, service)

    # Two arm cycles: a valid push must not re-arm a per-cycle warning.
    for _ in range(2):
        acc.char_target_state.client_update_value(target)
        await hass.async_block_till_done()

        # Call the update path directly: the state-change dispatcher swallows
        # callback exceptions, so a raising set_value would go unnoticed there.
        acc.async_update_state(State(entity_id, AlarmControlPanelState.ARMING))
        assert acc.char_target_state.value == target
        assert acc.char_current_state.value == 3

        acc.async_update_state(State(entity_id, armed_state))
        assert acc.char_target_state.value == target
        assert acc.char_current_state.value == target

        acc.async_update_state(State(entity_id, AlarmControlPanelState.DISARMED))

    assert "Skipping unsupported" not in caplog.text
    assert "invalid value" not in caplog.text


async def test_supported_states(hass: HomeAssistant, hk_driver) -> None:
    """Test different supported states."""
    code = "1234"
    config = {ATTR_CODE: code}
    entity_id = "alarm_control_panel.test"

    loader = get_loader()
    default_current_states = loader.get_char(
        "SecuritySystemCurrentState"
    ).properties.get("ValidValues")
    default_target_services = loader.get_char(
        "SecuritySystemTargetState"
    ).properties.get("ValidValues")

    # Set up a number of test configuration
    test_configs = [
        {
            "features": AlarmControlPanelEntityFeature.ARM_HOME,
            "current_values": [
                default_current_states["Disarmed"],
                default_current_states["AlarmTriggered"],
                default_current_states["StayArm"],
            ],
            "target_values": [
                default_target_services["Disarm"],
                default_target_services["StayArm"],
            ],
        },
        {
            "features": AlarmControlPanelEntityFeature.ARM_AWAY,
            "current_values": [
                default_current_states["Disarmed"],
                default_current_states["AlarmTriggered"],
                default_current_states["AwayArm"],
            ],
            "target_values": [
                default_target_services["Disarm"],
                default_target_services["AwayArm"],
            ],
        },
        {
            "features": AlarmControlPanelEntityFeature.ARM_VACATION,
            "current_values": [
                default_current_states["Disarmed"],
                default_current_states["AlarmTriggered"],
                default_current_states["AwayArm"],
            ],
            "target_values": [
                default_target_services["Disarm"],
                default_target_services["AwayArm"],
            ],
        },
        {
            "features": AlarmControlPanelEntityFeature.ARM_HOME
            | AlarmControlPanelEntityFeature.ARM_AWAY,
            "current_values": [
                default_current_states["Disarmed"],
                default_current_states["AlarmTriggered"],
                default_current_states["StayArm"],
                default_current_states["AwayArm"],
            ],
            "target_values": [
                default_target_services["Disarm"],
                default_target_services["StayArm"],
                default_target_services["AwayArm"],
            ],
        },
        {
            "features": AlarmControlPanelEntityFeature.ARM_HOME
            | AlarmControlPanelEntityFeature.ARM_AWAY
            | AlarmControlPanelEntityFeature.ARM_NIGHT,
            "current_values": [
                default_current_states["Disarmed"],
                default_current_states["AlarmTriggered"],
                default_current_states["StayArm"],
                default_current_states["AwayArm"],
                default_current_states["NightArm"],
            ],
            "target_values": [
                default_target_services["Disarm"],
                default_target_services["StayArm"],
                default_target_services["AwayArm"],
                default_target_services["NightArm"],
            ],
        },
        {
            "features": AlarmControlPanelEntityFeature.ARM_HOME
            | AlarmControlPanelEntityFeature.ARM_AWAY
            | AlarmControlPanelEntityFeature.ARM_NIGHT
            | AlarmControlPanelEntityFeature.TRIGGER,
            "current_values": [
                default_current_states["Disarmed"],
                default_current_states["AlarmTriggered"],
                default_current_states["StayArm"],
                default_current_states["AwayArm"],
                default_current_states["NightArm"],
            ],
            "target_values": [
                default_target_services["Disarm"],
                default_target_services["StayArm"],
                default_target_services["AwayArm"],
                default_target_services["NightArm"],
            ],
        },
    ]

    aid = 1

    for test_config in test_configs:
        attrs = {"supported_features": test_config.get("features")}

        hass.states.async_set(entity_id, None, attributes=attrs)
        await hass.async_block_till_done()

        aid += 1
        acc = SecuritySystem(hass, hk_driver, "SecuritySystem", entity_id, aid, config)
        acc.run()
        await hass.async_block_till_done()

        valid_current_values = acc.char_current_state.properties.get("ValidValues")
        valid_target_values = acc.char_target_state.properties.get("ValidValues")

        assert sorted(valid_current_values.values()) == sorted(
            test_config["current_values"]
        )
        assert sorted(valid_target_values.values()) == sorted(
            test_config["target_values"]
        )


async def test_supported_states_without_arm_home_log_no_error(
    hass: HomeAssistant, hk_driver, caplog: pytest.LogCaptureFixture
) -> None:
    """Test restricting the valid values does not log the HAP default as invalid."""
    entity_id = "alarm_control_panel.test"

    hass.states.async_set(
        entity_id,
        AlarmControlPanelState.DISARMED,
        {"supported_features": AlarmControlPanelEntityFeature.ARM_AWAY},
    )
    await hass.async_block_till_done()

    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", entity_id, 2, {})
    acc.run()
    await hass.async_block_till_done()

    assert acc.char_current_state.value == 3
    assert acc.char_target_state.value == 3
    assert "is an invalid value" not in caplog.text


@pytest.mark.parametrize(
    ("state"),
    [
        (None),
        ("None"),
        (STATE_UNKNOWN),
        (STATE_UNAVAILABLE),
    ],
)
async def test_handle_non_alarm_states(
    hass: HomeAssistant, hk_driver, events: list[Event], state: str
) -> None:
    """Test we can handle states that should not raise."""
    code = "1234"
    config = {ATTR_CODE: code}
    entity_id = "alarm_control_panel.test"

    hass.states.async_set(entity_id, state)
    await hass.async_block_till_done()
    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", entity_id, 2, config)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 11  # AlarmSystem

    assert acc.char_current_state.value == 3
    assert acc.char_target_state.value == 3


@pytest.mark.parametrize(
    ("build_features", "value_is_valid", "expected_current", "expected_target"),
    [
        pytest.param(
            AlarmControlPanelEntityFeature.ARM_AWAY, False, 3, 3, id="outside_valid"
        ),
        pytest.param(
            AlarmControlPanelEntityFeature.ARM_HOME, True, 0, 0, id="inside_valid"
        ),
    ],
)
async def test_set_if_valid_guards_valid_values(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    hk_driver: HomeDriver,
    build_features: AlarmControlPanelEntityFeature,
    value_is_valid: bool,
    expected_current: int,
    expected_target: int,
) -> None:
    """Test armed_home is pushed only when it is in the valid values.

    armed_home maps to StayArm (0) for both the current and target
    characteristics, so a build without ARM_HOME must skip both.
    """
    entity_id = "alarm_control_panel.test"

    hass.states.async_set(
        entity_id,
        AlarmControlPanelState.DISARMED,
        attributes={"supported_features": build_features},
    )
    await hass.async_block_till_done()
    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert (0 in acc.char_current_state.properties["ValidValues"].values()) is (
        value_is_valid
    )

    # Call the update path directly: the state-change dispatcher swallows
    # callback exceptions, so a regressed set_value would raise unnoticed there.
    # The live state reports a mode its features don't declare, as read-only
    # panels do.
    acc.async_update_state(
        State(
            entity_id,
            AlarmControlPanelState.ARMED_HOME,
            attributes={"supported_features": build_features},
        )
    )
    await hass.async_block_till_done()

    assert acc.char_current_state.value == expected_current
    assert acc.char_target_state.value == expected_target
    assert ("Skipping unsupported" in caplog.text) is not value_is_valid


async def test_skip_warning_logged_once_per_value(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    hk_driver: HomeDriver,
) -> None:
    """Test each unsupported value is warned about once, across arm cycles."""
    entity_id = "alarm_control_panel.test"

    hass.states.async_set(
        entity_id,
        AlarmControlPanelState.DISARMED,
        attributes={"supported_features": AlarmControlPanelEntityFeature.ARM_AWAY},
    )
    await hass.async_block_till_done()
    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    # Alternate two unsupported states with valid pushes in between, as a
    # read-only panel (e.g. SIA) does on every arm cycle.
    for _ in range(2):
        for state in (
            AlarmControlPanelState.ARMED_HOME,
            AlarmControlPanelState.DISARMED,
            AlarmControlPanelState.ARMED_NIGHT,
            AlarmControlPanelState.DISARMED,
        ):
            acc.async_update_state(State(entity_id, state))

    for char in ("SecuritySystemCurrentState", "SecuritySystemTargetState"):
        for value in (0, 2):
            assert caplog.text.count(f"Skipping unsupported {char} value {value}") == 1


async def _async_setup_panel(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    features: AlarmControlPanelEntityFeature,
) -> SecuritySystem:
    """Set up a panel accessory whose config hash is already advertised."""
    hass.states.async_set(
        PANEL_ENTITY_ID,
        AlarmControlPanelState.DISARMED,
        {"supported_features": features},
    )
    await hass.async_block_till_done()
    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", PANEL_ENTITY_ID, 1, {})
    hk_driver.add_accessory(acc)
    hk_driver.state.set_accessories_hash(hk_driver.accessories_hash)
    acc.run()
    await hass.async_block_till_done()
    return acc


@pytest.mark.parametrize(
    "before_change",
    [
        pytest.param(lambda hass: None, id="while_available"),
        # A config entry reload writes the registry's old features as unavailable
        pytest.param(
            lambda hass: hass.states.async_set(
                PANEL_ENTITY_ID,
                STATE_UNAVAILABLE,
                {"supported_features": AlarmControlPanelEntityFeature.ARM_AWAY},
            ),
            id="across_unavailable",
        ),
        # A YAML reload of an entity without a unique ID removes its state
        pytest.param(
            lambda hass: hass.states.async_remove(PANEL_ENTITY_ID),
            id="across_removal",
        ),
    ],
)
async def test_feature_change_updates_valid_values_in_place(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    before_change: Callable[[HomeAssistant], object],
) -> None:
    """Test a new arm mode is advertised without rebuilding the accessory."""
    acc = await _async_setup_panel(
        hass, hk_driver, AlarmControlPanelEntityFeature.ARM_AWAY
    )

    with (
        patch.object(acc, "async_reload") as mock_reload,
        patch.object(hk_driver, "async_update_advertisement") as mock_advertise,
    ):
        before_change(hass)
        hass.states.async_set(
            PANEL_ENTITY_ID,
            AlarmControlPanelState.ARMED_HOME,
            {"supported_features": HOME_AND_AWAY},
        )
        await hass.async_block_till_done()

    mock_reload.assert_not_called()
    mock_advertise.assert_called_once()
    assert acc.char_current_state.value == 0
    assert acc.char_target_state.value == 0


@pytest.mark.parametrize(
    "before_change",
    [
        pytest.param(lambda hass: None, id="while_available"),
        # A config entry reload writes the registry's old features as unavailable
        pytest.param(
            lambda hass: hass.states.async_set(
                PANEL_ENTITY_ID,
                STATE_UNAVAILABLE,
                {"supported_features": AlarmControlPanelEntityFeature.ARM_AWAY},
            ),
            id="across_unavailable",
        ),
    ],
)
async def test_feature_change_while_unknown_updates_valid_values(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    before_change: Callable[[HomeAssistant], object],
) -> None:
    """Test a new arm mode is advertised before a known state arrives."""
    acc = await _async_setup_panel(
        hass, hk_driver, AlarmControlPanelEntityFeature.ARM_AWAY
    )

    with patch.object(hk_driver, "async_update_advertisement") as mock_advertise:
        before_change(hass)
        hass.states.async_set(
            PANEL_ENTITY_ID, STATE_UNKNOWN, {"supported_features": HOME_AND_AWAY}
        )
        await hass.async_block_till_done()

    mock_advertise.assert_called_once()
    assert 0 in acc.char_current_state.properties[PROP_VALID_VALUES].values()
    assert 0 in acc.char_target_state.properties[PROP_VALID_VALUES].values()


@pytest.mark.parametrize(
    ("state", "expected_value"),
    [
        pytest.param(AlarmControlPanelState.ARMED_HOME, 0, id="known"),
        # Unknown states aren't mapped, so the disarmed value stays
        pytest.param(STATE_UNKNOWN, 3, id="unknown"),
    ],
)
async def test_missing_features_restore_default_valid_values(
    hass: HomeAssistant, hk_driver: HomeDriver, state: str, expected_value: int
) -> None:
    """Test a state without supported features advertises the default arm modes."""
    acc = await _async_setup_panel(
        hass, hk_driver, AlarmControlPanelEntityFeature.ARM_AWAY
    )

    with patch.object(hk_driver, "async_update_advertisement") as mock_advertise:
        hass.states.async_set(PANEL_ENTITY_ID, state)
        await hass.async_block_till_done()

    mock_advertise.assert_called_once()
    for char in (acc.char_current_state, acc.char_target_state):
        assert 0 in char.properties[PROP_VALID_VALUES].values()
        assert char.value == expected_value


async def test_feature_change_in_bridge_bumps_config_version(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a bridged panel's new arm mode reaches the bridge's accessory response."""
    hass.states.async_set(
        PANEL_ENTITY_ID,
        AlarmControlPanelState.DISARMED,
        {"supported_features": AlarmControlPanelEntityFeature.ARM_AWAY},
    )
    await hass.async_block_till_done()
    acc = SecuritySystem(hass, hk_driver, "SecuritySystem", PANEL_ENTITY_ID, 2, {})
    bridge = HomeBridge(hass, hk_driver, "Test Bridge")
    bridge.add_accessory(acc)
    hk_driver.add_accessory(bridge)
    hk_driver.state.set_accessories_hash(hk_driver.accessories_hash)
    config_version = hk_driver.state.config_version
    acc.run()
    await hass.async_block_till_done()

    with patch.object(hk_driver, "async_update_advertisement"):
        hass.states.async_set(
            PANEL_ENTITY_ID,
            AlarmControlPanelState.ARMED_HOME,
            {"supported_features": HOME_AND_AWAY},
        )
        await hass.async_block_till_done()

    assert hk_driver.state.config_version == config_version + 1
    hap_acc = next(
        hap_acc
        for hap_acc in hk_driver.get_accessories()["accessories"]
        if hap_acc["aid"] == acc.aid
    )
    assert [
        (char["value"], sorted(char["valid-values"]))
        for service in hap_acc["services"]
        for char in service["characteristics"]
        if "valid-values" in char
    ] == [(0, [0, 1, 3, 4]), (0, [0, 1, 3])]


async def test_feature_change_without_new_valid_values_changes_nothing(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test features HomeKit can't represent leave the accessory untouched."""
    acc = await _async_setup_panel(
        hass, hk_driver, AlarmControlPanelEntityFeature.ARM_AWAY
    )

    with (
        patch.object(acc, "async_reload") as mock_reload,
        patch.object(hk_driver, "async_update_accessories_hash") as mock_update_hash,
    ):
        # Vacation shares away's HomeKit value; trigger has no target value.
        hass.states.async_set(
            PANEL_ENTITY_ID,
            AlarmControlPanelState.ARMED_AWAY,
            {
                "supported_features": AlarmControlPanelEntityFeature.ARM_AWAY
                | AlarmControlPanelEntityFeature.ARM_VACATION
                | AlarmControlPanelEntityFeature.TRIGGER
            },
        )
        await hass.async_block_till_done()

    mock_reload.assert_not_called()
    mock_update_hash.assert_not_called()
    assert acc.char_current_state.value == 1


async def test_feature_removal_falls_back_to_disarmed(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test removing the active arm mode falls back cleanly and warns again."""
    acc = await _async_setup_panel(
        hass, hk_driver, AlarmControlPanelEntityFeature.ARM_AWAY
    )

    with patch.object(hk_driver, "async_update_advertisement") as mock_advertise:
        for features in (
            AlarmControlPanelEntityFeature.ARM_AWAY,
            HOME_AND_AWAY,
            AlarmControlPanelEntityFeature.ARM_AWAY,
        ):
            hass.states.async_set(
                PANEL_ENTITY_ID,
                AlarmControlPanelState.ARMED_HOME,
                {"supported_features": features},
            )
            await hass.async_block_till_done()

    assert mock_advertise.call_count == 2
    assert acc.char_current_state.value == 3
    assert acc.char_target_state.value == 3
    # Once before home was added, and again after it was removed.
    assert caplog.text.count("Skipping unsupported SecuritySystemCurrentState") == 2
    assert "is an invalid value" not in caplog.text


@pytest.mark.parametrize(
    ("states", "expected_published"),
    [
        pytest.param((AlarmControlPanelState.ARMED_AWAY,), [1], id="to_away"),
        pytest.param((AlarmControlPanelState.DISARMED,), [3], id="to_disarmed"),
        # Home can't be shown anymore, so nothing is sent until a real disarm
        pytest.param(
            (AlarmControlPanelState.ARMED_HOME, AlarmControlPanelState.DISARMED),
            [3],
            id="unsupported_then_disarmed",
        ),
    ],
)
async def test_feature_removal_notifies_only_real_states(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    states: tuple[AlarmControlPanelState, ...],
    expected_published: list[int],
) -> None:
    """Test controllers only see real states when the active mode is removed."""
    acc = await _async_setup_panel(hass, hk_driver, HOME_AND_AWAY)
    hass.states.async_set(
        PANEL_ENTITY_ID,
        AlarmControlPanelState.ARMED_HOME,
        {"supported_features": HOME_AND_AWAY},
    )
    await hass.async_block_till_done()

    with (
        patch.object(hk_driver, "async_update_advertisement"),
        patch.object(acc, "publish") as mock_publish,
    ):
        for state in states:
            hass.states.async_set(
                PANEL_ENTITY_ID,
                state,
                {"supported_features": AlarmControlPanelEntityFeature.ARM_AWAY},
            )
            await hass.async_block_till_done()
        # A repeated update, e.g. an attribute change, must not announce it again
        acc.async_update_state(hass.states.get(PANEL_ENTITY_ID))

    for char in (acc.char_current_state, acc.char_target_state):
        assert [
            call.args[0] for call in mock_publish.call_args_list if call.args[1] is char
        ] == expected_published
