"""The tests for Mobile App device actions."""

from typing import Any

import pytest
from pytest_homeassistant.common import async_get_device_automations, patch

from homeassistant.components import automation, device_automation
from homeassistant.components.mobile_app import (
    DATA_DEVICES,
    DOMAIN,
    device_action,
    util,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component


async def test_get_actions(hass: HomeAssistant, push_registration) -> None:
    """Test we get the expected actions from a mobile_app."""
    webhook_id = push_registration["webhook_id"]
    device_id = hass.data[DOMAIN][DATA_DEVICES][webhook_id].id

    assert await async_get_device_automations(
        hass, device_automation.DeviceAutomationType.ACTION, device_id
    ) == [{"domain": DOMAIN, "device_id": device_id, "metadata": {}, "type": "notify"}]

    capabilitites = await device_automation._async_get_device_automation_capabilities(
        hass,
        device_automation.DeviceAutomationType.ACTION,
        {"domain": DOMAIN, "device_id": device_id, "type": "notify"},
    )
    assert "extra_fields" in capabilitites


async def test_action(hass: HomeAssistant, push_registration) -> None:
    """Test for turn_on and turn_off actions."""
    webhook_id = push_registration["webhook_id"]

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "event",
                        "event_type": "test_notify",
                    },
                    "action": [
                        {"variables": {"name": "Paulus"}},
                        {
                            "domain": DOMAIN,
                            "device_id": hass.data[DOMAIN]["devices"][webhook_id].id,
                            "type": "notify",
                            "message": "Hello {{ name }}",
                        },
                    ],
                },
            ]
        },
    )

    service_name = util.get_notify_service(hass, webhook_id)

    # Make sure it was actually registered
    assert hass.services.has_service("notify", service_name)

    with patch(
        "homeassistant.components.mobile_app.notify.MobileAppNotificationService.async_send_message"
    ) as mock_send_message:
        hass.bus.async_fire("test_notify")
        await hass.async_block_till_done()
        assert len(mock_send_message.mock_calls) == 1

    assert mock_send_message.mock_calls[0][2] == {
        "target": [webhook_id],
        "message": "Hello Paulus",
        "data": None,
    }


async def test_get_actions_no_push(
    hass: HomeAssistant, create_registrations: tuple[dict[str, Any], dict[str, Any]]
) -> None:
    """Test no actions are returned for a mobile_app without push support."""
    webhook_id = create_registrations[1]["webhook_id"]
    device_id = hass.data[DOMAIN][DATA_DEVICES][webhook_id].id

    assert (
        await async_get_device_automations(
            hass, device_automation.DeviceAutomationType.ACTION, device_id
        )
        == []
    )


async def test_get_action_capabilities_unknown_type(hass: HomeAssistant) -> None:
    """Test no capabilities are returned for an unknown action type."""
    assert (
        await device_action.async_get_action_capabilities(
            hass, {"domain": DOMAIN, "device_id": "abcd", "type": "unknown"}
        )
        == {}
    )


async def _async_call_notify_action(
    hass: HomeAssistant, device_id: str, message: str
) -> None:
    """Validate and call the notify action."""
    config = device_action.ACTION_SCHEMA(
        {
            "domain": DOMAIN,
            "device_id": device_id,
            "type": "notify",
            "message": message,
        }
    )
    await device_action.async_call_action_from_config(hass, config, {}, None)


@pytest.mark.usefixtures("push_registration")
async def test_action_unknown_device(hass: HomeAssistant) -> None:
    """Test calling the action for a device which is not a mobile app."""
    with pytest.raises(
        HomeAssistantError, match="Unable to resolve webhook ID from the device ID"
    ) as exc_info:
        await _async_call_notify_action(hass, "unknown", "Hello")

    assert type(exc_info.value) is HomeAssistantError


async def test_action_no_notify_service(
    hass: HomeAssistant,
    create_registrations: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """Test calling the action for a device without push notifications."""
    webhook_id = create_registrations[0]["webhook_id"]
    device_id = hass.data[DOMAIN][DATA_DEVICES][webhook_id].id

    with pytest.raises(
        HomeAssistantError, match="Unable to find notify service for webhook ID"
    ) as exc_info:
        await _async_call_notify_action(hass, device_id, "Hello")

    assert type(exc_info.value) is HomeAssistantError


async def test_action_template_error(
    hass: HomeAssistant, push_registration: dict[str, Any]
) -> None:
    """Test calling the action with a message which fails to render."""
    webhook_id = push_registration["webhook_id"]
    device_id = hass.data[DOMAIN][DATA_DEVICES][webhook_id].id

    with pytest.raises(
        HomeAssistantError, match="Error rendering message: ZeroDivisionError"
    ) as exc_info:
        await _async_call_notify_action(hass, device_id, "{{ 1 / 0 }}")

    assert type(exc_info.value) is HomeAssistantError
