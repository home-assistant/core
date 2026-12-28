"""Test the automations that are suggested to replace alerts."""

import asyncio
from datetime import timedelta
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.alert import ALERT_SCHEMA
from homeassistant.components.alert.const import DOMAIN
from homeassistant.components.alert.migration import async_create_automation_issue
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import CoreState, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import parse_yaml

from . import async_settle

ISSUE_ID = "suggested_automation_garage_door"
WATCHED_ENTITY = "binary_sensor.garage_door"
HELPER_ENTITY = "input_boolean.garage_door_acknowledged"
BASE_CONFIG = {
    "name": "Garage is open",
    "entity_id": WATCHED_ENTITY,
    "done_message": "Garage is closed",
    "repeat": 30,
    "notifiers": "phone",
}


async def _async_setup_automation(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry, config: dict[str, Any]
) -> None:
    """Set up the automation that is suggested for an alert."""
    async_create_automation_issue(
        hass, "garage_door", ALERT_SCHEMA(BASE_CONFIG | config)
    )
    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    automation = parse_yaml(issue.data["automation"])
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "automation", {"automation": automation})
    await async_settle()


async def _async_set_state(hass: HomeAssistant, state: str) -> None:
    """Set the state of the watched entity."""
    hass.states.async_set(WATCHED_ENTITY, state)
    await async_settle()


async def _async_wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: float
) -> None:
    """Move the time forward."""
    freezer.tick(timedelta(minutes=minutes, seconds=1))
    async_fire_time_changed(hass)
    await async_settle()


def _messages(calls: list[ServiceCall]) -> list[str]:
    """Return the messages that were sent."""
    return [call.data["message"] for call in calls]


@pytest.fixture
def phone_calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Mock the notifier."""
    return async_mock_service(hass, "notify", "phone")


@pytest.fixture
async def acknowledged_helper(hass: HomeAssistant) -> None:
    """Set up the helper that acknowledges the notifications."""
    assert await async_setup_component(
        hass, "input_boolean", {"input_boolean": {"garage_door_acknowledged": None}}
    )


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({}, id="acknowledge"),
        pytest.param({"can_acknowledge": False}, id="no_acknowledge"),
        pytest.param(
            {
                "state": "it's open",
                "message": "Open for {{ relative_time(states.binary_sensor.garage_door.last_changed) }}",
                "title": "{{ state_attr('binary_sensor.garage_door', 'friendly_name') }}",
                "repeat": [15, 30, 0.5],
                "skip_first": True,
                "notifiers": ["phone", "tablet"],
                "data": {"actions": [{"action": "CLOSE", "title": "Close"}]},
            },
            id="all_options",
        ),
    ],
)
async def test_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    snapshot: SnapshotAssertion,
    config: dict[str, Any],
) -> None:
    """Test a repair issue suggests an automation for the alert."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"garage_door": BASE_CONFIG | config}}
    )

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.is_fixable
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "suggested_automation"
    assert issue.translation_placeholders == {"name": "Garage is open"}
    data = dict(issue.data)
    assert data.pop("automation") == snapshot(name="automation")
    assert data == snapshot(name="data")


async def test_no_issue_without_notifiers(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test no automation is suggested for an alert without notifiers."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {"garage_door": BASE_CONFIG | {"notifiers": []}}}
    )

    assert issue_registry.async_get_issue(DOMAIN, "deprecated_integration")
    assert issue_registry.async_get_issue(DOMAIN, ISSUE_ID) is None


@pytest.mark.parametrize(
    ("config", "intervals"),
    [
        pytest.param({"repeat": 30}, [0, 30, 30], id="single"),
        pytest.param({"repeat": [15, 30, 60]}, [0, 15, 30, 60, 60], id="list"),
        pytest.param(
            {"repeat": 30, "skip_first": True}, [30, 30, 30], id="skip_first_single"
        ),
        pytest.param(
            {"repeat": [15, 30, 60], "skip_first": True},
            [15, 30, 60, 60],
            id="skip_first_list",
        ),
    ],
)
@pytest.mark.usefixtures("acknowledged_helper")
async def test_repeat(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    phone_calls: list[ServiceCall],
    config: dict[str, Any],
    intervals: list[int],
) -> None:
    """Test the automation repeats the notification and sends the done message."""
    await _async_setup_automation(hass, issue_registry, config)
    await _async_set_state(hass, STATE_ON)

    for count, minutes in enumerate(intervals, start=1):
        await _async_wait(hass, freezer, max(minutes - 1, 0))
        await _async_wait(hass, freezer, min(minutes, 1))
        assert _messages(phone_calls) == ["Garage is open"] * count

    await _async_set_state(hass, STATE_OFF)
    assert _messages(phone_calls)[len(intervals) :] == ["Garage is closed"]

    await _async_wait(hass, freezer, 120)
    assert len(phone_calls) == len(intervals) + 1


@pytest.mark.usefixtures("acknowledged_helper")
async def test_skip_first_no_notification(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    phone_calls: list[ServiceCall],
) -> None:
    """Test nothing is sent when the alert ends before the first notification."""
    await _async_setup_automation(hass, issue_registry, {"skip_first": True})
    await _async_set_state(hass, STATE_ON)
    await _async_wait(hass, freezer, 10)
    await _async_set_state(hass, STATE_OFF)
    await _async_wait(hass, freezer, 60)

    assert phone_calls == []


@pytest.mark.usefixtures("acknowledged_helper")
async def test_acknowledge(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    phone_calls: list[ServiceCall],
) -> None:
    """Test the helper stops the reminders until the next alert."""
    await _async_setup_automation(hass, issue_registry, {})
    await _async_set_state(hass, STATE_ON)
    await hass.services.async_call(
        "input_boolean", "turn_on", {"entity_id": HELPER_ENTITY}, blocking=True
    )
    await _async_wait(hass, freezer, 30)
    assert _messages(phone_calls) == ["Garage is open"]

    await _async_set_state(hass, STATE_OFF)
    assert _messages(phone_calls) == ["Garage is open", "Garage is closed"]

    await _async_set_state(hass, STATE_ON)
    assert hass.states.get(HELPER_ENTITY).state == STATE_OFF
    assert _messages(phone_calls)[2:] == ["Garage is open"]


@pytest.mark.parametrize("integration", ["homeassistant", "input_boolean"])
async def test_missing_helper(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    phone_calls: list[ServiceCall],
    integration: str,
) -> None:
    """Test notifications are still sent when the helper doesn't exist."""
    assert await async_setup_component(hass, integration, {})
    await _async_setup_automation(hass, issue_registry, {})
    await _async_set_state(hass, STATE_ON)
    await _async_wait(hass, freezer, 30)

    assert _messages(phone_calls) == ["Garage is open", "Garage is open"]


@pytest.mark.usefixtures("acknowledged_helper")
async def test_failing_notifier(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    phone_calls: list[ServiceCall],
) -> None:
    """Test a failing notifier doesn't stop the other one or the reminders."""
    async_mock_service(
        hass, "notify", "failing", raise_exception=HomeAssistantError("Failed")
    )
    await _async_setup_automation(
        hass, issue_registry, {"notifiers": ["failing", "phone"]}
    )
    await _async_set_state(hass, STATE_ON)
    await _async_wait(hass, freezer, 30)

    assert _messages(phone_calls) == ["Garage is open", "Garage is open"]


@pytest.mark.usefixtures("acknowledged_helper")
async def test_slow_notifier(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    phone_calls: list[ServiceCall],
) -> None:
    """Test a slow notifier doesn't delay the other one."""
    release = asyncio.Event()

    async def _async_send(call: ServiceCall) -> None:
        await release.wait()

    hass.services.async_register("notify", "slow", _async_send)
    await _async_setup_automation(
        hass, issue_registry, {"notifiers": ["slow", "phone"]}
    )
    await _async_set_state(hass, STATE_ON)
    assert _messages(phone_calls) == ["Garage is open"]

    release.set()
    await _async_set_state(hass, STATE_OFF)
    assert _messages(phone_calls) == ["Garage is open", "Garage is closed"]


@pytest.mark.usefixtures("acknowledged_helper")
async def test_start_in_alert_state(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    phone_calls: list[ServiceCall],
) -> None:
    """Test the automation notifies when Home Assistant starts in the alert state."""
    hass.set_state(CoreState.not_running)
    hass.states.async_set(WATCHED_ENTITY, STATE_ON)
    await _async_setup_automation(hass, issue_registry, {})
    assert phone_calls == []

    await hass.async_start()
    await async_settle()
    assert _messages(phone_calls) == ["Garage is open"]
