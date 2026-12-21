"""The test for light device automation."""

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import attr
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator
from pytest_unordered import unordered

from homeassistant import loader
from homeassistant.components import automation, device_automation
from homeassistant.components.device_automation import (
    DOMAIN,
    DeviceAutomationType,
    InvalidDeviceAutomationConfig,
    action as device_action,
    condition as device_condition,
    toggle_entity,
    trigger as device_trigger,
)
from homeassistant.components.device_automation.helpers import (
    _resolve_device_id,
    async_validate_device_automation_config,
)
from homeassistant.components.websocket_api import TYPE_RESULT
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import IntegrationNotFound
from homeassistant.requirements import RequirementsNotFound
from homeassistant.setup import async_setup_component


@attr.s(frozen=True, slots=True)
class MockDeviceEntry(dr.DeviceEntry):
    """Device Registry Entry with fixed UUID."""

    id: str = attr.ib(default="very_unique")


@pytest.fixture
def fake_integration(hass: HomeAssistant) -> None:
    """Set up a mock integration with device automation support."""
    FAKE_DOMAIN = "fake_integration"

    hass.config.components.add(FAKE_DOMAIN)

    async def _async_get_actions(
        hass: HomeAssistant, device_id: str
    ) -> list[dict[str, str]]:
        """List device actions."""
        return await toggle_entity.async_get_actions(hass, device_id, FAKE_DOMAIN)

    async def _async_get_conditions(
        hass: HomeAssistant, device_id: str
    ) -> list[dict[str, str]]:
        """List device conditions."""
        return await toggle_entity.async_get_conditions(hass, device_id, FAKE_DOMAIN)

    async def _async_get_triggers(
        hass: HomeAssistant, device_id: str
    ) -> list[dict[str, str]]:
        """List device triggers."""
        return await toggle_entity.async_get_triggers(hass, device_id, FAKE_DOMAIN)

    mock_platform(
        hass,
        f"{FAKE_DOMAIN}.device_action",
        Mock(
            ACTION_SCHEMA=toggle_entity.ACTION_SCHEMA.extend(
                {probatio.Required("domain"): FAKE_DOMAIN}
            ),
            async_get_actions=_async_get_actions,
            spec=["ACTION_SCHEMA", "async_get_actions"],
        ),
    )

    mock_platform(
        hass,
        f"{FAKE_DOMAIN}.device_condition",
        Mock(
            CONDITION_SCHEMA=toggle_entity.CONDITION_SCHEMA.extend(
                {probatio.Required("domain"): FAKE_DOMAIN}
            ),
            async_get_conditions=_async_get_conditions,
            spec=["CONDITION_SCHEMA", "async_get_conditions"],
        ),
    )

    mock_platform(
        hass,
        f"{FAKE_DOMAIN}.device_trigger",
        Mock(
            TRIGGER_SCHEMA=probatio.All(
                toggle_entity.TRIGGER_SCHEMA,
                probatio.Schema(
                    {probatio.Required("domain"): FAKE_DOMAIN},
                    extra=probatio.ALLOW_EXTRA,
                ),
            ),
            async_get_triggers=_async_get_triggers,
            spec=["TRIGGER_SCHEMA", "async_get_triggers"],
        ),
    )


async def test_websocket_get_actions(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get the expected actions through websocket."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )
    expected_actions = [
        {
            "domain": "fake_integration",
            "type": "turn_off",
            "device_id": device_entry.id,
            "entity_id": entity_entry.id,
            "metadata": {"secondary": False},
        },
        {
            "domain": "fake_integration",
            "type": "turn_on",
            "device_id": device_entry.id,
            "entity_id": entity_entry.id,
            "metadata": {"secondary": False},
        },
        {
            "domain": "fake_integration",
            "type": "toggle",
            "device_id": device_entry.id,
            "entity_id": entity_entry.id,
            "metadata": {"secondary": False},
        },
    ]

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "device_automation/action/list", "device_id": device_entry.id}
    )
    msg = await client.receive_json()

    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    actions = msg["result"]
    assert actions == unordered(expected_actions)


async def test_websocket_get_conditions(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get the expected conditions through websocket."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )
    expected_conditions = [
        {
            "condition": "device",
            "domain": "fake_integration",
            "type": "is_off",
            "device_id": device_entry.id,
            "entity_id": entity_entry.id,
            "metadata": {"secondary": False},
        },
        {
            "condition": "device",
            "domain": "fake_integration",
            "type": "is_on",
            "device_id": device_entry.id,
            "entity_id": entity_entry.id,
            "metadata": {"secondary": False},
        },
    ]

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/condition/list",
            "device_id": device_entry.id,
        }
    )
    msg = await client.receive_json()

    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    conditions = msg["result"]
    assert conditions == unordered(expected_conditions)


async def test_websocket_get_triggers(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get the expected triggers through websocket."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )
    expected_triggers = [
        {
            "platform": "device",
            "domain": "fake_integration",
            "type": "changed_states",
            "device_id": device_entry.id,
            "entity_id": entity_entry.id,
            "metadata": {"secondary": False},
        },
        {
            "platform": "device",
            "domain": "fake_integration",
            "type": "turned_off",
            "device_id": device_entry.id,
            "entity_id": entity_entry.id,
            "metadata": {"secondary": False},
        },
        {
            "platform": "device",
            "domain": "fake_integration",
            "type": "turned_on",
            "device_id": device_entry.id,
            "entity_id": entity_entry.id,
            "metadata": {"secondary": False},
        },
    ]

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/trigger/list",
            "device_id": device_entry.id,
        }
    )
    msg = await client.receive_json()

    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    triggers = msg["result"]
    assert triggers == unordered(expected_triggers)


async def test_websocket_get_action_capabilities(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get the expected action capabilities through websocket."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )
    expected_capabilities = {
        "turn_on": {
            "extra_fields": [
                {"type": "string", "name": "code", "optional": True, "required": False}
            ]
        },
        "turn_off": {"extra_fields": []},
        "toggle": {"extra_fields": []},
    }

    async def _async_get_action_capabilities(
        hass: HomeAssistant, config: ConfigType
    ) -> dict[str, probatio.Schema]:
        """List action capabilities."""
        if config["type"] == "turn_on":
            return {"extra_fields": probatio.Schema({probatio.Optional("code"): str})}
        return {}

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_action"]
    module.async_get_action_capabilities = _async_get_action_capabilities

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "device_automation/action/list", "device_id": device_entry.id}
    )
    msg = await client.receive_json()

    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    actions = msg["result"]

    msg_id = 2
    assert len(actions) == 3
    for action in actions:
        await client.send_json(
            {
                "id": msg_id,
                "type": "device_automation/action/capabilities",
                "action": action,
            }
        )
        msg = await client.receive_json()
        assert msg["id"] == msg_id
        assert msg["type"] == TYPE_RESULT
        assert msg["success"]
        capabilities = msg["result"]
        assert capabilities == expected_capabilities[action["type"]]
        msg_id = msg_id + 1


async def test_websocket_get_action_capabilities_unknown_domain(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we get no action capabilities for a non existing domain."""
    await async_setup_component(hass, DOMAIN, {})
    expected_capabilities = {}

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/action/capabilities",
            "action": {"domain": "beer"},
        }
    )
    msg = await client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    capabilities = msg["result"]
    assert capabilities == expected_capabilities


async def test_websocket_get_action_capabilities_no_capabilities(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get no action capabilities for a domain which has none.

    The tests tests a domain which has a device action platform, but no
    async_get_action_capabilities.
    """
    await async_setup_component(hass, DOMAIN, {})
    expected_capabilities = {}

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/action/capabilities",
            "action": {"domain": "fake_integration"},
        }
    )
    msg = await client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    capabilities = msg["result"]
    assert capabilities == expected_capabilities


@pytest.mark.parametrize(
    ("ws_type", "func_name"),
    [
        pytest.param(
            "device_automation/action/list", "async_get_actions", id="actions"
        ),
        pytest.param(
            "device_automation/condition/list", "async_get_conditions", id="conditions"
        ),
        pytest.param(
            "device_automation/trigger/list", "async_get_triggers", id="triggers"
        ),
    ],
)
@pytest.mark.parametrize(
    ("error", "expected_error"),
    [
        pytest.param(
            InvalidDeviceAutomationConfig("Device not found"),
            {"code": "home_assistant_error", "message": "Device not found"},
            id="message",
        ),
        pytest.param(
            InvalidDeviceAutomationConfig(
                translation_domain="fake_integration",
                translation_key="device_not_found",
                translation_placeholders={"device": "abcd"},
            ),
            {
                "code": "home_assistant_error",
                "message": "device_not_found",
                "translation_domain": "fake_integration",
                "translation_key": "device_not_found",
                "translation_placeholders": {"device": "abcd"},
            },
            id="translated",
        ),
        pytest.param(
            InvalidDeviceAutomationConfig(),
            {"code": "home_assistant_error", "message": "Unknown error"},
            id="no_message",
        ),
    ],
)
@pytest.mark.usefixtures("fake_integration")
async def test_websocket_list_invalid_device_automation_config(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    ws_type: str,
    func_name: str,
    error: InvalidDeviceAutomationConfig,
    expected_error: dict[str, Any],
) -> None:
    """Test listing which raises InvalidDeviceAutomationConfig is not a config error."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    module = hass.data[loader.DATA_COMPONENTS][
        f"fake_integration.device_{ws_type.split('/')[1]}"
    ]
    setattr(module, func_name, AsyncMock(side_effect=error))

    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": ws_type, "device_id": device_entry.id})
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"] == expected_error


async def test_websocket_get_action_capabilities_bad_action(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get no action capabilities when there is an error."""
    await async_setup_component(hass, DOMAIN, {})
    expected_capabilities = {}

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_action"]
    module.async_get_action_capabilities = Mock(
        side_effect=InvalidDeviceAutomationConfig
    )

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/action/capabilities",
            "action": {"domain": "fake_integration"},
        }
    )
    msg = await client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    capabilities = msg["result"]
    assert capabilities == expected_capabilities
    module.async_get_action_capabilities.assert_called_once()


async def test_websocket_get_condition_capabilities(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get the expected condition capabilities through websocket."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )
    expected_capabilities = {
        "extra_fields": [
            {
                "name": "for",
                "optional": True,
                "required": False,
                "type": "positive_time_period_dict",
            }
        ]
    }

    async def _async_get_condition_capabilities(
        hass: HomeAssistant, config: ConfigType
    ) -> dict[str, probatio.Schema]:
        """List condition capabilities."""
        return await toggle_entity.async_get_condition_capabilities(hass, config)

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_condition"]
    module.async_get_condition_capabilities = _async_get_condition_capabilities

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/condition/list",
            "device_id": device_entry.id,
        }
    )
    msg = await client.receive_json()

    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    conditions = msg["result"]

    msg_id = 2
    assert len(conditions) == 2
    for condition in conditions:
        await client.send_json(
            {
                "id": msg_id,
                "type": "device_automation/condition/capabilities",
                "condition": condition,
            }
        )
        msg = await client.receive_json()
        assert msg["id"] == msg_id
        assert msg["type"] == TYPE_RESULT
        assert msg["success"]
        capabilities = msg["result"]
        assert capabilities == expected_capabilities
        msg_id = msg_id + 1


async def test_websocket_get_condition_capabilities_unknown_domain(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we get no condition capabilities for a non existing domain."""
    await async_setup_component(hass, DOMAIN, {})
    expected_capabilities = {}

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/condition/capabilities",
            "condition": {"condition": "device", "domain": "beer", "device_id": "1234"},
        }
    )
    msg = await client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    capabilities = msg["result"]
    assert capabilities == expected_capabilities


async def test_websocket_get_condition_capabilities_no_capabilities(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get no condition capabilities for a domain which has none.

    The tests tests a domain which has a device condition platform, but no
    async_get_condition_capabilities.
    """
    await async_setup_component(hass, DOMAIN, {})
    expected_capabilities = {}

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/condition/capabilities",
            "condition": {
                "condition": "device",
                "device_id": "abcd",
                "domain": "fake_integration",
            },
        }
    )
    msg = await client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    capabilities = msg["result"]
    assert capabilities == expected_capabilities


async def test_websocket_get_condition_capabilities_bad_condition(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get no condition capabilities when there is an error."""
    await async_setup_component(hass, DOMAIN, {})
    expected_capabilities = {}

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_condition"]
    module.async_get_condition_capabilities = Mock(
        side_effect=InvalidDeviceAutomationConfig
    )

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/condition/capabilities",
            "condition": {
                "condition": "device",
                "device_id": "abcd",
                "domain": "fake_integration",
            },
        }
    )
    msg = await client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    capabilities = msg["result"]
    assert capabilities == expected_capabilities
    module.async_get_condition_capabilities.assert_called_once()


async def test_async_get_device_automations_single_device_trigger(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we get can fetch the triggers for a device id."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_registry.async_get_or_create(
        "light", "test", "5678", device_id=device_entry.id
    )
    result = await device_automation.async_get_device_automations(
        hass, device_automation.DeviceAutomationType.TRIGGER, [device_entry.id]
    )
    assert device_entry.id in result
    assert len(result[device_entry.id]) == 3


async def test_async_get_device_automations_all_devices_trigger(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we get can fetch all the triggers when no device id is passed."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_registry.async_get_or_create(
        "light", "test", "5678", device_id=device_entry.id
    )
    result = await device_automation.async_get_device_automations(
        hass, device_automation.DeviceAutomationType.TRIGGER
    )
    assert device_entry.id in result
    assert len(result[device_entry.id]) == 3  # toggled, turned_on, turned_off


async def test_async_get_device_automations_all_devices_condition(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we get can fetch all the conditions when no device id is passed."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_registry.async_get_or_create(
        "light", "test", "5678", device_id=device_entry.id
    )
    result = await device_automation.async_get_device_automations(
        hass, device_automation.DeviceAutomationType.CONDITION
    )
    assert device_entry.id in result
    assert len(result[device_entry.id]) == 2


async def test_async_get_device_automations_all_devices_action(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we get can fetch all the actions when no device id is passed."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_registry.async_get_or_create(
        "light", "test", "5678", device_id=device_entry.id
    )
    result = await device_automation.async_get_device_automations(
        hass, device_automation.DeviceAutomationType.ACTION
    )
    assert device_entry.id in result
    assert len(result[device_entry.id]) == 3


async def test_async_get_device_automations_all_devices_action_exception_throw(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test we can fetch all actions with no device id and handle exceptions."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_registry.async_get_or_create(
        "light", "test", "5678", device_id=device_entry.id
    )
    with patch(
        "homeassistant.components.light.device_trigger.async_get_triggers",
        side_effect=KeyError,
    ):
        result = await device_automation.async_get_device_automations(
            hass, device_automation.DeviceAutomationType.TRIGGER
        )
    assert device_entry.id in result
    assert len(result[device_entry.id]) == 0
    assert "KeyError" in caplog.text


@pytest.mark.parametrize(
    "trigger_key",
    ["trigger", "platform"],
)
async def test_websocket_get_trigger_capabilities(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
    trigger_key: str,
) -> None:
    """Test we get the expected trigger capabilities through websocket."""
    await async_setup_component(hass, DOMAIN, {})
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )
    expected_capabilities = {
        "extra_fields": [
            {
                "name": "for",
                "optional": True,
                "required": False,
                "type": "positive_time_period_dict",
            }
        ]
    }

    async def _async_get_trigger_capabilities(
        hass: HomeAssistant, config: ConfigType
    ) -> dict[str, probatio.Schema]:
        """List trigger capabilities."""
        return await toggle_entity.async_get_trigger_capabilities(hass, config)

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_trigger"]
    module.async_get_trigger_capabilities = _async_get_trigger_capabilities

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/trigger/list",
            "device_id": device_entry.id,
        }
    )
    msg = await client.receive_json()

    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    triggers: dict = msg["result"]

    msg_id = 2
    assert len(triggers) == 3  # toggled, turned_on, turned_off
    for trigger in triggers:
        trigger[trigger_key] = trigger.pop("platform")
        await client.send_json(
            {
                "id": msg_id,
                "type": "device_automation/trigger/capabilities",
                "trigger": trigger,
            }
        )
        msg = await client.receive_json()
        assert msg["id"] == msg_id
        assert msg["type"] == TYPE_RESULT
        assert msg["success"]
        capabilities = msg["result"]
        assert capabilities == expected_capabilities
        msg_id = msg_id + 1


async def test_websocket_get_trigger_capabilities_unknown_domain(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test we get no trigger capabilities for a non existing domain."""
    await async_setup_component(hass, DOMAIN, {})
    expected_capabilities = {}

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/trigger/capabilities",
            "trigger": {"platform": "device", "domain": "beer", "device_id": "abcd"},
        }
    )
    msg = await client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    capabilities = msg["result"]
    assert capabilities == expected_capabilities


async def test_websocket_get_trigger_capabilities_no_capabilities(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get no trigger capabilities for a domain which has none.

    The tests tests a domain which has a device trigger platform, but no
    async_get_trigger_capabilities.
    """
    await async_setup_component(hass, DOMAIN, {})
    expected_capabilities = {}

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/trigger/capabilities",
            "trigger": {
                "platform": "device",
                "device_id": "abcd",
                "domain": "fake_integration",
            },
        }
    )
    msg = await client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    capabilities = msg["result"]
    assert capabilities == expected_capabilities


async def test_websocket_get_trigger_capabilities_bad_trigger(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test we get no trigger capabilities when there is an error."""
    await async_setup_component(hass, DOMAIN, {})
    expected_capabilities = {}

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_trigger"]
    module.async_get_trigger_capabilities = Mock(
        side_effect=InvalidDeviceAutomationConfig
    )

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "device_automation/trigger/capabilities",
            "trigger": {
                "platform": "device",
                "device_id": "abcd",
                "domain": "fake_integration",
            },
        }
    )
    msg = await client.receive_json()
    assert msg["id"] == 1
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    capabilities = msg["result"]
    assert capabilities == expected_capabilities
    module.async_get_trigger_capabilities.assert_called_once()


async def test_automation_with_non_existing_integration(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test device automation trigger with non existing integration."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {
                    "platform": "device",
                    "device_id": "none",
                    "domain": "beer",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    assert "Integration 'beer' not found" in caplog.text


async def test_automation_with_device_action(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test automation with a device action."""

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_action"]
    module.async_call_action_from_config = AsyncMock()

    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "action": {
                    "device_id": device_entry.id,
                    "domain": "fake_integration",
                    "entity_id": entity_entry.id,
                    "type": "turn_on",
                },
            }
        },
    )

    module.async_call_action_from_config.assert_not_called()

    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()

    module.async_call_action_from_config.assert_awaited_once()


async def test_automation_with_dynamically_validated_action(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    fake_integration,
) -> None:
    """Test device automation with an action which is dynamically validated."""

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_action"]
    module.async_validate_action_config = AsyncMock()

    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "action": {"device_id": device_entry.id, "domain": "fake_integration"},
            }
        },
    )

    module.async_validate_action_config.assert_awaited_once()


async def test_automation_with_integration_without_device_action(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test device automation action with integration without device action support."""
    mock_integration(hass, MockModule(domain="test"))
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "action": {"device_id": "abc123", "domain": "test"},
            }
        },
    )

    assert (
        "Integration 'test' does not support device automation actions" in caplog.text
    )


async def test_automation_with_device_condition(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test automation with a device condition."""

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_condition"]
    module.async_condition_from_config = Mock()

    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "condition": {
                    "condition": "device",
                    "device_id": device_entry.id,
                    "domain": "fake_integration",
                    "entity_id": entity_entry.id,
                    "type": "is_on",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    module.async_condition_from_config.assert_called_once()


async def test_automation_with_dynamically_validated_condition(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    fake_integration,
) -> None:
    """Test device automation with a condition which is dynamically validated."""

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_condition"]
    module.async_validate_condition_config = AsyncMock(return_value=MagicMock())

    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "condition": {
                    "condition": "device",
                    "device_id": device_entry.id,
                    "domain": "fake_integration",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    module.async_validate_condition_config.assert_awaited_once()


async def test_automation_with_integration_without_device_condition(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test device condition with integration without device condition support."""
    mock_integration(hass, MockModule(domain="test"))
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "condition": {
                    "condition": "device",
                    "device_id": "none",
                    "domain": "test",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    assert (
        "Integration 'test' does not support device automation conditions"
        in caplog.text
    )


async def test_automation_with_device_trigger(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test automation with a device trigger."""

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_trigger"]
    module.async_attach_trigger = AsyncMock()

    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {
                    "platform": "device",
                    "device_id": device_entry.id,
                    "domain": "fake_integration",
                    "entity_id": entity_entry.id,
                    "type": "turned_off",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    module.async_attach_trigger.assert_awaited_once()


async def test_automation_with_dynamically_validated_trigger(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration,
) -> None:
    """Test device automation with a trigger which is dynamically validated."""

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_trigger"]
    module.async_attach_trigger = AsyncMock()
    module.async_validate_trigger_config = AsyncMock(wraps=lambda hass, config: config)

    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {
                    "platform": "device",
                    "device_id": device_entry.id,
                    "domain": "fake_integration",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    module.async_validate_trigger_config.assert_awaited_once()
    module.async_attach_trigger.assert_awaited_once()


@pytest.mark.usefixtures("fake_integration")
async def test_automation_with_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device automation targeting a child device of the domain's config entry."""
    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_trigger"]
    module.async_attach_trigger = AsyncMock()
    module.async_validate_trigger_config = AsyncMock(wraps=lambda hass, config: config)

    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    parent_device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("fake_integration", "parent")},
    )
    child_device_entry = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={("fake_integration", "child")},
        parent_device_id=parent_device_entry.id,
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {
                    "platform": "device",
                    "device_id": child_device_entry.id,
                    "domain": "fake_integration",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    module.async_validate_trigger_config.assert_awaited_once()
    module.async_attach_trigger.assert_awaited_once()


_NOT_LOADED_VALIDATORS = [
    pytest.param(
        "device_trigger",
        "async_validate_trigger_config",
        device_trigger.TRIGGER_SCHEMA,
        DeviceAutomationType.TRIGGER,
        {"platform": "device", "type": "turned_on"},
        id="trigger",
    ),
    pytest.param(
        "device_condition",
        "async_validate_condition_config",
        cv.DEVICE_CONDITION_SCHEMA,
        DeviceAutomationType.CONDITION,
        {"condition": "device", "type": "is_on"},
        id="condition",
    ),
    pytest.param(
        "device_action",
        "async_validate_action_config",
        cv.DEVICE_ACTION_SCHEMA,
        DeviceAutomationType.ACTION,
        {"type": "turn_on"},
        id="action",
    ),
]


@pytest.mark.usefixtures("fake_integration")
@pytest.mark.parametrize(
    ("platform", "dynamic_validator", "schema", "automation_type", "base_config"),
    _NOT_LOADED_VALIDATORS,
)
@pytest.mark.parametrize(
    "entry_state",
    [
        ConfigEntryState.NOT_LOADED,
        ConfigEntryState.SETUP_ERROR,
        ConfigEntryState.SETUP_RETRY,
    ],
)
async def test_static_schema_used_when_config_entry_not_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    platform: str,
    dynamic_validator: str,
    schema: probatio.Schema,
    automation_type: DeviceAutomationType,
    base_config: ConfigType,
    entry_state: ConfigEntryState,
) -> None:
    """Test the static schema replaces a skipped dynamic validator."""
    module = hass.data[loader.DATA_COMPONENTS][f"fake_integration.{platform}"]
    mock_dynamic_validator = AsyncMock()
    setattr(module, dynamic_validator, mock_dynamic_validator)

    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, entry_state)
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )
    config = {
        **base_config,
        "device_id": device_entry.id,
        "domain": "fake_integration",
        "entity_id": entity_entry.id,
    }

    assert (
        await async_validate_device_automation_config(
            hass, dict(config), schema, automation_type
        )
        == config
    )

    with pytest.raises(probatio.Invalid, match=r"one of \[.*\] at 'type'"):
        await async_validate_device_automation_config(
            hass, config | {"type": "bogus"}, schema, automation_type
        )

    with pytest.raises(probatio.Invalid, match="at 'type'"):
        await async_validate_device_automation_config(
            hass,
            {key: value for key, value in config.items() if key != "type"},
            schema,
            automation_type,
        )

    mock_dynamic_validator.assert_not_awaited()


@pytest.mark.parametrize(
    ("platform", "dynamic_validator", "schema", "automation_type", "base_config"),
    _NOT_LOADED_VALIDATORS,
)
async def test_no_static_schema_when_config_entry_not_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    platform: str,
    dynamic_validator: str,
    schema: probatio.Schema,
    automation_type: DeviceAutomationType,
    base_config: ConfigType,
) -> None:
    """Test a platform with only a dynamic validator is validated by the base schema."""
    hass.config.components.add("fake_integration")
    mock_dynamic_validator = AsyncMock()
    mock_platform(
        hass,
        f"fake_integration.{platform}",
        Mock(**{dynamic_validator: mock_dynamic_validator}, spec=[dynamic_validator]),
    )

    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    config = {
        **base_config,
        "device_id": device_entry.id,
        "domain": "fake_integration",
        "type": "bogus",
    }

    assert (
        await async_validate_device_automation_config(
            hass, dict(config), schema, automation_type
        )
        == config
    )

    mock_dynamic_validator.assert_not_awaited()


@pytest.mark.usefixtures("fake_integration")
async def test_automation_with_invalid_trigger_config_entry_not_loaded(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an invalid trigger is rejected at validation when the entry is not loaded."""
    module = hass.data[loader.DATA_COMPONENTS]["fake_integration.device_trigger"]
    module.async_attach_trigger = AsyncMock()
    module.async_validate_trigger_config = AsyncMock()

    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "fake_integration", "test", "5678", device_id=device_entry.id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {
                    "platform": "device",
                    "device_id": device_entry.id,
                    "domain": "fake_integration",
                    "entity_id": entity_entry.id,
                    "type": "bogus",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    assert (
        "Automation with alias 'hello' failed to setup triggers and has been disabled: "
        "expected type to be one of"
    ) in caplog.text
    assert "Error setting up trigger" not in caplog.text
    module.async_validate_trigger_config.assert_not_awaited()
    module.async_attach_trigger.assert_not_awaited()


async def test_automation_with_integration_without_device_trigger(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test device trigger with integration without device trigger support."""
    mock_integration(hass, MockModule(domain="test"))
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {
                    "platform": "device",
                    "device_id": "none",
                    "domain": "test",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    assert (
        "Integration 'test' does not support device automation triggers" in caplog.text
    )


BAD_AUTOMATIONS = [
    (
        {"device_id": "very_unique", "domain": "light"},
        "required key not provided at '{path}entity_id'",
    ),
    (
        {"device_id": "wrong", "domain": "light"},
        "Unknown device 'wrong'",
    ),
    (
        {"device_id": "wrong"},
        "required key not provided at '{path}domain'",
    ),
    (
        {"device_id": "wrong", "domain": "light"},
        "Unknown device 'wrong'",
    ),
    (
        {"device_id": "very_unique", "domain": "light"},
        "required key not provided at '{path}entity_id'",
    ),
    (
        {"device_id": "very_unique", "domain": "light", "entity_id": "wrong"},
        "Unknown entity 'wrong'",
    ),
    (
        {"device_id": "", "domain": ""},
        "required value is empty at '{path}device_id'",
    ),
    (
        {"device_id": "", "domain": "light"},
        "required value is empty at '{path}device_id'",
    ),
    (
        {"device_id": "very_unique", "domain": ""},
        "required value is empty at '{path}domain'",
    ),
]

BAD_CONDITIONS = [
    *BAD_AUTOMATIONS,
    ({"domain": "light"}, "required key not provided at '{path}device_id'"),
]

BAD_TRIGGERS = [
    (
        {"device_id": "very_unique", "domain": "light"},
        "expected type to be one of",
    ),
    (
        {"device_id": "wrong", "domain": "light"},
        "Unknown device 'wrong'",
    ),
    (
        {"device_id": "wrong"},
        "required key not provided at '{path}domain'",
    ),
    (
        {"device_id": "very_unique", "domain": "light", "entity_id": "wrong"},
        "Unknown entity 'wrong'",
    ),
    ({"domain": "light"}, "required key not provided at '{path}device_id'"),
    (
        {"device_id": "", "domain": ""},
        "required value is empty at '{path}device_id'",
    ),
    (
        {"device_id": "", "domain": "light"},
        "required value is empty at '{path}device_id'",
    ),
    (
        {"device_id": "very_unique", "domain": ""},
        "required value is empty at '{path}domain'",
    ),
]


_ENABLED_PARAMS = [
    pytest.param({}, True, id="no_enabled"),
    pytest.param({"enabled": True}, True, id="enabled_true"),
    pytest.param({"enabled": False}, False, id="enabled_false"),
    pytest.param({"enabled": "{{ true }}"}, True, id="enabled_template_true"),
    pytest.param({"enabled": "{{ false }}"}, False, id="enabled_template_false"),
]


@pytest.mark.parametrize(("enabled_config", "enabled"), _ENABLED_PARAMS)
async def test_automation_with_device_action_enabled(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    enabled_config: ConfigType,
    enabled: bool,
) -> None:
    """Test the enabled option of a device action."""
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "light", "test", "5678", device_id=device_entry.id
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "action": [
                    {
                        "device_id": device_entry.id,
                        "domain": "light",
                        "entity_id": entity_entry.id,
                        "type": "turn_on",
                        **enabled_config,
                    },
                    {"service": "test.automation"},
                ],
            }
        },
    )
    assert hass.states.get("automation.hello").state == STATE_ON

    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()

    assert [(call.domain, call.service) for call in service_calls] == [
        *[("light", "turn_on")] * int(enabled),
        ("test", "automation"),
    ]


@pytest.mark.parametrize(("enabled_config", "enabled"), _ENABLED_PARAMS)
@pytest.mark.parametrize(
    "condition_key",
    [
        pytest.param("condition", id="condition"),
        pytest.param("action", id="condition_action"),
    ],
)
async def test_automation_with_device_condition_enabled(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    condition_key: str,
    enabled_config: ConfigType,
    enabled: bool,
) -> None:
    """Test the enabled option of a device condition."""
    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry = entity_registry.async_get_or_create(
        "light", "test", "5678", device_id=device_entry.id
    )
    hass.states.async_set(entity_entry.entity_id, STATE_OFF)

    config: dict[str, Any] = {
        "alias": "hello",
        "trigger": {"platform": "event", "event_type": "test_event1"},
        "condition": [],
        "action": [{"service": "test.automation"}],
    }
    config[condition_key].insert(
        0,
        {
            "condition": "device",
            "device_id": device_entry.id,
            "domain": "light",
            "entity_id": entity_entry.id,
            "type": "is_on",
            **enabled_config,
        },
    )
    assert await async_setup_component(
        hass, automation.DOMAIN, {automation.DOMAIN: config}
    )
    assert hass.states.get("automation.hello").state == STATE_ON

    # The condition is false, the action only runs if the condition is disabled
    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(service_calls) == int(not enabled)

    hass.states.async_set(entity_entry.entity_id, STATE_ON)
    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(service_calls) == int(not enabled) + 1


@patch("homeassistant.helpers.device_registry.DeviceEntry", MockDeviceEntry)
@pytest.mark.parametrize(("action", "expected_error"), BAD_AUTOMATIONS)
async def test_automation_with_bad_action(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    action: dict[str, str],
    expected_error: str,
) -> None:
    """Test automation with bad device action."""
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "action": action,
            }
        },
    )

    assert expected_error.format(path="action.") in caplog.text


@patch("homeassistant.helpers.device_registry.DeviceEntry", MockDeviceEntry)
@pytest.mark.parametrize(("condition", "expected_error"), BAD_CONDITIONS)
async def test_automation_with_bad_condition_action(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    condition: dict[str, str],
    expected_error: str,
) -> None:
    """Test automation with bad device action."""
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "action": {"condition": "device"} | condition,
            }
        },
    )

    assert expected_error.format(path="action.") in caplog.text


@patch("homeassistant.helpers.device_registry.DeviceEntry", MockDeviceEntry)
@pytest.mark.parametrize(("condition", "expected_error"), BAD_CONDITIONS)
async def test_automation_with_bad_condition(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    condition: dict[str, str],
    expected_error: str,
) -> None:
    """Test automation with bad device condition."""
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "condition": {"condition": "device"} | condition,
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    assert expected_error.format(path="condition.") in caplog.text


async def test_automation_with_sub_condition(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test automation with device condition under and/or conditions."""
    LIGHT_DOMAIN = "light"

    config_entry = MockConfigEntry(domain="test", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    entity_entry1 = entity_registry.async_get_or_create(
        "fake_integration", "test", "0001", device_id=device_entry.id
    )
    entity_entry2 = entity_registry.async_get_or_create(
        "fake_integration", "test", "0002", device_id=device_entry.id
    )

    hass.states.async_set(entity_entry1.entity_id, STATE_ON)
    hass.states.async_set(entity_entry2.entity_id, STATE_OFF)

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {"platform": "event", "event_type": "test_event1"},
                    "condition": [
                        {
                            "condition": "and",
                            "conditions": [
                                {
                                    "condition": "device",
                                    "domain": LIGHT_DOMAIN,
                                    "device_id": device_entry.id,
                                    "entity_id": entity_entry1.id,
                                    "type": "is_on",
                                },
                                {
                                    "condition": "device",
                                    "domain": LIGHT_DOMAIN,
                                    "device_id": device_entry.id,
                                    "entity_id": entity_entry2.id,
                                    "type": "is_on",
                                },
                            ],
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "and {{ trigger.platform }}"
                                " - {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
                {
                    "trigger": {"platform": "event", "event_type": "test_event1"},
                    "condition": [
                        {
                            "condition": "or",
                            "conditions": [
                                {
                                    "condition": "device",
                                    "domain": LIGHT_DOMAIN,
                                    "device_id": device_entry.id,
                                    "entity_id": entity_entry1.id,
                                    "type": "is_on",
                                },
                                {
                                    "condition": "device",
                                    "domain": LIGHT_DOMAIN,
                                    "device_id": device_entry.id,
                                    "entity_id": entity_entry2.id,
                                    "type": "is_on",
                                },
                            ],
                        }
                    ],
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": (
                                "or {{ trigger.platform }}"
                                " - {{ trigger.event.event_type }}"
                            )
                        },
                    },
                },
            ]
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_entry1.entity_id).state == STATE_ON
    assert hass.states.get(entity_entry2.entity_id).state == STATE_OFF
    assert len(service_calls) == 0

    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["some"] == "or event - test_event1"

    hass.states.async_set(entity_entry1.entity_id, STATE_OFF)
    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(service_calls) == 1

    hass.states.async_set(entity_entry2.entity_id, STATE_ON)
    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == "or event - test_event1"

    hass.states.async_set(entity_entry1.entity_id, STATE_ON)
    hass.bus.async_fire("test_event1")
    await hass.async_block_till_done()
    assert len(service_calls) == 4
    assert [service_calls[2].data["some"], service_calls[3].data["some"]] == unordered(
        ["or event - test_event1", "and event - test_event1"]
    )


@patch("homeassistant.helpers.device_registry.DeviceEntry", MockDeviceEntry)
@pytest.mark.parametrize(("condition", "expected_error"), BAD_CONDITIONS)
async def test_automation_with_bad_sub_condition(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    condition: dict[str, str],
    expected_error: str,
) -> None:
    """Test automation with bad device condition under and/or conditions."""
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "event", "event_type": "test_event1"},
                "condition": {
                    "condition": "and",
                    "conditions": [{"condition": "device"} | condition],
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    assert expected_error.format(path="condition.conditions[0].") in caplog.text


@patch("homeassistant.helpers.device_registry.DeviceEntry", MockDeviceEntry)
@pytest.mark.parametrize(("trigger", "expected_error"), BAD_TRIGGERS)
async def test_automation_with_bad_trigger(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    trigger: dict[str, str],
    expected_error: str,
) -> None:
    """Test automation with bad device trigger."""
    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {"platform": "device"} | trigger,
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    assert expected_error.format(path="trigger.") in caplog.text


async def test_websocket_device_not_found(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test calling command with unknown device."""
    await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "device_automation/action/list", "device_id": "non-existing"}
    )
    msg = await client.receive_json()

    assert msg["id"] == 1
    assert not msg["success"]
    assert msg["error"] == {"code": "not_found", "message": "Device not found"}


async def test_automation_with_unknown_device(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, fake_integration
) -> None:
    """Test device automation with a trigger with an unknown device."""

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_trigger"]
    module.async_validate_trigger_config = AsyncMock()

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {
                    "platform": "device",
                    "device_id": "no_such_device",
                    "domain": "fake_integration",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    module.async_validate_trigger_config.assert_not_awaited()
    assert (
        "Automation with alias 'hello' failed to setup triggers and has been disabled: "
        "Unknown device 'no_such_device'" in caplog.text
    )


async def test_automation_with_device_wrong_domain(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    fake_integration,
) -> None:
    """Test device automation where the device doesn't have the right config entry."""

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_trigger"]
    module.async_validate_trigger_config = AsyncMock()

    source_config_entry = MockConfigEntry(domain="not_fake_integration")
    source_config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=source_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {
                    "platform": "device",
                    "device_id": device_entry.id,
                    "domain": "fake_integration",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    module.async_validate_trigger_config.assert_not_awaited()
    assert (
        "Automation with alias 'hello' failed to setup triggers and has been disabled: "
        f"Device '{device_entry.id}' has no config entry from domain 'fake_integration'"
        in caplog.text
    )


async def test_automation_with_device_component_not_loaded(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    device_registry: dr.DeviceRegistry,
    fake_integration,
) -> None:
    """Test device automation where the device's config entry is not loaded."""

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_trigger"]
    module.async_validate_trigger_config = AsyncMock()
    module.async_attach_trigger = AsyncMock()

    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "hello",
                "trigger": {
                    "platform": "device",
                    "device_id": device_entry.id,
                    "domain": "fake_integration",
                },
                "action": {"service": "test.automation", "entity_id": "hello.world"},
            }
        },
    )

    module.async_validate_trigger_config.assert_not_awaited()


@pytest.mark.parametrize(
    "exc",
    [
        IntegrationNotFound("test"),
        RequirementsNotFound("test", []),
        ImportError("test"),
    ],
)
async def test_async_get_device_automations_platform_reraises_exceptions(
    hass: HomeAssistant, exc: Exception
) -> None:
    """Test InvalidDeviceAutomationConfig is raised when get_integration fails."""
    await async_setup_component(hass, DOMAIN, {})
    with (
        patch(
            "homeassistant.components.device_automation.async_get_integration_with_requirements",
            side_effect=exc,
        ),
        pytest.raises(InvalidDeviceAutomationConfig),
    ):
        await device_automation.async_get_device_automation_platform(
            hass, "test", device_automation.DeviceAutomationType.TRIGGER
        )


COMPOSITE_ID = "composite0000000000000000000000"


@pytest.mark.parametrize("load_registries", [False])
async def test_device_automation_resolves_legacy_id(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """A device automation legacy id resolves to the split owning its domain's entry.

    Automations for an entity platform domain are left as the composite id, which the
    restored composite device and async_entries_for_device handle directly.
    """
    entry_a = MockConfigEntry(domain="domain_a")
    entry_a.add_to_hass(hass)
    entry_b = MockConfigEntry(domain="domain_b")
    entry_b.add_to_hass(hass)
    hass_storage[dr.STORAGE_KEY] = {
        "version": 1,
        "minor_version": 10,
        "data": {
            "devices": [
                {
                    "area_id": "area_1",
                    "config_entries": [entry_a.entry_id, entry_b.entry_id],
                    "config_entries_subentries": {
                        entry_a.entry_id: [None],
                        entry_b.entry_id: [None],
                    },
                    "configuration_url": None,
                    "connections": [["mac", "12:34:56:ab:cd:ef"]],
                    "created_at": "1970-01-01T00:00:00+00:00",
                    "disabled_by": None,
                    "entry_type": None,
                    "hw_version": None,
                    "id": COMPOSITE_ID,
                    "identifiers": [["domain_a", "1"], ["domain_b", "1"]],
                    "labels": ["lab"],
                    "manufacturer": "man",
                    "model": "mod",
                    "name": "composite",
                    "model_id": None,
                    "modified_at": "1970-01-01T00:00:00+00:00",
                    "name_by_user": "custom name",
                    "primary_config_entry": entry_a.entry_id,
                    "serial_number": "SERIAL",
                    "sw_version": None,
                    "via_device_id": None,
                }
            ],
            "deleted_devices": [],
        },
    }

    dr.async_setup(hass)
    await dr.async_load(hass)
    await er.async_load(hass)
    await ar.async_load(hass)
    device_registry = dr.async_get(hass)  # pylint: disable=home-assistant-tests-registry-fixtures
    entity_registry = er.async_get(hass)  # pylint: disable=home-assistant-tests-registry-fixtures
    by_entry = {
        d.config_entry_id: d.id
        for d in device_registry.async_get_devices_for_composite_device_id(COMPOSITE_ID)
    }

    # A config-entry domain resolves to the split owning that domain's config entry
    assert (
        _resolve_device_id(hass, COMPOSITE_ID, "domain_a") == by_entry[entry_a.entry_id]
    )
    assert (
        _resolve_device_id(hass, COMPOSITE_ID, "domain_b") == by_entry[entry_b.entry_id]
    )

    # An entity platform domain is left unresolved, even when a split has such entities
    entity_registry.async_get_or_create(
        "light",
        "domain_a",
        "unique",
        config_entry=entry_a,
        device_id=by_entry[entry_a.entry_id],
    )
    assert _resolve_device_id(hass, COMPOSITE_ID, "light") == COMPOSITE_ID

    # An unknown domain is returned unchanged
    assert _resolve_device_id(hass, COMPOSITE_ID, "not_present") == COMPOSITE_ID


async def test_validate_config_rewrites_composite_device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    fake_integration: None,
) -> None:
    """Validating a device automation rewrites a composite id to its domain's split."""
    fake_entry = MockConfigEntry(domain="fake_integration")
    fake_entry.add_to_hass(hass)
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    device_fake = device_registry.async_get_or_create(
        config_entry_id=fake_entry.entry_id, identifiers={("fake_integration", "1")}
    )
    device_other = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id, identifiers={("other", "1")}
    )
    entity = entity_registry.async_get_or_create(
        "light", "fake_integration", "u", device_id=device_fake.id
    )
    old_id = "composite00000000000000000000ab"
    # Simulate a migration split: both devices carry the pre-migration composite id
    device_registry._devices[device_fake.id] = attr.evolve(
        device_fake, composite_device_id=old_id
    )
    device_registry._devices[device_other.id] = attr.evolve(
        device_other, composite_device_id=old_id
    )
    assert old_id not in device_registry._devices

    validated = await async_validate_device_automation_config(
        hass,
        {
            "platform": "device",
            "domain": "fake_integration",
            "device_id": old_id,
            "entity_id": entity.entity_id,
            "type": "turned_on",
        },
        probatio.Schema(
            {probatio.Required("device_id"): str, probatio.Required("domain"): str},
            extra=probatio.ALLOW_EXTRA,
        ),
        DeviceAutomationType.TRIGGER,
    )
    assert validated["device_id"] == device_fake.id


@pytest.mark.parametrize(
    ("validator", "base_config"),
    [
        pytest.param(
            device_trigger.async_validate_trigger_config,
            {"platform": "device"},
            id="trigger",
        ),
        pytest.param(
            device_condition.DeviceCondition.async_validate_complete_config,
            {"condition": "device"},
            id="condition",
        ),
        pytest.param(device_action.async_validate_action_config, {}, id="action"),
    ],
)
@pytest.mark.parametrize(
    ("config", "path"),
    [
        pytest.param(
            {"device_id": "", "domain": ""},
            ["device_id"],
            id="empty_device_id_and_domain",
        ),
        pytest.param(
            {"device_id": "", "domain": "light"}, ["device_id"], id="empty_device_id"
        ),
        pytest.param(
            {"device_id": "abc123", "domain": ""}, ["domain"], id="empty_domain"
        ),
    ],
)
async def test_validate_config_empty_device_id_or_domain(
    hass: HomeAssistant,
    validator: Callable[[HomeAssistant, ConfigType], Awaitable[ConfigType]],
    base_config: ConfigType,
    config: ConfigType,
    path: list[str],
) -> None:
    """Test an empty device ID or domain is reported as an empty required value."""
    with pytest.raises(probatio.RequiredFieldInvalid) as excinfo:
        await validator(hass, base_config | config)

    assert excinfo.value.error_message == "required value is empty"
    assert excinfo.value.path == path
    assert excinfo.value.code == "required"


@pytest.mark.parametrize(
    ("validator", "base_config"),
    [
        pytest.param(
            device_trigger.async_validate_trigger_config,
            {"platform": "device"},
            id="trigger",
        ),
        pytest.param(
            device_condition.DeviceCondition.async_validate_complete_config,
            {"condition": "device"},
            id="condition",
        ),
        pytest.param(device_action.async_validate_action_config, {}, id="action"),
    ],
)
@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param(1, id="int"),
        pytest.param(-1, id="negative_int"),
        pytest.param(True, id="bool"),
        pytest.param(["light.kitchen"], id="list"),
        pytest.param({"light": "kitchen"}, id="dict"),
    ],
)
async def test_validate_config_non_string_entity_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    validator: Callable[[HomeAssistant, ConfigType], Awaitable[ConfigType]],
    base_config: ConfigType,
    entity_id: Any,
) -> None:
    """Test a non-string entity ID is a validation error."""
    config_entry = MockConfigEntry(domain="fake_integration")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    with pytest.raises(probatio.TypeInvalid) as excinfo:
        await validator(
            hass,
            base_config
            | {
                "device_id": device.id,
                "domain": "light",
                "entity_id": entity_id,
                "type": "turned_on",
            },
        )

    assert excinfo.value.error_message == "expected str"
    assert excinfo.value.path == ["entity_id"]
    assert excinfo.value.code == "type"


def _mock_device_trigger_platform(hass: HomeAssistant, domain: str) -> None:
    """Mock a device_trigger platform returning one trigger for the queried device."""

    async def _async_get_triggers(
        hass: HomeAssistant, device_id: str
    ) -> list[dict[str, str]]:
        """List device triggers."""
        return [
            {
                "platform": "device",
                "domain": domain,
                "type": "changed_states",
                "device_id": device_id,
            }
        ]

    mock_platform(
        hass,
        f"{domain}.device_trigger",
        Mock(async_get_triggers=_async_get_triggers, spec=["async_get_triggers"]),
    )


async def test_async_get_device_automations_composite_device(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test a composite id is queried for the domains of all its splits' config entries.

    A split device is queried only for the domain of its own config entry.
    """
    await async_setup_component(hass, DOMAIN, {})
    entry_a = MockConfigEntry(domain="domain_a")
    entry_a.add_to_hass(hass)
    entry_b = MockConfigEntry(domain="domain_b")
    entry_b.add_to_hass(hass)
    _mock_device_trigger_platform(hass, "domain_a")
    _mock_device_trigger_platform(hass, "domain_b")

    device_a = device_registry.async_get_or_create(
        config_entry_id=entry_a.entry_id, identifiers={("domain_a", "1")}
    )
    device_b = device_registry.async_get_or_create(
        config_entry_id=entry_b.entry_id, identifiers={("domain_b", "1")}
    )
    # Simulate a migration split: both devices carry the pre-migration composite id
    device_registry._devices[device_a.id] = attr.evolve(
        device_a, composite_device_id=COMPOSITE_ID
    )
    device_registry._devices[device_b.id] = attr.evolve(
        device_b, composite_device_id=COMPOSITE_ID
    )
    assert device_registry.async_get(COMPOSITE_ID).is_composite_device is True
    assert device_registry.async_get(device_a.id).is_composite_device is False

    result = await device_automation.async_get_device_automations(
        hass,
        device_automation.DeviceAutomationType.TRIGGER,
        [COMPOSITE_ID, device_a.id],
    )

    # Results are keyed by the requested ids, the composite id included
    assert set(result) == {COMPOSITE_ID, device_a.id}
    # The composite is queried for both of its splits' config entry domains
    assert result[COMPOSITE_ID] == unordered(
        [
            {
                "platform": "device",
                "domain": "domain_a",
                "type": "changed_states",
                "device_id": COMPOSITE_ID,
                "metadata": {},
            },
            {
                "platform": "device",
                "domain": "domain_b",
                "type": "changed_states",
                "device_id": COMPOSITE_ID,
                "metadata": {},
            },
        ]
    )
    # A split is queried for its own config entry domain only
    assert result[device_a.id] == [
        {
            "platform": "device",
            "domain": "domain_a",
            "type": "changed_states",
            "device_id": device_a.id,
            "metadata": {},
        }
    ]
