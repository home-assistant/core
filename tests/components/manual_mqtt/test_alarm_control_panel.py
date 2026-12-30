"""The tests for the manual_mqtt Alarm Control Panel component."""

from datetime import timedelta
from unittest.mock import Mock, patch

from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import (
    assert_setup_component,
    async_fire_mqtt_message,
    async_fire_time_changed,
)
from pytest_homeassistant.typing import MqttMockHAClient

from homeassistant.components import alarm_control_panel
from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntityStateAttribute,
    AlarmControlPanelService,
    AlarmControlPanelServiceArgument,
    AlarmControlPanelState,
)
from homeassistant.components.manual_mqtt.alarm_control_panel import ManualMQTTAlarm
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from tests.components.alarm_control_panel import common

CODE = "HELLO_CODE"


async def test_fail_setup_without_state_topic(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test for failing with no state topic."""
    with assert_setup_component(0, alarm_control_panel.DOMAIN) as config:
        assert await async_setup_component(
            hass,
            alarm_control_panel.DOMAIN,
            {
                alarm_control_panel.DOMAIN: {
                    "platform": "mqtt_alarm",
                    "command_topic": "alarm/command",
                }
            },
        )
        assert not config[alarm_control_panel.DOMAIN]


async def test_fail_setup_without_command_topic(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test failing with no command topic."""
    with assert_setup_component(0, alarm_control_panel.DOMAIN):
        assert await async_setup_component(
            hass,
            alarm_control_panel.DOMAIN,
            {
                alarm_control_panel.DOMAIN: {
                    "platform": "mqtt_alarm",
                    "state_topic": "alarm/state",
                }
            },
        )


@pytest.mark.parametrize(
    ("service", "expected_state"),
    [
        (AlarmControlPanelService.ARM_AWAY, AlarmControlPanelState.ARMED_AWAY),
        (
            AlarmControlPanelService.ARM_CUSTOM_BYPASS,
            AlarmControlPanelState.ARMED_CUSTOM_BYPASS,
        ),
        (AlarmControlPanelService.ARM_HOME, AlarmControlPanelState.ARMED_HOME),
        (AlarmControlPanelService.ARM_NIGHT, AlarmControlPanelState.ARMED_NIGHT),
        (AlarmControlPanelService.ARM_VACATION, AlarmControlPanelState.ARMED_VACATION),
    ],
)
async def test_no_pending(
    hass: HomeAssistant,
    service,
    expected_state,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Test arm method."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "pending_time": 0,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await hass.services.async_call(
        alarm_control_panel.DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: "alarm_control_panel.test",
            AlarmControlPanelServiceArgument.CODE: CODE,
        },
        blocking=True,
    )

    assert hass.states.get(entity_id).state == expected_state


@pytest.mark.parametrize(
    ("service", "expected_state"),
    [
        (AlarmControlPanelService.ARM_AWAY, AlarmControlPanelState.ARMED_AWAY),
        (
            AlarmControlPanelService.ARM_CUSTOM_BYPASS,
            AlarmControlPanelState.ARMED_CUSTOM_BYPASS,
        ),
        (AlarmControlPanelService.ARM_HOME, AlarmControlPanelState.ARMED_HOME),
        (AlarmControlPanelService.ARM_NIGHT, AlarmControlPanelState.ARMED_NIGHT),
        (AlarmControlPanelService.ARM_VACATION, AlarmControlPanelState.ARMED_VACATION),
    ],
)
async def test_no_pending_when_code_not_req(
    hass: HomeAssistant,
    service,
    expected_state,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Test arm method."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "code_arm_required": False,
                "pending_time": 0,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await hass.services.async_call(
        alarm_control_panel.DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: "alarm_control_panel.test",
            AlarmControlPanelServiceArgument.CODE: CODE,
        },
        blocking=True,
    )

    assert hass.states.get(entity_id).state == expected_state


@pytest.mark.parametrize(
    ("service", "expected_state"),
    [
        (AlarmControlPanelService.ARM_AWAY, AlarmControlPanelState.ARMED_AWAY),
        (
            AlarmControlPanelService.ARM_CUSTOM_BYPASS,
            AlarmControlPanelState.ARMED_CUSTOM_BYPASS,
        ),
        (AlarmControlPanelService.ARM_HOME, AlarmControlPanelState.ARMED_HOME),
        (AlarmControlPanelService.ARM_NIGHT, AlarmControlPanelState.ARMED_NIGHT),
        (AlarmControlPanelService.ARM_VACATION, AlarmControlPanelState.ARMED_VACATION),
    ],
)
async def test_with_pending(
    hass: HomeAssistant,
    service,
    expected_state,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Test arm method."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "pending_time": 1,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await hass.services.async_call(
        alarm_control_panel.DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: "alarm_control_panel.test",
            AlarmControlPanelServiceArgument.CODE: CODE,
        },
        blocking=True,
    )

    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    state = hass.states.get(entity_id)
    assert state.attributes["post_pending_state"] == expected_state

    future = dt_util.utcnow() + timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == expected_state

    # Do not go to the pending state when updating to the same state
    await hass.services.async_call(
        alarm_control_panel.DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: "alarm_control_panel.test",
            AlarmControlPanelServiceArgument.CODE: CODE,
        },
        blocking=True,
    )

    assert hass.states.get(entity_id).state == expected_state


@pytest.mark.parametrize(
    ("service", "expected_state"),
    [
        (AlarmControlPanelService.ARM_AWAY, AlarmControlPanelState.ARMED_AWAY),
        (
            AlarmControlPanelService.ARM_CUSTOM_BYPASS,
            AlarmControlPanelState.ARMED_CUSTOM_BYPASS,
        ),
        (AlarmControlPanelService.ARM_HOME, AlarmControlPanelState.ARMED_HOME),
        (AlarmControlPanelService.ARM_NIGHT, AlarmControlPanelState.ARMED_NIGHT),
        (AlarmControlPanelService.ARM_VACATION, AlarmControlPanelState.ARMED_VACATION),
    ],
)
async def test_with_invalid_code(
    hass: HomeAssistant,
    service,
    expected_state,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Attempt to arm without a valid code."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "pending_time": 1,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    with pytest.raises(HomeAssistantError, match=r"^Invalid alarm code provided$"):
        await hass.services.async_call(
            alarm_control_panel.DOMAIN,
            service,
            {
                TargetKey.ENTITY_ID: "alarm_control_panel.test",
                AlarmControlPanelServiceArgument.CODE: f"{CODE}2",
            },
            blocking=True,
        )

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


@pytest.mark.parametrize(
    ("service", "expected_state"),
    [
        (AlarmControlPanelService.ARM_AWAY, AlarmControlPanelState.ARMED_AWAY),
        (
            AlarmControlPanelService.ARM_CUSTOM_BYPASS,
            AlarmControlPanelState.ARMED_CUSTOM_BYPASS,
        ),
        (AlarmControlPanelService.ARM_HOME, AlarmControlPanelState.ARMED_HOME),
        (AlarmControlPanelService.ARM_NIGHT, AlarmControlPanelState.ARMED_NIGHT),
        (AlarmControlPanelService.ARM_VACATION, AlarmControlPanelState.ARMED_VACATION),
    ],
)
async def test_with_template_code(
    hass: HomeAssistant,
    service,
    expected_state,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Attempt to arm with a template-based code."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code_template": '{{ "abc" }}',
                "pending_time": 0,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await hass.services.async_call(
        alarm_control_panel.DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: "alarm_control_panel.test",
            AlarmControlPanelServiceArgument.CODE: "abc",
        },
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("service", "expected_state"),
    [
        (AlarmControlPanelService.ARM_AWAY, AlarmControlPanelState.ARMED_AWAY),
        (
            AlarmControlPanelService.ARM_CUSTOM_BYPASS,
            AlarmControlPanelState.ARMED_CUSTOM_BYPASS,
        ),
        (AlarmControlPanelService.ARM_HOME, AlarmControlPanelState.ARMED_HOME),
        (AlarmControlPanelService.ARM_NIGHT, AlarmControlPanelState.ARMED_NIGHT),
        (AlarmControlPanelService.ARM_VACATION, AlarmControlPanelState.ARMED_VACATION),
    ],
)
async def test_with_specific_pending(
    hass: HomeAssistant,
    service,
    expected_state,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Test arm method."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 10,
                expected_state: {"pending_time": 2},
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    await hass.services.async_call(
        alarm_control_panel.DOMAIN,
        service,
        {
            TargetKey.ENTITY_ID: "alarm_control_panel.test",
            AlarmControlPanelServiceArgument.CODE: "1234",
        },
        blocking=True,
    )

    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    future = dt_util.utcnow() + timedelta(seconds=2)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == expected_state


async def test_trigger_no_pending(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test triggering when no pending submitted method."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "trigger_time": 1,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass, entity_id=entity_id)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    future = dt_util.utcnow() + timedelta(seconds=60)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED


async def test_trigger_with_delay(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test trigger method and switch from pending to triggered."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "delay_time": 1,
                "pending_time": 0,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_arm_away(hass, CODE)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.PENDING
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.TRIGGERED


async def test_trigger_zero_trigger_time(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test disabled trigger."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 0,
                "trigger_time": 0,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_trigger_zero_trigger_time_with_pending(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test disabled trigger."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 2,
                "trigger_time": 0,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_trigger_with_pending(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test arm home method."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 2,
                "trigger_time": 3,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    state = hass.states.get(entity_id)
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=2)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_trigger_with_disarm_after_trigger(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test disarm after trigger."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "trigger_time": 5,
                "pending_time": 0,
                "disarm_after_trigger": True,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_trigger_with_zero_specific_trigger_time(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test trigger method."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "trigger_time": 5,
                "disarmed": {"trigger_time": 0},
                "pending_time": 0,
                "disarm_after_trigger": True,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_trigger_with_unused_zero_specific_trigger_time(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test disarm after trigger."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "trigger_time": 5,
                "armed_home": {"trigger_time": 0},
                "pending_time": 0,
                "disarm_after_trigger": True,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_trigger_with_specific_trigger_time(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test disarm after trigger."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "disarmed": {"trigger_time": 5},
                "pending_time": 0,
                "disarm_after_trigger": True,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_back_to_back_trigger_with_no_disarm_after_trigger(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test no disarm after back to back trigger."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "trigger_time": 5,
                "pending_time": 0,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_arm_away(hass, CODE, entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY


async def test_disarm_while_pending_trigger(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test disarming while pending state."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "trigger_time": 5,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    await common.async_alarm_disarm(hass, entity_id=entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_disarm_during_trigger_with_invalid_code(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test disarming while code is invalid."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 5,
                "code": "12345",
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED
    assert (
        hass.states.get(entity_id).attributes[
            AlarmControlPanelEntityStateAttribute.CODE_FORMAT
        ]
        == alarm_control_panel.CodeFormat.NUMBER
    )

    await common.async_alarm_trigger(hass)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    with pytest.raises(HomeAssistantError, match=r"Invalid alarm code provided$"):
        await common.async_alarm_disarm(hass, entity_id=entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED


async def test_trigger_with_unused_specific_delay(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test trigger method and switch from pending to triggered."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "delay_time": 5,
                "pending_time": 0,
                "armed_home": {"delay_time": 10},
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_arm_away(hass, CODE)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.PENDING
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.TRIGGERED


async def test_trigger_with_specific_delay(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test trigger method and switch from pending to triggered."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "delay_time": 10,
                "pending_time": 0,
                "armed_away": {"delay_time": 1},
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_arm_away(hass, CODE)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.PENDING
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.TRIGGERED


async def test_trigger_with_pending_and_delay(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test trigger method and switch from pending to triggered."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "delay_time": 1,
                "pending_time": 0,
                "triggered": {"pending_time": 1},
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_arm_away(hass, CODE)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.PENDING
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.PENDING
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.TRIGGERED

    future += timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.TRIGGERED


async def test_trigger_with_pending_and_specific_delay(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test trigger method and switch from pending to triggered."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "delay_time": 10,
                "pending_time": 0,
                "armed_away": {"delay_time": 1},
                "triggered": {"pending_time": 1},
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_arm_away(hass, CODE)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.PENDING
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.PENDING
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.TRIGGERED

    future += timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.TRIGGERED


async def test_trigger_with_specific_pending(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test arm home method."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 10,
                "triggered": {"pending_time": 2},
                "trigger_time": 3,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    await common.async_alarm_trigger(hass)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    future = dt_util.utcnow() + timedelta(seconds=2)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_trigger_with_no_disarm_after_trigger(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test disarm after trigger."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "trigger_time": 5,
                "pending_time": 0,
                "delay_time": 0,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_arm_away(hass, CODE, entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    assert hass.states.get(entity_id).state == AlarmControlPanelState.TRIGGERED

    future = dt_util.utcnow() + timedelta(seconds=5)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.ARMED_AWAY


async def test_arm_away_after_disabled_disarmed(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test pending state with and without zero trigger time."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code": CODE,
                "pending_time": 0,
                "delay_time": 1,
                "armed_away": {"pending_time": 1},
                "disarmed": {"trigger_time": 0},
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_arm_away(hass, CODE)

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.PENDING
    assert state.attributes["pre_pending_state"] == AlarmControlPanelState.DISARMED
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.ARMED_AWAY

    await common.async_alarm_trigger(hass, entity_id=entity_id)

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.PENDING
    assert state.attributes["pre_pending_state"] == AlarmControlPanelState.DISARMED
    assert state.attributes["post_pending_state"] == AlarmControlPanelState.ARMED_AWAY

    future = dt_util.utcnow() + timedelta(seconds=1)
    with freeze_time(future):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

        state = hass.states.get(entity_id)
        assert state.state == AlarmControlPanelState.ARMED_AWAY

        await common.async_alarm_trigger(hass, entity_id=entity_id)

        state = hass.states.get(entity_id)
        assert state.state == AlarmControlPanelState.PENDING
        assert (
            state.attributes["pre_pending_state"] == AlarmControlPanelState.ARMED_AWAY
        )
        assert (
            state.attributes["post_pending_state"] == AlarmControlPanelState.TRIGGERED
        )

    future += timedelta(seconds=1)
    with freeze_time(future):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.TRIGGERED


async def test_disarm_with_template_code(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Attempt to disarm with a valid or invalid template-based code."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            "alarm_control_panel": {
                "platform": "manual_mqtt",
                "name": "test",
                "code_template": '{{ "" if from_state == "disarmed" else "abc" }}',
                "pending_time": 0,
                "disarm_after_trigger": False,
                "command_topic": "alarm/command",
                "state_topic": "alarm/state",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_arm_home(hass, "def")

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.ARMED_HOME

    with pytest.raises(HomeAssistantError, match=r"Invalid alarm code provided$"):
        await common.async_alarm_disarm(hass, "def")

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.ARMED_HOME

    await common.async_alarm_disarm(hass, "abc")

    state = hass.states.get(entity_id)
    assert state.state == AlarmControlPanelState.DISARMED


@pytest.mark.parametrize(
    ("config", "expected_state"),
    [
        ("payload_arm_away", AlarmControlPanelState.ARMED_AWAY),
        ("payload_arm_custom_bypass", AlarmControlPanelState.ARMED_CUSTOM_BYPASS),
        ("payload_arm_home", AlarmControlPanelState.ARMED_HOME),
        ("payload_arm_night", AlarmControlPanelState.ARMED_NIGHT),
        ("payload_arm_vacation", AlarmControlPanelState.ARMED_VACATION),
    ],
)
async def test_arm_via_command_topic(
    hass: HomeAssistant,
    config,
    expected_state,
    mqtt_mock: MqttMockHAClient,
) -> None:
    """Test arming via command topic."""
    command = config[8:].upper()
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            alarm_control_panel.DOMAIN: {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 1,
                "state_topic": "alarm/state",
                "command_topic": "alarm/command",
                config: command,
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    # Fire the arm command via MQTT; ensure state changes to arming
    async_fire_mqtt_message(hass, "alarm/command", command)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    # Fast-forward a little bit
    future = dt_util.utcnow() + timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == expected_state


@pytest.mark.parametrize(
    ("state_topic", "command_topic", "error"),
    [
        pytest.param(
            "alarm/+", "alarm/command", "Wildcards cannot be used", id="state_wildcard"
        ),
        pytest.param(
            "alarm/state",
            "$share/group/command",
            "Shared subscriptions ($share/) are not supported",
            id="command_shared_subscription",
        ),
    ],
)
async def test_invalid_topics(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    caplog: pytest.LogCaptureFixture,
    state_topic: str,
    command_topic: str,
    error: str,
) -> None:
    """Test the alarm is not set up with a topic it cannot use."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            alarm_control_panel.DOMAIN: {
                "platform": "manual_mqtt",
                "name": "test",
                "state_topic": state_topic,
                "command_topic": command_topic,
            }
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get("alarm_control_panel.test") is None
    assert error in caplog.text


@pytest.mark.parametrize(
    ("state_topic", "command_topic"),
    [
        pytest.param("alarm/state", "alarm/command", id="topics"),
        pytest.param("$share/group/state", "alarm/+", id="command_wildcard"),
    ],
)
async def test_disarm_pending_via_command_topic(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    state_topic: str,
    command_topic: str,
) -> None:
    """Test disarming pending alarm via command topic."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            alarm_control_panel.DOMAIN: {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 1,
                "state_topic": state_topic,
                "command_topic": command_topic,
                "payload_disarm": "DISARM",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED

    await common.async_alarm_trigger(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.PENDING

    # Now that we're pending, receive a command to disarm
    async_fire_mqtt_message(hass, "alarm/command", "DISARM")
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == AlarmControlPanelState.DISARMED


async def test_state_changes_are_published_to_mqtt(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test publishing of MQTT messages when state changes."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            alarm_control_panel.DOMAIN: {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 1,
                "trigger_time": 1,
                "state_topic": "alarm/state",
                "command_topic": "alarm/command",
            }
        },
    )
    await hass.async_block_till_done()

    # Component should send disarmed alarm state on startup
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_called_once_with(
        "alarm/state",
        AlarmControlPanelState.DISARMED,
        0,
        True,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()

    # Arm in home mode
    await common.async_alarm_arm_home(hass, "1234")
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_called_once_with(
        "alarm/state",
        AlarmControlPanelState.PENDING,
        0,
        True,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()
    # Fast-forward a little bit
    future = dt_util.utcnow() + timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_called_once_with(
        "alarm/state",
        AlarmControlPanelState.ARMED_HOME,
        0,
        True,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()

    # Arm in away mode
    await common.async_alarm_arm_away(hass, "1234")
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_called_once_with(
        "alarm/state",
        AlarmControlPanelState.PENDING,
        0,
        True,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()
    # Fast-forward a little bit
    future = dt_util.utcnow() + timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_called_once_with(
        "alarm/state",
        AlarmControlPanelState.ARMED_AWAY,
        0,
        True,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()

    # Arm in night mode
    await common.async_alarm_arm_night(hass, "1234")
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_called_once_with(
        "alarm/state",
        AlarmControlPanelState.PENDING,
        0,
        True,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()
    # Fast-forward a little bit
    future = dt_util.utcnow() + timedelta(seconds=1)
    with patch(
        ("homeassistant.components.manual_mqtt.alarm_control_panel.dt_util.utcnow"),
        return_value=future,
    ):
        async_fire_time_changed(hass, future)
        await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_called_once_with(
        "alarm/state",
        AlarmControlPanelState.ARMED_NIGHT,
        0,
        True,
        message_expiry_interval=None,
    )
    mqtt_mock.async_publish.reset_mock()

    # Disarm
    await common.async_alarm_disarm(hass)
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_called_once_with(
        "alarm/state",
        AlarmControlPanelState.DISARMED,
        0,
        True,
        message_expiry_interval=None,
    )


async def test_subscriptions_removed_with_entity(
    hass: HomeAssistant, mqtt_mock: MqttMockHAClient
) -> None:
    """Test a removed alarm ignores commands and stops publishing its state."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            alarm_control_panel.DOMAIN: {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 0,
                "state_topic": "alarm/state",
                "command_topic": "alarm/command",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"
    entity = hass.data[DATA_INSTANCES][alarm_control_panel.DOMAIN].get_entity(entity_id)
    await entity.async_remove()
    assert hass.states.get(entity_id) is None

    async_fire_mqtt_message(hass, "alarm/command", "ARM_AWAY")
    await hass.async_block_till_done()
    assert entity.alarm_state == AlarmControlPanelState.DISARMED

    mqtt_mock.async_publish.reset_mock()
    hass.states.async_set(entity_id, AlarmControlPanelState.ARMED_AWAY)
    await hass.async_block_till_done()
    mqtt_mock.async_publish.assert_not_called()


async def _async_setup_timed_alarm(hass: HomeAssistant) -> ManualMQTTAlarm:
    """Set up an alarm with pending and trigger times and return its entity."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            alarm_control_panel.DOMAIN: {
                "platform": "manual_mqtt",
                "name": "test",
                "pending_time": 10,
                "trigger_time": 10,
                "delay_time": 0,
                "code_arm_required": False,
                "state_topic": "alarm/state",
                "command_topic": "alarm/command",
            }
        },
    )
    await hass.async_block_till_done()
    return hass.data[DATA_INSTANCES][alarm_control_panel.DOMAIN].get_entity(
        "alarm_control_panel.test"
    )


@pytest.mark.usefixtures("mqtt_mock")
async def test_scheduled_updates_cancelled_on_removal(hass: HomeAssistant) -> None:
    """Test removing the alarm cancels its pending scheduled updates."""
    entity = await _async_setup_timed_alarm(hass)

    with patch.object(
        entity, "async_scheduled_update", callback(Mock())
    ) as mock_scheduled_update:
        await common.async_alarm_arm_away(hass, entity_id=entity.entity_id)
        assert len(entity._scheduled_update_unsubs) == 1

        await entity.async_remove()
        assert entity._scheduled_update_unsubs == []

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        await hass.async_block_till_done()

    mock_scheduled_update.assert_not_called()


@pytest.mark.usefixtures("mqtt_mock")
async def test_scheduled_updates_replaced_on_state_change(
    hass: HomeAssistant,
) -> None:
    """Test state changes replace obsolete scheduled updates instead of piling up."""
    entity = await _async_setup_timed_alarm(hass)

    for _ in range(3):
        await common.async_alarm_arm_home(hass, entity_id=entity.entity_id)
        assert len(entity._scheduled_update_unsubs) == 1

        await common.async_alarm_arm_away(hass, entity_id=entity.entity_id)
        assert len(entity._scheduled_update_unsubs) == 1

        await common.async_alarm_trigger(hass, entity_id=entity.entity_id)
        assert len(entity._scheduled_update_unsubs) == 2

        await common.async_alarm_disarm(hass, entity_id=entity.entity_id)
        assert entity._scheduled_update_unsubs == []


async def test_no_mqtt(hass: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    """Test publishing of MQTT messages when state changes."""
    assert await async_setup_component(
        hass,
        alarm_control_panel.DOMAIN,
        {
            alarm_control_panel.DOMAIN: {
                "platform": "manual_mqtt",
                "name": "test",
                "state_topic": "alarm/state",
                "command_topic": "alarm/command",
            }
        },
    )
    await hass.async_block_till_done()

    entity_id = "alarm_control_panel.test"
    assert hass.states.get(entity_id) is None
    assert "MQTT integration is not available" in caplog.text
