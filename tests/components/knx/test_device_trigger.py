"""Tests for KNX device triggers."""

import logging
from typing import Any

from probatio import to_field_list
import pytest
from pytest_homeassistant.common import async_get_device_automations

from homeassistant.components import automation
from homeassistant.components.automation import AutomationService
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.knx import DOMAIN, device_trigger
from homeassistant.const import TargetKey
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.trigger import (
    async_initialize_triggers,
    async_validate_trigger_config,
)
from homeassistant.setup import async_setup_component

from .conftest import KNXTestKit


async def test_if_fires_on_telegram(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    knx: KNXTestKit,
) -> None:
    """Test telegram device triggers firing."""
    await knx.setup_integration()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"_{knx.mock_config_entry.entry_id}_interface"),
        knx.mock_config_entry.entry_id,
    )

    # "id" field added to action to test if `trigger_data` passed
    # correctly in `async_attach_trigger`
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                # "catch_all" trigger
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "telegram",
                        "group_value_write": True,
                        "group_value_response": True,
                        "group_value_read": True,
                        "incoming": True,
                        "outgoing": True,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "catch_all": ("telegram - {{ trigger.destination }}"),
                            "id": (" {{ trigger.id }}"),
                        },
                    },
                },
                # "specific" trigger
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "id": "test-id",
                        "type": "telegram",
                        "destination": [
                            "1/2/3",
                            "1/516",  # "1/516" -> "1/2/4" in 2level format
                        ],
                        "group_value_write": True,
                        "group_value_response": False,
                        "group_value_read": False,
                        "incoming": True,
                        "outgoing": False,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "specific": ("telegram - {{ trigger.destination }}"),
                            "id": (" {{ trigger.id }}"),
                        },
                    },
                },
            ]
        },
    )

    # "specific" shall ignore destination address
    await knx.receive_write("0/0/1", (0x03, 0x2F))
    assert len(service_calls) == 1
    test_call = service_calls.pop()
    assert test_call.data["catch_all"] == "telegram - 0/0/1"
    assert test_call.data["id"] == 0

    await knx.receive_write("1/2/4", (0x03, 0x2F))
    assert len(service_calls) == 2
    test_call = service_calls.pop()
    assert test_call.data["specific"] == "telegram - 1/2/4"
    assert test_call.data["id"] == "test-id"
    test_call = service_calls.pop()
    assert test_call.data["catch_all"] == "telegram - 1/2/4"
    assert test_call.data["id"] == 0

    # "specific" shall ignore GroupValueRead
    await knx.receive_read("1/2/4")
    assert len(service_calls) == 1
    test_call = service_calls.pop()
    assert test_call.data["catch_all"] == "telegram - 1/2/4"
    assert test_call.data["id"] == 0


async def test_default_if_fires_on_telegram(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    knx: KNXTestKit,
) -> None:
    """Test default telegram device triggers firing."""
    # by default (without a user changing any) extra_fields are not
    # added to the trigger and pre 2024.2 device triggers did only
    # support "destination" field so they didn't have
    # "group_value_write", "group_value_response",
    # "group_value_read", "incoming", "outgoing"
    await knx.setup_integration()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"_{knx.mock_config_entry.entry_id}_interface"),
        knx.mock_config_entry.entry_id,
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                # "catch_all" trigger
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "telegram",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "catch_all": ("telegram - {{ trigger.destination }}"),
                            "id": (" {{ trigger.id }}"),
                        },
                    },
                },
                # "specific" trigger
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "telegram",
                        "destination": ["1/2/3", "1/2/4"],
                        "id": "test-id",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "specific": ("telegram - {{ trigger.destination }}"),
                            "id": (" {{ trigger.id }}"),
                        },
                    },
                },
            ]
        },
    )

    await knx.receive_write("0/0/1", (0x03, 0x2F))
    assert len(service_calls) == 1
    test_call = service_calls.pop()
    assert test_call.data["catch_all"] == "telegram - 0/0/1"
    assert test_call.data["id"] == 0

    await knx.receive_write("1/2/4", (0x03, 0x2F))
    assert len(service_calls) == 2
    test_call = service_calls.pop()
    assert test_call.data["specific"] == "telegram - 1/2/4"
    assert test_call.data["id"] == "test-id"
    test_call = service_calls.pop()
    assert test_call.data["catch_all"] == "telegram - 1/2/4"
    assert test_call.data["id"] == 0

    # "specific" shall catch GroupValueRead as it is not set explicitly
    await knx.receive_read("1/2/4")
    assert len(service_calls) == 2
    test_call = service_calls.pop()
    assert test_call.data["specific"] == "telegram - 1/2/4"
    assert test_call.data["id"] == "test-id"
    test_call = service_calls.pop()
    assert test_call.data["catch_all"] == "telegram - 1/2/4"
    assert test_call.data["id"] == 0


async def test_remove_device_trigger(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    knx: KNXTestKit,
) -> None:
    """Test for removed callback when device trigger not used."""
    automation_name = "telegram_trigger_automation"
    await knx.setup_integration()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"_{knx.mock_config_entry.entry_id}_interface"),
        knx.mock_config_entry.entry_id,
    )
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "alias": automation_name,
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "telegram",
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "catch_all": ("telegram - {{ trigger.destination }}")
                        },
                    },
                }
            ]
        },
    )

    await knx.receive_write("0/0/1", (0x03, 0x2F))
    assert len(service_calls) == 1
    assert service_calls.pop().data["catch_all"] == "telegram - 0/0/1"

    await hass.services.async_call(
        automation.DOMAIN,
        AutomationService.TURN_OFF,
        {TargetKey.ENTITY_ID: f"automation.{automation_name}"},
        blocking=True,
    )
    assert len(service_calls) == 1

    await knx.receive_write("0/0/1", (0x03, 0x2F))
    assert len(service_calls) == 1


async def test_get_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    knx: KNXTestKit,
) -> None:
    """Test we get the expected device triggers from knx."""
    await knx.setup_integration()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"_{knx.mock_config_entry.entry_id}_interface"),
        knx.mock_config_entry.entry_id,
    )
    expected_trigger = {
        "platform": "device",
        "domain": DOMAIN,
        "device_id": device_entry.id,
        "type": "telegram",
        "metadata": {},
    }
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert expected_trigger in triggers


async def test_attach_validated_get_triggers_config(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    knx: KNXTestKit,
) -> None:
    """Test attaching the validated config of a listed trigger."""
    await knx.setup_integration()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"_{knx.mock_config_entry.entry_id}_interface"),
        knx.mock_config_entry.entry_id,
    )
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    trigger = next(trigger for trigger in triggers if trigger["domain"] == DOMAIN)

    # The listed trigger has no telegram options, validation adds the defaults
    assert "destination" not in trigger
    validated_triggers = await async_validate_trigger_config(hass, [trigger])
    assert validated_triggers == [
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device_entry.id,
            "type": "telegram",
            "destination": [],
            "group_value_write": True,
            "group_value_response": True,
            "group_value_read": True,
            "incoming": True,
            "outgoing": True,
        }
    ]

    trigger_runs: list[dict[str, Any]] = []

    async def action(
        run_variables: dict[str, Any], context: Context | None = None
    ) -> None:
        trigger_runs.append(run_variables)

    remove_triggers = await async_initialize_triggers(
        hass, validated_triggers, action, DOMAIN, "test", logging.getLogger().log
    )
    assert remove_triggers is not None

    await knx.receive_write("0/0/1", (0x03, 0x2F))
    await hass.async_block_till_done()
    assert len(trigger_runs) == 1
    assert trigger_runs[0]["trigger"]["destination"] == "0/0/1"

    remove_triggers()
    await knx.receive_write("0/0/1", (0x03, 0x2F))
    await hass.async_block_till_done()
    assert len(trigger_runs) == 1


async def test_get_trigger_capabilities(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    knx: KNXTestKit,
) -> None:
    """Test we get the expected capabilities telegram device trigger."""
    await knx.setup_integration()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"_{knx.mock_config_entry.entry_id}_interface"),
        knx.mock_config_entry.entry_id,
    )

    capabilities = await device_trigger.async_get_trigger_capabilities(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device_entry.id,
            "type": "telegram",
        },
    )
    assert capabilities and "extra_fields" in capabilities

    assert to_field_list(
        capabilities["extra_fields"], custom_serializer=cv.custom_serializer
    ) == [
        {
            "name": "destination",
            "optional": True,
            "required": False,
            "selector": {
                "select": {
                    "custom_value": True,
                    "mode": "dropdown",
                    "multiple": True,
                    "options": [],
                    "sort": False,
                },
            },
        },
        {
            "name": "group_value_write",
            "optional": True,
            "required": False,
            "default": True,
            "selector": {
                "boolean": {},
            },
        },
        {
            "name": "group_value_response",
            "optional": True,
            "required": False,
            "default": True,
            "selector": {
                "boolean": {},
            },
        },
        {
            "name": "group_value_read",
            "optional": True,
            "required": False,
            "default": True,
            "selector": {
                "boolean": {},
            },
        },
        {
            "name": "incoming",
            "optional": True,
            "required": False,
            "default": True,
            "selector": {
                "boolean": {},
            },
        },
        {
            "name": "outgoing",
            "optional": True,
            "required": False,
            "default": True,
            "selector": {
                "boolean": {},
            },
        },
    ]


@pytest.mark.parametrize(
    ("invalid_config", "expected_error"),
    [
        pytest.param(
            {"invalid": True},
            "not a valid option at 'trigger.invalid'. Got True",
            id="unknown_option",
        ),
        pytest.param(
            {"group_value_write": "invalid"},
            "invalid boolean value invalid at 'trigger.group_value_write'. "
            "Got 'invalid'",
            id="invalid_option_value",
        ),
    ],
)
async def test_invalid_device_trigger(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    knx: KNXTestKit,
    caplog: pytest.LogCaptureFixture,
    invalid_config: dict[str, Any],
    expected_error: str,
) -> None:
    """Test invalid telegram device trigger configuration."""
    await knx.setup_integration()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"_{knx.mock_config_entry.entry_id}_interface"),
        knx.mock_config_entry.entry_id,
    )
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: [
                    {
                        "trigger": {
                            "platform": "device",
                            "domain": DOMAIN,
                            "device_id": device_entry.id,
                            "type": "telegram",
                            **invalid_config,
                        },
                        "action": {
                            "service": "test.automation",
                            "data_template": {
                                "catch_all": ("telegram - {{ trigger.destination }}"),
                                "id": (" {{ trigger.id }}"),
                            },
                        },
                    },
                ]
            },
        )
        assert (
            "Unnamed automation failed to setup triggers and has been disabled: "
            f"{expected_error}" in caplog.records[0].message
        )
