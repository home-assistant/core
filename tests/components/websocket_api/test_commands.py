"""Tests for WebSocket API commands."""

import asyncio
from collections.abc import Callable, Generator
from copy import copy, deepcopy
import io
import logging
import math
from typing import Any
from unittest.mock import ANY, AsyncMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockEntity,
    MockEntityPlatform,
    MockGroup,
    MockModule,
    MockUser,
    async_fire_time_changed,
    async_mock_service,
    mock_device_registry,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.typing import (
    ClientSessionGenerator,
    MockHAClientWebSocket,
    WebSocketGenerator,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant import loader
from homeassistant.auth.permissions.models import PermissionLookup
from homeassistant.components.device_automation import (
    InvalidDeviceAutomationConfig,
    toggle_entity,
)
from homeassistant.components.group import DOMAIN as GROUP_DOMAIN
from homeassistant.components.light import LightEntityFeature
from homeassistant.components.logger import DOMAIN as LOGGER_DOMAIN
from homeassistant.components.websocket_api import DOMAIN, const
from homeassistant.components.websocket_api.auth import (
    TYPE_AUTH,
    TYPE_AUTH_OK,
    TYPE_AUTH_REQUIRED,
)
from homeassistant.components.websocket_api.automation import (
    AUTOMATION_COMPONENT_LOOKUP_CACHE,
    _get_automation_component_lookup_table,
)
from homeassistant.components.websocket_api.commands import (
    ALL_CONDITION_DESCRIPTIONS_JSON_CACHE,
    ALL_SERVICE_DESCRIPTIONS_JSON_CACHE,
    ALL_TRIGGER_DESCRIPTIONS_JSON_CACHE,
)
from homeassistant.components.websocket_api.const import FEATURE_COALESCE_MESSAGES, URL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EXTERNAL_URL, EntityCategory
from homeassistant.core import (
    Context,
    HomeAssistant,
    ServiceCall,
    State,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
    system_state,
    trace,
)
from homeassistant.helpers.bootstrap_progress import (
    BootstrapIntegrationsProgress,
    BootstrapPhase,
    BootstrapProgress,
    _async_set_bootstrap_progress_source,
)
from homeassistant.helpers.event import (
    TrackTemplateResultInfo,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.loader import Integration, async_get_integration
from homeassistant.setup import async_set_domains_to_be_loaded, async_setup_component
from homeassistant.util.json import json_loads
from homeassistant.util.thread import ThreadWithException
from homeassistant.util.yaml.loader import JSON_TYPE, parse_yaml

STATE_KEY_SHORT_NAMES = {
    "entity_id": "e",
    "state": "s",
    "last_changed": "lc",
    "last_updated": "lu",
    "context": "c",
    "attributes": "a",
}
STATE_KEY_LONG_NAMES = {v: k for k, v in STATE_KEY_SHORT_NAMES.items()}


@pytest.fixture
def fake_integration(hass: HomeAssistant):
    """Set up a mock integration with device automation support."""
    DOMAIN = "fake_integration"

    hass.config.components.add(DOMAIN)

    mock_platform(
        hass,
        f"{DOMAIN}.device_action",
        Mock(
            ACTION_SCHEMA=toggle_entity.ACTION_SCHEMA.extend(
                {probatio.Required("domain"): DOMAIN}
            ),
            spec=["ACTION_SCHEMA"],
        ),
    )


@pytest.fixture
async def target_entities(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
):
    """Fixture to create targets and entities used in target-based tests.

    The list of created entities, areas, labels, and devices can be found in the
    assertions at the end.
    """
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    kitchen_area = area_registry.async_create("Kitchen")
    living_room_area = area_registry.async_create("Living Room")
    label_area = area_registry.async_create("Bathroom")
    garage_area = area_registry.async_create("Garage")
    label1 = label_registry.async_create("Label 1")
    label2 = label_registry.async_create("Label 2")
    label3 = label_registry.async_create("Label 3")

    area_registry.async_update(label_area.id, labels={label1.label_id})

    device1 = dr.DeviceEntry(
        config_entry_id=config_entry.entry_id,
        id="device1",
        identifiers={("test", "device1")},
    )
    device2 = dr.DeviceEntry(
        config_entry_id=config_entry.entry_id,
        id="device2",
        identifiers={("test", "device2")},
    )
    area_device = dr.DeviceEntry(
        config_entry_id=config_entry.entry_id,
        id="area_device",
        identifiers={("test", "device3")},
        area_id=kitchen_area.id,
    )
    label2_device = dr.DeviceEntry(
        config_entry_id=config_entry.entry_id,
        id="label_device",
        identifiers={("test", "device4")},
        labels={label2.label_id},
    )
    diag_only_device = dr.DeviceEntry(
        config_entry_id=config_entry.entry_id,
        id="diag_only_device",
        identifiers={("test", "device5")},
        area_id=garage_area.id,
        labels={label3.label_id},
    )
    mock_device_registry(
        hass,
        {
            device1.id: device1,
            device2.id: device2,
            area_device.id: area_device,
            label2_device.id: label2_device,
            diag_only_device.id: diag_only_device,
        },
    )

    # Create entities
    not_registry_light = MockEntity(entity_id="light.not_registry")
    device1_light = MockEntity(
        entity_id="light.test1",
        unique_id="test1",
        device_info=dr.DeviceInfo(identifiers=device1.identifiers),
    )
    label_device_light = MockEntity(
        entity_id="light.test4",
        unique_id="test4",
        device_info=dr.DeviceInfo(identifiers=label2_device.identifiers),
    )
    area_light = MockEntity(entity_id="light.test6", unique_id="test6")

    light_platform = MockEntityPlatform(hass, domain="light", platform_name="test")
    light_platform.config_entry = config_entry
    await light_platform.async_add_entities(
        [not_registry_light, device1_light, label_device_light, area_light]
    )
    assert entity_registry.async_get(not_registry_light.entity_id) is None

    device1_switch = MockEntity(
        entity_id="switch.test2",
        unique_id="test2",
        device_info=dr.DeviceInfo(identifiers=device1.identifiers),
    )
    area_device_switch = MockEntity(
        entity_id="switch.test5",
        unique_id="test5",
        device_info=dr.DeviceInfo(identifiers=area_device.identifiers),
    )
    switch_platform = MockEntityPlatform(hass, domain="switch", platform_name="test")
    switch_platform.config_entry = config_entry
    await switch_platform.async_add_entities([device1_switch, area_device_switch])

    area_device_diagnostic_sensor = MockEntity(
        entity_id="sensor.test7",
        unique_id="test7",
        device_info=dr.DeviceInfo(identifiers=area_device.identifiers),
        entity_category=EntityCategory.DIAGNOSTIC,
    )
    label2_device_config_sensor = MockEntity(
        entity_id="sensor.test8",
        unique_id="test8",
        device_info=dr.DeviceInfo(identifiers=label2_device.identifiers),
        entity_category=EntityCategory.CONFIG,
    )
    diag_only_device_sensor = MockEntity(
        entity_id="sensor.test9",
        unique_id="test9",
        device_info=dr.DeviceInfo(identifiers=diag_only_device.identifiers),
        entity_category=EntityCategory.DIAGNOSTIC,
    )
    sensor_platform = MockEntityPlatform(hass, domain="sensor", platform_name="test")
    sensor_platform.config_entry = config_entry
    await sensor_platform.async_add_entities(
        [
            area_device_diagnostic_sensor,
            label2_device_config_sensor,
            diag_only_device_sensor,
        ]
    )

    component1_light = MockEntity(
        entity_id="light.component1_light", unique_id="component1_light"
    )
    component1_flash_light = MockEntity(
        entity_id="light.component1_flash_light",
        unique_id="component1_flash_light",
        supported_features=LightEntityFeature.FLASH,
    )
    component1_effect_flash_light = MockEntity(
        entity_id="light.component1_effect_flash_light",
        unique_id="component1_effect_flash_light",
        supported_features=LightEntityFeature.EFFECT | LightEntityFeature.FLASH,
    )
    component1_flash_transition_light = MockEntity(
        entity_id="light.component1_flash_transition_light",
        unique_id="component1_flash_transition_light",
        supported_features=LightEntityFeature.FLASH | LightEntityFeature.TRANSITION,
    )

    component1_light_platform = MockEntityPlatform(
        hass, domain="light", platform_name="component1"
    )
    component1_light_platform.config_entry = config_entry
    await component1_light_platform.async_add_entities(
        [
            component1_light,
            component1_flash_light,
            component1_effect_flash_light,
            component1_flash_transition_light,
        ]
    )

    label_component1_switch = MockEntity(
        entity_id="switch.component1_switch", unique_id="component1_switch"
    )

    component1_switch_platform = MockEntityPlatform(
        hass, domain="switch", platform_name="component1"
    )
    component1_switch_platform.config_entry = config_entry
    await component1_switch_platform.async_add_entities([label_component1_switch])

    device2_component1_sensor = MockEntity(
        entity_id="sensor.component1_sensor",
        unique_id="component1_sensor",
        device_class="illuminance",
        device_info=dr.DeviceInfo(identifiers=device2.identifiers),
    )
    component1_sensor_platform = MockEntityPlatform(
        hass, domain="sensor", platform_name="component1"
    )
    component1_sensor_platform.config_entry = config_entry
    await component1_sensor_platform.async_add_entities([device2_component1_sensor])

    # Associate entities with areas and labels
    entity_registry.async_update_entity(
        area_light.entity_id, area_id=living_room_area.id
    )
    entity_registry.async_update_entity(
        label_component1_switch.entity_id, labels={label1.label_id}
    )

    assert set(hass.states.async_entity_ids()) == {
        "light.not_registry",
        "light.test1",
        "light.test4",
        "light.test6",
        "switch.test2",
        "switch.test5",
        "sensor.test7",
        "sensor.test8",
        "sensor.test9",
        "light.component1_light",
        "light.component1_flash_light",
        "light.component1_effect_flash_light",
        "light.component1_flash_transition_light",
        "switch.component1_switch",
        "sensor.component1_sensor",
    }
    assert set(label_registry.labels) == {"label_1", "label_2", "label_3"}
    assert set(area_registry.areas) == {"kitchen", "living_room", "bathroom", "garage"}
    # pylint: disable-next=home-assistant-tests-registry-fixtures
    assert {device.id for device in dr.async_get(hass).devices} == {
        "device1",
        "device2",
        "area_device",
        "label_device",
        "diag_only_device",
    }


def _apply_entities_changes(state_dict: dict, change_dict: dict) -> None:
    """Apply a diff set to a dict.

    Port of the client side merging
    """
    additions = change_dict.get("+", {})
    if "lc" in additions:
        additions["lu"] = additions["lc"]
    if attributes := additions.pop("a", None):
        state_dict["attributes"].update(attributes)
    if context := additions.pop("c", None):
        if isinstance(context, str):
            state_dict["context"]["id"] = context
        else:
            state_dict["context"].update(context)
    for k, v in additions.items():
        state_dict[STATE_KEY_LONG_NAMES[k]] = v
    for key, items in change_dict.get("-", {}).items():
        for item in items:
            del state_dict[STATE_KEY_LONG_NAMES[key]][item]


def _assert_extract_from_target_command_result(
    msg: dict[str, Any],
    entities: set[str] | None = None,
    devices: set[str] | None = None,
    areas: set[str] | None = None,
    missing_devices: set[str] | None = None,
    missing_areas: set[str] | None = None,
    missing_labels: set[str] | None = None,
    missing_floors: set[str] | None = None,
) -> None:
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    result = msg["result"]
    assert set(result["referenced_entities"]) == (entities or set())
    assert set(result["referenced_devices"]) == (devices or set())
    assert set(result["referenced_areas"]) == (areas or set())
    assert set(result["missing_devices"]) == (missing_devices or set())
    assert set(result["missing_areas"]) == (missing_areas or set())
    assert set(result["missing_floors"]) == (missing_floors or set())
    assert set(result["missing_labels"]) == (missing_labels or set())


async def test_fire_event(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test fire event command."""
    runs = []

    async def event_handler(event):
        runs.append(event)

    hass.bus.async_listen_once("event_type_test", event_handler)

    await websocket_client.send_json_auto_id(
        {
            "type": "fire_event",
            "event_type": "event_type_test",
            "event_data": {"hello": "world"},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    assert len(runs) == 1

    assert runs[0].event_type == "event_type_test"
    assert runs[0].data == {"hello": "world"}


async def test_fire_event_without_data(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test fire event command."""
    runs = []

    async def event_handler(event):
        runs.append(event)

    hass.bus.async_listen_once("event_type_test", event_handler)

    await websocket_client.send_json_auto_id(
        {
            "type": "fire_event",
            "event_type": "event_type_test",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    assert len(runs) == 1

    assert runs[0].event_type == "event_type_test"
    assert runs[0].data == {}


async def test_call_service(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test call service command."""
    calls = async_mock_service(hass, "domain_test", "test_service")

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "test_service",
            "service_data": {"hello": "world"},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    assert len(calls) == 1
    call = calls[0]

    assert call.domain == "domain_test"
    assert call.service == "test_service"
    assert call.data == {"hello": "world"}
    assert call.context.as_dict() == msg["result"]["context"]


async def test_return_response_error(hass: HomeAssistant, websocket_client) -> None:
    """Test return_response=True errors when service has no response."""
    hass.services.async_register(
        "domain_test", "test_service_with_no_response", lambda x: None
    )
    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "test_service_with_no_response",
            "service_data": {"hello": "world"},
            "return_response": True,
        },
    )
    msg = await websocket_client.receive_json()

    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == "service_validation_error"


@pytest.mark.parametrize("command", ["call_service", "call_service_action"])
async def test_call_service_blocking(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket, command
) -> None:
    """Test call service commands block, except for homeassistant restart / stop."""
    async_mock_service(
        hass,
        "domain_test",
        "test_service",
        response={"hello": "world"},
        supports_response=SupportsResponse.OPTIONAL,
    )
    with patch(
        "homeassistant.core.ServiceRegistry.async_call", autospec=True
    ) as mock_call:
        mock_call.return_value = {"foo": "bar"}
        await websocket_client.send_json_auto_id(
            {
                "type": "call_service",
                "domain": "domain_test",
                "service": "test_service",
                "service_data": {"hello": "world"},
                "return_response": True,
            },
        )
        msg = await websocket_client.receive_json()

    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["response"] == {"foo": "bar"}
    mock_call.assert_called_once_with(
        ANY,
        "domain_test",
        "test_service",
        {"hello": "world"},
        blocking=True,
        context=ANY,
        target=ANY,
        return_response=True,
    )

    with patch(
        "homeassistant.core.ServiceRegistry.async_call", autospec=True
    ) as mock_call:
        mock_call.return_value = None
        await websocket_client.send_json_auto_id(
            {
                "type": "call_service",
                "domain": "domain_test",
                "service": "test_service",
                "service_data": {"hello": "world"},
            },
        )
        msg = await websocket_client.receive_json()

    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    mock_call.assert_called_once_with(
        ANY,
        "domain_test",
        "test_service",
        {"hello": "world"},
        blocking=True,
        context=ANY,
        target=ANY,
        return_response=False,
    )

    async_mock_service(hass, "homeassistant", "test_service")
    with patch(
        "homeassistant.core.ServiceRegistry.async_call", autospec=True
    ) as mock_call:
        mock_call.return_value = None
        await websocket_client.send_json_auto_id(
            {
                "type": "call_service",
                "domain": "homeassistant",
                "service": "test_service",
            },
        )
        msg = await websocket_client.receive_json()

    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    mock_call.assert_called_once_with(
        ANY,
        "homeassistant",
        "test_service",
        ANY,
        blocking=True,
        context=ANY,
        target=ANY,
        return_response=False,
    )

    async_mock_service(hass, "homeassistant", "restart")
    with patch(
        "homeassistant.core.ServiceRegistry.async_call", autospec=True
    ) as mock_call:
        mock_call.return_value = None
        await websocket_client.send_json_auto_id(
            {
                "type": "call_service",
                "domain": "homeassistant",
                "service": "restart",
            },
        )
        msg = await websocket_client.receive_json()

    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    mock_call.assert_called_once_with(
        ANY,
        "homeassistant",
        "restart",
        ANY,
        blocking=True,
        context=ANY,
        target=ANY,
        return_response=False,
    )


async def test_call_service_target(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test call service command with target."""
    calls = async_mock_service(hass, "domain_test", "test_service")

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "test_service",
            "service_data": {"hello": "world"},
            "target": {
                "entity_id": ["entity.one", "entity.two"],
                "device_id": "deviceid",
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    assert len(calls) == 1
    call = calls[0]

    assert call.domain == "domain_test"
    assert call.service == "test_service"
    assert call.data == {
        "hello": "world",
        "entity_id": ["entity.one", "entity.two"],
        "device_id": ["deviceid"],
    }
    assert call.context.as_dict() == msg["result"]["context"]


async def test_call_service_target_template(
    hass: HomeAssistant, websocket_client
) -> None:
    """Test call service command with target does not allow template."""
    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "test_service",
            "service_data": {"hello": "world"},
            "target": {
                "entity_id": "{{ 1 }}",
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_INVALID_FORMAT


async def test_call_service_not_found(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test call service command."""
    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "test_service",
            "service_data": {"hello": "world"},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_NOT_FOUND
    assert msg["error"]["message"] == "Service domain_test.test_service not found."
    assert msg["error"]["translation_placeholders"] == {
        "domain": "domain_test",
        "service": "test_service",
    }
    assert msg["error"]["translation_key"] == "service_not_found"
    assert msg["error"]["translation_domain"] == "homeassistant"


async def test_call_service_child_not_found(
    hass: HomeAssistant, websocket_client
) -> None:
    """Test not reporting not found errors if it's not the called service."""

    async def serv_handler(call):
        await hass.services.async_call("non", "existing")

    hass.services.async_register("domain_test", "test_service", serv_handler)

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "test_service",
            "service_data": {"hello": "world"},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_HOME_ASSISTANT_ERROR
    assert (
        msg["error"]["message"] == "Service non.existing called service "
        "domain_test.test_service which was not found."
    )
    assert msg["error"]["translation_placeholders"] == {
        "domain": "domain_test",
        "service": "test_service",
        "child_domain": "non",
        "child_service": "existing",
    }
    assert msg["error"]["translation_key"] == "child_service_not_found"
    assert msg["error"]["translation_domain"] == "websocket_api"


async def test_call_service_schema_validation_error(
    hass: HomeAssistant, websocket_client
) -> None:
    """Test call service command with invalid service data."""

    calls = []
    service_schema = probatio.Schema(
        {
            probatio.Required("message"): str,
        }
    )

    @callback
    def service_call(call):
        calls.append(call)

    hass.services.async_register(
        "domain_test",
        "test_service",
        service_call,
        schema=service_schema,
    )

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "test_service",
            "service_data": {},
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_INVALID_FORMAT

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "test_service",
            "service_data": {"extra_key": "not allowed"},
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_INVALID_FORMAT

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "test_service",
            "service_data": {"message": []},
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_INVALID_FORMAT

    assert len(calls) == 0


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
async def test_call_service_error(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test call service command with error."""
    caplog.set_level(logging.ERROR)

    @callback
    def ha_error_call(_):
        raise HomeAssistantError(
            "error_message",
            translation_domain="test",
            translation_key="custom_error",
            translation_placeholders={"option": "bla"},
        )

    hass.services.async_register("domain_test", "ha_error", ha_error_call)

    @callback
    def service_error_call(_):
        raise ServiceValidationError(
            "error_message",
            translation_domain="test",
            translation_key="custom_error",
            translation_placeholders={"option": "bla"},
        )

    hass.services.async_register("domain_test", "service_error", service_error_call)

    async def unknown_error_call(_):
        raise ValueError("value_error")

    hass.services.async_register("domain_test", "unknown_error", unknown_error_call)

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "ha_error",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"] is False
    assert msg["error"]["code"] == "home_assistant_error"
    assert msg["error"]["message"] == "error_message"
    assert msg["error"]["translation_placeholders"] == {"option": "bla"}
    assert msg["error"]["translation_key"] == "custom_error"
    assert msg["error"]["translation_domain"] == "test"
    assert "Traceback" not in caplog.text

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "service_error",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"] is False
    assert msg["error"]["code"] == "service_validation_error"
    assert msg["error"]["message"] == "Validation error: error_message"
    assert msg["error"]["translation_placeholders"] == {"option": "bla"}
    assert msg["error"]["translation_key"] == "custom_error"
    assert msg["error"]["translation_domain"] == "test"
    assert "Traceback" not in caplog.text

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "unknown_error",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"] is False
    assert msg["error"]["code"] == "unknown_error"
    assert msg["error"]["message"] == "value_error"
    assert "Traceback" in caplog.text


@pytest.mark.parametrize(
    ("call_data", "log_message"),
    [
        pytest.param(
            {},
            "Error during service call to domain_test.ha_error: device did not respond",
            id="no_target",
        ),
        pytest.param(
            {"service_data": {"brightness": 10}},
            "Error during service call to domain_test.ha_error: device did not respond",
            id="no_target_in_service_data",
        ),
        pytest.param(
            {"target": {"entity_id": "light.kitchen"}},
            "Error during service call to domain_test.ha_error with target "
            "{'entity_id': ['light.kitchen']}: device did not respond",
            id="target",
        ),
        pytest.param(
            {"service_data": {"entity_id": "light.kitchen", "brightness": 10}},
            "Error during service call to domain_test.ha_error with target "
            "{'entity_id': 'light.kitchen'}: device did not respond",
            id="target_in_service_data",
        ),
        pytest.param(
            {
                "target": {"area_id": "kitchen"},
                "service_data": {"device_id": "abc123"},
            },
            "Error during service call to domain_test.ha_error with target "
            "{'device_id': 'abc123', 'area_id': ['kitchen']}: device did not respond",
            id="target_and_service_data",
        ),
    ],
)
async def test_call_service_error_logs_target(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    websocket_client: MockHAClientWebSocket,
    call_data: dict[str, Any],
    log_message: str,
) -> None:
    """Test the error log of a failed service call names the target."""

    @callback
    def ha_error_call(_: ServiceCall) -> None:
        raise HomeAssistantError("device did not respond")

    hass.services.async_register("domain_test", "ha_error", ha_error_call)

    await websocket_client.send_json_auto_id(
        {
            "type": "call_service",
            "domain": "domain_test",
            "service": "ha_error",
            **call_data,
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["success"] is False
    assert log_message in caplog.text


async def test_subscribe_unsubscribe_events(
    hass: HomeAssistant, websocket_client
) -> None:
    """Test subscribe/unsubscribe events command."""
    init_count = sum(hass.bus.async_listeners().values())

    await websocket_client.send_json_auto_id(
        {"type": "subscribe_events", "event_type": "test_event"}
    )

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    # Verify we have a new listener
    assert sum(hass.bus.async_listeners().values()) == init_count + 1

    hass.bus.async_fire("ignore_event")
    hass.bus.async_fire("test_event", {"hello": "world"})
    hass.bus.async_fire("ignore_event")

    async with asyncio.timeout(3):
        msg = await websocket_client.receive_json()

    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]

    assert event["event_type"] == "test_event"
    assert event["data"] == {"hello": "world"}
    assert event["origin"] == "LOCAL"

    await websocket_client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": subscription}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert sum(hass.bus.async_listeners().values()) == init_count


async def test_get_states(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test get_states command."""
    hass.states.async_set("greeting.hello", "world")
    hass.states.async_set("greeting.bye", "universe")

    await websocket_client.send_json_auto_id({"type": "get_states"})

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    states = [state.as_dict() for state in hass.states.async_all()]

    assert msg["result"] == states


async def test_get_services(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    snapshot: SnapshotAssertion,
) -> None:
    """Test get_services command."""
    assert ALL_SERVICE_DESCRIPTIONS_JSON_CACHE not in hass.data
    await websocket_client.send_json_auto_id({"type": "get_services"})
    msg = await websocket_client.receive_json()
    assert msg == {"id": 1, "result": {}, "success": True, "type": "result"}

    # Check cache is reused
    old_cache = hass.data[ALL_SERVICE_DESCRIPTIONS_JSON_CACHE]
    await websocket_client.send_json_auto_id({"type": "get_services"})
    msg = await websocket_client.receive_json()
    assert msg == {"id": 2, "result": {}, "success": True, "type": "result"}
    assert hass.data[ALL_SERVICE_DESCRIPTIONS_JSON_CACHE] is old_cache

    # Set up an integration that has services and check cache is updated
    assert await async_setup_component(hass, GROUP_DOMAIN, {GROUP_DOMAIN: {}})
    await websocket_client.send_json_auto_id({"type": "get_services"})
    msg = await websocket_client.receive_json()
    assert msg == {
        "id": 3,
        "result": {GROUP_DOMAIN: ANY},
        "success": True,
        "type": "result",
    }
    group_services = msg["result"][GROUP_DOMAIN]
    assert group_services == snapshot
    assert hass.data[ALL_SERVICE_DESCRIPTIONS_JSON_CACHE] is not old_cache

    # Check cache is reused
    old_cache = hass.data[ALL_SERVICE_DESCRIPTIONS_JSON_CACHE]
    await websocket_client.send_json_auto_id({"type": "get_services"})
    msg = await websocket_client.receive_json()
    assert msg == {
        "id": 4,
        "result": {GROUP_DOMAIN: group_services},
        "success": True,
        "type": "result",
    }
    assert hass.data[ALL_SERVICE_DESCRIPTIONS_JSON_CACHE] is old_cache

    # Set up an integration with legacy translations in services.yaml
    def _load_services_file(integration: Integration) -> JSON_TYPE:
        return {
            "set_default_level": {
                "description": "Translated description",
                "fields": {
                    "level": {
                        "description": "Field description",
                        "example": "Field example",
                        "name": "Field name",
                        "selector": {
                            "select": {
                                "options": [
                                    "debug",
                                    "info",
                                    "warning",
                                    "error",
                                    "fatal",
                                    "critical",
                                ],
                                "translation_key": "level",
                            }
                        },
                    }
                },
                "name": "Translated name",
            },
            "set_level": None,
        }

    await async_setup_component(hass, LOGGER_DOMAIN, {LOGGER_DOMAIN: {}})
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.helpers.service._load_services_file",
            side_effect=_load_services_file,
        ),
    ):
        await websocket_client.send_json_auto_id({"type": "get_services"})
        msg = await websocket_client.receive_json()

    assert msg == {
        "id": 5,
        "result": {
            LOGGER_DOMAIN: ANY,
            GROUP_DOMAIN: group_services,
        },
        "success": True,
        "type": "result",
    }
    logger_services = msg["result"][LOGGER_DOMAIN]
    assert logger_services == snapshot


@patch("annotatedyaml.loader.load_yaml")
@patch.object(Integration, "has_conditions", return_value=True)
async def test_subscribe_conditions(
    mock_has_conditions: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test condition_platforms/subscribe command."""
    sun_condition_descriptions = """
        _: {}
        """
    device_automation_condition_descriptions = """
        _device: {}
        """

    def _load_yaml(fname, secrets=None):
        if fname.endswith("device_automation/conditions.yaml"):
            condition_descriptions = device_automation_condition_descriptions
        elif fname.endswith("sun/conditions.yaml"):
            condition_descriptions = sun_condition_descriptions
        else:
            raise FileNotFoundError
        with io.StringIO(condition_descriptions) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml

    assert await async_setup_component(hass, "sun", {})
    assert await async_setup_component(hass, "system_health", {})
    await hass.async_block_till_done()

    assert ALL_CONDITION_DESCRIPTIONS_JSON_CACHE not in hass.data

    await websocket_client.send_json_auto_id({"type": "condition_platforms/subscribe"})

    # Test start subscription with initial event
    msg = await websocket_client.receive_json()
    assert msg == {"id": 1, "result": None, "success": True, "type": "result"}
    msg = await websocket_client.receive_json()
    assert msg == {"event": {"sun": {"fields": {}}}, "id": 1, "type": "event"}

    old_cache = hass.data[ALL_CONDITION_DESCRIPTIONS_JSON_CACHE]

    # Test we receive an event when a new platform is loaded, if it has descriptions
    assert await async_setup_component(hass, "calendar", {})
    assert await async_setup_component(hass, "device_automation", {})
    await hass.async_block_till_done()
    msg = await websocket_client.receive_json()
    assert msg == {
        "event": {"device": {"fields": {}}},
        "id": 1,
        "type": "event",
    }

    # Initiate a second subscription to check the cache is updated because of the new
    # condition
    await websocket_client.send_json_auto_id({"type": "condition_platforms/subscribe"})
    msg = await websocket_client.receive_json()
    assert msg == {"id": 2, "result": None, "success": True, "type": "result"}
    msg = await websocket_client.receive_json()
    assert msg == {
        "event": {"device": {"fields": {}}, "sun": {"fields": {}}},
        "id": 2,
        "type": "event",
    }

    assert hass.data[ALL_CONDITION_DESCRIPTIONS_JSON_CACHE] is not old_cache

    # Initiate a third subscription to check the cache is not updated because no new
    # condition was added
    old_cache = hass.data[ALL_CONDITION_DESCRIPTIONS_JSON_CACHE]
    await websocket_client.send_json_auto_id({"type": "condition_platforms/subscribe"})
    msg = await websocket_client.receive_json()
    assert msg == {"id": 3, "result": None, "success": True, "type": "result"}
    msg = await websocket_client.receive_json()
    assert msg == {
        "event": {"device": {"fields": {}}, "sun": {"fields": {}}},
        "id": 3,
        "type": "event",
    }

    assert hass.data[ALL_CONDITION_DESCRIPTIONS_JSON_CACHE] is old_cache


@patch("annotatedyaml.loader.load_yaml")
@patch.object(Integration, "has_triggers", return_value=True)
async def test_subscribe_triggers(
    mock_has_triggers: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test trigger_platforms/subscribe command."""
    sun_trigger_descriptions = """
        _: {}
        """
    tag_trigger_descriptions = """
        _: {}
        """

    def _load_yaml(fname, secrets=None):
        if fname.endswith("sun/triggers.yaml"):
            trigger_descriptions = sun_trigger_descriptions
        elif fname.endswith("tag/triggers.yaml"):
            trigger_descriptions = tag_trigger_descriptions
        else:
            raise FileNotFoundError
        with io.StringIO(trigger_descriptions) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml

    assert await async_setup_component(hass, "sun", {})
    assert await async_setup_component(hass, "system_health", {})
    await hass.async_block_till_done()

    assert ALL_TRIGGER_DESCRIPTIONS_JSON_CACHE not in hass.data

    await websocket_client.send_json_auto_id({"type": "trigger_platforms/subscribe"})

    # Test start subscription with initial event
    msg = await websocket_client.receive_json()
    assert msg == {"id": 1, "result": None, "success": True, "type": "result"}
    msg = await websocket_client.receive_json()
    assert msg == {"event": {"sun": {"fields": {}}}, "id": 1, "type": "event"}

    old_cache = hass.data[ALL_TRIGGER_DESCRIPTIONS_JSON_CACHE]

    # Test we receive an event when a new platform is loaded, if it has descriptions
    assert await async_setup_component(hass, "calendar", {})
    assert await async_setup_component(hass, "tag", {})
    await hass.async_block_till_done()
    msg = await websocket_client.receive_json()
    assert msg == {
        "event": {"tag": {"fields": {}}},
        "id": 1,
        "type": "event",
    }

    # Initiate a second subscription to check the cache is updated because of the new
    # trigger
    await websocket_client.send_json_auto_id({"type": "trigger_platforms/subscribe"})
    msg = await websocket_client.receive_json()
    assert msg == {"id": 2, "result": None, "success": True, "type": "result"}
    msg = await websocket_client.receive_json()
    assert msg == {
        "event": {"sun": {"fields": {}}, "tag": {"fields": {}}},
        "id": 2,
        "type": "event",
    }

    assert hass.data[ALL_TRIGGER_DESCRIPTIONS_JSON_CACHE] is not old_cache

    # Initiate a third subscription to check the cache is not updated because no new
    # trigger was added
    old_cache = hass.data[ALL_TRIGGER_DESCRIPTIONS_JSON_CACHE]
    await websocket_client.send_json_auto_id({"type": "trigger_platforms/subscribe"})
    msg = await websocket_client.receive_json()
    assert msg == {"id": 3, "result": None, "success": True, "type": "result"}
    msg = await websocket_client.receive_json()
    assert msg == {
        "event": {"sun": {"fields": {}}, "tag": {"fields": {}}},
        "id": 3,
        "type": "event",
    }

    assert hass.data[ALL_TRIGGER_DESCRIPTIONS_JSON_CACHE] is old_cache


@pytest.mark.parametrize(
    ("local_only_user", "forbidden_keys"), [(False, []), (True, [CONF_EXTERNAL_URL])]
)
async def test_get_config(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    local_only_user: bool,
    forbidden_keys: list[str],
) -> None:
    """Test get_config command."""
    hass_admin_user.local_only = local_only_user
    await websocket_client.send_json_auto_id({"type": "get_config"})

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    result = msg["result"]
    ignore_order_keys = (
        "components",
        "allowlist_external_dirs",
        "whitelist_external_dirs",
        "allowlist_external_urls",
    )
    config = hass.config.as_dict()

    for key in ignore_order_keys:
        if key in result:
            result[key] = set(result[key])
            config[key] = set(config[key])

    for key in forbidden_keys:
        assert key in config
        config.pop(key)

    assert result == config


async def test_ping(websocket_client: MockHAClientWebSocket) -> None:
    """Test get_panels command."""
    await websocket_client.send_json_auto_id({"type": "ping"})

    msg = await websocket_client.receive_json()
    assert msg["type"] == "pong"


async def test_slugify(websocket_client: MockHAClientWebSocket) -> None:
    """Test slugify command."""
    await websocket_client.send_json_auto_id(
        {"type": "slugify", "text": "Living room Thermostat Temperature"}
    )

    msg = await websocket_client.receive_json()
    assert msg["success"] is True
    assert msg["result"] == {"slug": "living_room_thermostat_temperature"}


async def test_call_service_context_with_user(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    hass_access_token: str,
) -> None:
    """Test that the user is set in the service call context."""
    assert await async_setup_component(hass, DOMAIN, {})

    calls = async_mock_service(hass, "domain_test", "test_service")
    client = await hass_client_no_auth()

    async with client.ws_connect(URL) as ws:
        auth_msg = await ws.receive_json()
        assert auth_msg["type"] == TYPE_AUTH_REQUIRED

        await ws.send_json({"type": TYPE_AUTH, "access_token": hass_access_token})

        auth_msg = await ws.receive_json()
        assert auth_msg["type"] == TYPE_AUTH_OK

        await ws.send_json(
            {
                "id": 5,
                "type": "call_service",
                "domain": "domain_test",
                "service": "test_service",
                "service_data": {"hello": "world"},
            }
        )

        msg = await ws.receive_json()
        assert msg["success"]

        refresh_token = hass.auth.async_validate_access_token(hass_access_token)

        assert len(calls) == 1
        call = calls[0]
        assert call.domain == "domain_test"
        assert call.service == "test_service"
        assert call.data == {"hello": "world"}
        assert call.context.user_id == refresh_token.user.id


async def test_subscribe_requires_admin(
    websocket_client: MockHAClientWebSocket, hass_admin_user: MockUser
) -> None:
    """Test subscribing events without being admin."""
    hass_admin_user.groups = []
    await websocket_client.send_json_auto_id(
        {"type": "subscribe_events", "event_type": "test_event"}
    )

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_UNAUTHORIZED


async def test_states_filters_visible(
    hass: HomeAssistant, hass_admin_user: MockUser, websocket_client
) -> None:
    """Test we only get entities that we're allowed to see."""
    hass_admin_user.groups = []
    hass_admin_user.mock_policy({"entities": {"entity_ids": {"test.entity": True}}})
    hass.states.async_set("test.entity", "hello")
    hass.states.async_set("test.not_visible_entity", "invisible")
    await websocket_client.send_json_auto_id({"type": "get_states"})

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    assert len(msg["result"]) == 1
    assert msg["result"][0]["entity_id"] == "test.entity"


async def test_get_states_not_allows_nan(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test get_states command converts NaN to None."""
    hass.states.async_set("greeting.hello", "world")
    hass.states.async_set("greeting.bad", "data", {"hello": math.nan})
    hass.states.async_set("greeting.bye", "universe")

    await websocket_client.send_json_auto_id({"type": "get_states"})
    bad = dict(hass.states.get("greeting.bad").as_dict())
    bad["attributes"] = dict(bad["attributes"])
    bad["attributes"]["hello"] = None

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == [
        hass.states.get("greeting.hello").as_dict(),
        bad,
        hass.states.get("greeting.bye").as_dict(),
    ]


async def test_subscribe_unsubscribe_events_whitelist(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test subscribe/unsubscribe events on whitelist."""
    hass_admin_user.groups = []

    await websocket_client.send_json_auto_id(
        {"type": "subscribe_events", "event_type": "not-in-whitelist"}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"

    await websocket_client.send_json_auto_id(
        {"type": "subscribe_events", "event_type": "themes_updated"}
    )

    msg = await websocket_client.receive_json()
    themes_updated_subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    hass.bus.async_fire("themes_updated")

    async with asyncio.timeout(3):
        msg = await websocket_client.receive_json()

    assert msg["id"] == themes_updated_subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event["event_type"] == "themes_updated"
    assert event["origin"] == "LOCAL"


async def test_subscribe_unsubscribe_events_state_changed(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test subscribe/unsubscribe state_changed events."""
    hass_admin_user.groups = []
    hass_admin_user.mock_policy({"entities": {"entity_ids": {"light.permitted": True}}})

    await websocket_client.send_json_auto_id(
        {"type": "subscribe_events", "event_type": "state_changed"}
    )

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    hass.states.async_set("light.not_permitted", "on")
    hass.states.async_set("light.permitted", "on")

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"]["event_type"] == "state_changed"
    assert msg["event"]["data"]["entity_id"] == "light.permitted"


async def test_subscribe_entities_with_unserializable_state(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test subscribe entities with an unserializeable state."""

    class CannotSerializeMe:
        """Cannot serialize this."""

        def __init__(self) -> None:
            """Init cannot serialize this."""

    hass.states.async_set("light.permitted", "off", {"color": "red"})
    hass.states.async_set(
        "light.cannot_serialize",
        "off",
        {"color": "red", "cannot_serialize": CannotSerializeMe()},
    )
    original_state = hass.states.get("light.cannot_serialize")
    assert isinstance(original_state, State)
    state_dict = {
        "attributes": dict(original_state.attributes),
        "context": dict(original_state.context.as_dict()),
        "entity_id": original_state.entity_id,
        "last_changed": original_state.last_changed.isoformat(),
        "last_updated": original_state.last_updated.isoformat(),
        "state": original_state.state,
    }
    hass_admin_user.groups = []
    hass_admin_user.mock_policy(
        {
            "entities": {
                "entity_ids": {"light.permitted": True, "light.cannot_serialize": True}
            }
        }
    )

    await websocket_client.send_json_auto_id({"type": "subscribe_entities"})

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "a": {
            "light.permitted": {
                "a": {"color": "red"},
                "c": ANY,
                "lc": ANY,
                "s": "off",
            }
        }
    }
    hass.states.async_set("light.permitted", "on", {"effect": "help"})
    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {
            "light.permitted": {
                "+": {
                    "a": {"effect": "help"},
                    "c": ANY,
                    "lc": ANY,
                    "s": "on",
                },
                "-": {"a": ["color"]},
            }
        }
    }
    hass.states.async_set("light.cannot_serialize", "on", {"effect": "help"})
    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    # Order does not matter
    msg["event"]["c"]["light.cannot_serialize"]["-"]["a"] = set(
        msg["event"]["c"]["light.cannot_serialize"]["-"]["a"]
    )
    assert msg["event"] == {
        "c": {
            "light.cannot_serialize": {
                "+": {"a": {"effect": "help"}, "c": ANY, "lc": ANY, "s": "on"},
                "-": {"a": {"color", "cannot_serialize"}},
            }
        }
    }
    change_set = msg["event"]["c"]["light.cannot_serialize"]
    _apply_entities_changes(state_dict, change_set)
    assert state_dict == {
        "attributes": {"effect": "help"},
        "context": {
            "id": ANY,
            "parent_id": None,
            "user_id": None,
        },
        "entity_id": "light.cannot_serialize",
        "last_changed": ANY,
        "last_updated": ANY,
        "state": "on",
    }
    hass.states.async_set(
        "light.cannot_serialize",
        "off",
        {"color": "red", "cannot_serialize": CannotSerializeMe()},
    )
    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "result"
    assert msg["error"] == {
        "code": "unknown_error",
        "message": "Invalid JSON in response",
    }


async def test_subscribe_unsubscribe_entities(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test subscribe/unsubscribe entities."""

    hass.states.async_set("light.permitted", "off", {"color": "red"})
    original_state = hass.states.get("light.permitted")
    assert isinstance(original_state, State)
    state_dict = {
        "attributes": dict(original_state.attributes),
        "context": dict(original_state.context.as_dict()),
        "entity_id": original_state.entity_id,
        "last_changed": original_state.last_changed.isoformat(),
        "last_updated": original_state.last_updated.isoformat(),
        "state": original_state.state,
    }
    hass_admin_user.groups = []
    hass_admin_user.mock_policy({"entities": {"entity_ids": {"light.permitted": True}}})
    assert not hass_admin_user.is_admin

    await websocket_client.send_json_auto_id({"type": "subscribe_entities"})

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert isinstance(msg["event"]["a"]["light.permitted"]["c"], str)
    assert msg["event"] == {
        "a": {
            "light.permitted": {
                "a": {"color": "red"},
                "c": ANY,
                "lc": ANY,
                "s": "off",
            }
        }
    }
    hass.states.async_set("light.not_permitted", "on")
    hass.states.async_set("light.permitted", "on", {"color": "blue"})
    hass.states.async_set("light.permitted", "on", {"effect": "help"})
    hass.states.async_set(
        "light.permitted", "on", {"effect": "help", "color": ["blue", "green"]}
    )
    hass.states.async_remove("light.permitted")
    hass.states.async_set("light.permitted", "on", {"effect": "help", "color": "blue"})

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {
            "light.permitted": {
                "+": {
                    "a": {"color": "blue"},
                    "c": ANY,
                    "lc": ANY,
                    "s": "on",
                }
            }
        }
    }

    change_set = msg["event"]["c"]["light.permitted"]
    additions = deepcopy(change_set["+"])
    _apply_entities_changes(state_dict, change_set)
    assert state_dict == {
        "attributes": {"color": "blue"},
        "context": {
            "id": additions["c"],
            "parent_id": None,
            "user_id": None,
        },
        "entity_id": "light.permitted",
        "last_changed": additions["lc"],
        "last_updated": additions["lc"],
        "state": "on",
    }

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {
            "light.permitted": {
                "+": {
                    "a": {"effect": "help"},
                    "c": ANY,
                    "lu": ANY,
                },
                "-": {"a": ["color"]},
            }
        }
    }

    change_set = msg["event"]["c"]["light.permitted"]
    additions = deepcopy(change_set["+"])
    _apply_entities_changes(state_dict, change_set)

    assert state_dict == {
        "attributes": {"effect": "help"},
        "context": {
            "id": additions["c"],
            "parent_id": None,
            "user_id": None,
        },
        "entity_id": "light.permitted",
        "last_changed": ANY,
        "last_updated": additions["lu"],
        "state": "on",
    }

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {
            "light.permitted": {
                "+": {
                    "a": {"color": ["blue", "green"]},
                    "c": ANY,
                    "lu": ANY,
                }
            }
        }
    }

    change_set = msg["event"]["c"]["light.permitted"]
    additions = deepcopy(change_set["+"])
    _apply_entities_changes(state_dict, change_set)

    assert state_dict == {
        "attributes": {"effect": "help", "color": ["blue", "green"]},
        "context": {
            "id": additions["c"],
            "parent_id": None,
            "user_id": None,
        },
        "entity_id": "light.permitted",
        "last_changed": ANY,
        "last_updated": additions["lu"],
        "state": "on",
    }

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {"r": ["light.permitted"]}

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "a": {
            "light.permitted": {
                "a": {"color": "blue", "effect": "help"},
                "c": ANY,
                "lc": ANY,
                "s": "on",
            }
        }
    }


@pytest.mark.parametrize("unserializable_states", [[], ["light.cannot_serialize"]])
async def test_subscribe_unsubscribe_entities_specific_entities(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    unserializable_states: list[str],
) -> None:
    """Test subscribe/unsubscribe entities with a list of entity ids."""

    class CannotSerializeMe:
        """Cannot serialize this."""

        def __init__(self) -> None:
            """Init cannot serialize this."""

    for entity_id in unserializable_states:
        hass.states.async_set(
            entity_id,
            "off",
            {"color": "red", "cannot_serialize": CannotSerializeMe()},
        )

    hass.states.async_set("light.permitted", "off", {"color": "red"})
    hass.states.async_set("light.not_interested", "off", {"color": "blue"})
    original_state = hass.states.get("light.permitted")
    assert isinstance(original_state, State)
    hass_admin_user.groups = []
    hass_admin_user.mock_policy(
        {
            "entities": {
                "entity_ids": {
                    "light.permitted": True,
                    "light.not_interested": True,
                    "light.cannot_serialize": True,
                }
            }
        }
    )

    await websocket_client.send_json_auto_id(
        {
            "type": "subscribe_entities",
            "entity_ids": ["light.permitted", "light.cannot_serialize"],
        }
    )

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert isinstance(msg["event"]["a"]["light.permitted"]["c"], str)
    assert msg["event"] == {
        "a": {
            "light.permitted": {
                "a": {"color": "red"},
                "c": ANY,
                "lc": ANY,
                "s": "off",
            }
        }
    }
    hass.states.async_set("light.not_interested", "on", {"effect": "help"})
    hass.states.async_set("light.not_permitted", "on")
    hass.states.async_set("light.permitted", "on", {"color": "blue"})

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {
            "light.permitted": {
                "+": {
                    "a": {"color": "blue"},
                    "c": ANY,
                    "lc": ANY,
                    "s": "on",
                }
            }
        }
    }


@pytest.mark.parametrize("unserializable_states", [[], ["light.cannot_serialize"]])
async def test_subscribe_unsubscribe_entities_with_filter(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    unserializable_states: list[str],
) -> None:
    """Test subscribe/unsubscribe entities with an entity filter."""

    class CannotSerializeMe:
        """Cannot serialize this."""

        def __init__(self) -> None:
            """Init cannot serialize this."""

    for entity_id in unserializable_states:
        hass.states.async_set(
            entity_id,
            "off",
            {"color": "red", "cannot_serialize": CannotSerializeMe()},
        )

    hass.states.async_set("switch.not_included", "off")
    hass.states.async_set("light.include", "off")
    await websocket_client.send_json_auto_id(
        {"type": "subscribe_entities", "include": {"domains": ["light"]}}
    )

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "a": {
            "light.include": {
                "a": {},
                "c": ANY,
                "lc": ANY,
                "s": "off",
            }
        }
    }
    hass.states.async_set("switch.not_included", "on")
    hass.states.async_set("light.include", "on")
    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {
            "light.include": {
                "+": {
                    "c": ANY,
                    "lc": ANY,
                    "s": "on",
                }
            }
        }
    }


async def test_render_template_renders_template(
    hass: HomeAssistant, websocket_client
) -> None:
    """Test simple template is rendered and updated."""
    hass.states.async_set("light.test", "on")

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": "State is: {{ states('light.test') }}",
        }
    )

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event == {
        "result": "State is: on",
        "listeners": {
            "all": False,
            "domains": [],
            "entities": ["light.test"],
            "time": False,
        },
    }

    hass.states.async_set("light.test", "off")
    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event == {
        "result": "State is: off",
        "listeners": {
            "all": False,
            "domains": [],
            "entities": ["light.test"],
            "time": False,
        },
    }


async def test_render_template_with_timeout_and_variables(
    hass: HomeAssistant, websocket_client
) -> None:
    """Test a template with a timeout and variables renders without error."""
    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "timeout": 10,
            "variables": {"test": {"value": "hello"}},
            "template": "{{ test.value }}",
        }
    )

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event == {
        "result": "hello",
        "listeners": {
            "all": False,
            "domains": [],
            "entities": [],
            "time": False,
        },
    }


async def test_render_template_manual_entity_ids_no_longer_needed(
    hass: HomeAssistant, websocket_client
) -> None:
    """Test that updates to specified entity ids cause a template rerender."""
    hass.states.async_set("light.test", "on")

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": "State is: {{ states('light.test') }}",
        }
    )

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event == {
        "result": "State is: on",
        "listeners": {
            "all": False,
            "domains": [],
            "entities": ["light.test"],
            "time": False,
        },
    }

    hass.states.async_set("light.test", "off")
    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event == {
        "result": "State is: off",
        "listeners": {
            "all": False,
            "domains": [],
            "entities": ["light.test"],
            "time": False,
        },
    }


EMPTY_LISTENERS = {"all": False, "entities": [], "domains": [], "time": False}

ERR_MSG = {"type": "result", "success": False}

EVENT_UNDEFINED_FUNC_1 = {
    "error": "'my_unknown_func' is undefined",
    "level": "ERROR",
}
EVENT_UNDEFINED_FUNC_2 = {
    "error": "UndefinedError: 'my_unknown_func' is undefined",
    "level": "ERROR",
}

EVENT_UNDEFINED_VAR_WARN = {
    "error": "'my_unknown_var' is undefined",
    "level": "WARNING",
}
EVENT_UNDEFINED_VAR_ERR = {
    "error": "UndefinedError: 'my_unknown_var' is undefined",
    "level": "ERROR",
}

EVENT_UNDEFINED_FILTER = {
    "error": "TemplateAssertionError: No filter named 'unknown_filter'.",
    "level": "ERROR",
}


@pytest.mark.parametrize(
    ("template", "expected_events"),
    [
        (
            "{{ my_unknown_func() + 1 }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_1},
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_2},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_1},
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_2},
            ],
        ),
        (
            "{{ my_unknown_var }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_VAR_WARN},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_VAR_WARN},
                {
                    "type": "event",
                    "event": {"result": "", "listeners": EMPTY_LISTENERS},
                },
            ],
        ),
        (
            "{{ my_unknown_var + 1 }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_VAR_ERR},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_VAR_ERR},
            ],
        ),
        (
            "{{ now() | unknown_filter }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_FILTER},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_FILTER},
            ],
        ),
    ],
)
async def test_render_template_with_error(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    template: str,
    expected_events: list[dict[str, str]],
) -> None:
    """Test a template with an error."""
    caplog.set_level(logging.INFO)
    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": template,
            "report_errors": True,
        }
    )

    for expected_event in expected_events:
        msg = await websocket_client.receive_json()
        for key, value in expected_event.items():
            assert msg[key] == value

    assert "Template variable error" not in caplog.text
    assert "Template variable warning" not in caplog.text
    assert "TemplateError" not in caplog.text


@pytest.mark.parametrize(
    ("template", "expected_events"),
    [
        (
            "{{ my_unknown_func() + 1 }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_2},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_1},
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_2},
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_1},
            ],
        ),
        (
            "{{ my_unknown_var }}",
            [
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_VAR_WARN},
                {
                    "type": "event",
                    "event": {"result": "", "listeners": EMPTY_LISTENERS},
                },
                {"type": "event", "event": EVENT_UNDEFINED_VAR_WARN},
            ],
        ),
        (
            "{{ my_unknown_var + 1 }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_VAR_ERR},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_VAR_ERR},
            ],
        ),
        (
            "{{ now() | unknown_filter }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_FILTER},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_FILTER},
            ],
        ),
    ],
)
async def test_render_template_with_timeout_and_error(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    template: str,
    expected_events: list[dict[str, str]],
) -> None:
    """Test a template with an error with a timeout."""
    caplog.set_level(logging.INFO)
    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": template,
            "timeout": 5,
            "report_errors": True,
        }
    )

    for expected_event in expected_events:
        msg = await websocket_client.receive_json()
        for key, value in expected_event.items():
            assert msg[key] == value

    assert "Template variable error" not in caplog.text
    assert "Template variable warning" not in caplog.text
    assert "TemplateError" not in caplog.text


@pytest.mark.parametrize(
    ("template", "expected_events"),
    [
        (
            "{{ my_unknown_func() + 1 }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_2},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_FUNC_2},
            ],
        ),
        (
            "{{ my_unknown_var }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_VAR_ERR},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_VAR_ERR},
            ],
        ),
        (
            "{{ my_unknown_var + 1 }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_VAR_ERR},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_VAR_ERR},
            ],
        ),
        (
            "{{ now() | unknown_filter }}",
            [
                {"type": "event", "event": EVENT_UNDEFINED_FILTER},
                {"type": "result", "success": True, "result": None},
                {"type": "event", "event": EVENT_UNDEFINED_FILTER},
            ],
        ),
    ],
)
async def test_render_template_strict_with_timeout_and_error(
    hass: HomeAssistant,
    websocket_client,
    caplog: pytest.LogCaptureFixture,
    template: str,
    expected_events: list[dict[str, str]],
) -> None:
    """Test a template with an error with a timeout.

    In this test report_errors is enabled.
    """
    caplog.set_level(logging.INFO)
    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": template,
            "timeout": 5,
            "strict": True,
            "report_errors": True,
        }
    )

    for expected_event in expected_events:
        msg = await websocket_client.receive_json()
        for key, value in expected_event.items():
            assert msg[key] == value

    assert "Template variable error" not in caplog.text
    assert "Template variable warning" not in caplog.text
    assert "TemplateError" not in caplog.text


@pytest.mark.parametrize(
    ("template", "expected_events"),
    [
        (
            "{{ my_unknown_func() + 1 }}",
            [
                {"type": "result", "success": True, "result": None},
            ],
        ),
        (
            "{{ my_unknown_var }}",
            [
                {"type": "result", "success": True, "result": None},
            ],
        ),
        (
            "{{ my_unknown_var + 1 }}",
            [
                {"type": "result", "success": True, "result": None},
            ],
        ),
        (
            "{{ now() | unknown_filter }}",
            [
                {"type": "result", "success": True, "result": None},
            ],
        ),
    ],
)
async def test_render_template_strict_with_timeout_and_error_2(
    hass: HomeAssistant,
    websocket_client,
    caplog: pytest.LogCaptureFixture,
    template: str,
    expected_events: list[dict[str, str]],
) -> None:
    """Test a template with an error with a timeout.

    In this test report_errors is disabled.
    """
    caplog.set_level(logging.INFO)
    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": template,
            "timeout": 5,
            "strict": True,
        }
    )

    for expected_event in expected_events:
        msg = await websocket_client.receive_json()
        for key, value in expected_event.items():
            assert msg[key] == value

    assert "TemplateError" in caplog.text


@pytest.mark.parametrize(
    ("template", "expected_events_1", "expected_events_2"),
    [
        (
            "{{ now() | random }}",
            [
                {
                    "type": "event",
                    "event": {
                        "error": (
                            "TypeError: object of type 'datetime.datetime' has no len()"
                        ),
                        "level": "ERROR",
                    },
                },
                {"type": "result", "success": True, "result": None},
                {
                    "type": "event",
                    "event": {
                        "error": (
                            "TypeError: object of type 'datetime.datetime' has no len()"
                        ),
                        "level": "ERROR",
                    },
                },
            ],
            [],
        ),
        (
            "{{ float(states.sensor.foo.state) + 1 }}",
            [
                {
                    "type": "event",
                    "event": {
                        "error": "UndefinedError: 'None' has no attribute 'state'",
                        "level": "ERROR",
                    },
                },
                {"type": "result", "success": True, "result": None},
                {
                    "type": "event",
                    "event": {
                        "error": "UndefinedError: 'None' has no attribute 'state'",
                        "level": "ERROR",
                    },
                },
            ],
            [
                {
                    "type": "event",
                    "event": {
                        "result": 3.0,
                        "listeners": EMPTY_LISTENERS | {"entities": ["sensor.foo"]},
                    },
                },
            ],
        ),
    ],
)
async def test_render_template_error_in_template_code(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    template: str,
    expected_events_1: list[dict[str, str]],
    expected_events_2: list[dict[str, str]],
) -> None:
    """Test a template that will throw in template.py.

    In this test report_errors is enabled.
    """
    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": template,
            "report_errors": True,
        }
    )

    for expected_event in expected_events_1:
        msg = await websocket_client.receive_json()
        for key, value in expected_event.items():
            assert msg[key] == value

    hass.states.async_set("sensor.foo", "2")

    for expected_event in expected_events_2:
        msg = await websocket_client.receive_json()
        for key, value in expected_event.items():
            assert msg[key] == value

    assert "Template variable error" not in caplog.text
    assert "Template variable warning" not in caplog.text
    assert "TemplateError" not in caplog.text


@pytest.mark.parametrize(
    ("template", "expected_events_1", "expected_events_2"),
    [
        (
            "{{ now() | random }}",
            [
                {"type": "result", "success": True, "result": None},
            ],
            [],
        ),
        (
            "{{ float(states.sensor.foo.state) + 1 }}",
            [
                {"type": "result", "success": True, "result": None},
            ],
            [
                {
                    "type": "event",
                    "event": {
                        "result": 3.0,
                        "listeners": EMPTY_LISTENERS | {"entities": ["sensor.foo"]},
                    },
                },
            ],
        ),
    ],
)
async def test_render_template_error_in_template_code_2(
    hass: HomeAssistant,
    websocket_client,
    caplog: pytest.LogCaptureFixture,
    template: str,
    expected_events_1: list[dict[str, str]],
    expected_events_2: list[dict[str, str]],
) -> None:
    """Test a template that will throw in template.py.

    In this test report_errors is disabled.
    """
    await websocket_client.send_json_auto_id(
        {"type": "render_template", "template": template}
    )

    for expected_event in expected_events_1:
        msg = await websocket_client.receive_json()
        for key, value in expected_event.items():
            assert msg[key] == value

    hass.states.async_set("sensor.foo", "2")

    for expected_event in expected_events_2:
        msg = await websocket_client.receive_json()
        for key, value in expected_event.items():
            assert msg[key] == value

    assert "TemplateError" in caplog.text


async def test_render_template_with_delayed_error(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a template with an error that only happens after a state change.

    In this test report_errors is enabled.
    """
    caplog.set_level(logging.INFO)
    hass.states.async_set("sensor.test", "on")
    await hass.async_block_till_done()

    template_str = """
{% if states.sensor.test.state %}
   on
{% else %}
   {{ explode + 1 }}
{% endif %}
    """

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": template_str,
            "report_errors": True,
        }
    )
    await hass.async_block_till_done()

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    hass.states.async_remove("sensor.test")
    await hass.async_block_till_done()

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event == {
        "result": "on",
        "listeners": {
            "all": False,
            "domains": [],
            "entities": ["sensor.test"],
            "time": False,
        },
    }

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event["error"] == "'None' has no attribute 'state'"

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event == {
        "error": "UndefinedError: 'explode' is undefined",
        "level": "ERROR",
    }

    assert "Template variable error" not in caplog.text
    assert "Template variable warning" not in caplog.text
    assert "TemplateError" not in caplog.text


async def test_render_template_with_delayed_error_2(
    hass: HomeAssistant, websocket_client, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a template with an error that only happens after a state change.

    In this test report_errors is disabled.
    """
    hass.states.async_set("sensor.test", "on")
    await hass.async_block_till_done()

    template_str = """
{% if states.sensor.test.state %}
   on
{% else %}
   {{ explode + 1 }}
{% endif %}
    """

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": template_str,
            "report_errors": False,
        }
    )
    await hass.async_block_till_done()

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    hass.states.async_remove("sensor.test")
    await hass.async_block_till_done()

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    event = msg["event"]
    assert event == {
        "result": "on",
        "listeners": {
            "all": False,
            "domains": [],
            "entities": ["sensor.test"],
            "time": False,
        },
    }

    assert "Template variable warning" in caplog.text


async def test_render_template_with_timeout(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a template that will timeout."""

    slow_template_str = """
{% for var in range(10000) -%}
  {% for var in range(10000) -%}
    {{ "" }}
  {%- endfor %}
{%- endfor %}
"""

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "timeout": 0.000001,
            "template": slow_template_str,
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_TEMPLATE_ERROR

    assert "TemplateError" not in caplog.text


async def test_render_template_returns_with_match_all(
    hass: HomeAssistant, websocket_client
) -> None:
    """Test that a template that would match with all entities still return success."""
    await websocket_client.send_json_auto_id(
        {"type": "render_template", "template": "State is: {{ 42 }}"}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]


READABLE_LIGHT = "light.readable"
OTHER_READABLE_LIGHT = "light.other_readable"
UNREADABLE_LIGHT = "light.unreadable"


def _restrict_to_readable_lights(user: MockUser) -> None:
    user.groups = []
    user.mock_policy(
        {"entities": {"entity_ids": {READABLE_LIGHT: True, OTHER_READABLE_LIGHT: True}}}
    )


async def test_render_template_hides_unreadable_entities(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test a template rendered for a restricted user only sees readable entities."""
    _restrict_to_readable_lights(hass_admin_user)
    hass.states.async_set(READABLE_LIGHT, "on")
    hass.states.async_set(UNREADABLE_LIGHT, "on")

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": (
                "{{ states('light.readable') }} {{ states('Light.Readable') }}"
                " {{ states('light.unreadable') }} {{ states.light | count }}"
            ),
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "on on unknown 1"


@pytest.mark.parametrize(
    "set_up_user",
    [
        pytest.param(lambda user: None, id="admin"),
        pytest.param(_restrict_to_readable_lights, id="restricted"),
    ],
)
async def test_render_template_follows_permission_changes(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    set_up_user: Callable[[MockUser], None],
) -> None:
    """Test a subscribed template uses the permissions of the user at each render."""
    set_up_user(hass_admin_user)
    hass.states.async_set(READABLE_LIGHT, "on")
    hass.states.async_set(OTHER_READABLE_LIGHT, "on")

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": (
                "{{ states('light.readable') }} {{ states('light.other_readable') }}"
            ),
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "on on"

    hass_admin_user.groups = []
    hass_admin_user.mock_policy(
        {"entities": {"entity_ids": {OTHER_READABLE_LIGHT: True}}}
    )
    hass.states.async_set(READABLE_LIGHT, "off")
    hass.states.async_set(OTHER_READABLE_LIGHT, "off")
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "unknown off"


async def test_render_template_renders_again_when_groups_change(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test a subscribed template renders again when the user changes groups."""
    group = MockGroup(name="Other light").add_to_hass(hass)
    group.policy = {"entities": {"entity_ids": {OTHER_READABLE_LIGHT: True}}}
    admin_group_ids = [group.id for group in hass_admin_user.groups]
    hass.states.async_set(READABLE_LIGHT, "on")
    hass.states.async_set(OTHER_READABLE_LIGHT, "on")

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": (
                "{{ states('light.readable') }} {{ states('light.other_readable') }}"
            ),
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "on on"

    await hass.auth.async_update_user(hass_admin_user, group_ids=[group.id])
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "unknown on"

    await hass.auth.async_update_user(hass_admin_user, group_ids=admin_group_ids)
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "on on"


async def _async_add_entity_in_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
) -> tuple[str, str, str]:
    area = area_registry.async_create("Kitchen")
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "device")}
    )
    device_registry.async_update_device(device.id, area_id=area.id)
    platform = MockEntityPlatform(hass, domain="sensor", platform_name="test")
    platform.config_entry = config_entry
    entity = MockEntity(
        unique_id="temperature",
        name="Temperature",
        device_info={"identifiers": {("test", "device")}},
    )
    await platform.async_add_entities([entity])
    hass.states.async_set(entity.entity_id, "21")
    return entity.entity_id, area.id, device.id


@pytest.mark.parametrize(
    "policy",
    [
        pytest.param(
            lambda area_id, device_id: {"area_ids": {area_id: True}}, id="area"
        ),
        pytest.param(
            lambda area_id, device_id: {"device_ids": {device_id: True}}, id="device"
        ),
    ],
)
@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            lambda registry, entity_id: registry.async_remove(entity_id), id="removed"
        ),
        pytest.param(
            lambda registry, entity_id: registry.async_update_entity(
                entity_id, new_entity_id="sensor.renamed"
            ),
            id="renamed",
        ),
    ],
)
async def test_render_template_follows_entity_leaving_the_registry(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    policy: Callable[[str, str], dict[str, Any]],
    change: Callable[[er.EntityRegistry, str], Any],
) -> None:
    """Test an entity readable through its area or device renders unknown once gone."""
    entity_id, area_id, device_id = await _async_add_entity_in_area(
        hass, area_registry, device_registry
    )
    hass_admin_user.groups = []
    hass_admin_user.perm_lookup = PermissionLookup(entity_registry, device_registry)
    hass_admin_user.mock_policy({"entities": policy(area_id, device_id)})

    await websocket_client.send_json_auto_id(
        {"type": "render_template", "template": f"{{{{ states('{entity_id}') }}}}"}
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == 21

    change(entity_registry, entity_id)
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "unknown"


async def test_render_template_follows_device_moving_between_areas(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity readable through its area follows its device between areas."""
    entity_id, area_id, device_id = await _async_add_entity_in_area(
        hass, area_registry, device_registry
    )
    hass_admin_user.groups = []
    hass_admin_user.perm_lookup = PermissionLookup(entity_registry, device_registry)
    hass_admin_user.mock_policy({"entities": {"area_ids": {area_id: True}}})

    await websocket_client.send_json_auto_id(
        {"type": "render_template", "template": f"{{{{ states('{entity_id}') }}}}"}
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == 21

    device_registry.async_update_device(device_id, area_id=None)
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "unknown"

    device_registry.async_update_device(device_id, area_id=area_id)
    freezer.tick(1)
    async_fire_time_changed(hass)
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == 21


@pytest.fixture
def track_template_refresh() -> Generator[Mock]:
    """Spy on renders of tracked templates."""
    with patch.object(
        TrackTemplateResultInfo,
        "_refresh",
        autospec=True,
        side_effect=TrackTemplateResultInfo._refresh,
    ) as refresh:
        yield callback(refresh)


async def _async_subscribe_to_readable_light(
    websocket_client: MockHAClientWebSocket,
) -> int:
    await websocket_client.send_json_auto_id(
        {"type": "render_template", "template": "{{ states('light.readable') }}"}
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    await websocket_client.receive_json()
    return msg["id"]


def _read_all_entities(user: MockUser) -> None:
    user.groups = []
    user.mock_policy({"entities": {"all": {"read": True}}})


DEVICE_AREA_CHANGED = {
    "action": "update",
    "device_id": "device",
    "changes": {"area_id": None},
}


@pytest.mark.parametrize(
    ("set_up_user", "renders"),
    [
        pytest.param(lambda user: None, 0, id="admin"),
        pytest.param(_read_all_entities, 0, id="read_all"),
        pytest.param(_restrict_to_readable_lights, 1, id="restricted"),
    ],
)
async def test_render_template_registry_updates_render_only_for_restricted_users(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    track_template_refresh: Mock,
    set_up_user: Callable[[MockUser], None],
    renders: int,
) -> None:
    """Test registry updates only render templates of users with restrictions."""
    set_up_user(hass_admin_user)
    await _async_subscribe_to_readable_light(websocket_client)
    track_template_refresh.reset_mock()

    hass.bus.async_fire(dr.EVENT_DEVICE_REGISTRY_UPDATED, DEVICE_AREA_CHANGED)
    await hass.async_block_till_done()

    assert track_template_refresh.call_count == renders


@pytest.mark.parametrize(
    ("event_type", "data", "renders"),
    [
        pytest.param(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {"action": "create", "entity_id": "light.new"},
            0,
            id="entity_created",
        ),
        pytest.param(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {"action": "remove", "entity_id": "light.old"},
            1,
            id="entity_removed",
        ),
        pytest.param(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {
                "action": "update",
                "entity_id": "light.new",
                "old_entity_id": "light.old",
                "changes": {"entity_id": "light.old"},
            },
            1,
            id="entity_renamed",
        ),
        pytest.param(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {
                "action": "update",
                "entity_id": "light.lamp",
                "changes": {"device_id": None},
            },
            1,
            id="entity_device_changed",
        ),
        pytest.param(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {
                "action": "update",
                "entity_id": "light.lamp",
                "changes": {"area_id": None},
            },
            0,
            id="entity_area_changed",
        ),
        pytest.param(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            {"action": "update", "entity_id": "light.lamp", "changes": {"name": None}},
            0,
            id="entity_name_changed",
        ),
        pytest.param(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {"action": "create", "device_id": "device"},
            0,
            id="device_created",
        ),
        pytest.param(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {
                "action": "remove",
                "device_id": "device",
                "device": {"config_entry_id": None, "config_subentry_id": None},
            },
            1,
            id="device_removed",
        ),
        pytest.param(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            DEVICE_AREA_CHANGED,
            1,
            id="device_area_changed",
        ),
        pytest.param(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {
                "action": "update",
                "device_id": "device",
                "changes": {"parent_device_id": None},
            },
            1,
            id="device_parent_changed",
        ),
        pytest.param(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            {"action": "update", "device_id": "device", "changes": {"name": None}},
            0,
            id="device_name_changed",
        ),
    ],
)
async def test_render_template_registry_updates_that_can_change_permissions(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    track_template_refresh: Mock,
    caplog: pytest.LogCaptureFixture,
    event_type: str,
    data: dict[str, Any],
    renders: int,
) -> None:
    """Test only registry updates that can change permissions render again."""
    _restrict_to_readable_lights(hass_admin_user)
    await _async_subscribe_to_readable_light(websocket_client)
    track_template_refresh.reset_mock()

    hass.bus.async_fire(event_type, data)
    await hass.async_block_till_done()

    assert track_template_refresh.call_count == renders
    assert "Error running job" not in caplog.text


async def test_render_template_registry_updates_render_at_most_once_a_second(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    track_template_refresh: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a stream of registry updates renders once right away and once after."""
    _restrict_to_readable_lights(hass_admin_user)
    await _async_subscribe_to_readable_light(websocket_client)
    track_template_refresh.reset_mock()

    for _ in range(5):
        hass.bus.async_fire(dr.EVENT_DEVICE_REGISTRY_UPDATED, DEVICE_AREA_CHANGED)
        await asyncio.sleep(0)
    await hass.async_block_till_done()
    assert track_template_refresh.call_count == 1

    freezer.tick(0.4)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert track_template_refresh.call_count == 1

    freezer.tick(0.6)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert track_template_refresh.call_count == 2


async def test_render_template_own_user_updates_render_right_away(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    track_template_refresh: Mock,
) -> None:
    """Test every update of the own user renders the template right away."""
    await _async_subscribe_to_readable_light(websocket_client)
    track_template_refresh.reset_mock()

    await hass.auth.async_update_user(hass_admin_user, name="One")
    await hass.auth.async_update_user(hass_admin_user, name="Two")

    assert track_template_refresh.call_count == 2


async def test_render_template_follows_registry_for_user_restricted_later(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a user restricted after subscribing follows registry updates."""
    entity_id, area_id, device_id = await _async_add_entity_in_area(
        hass, area_registry, device_registry
    )
    await websocket_client.send_json_auto_id(
        {"type": "render_template", "template": f"{{{{ states('{entity_id}') }}}}"}
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == 21

    hass_admin_user.groups = []
    hass_admin_user.perm_lookup = PermissionLookup(entity_registry, device_registry)
    hass_admin_user.mock_policy({"entities": {"area_ids": {area_id: True}}})
    device_registry.async_update_device(device_id, area_id=None)
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "unknown"


async def test_render_template_other_user_updates_do_not_render(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    track_template_refresh: Mock,
) -> None:
    """Test updating another user does not render the template again."""
    _restrict_to_readable_lights(hass_admin_user)
    other_user = MockUser().add_to_hass(hass)
    await _async_subscribe_to_readable_light(websocket_client)
    track_template_refresh.reset_mock()

    await hass.auth.async_update_user(other_user, name="Other")
    await hass.async_block_till_done()

    assert track_template_refresh.call_count == 0


async def test_render_template_unsubscribe_drops_pending_render(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    track_template_refresh: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test unsubscribing drops a render held back for a registry update."""
    _restrict_to_readable_lights(hass_admin_user)
    subscription = await _async_subscribe_to_readable_light(websocket_client)
    hass.bus.async_fire(dr.EVENT_DEVICE_REGISTRY_UPDATED, DEVICE_AREA_CHANGED)
    hass.bus.async_fire(dr.EVENT_DEVICE_REGISTRY_UPDATED, DEVICE_AREA_CHANGED)
    await hass.async_block_till_done()
    track_template_refresh.reset_mock()

    await websocket_client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": subscription}
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    freezer.tick(1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert track_template_refresh.call_count == 0


async def test_render_template_unsubscribe_removes_permission_listeners(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test unsubscribing removes the listeners for permission changes."""
    listeners = hass.bus.async_listeners()

    await websocket_client.send_json_auto_id(
        {"type": "render_template", "template": "{{ states('light.readable') }}"}
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    subscription = msg["id"]
    await websocket_client.receive_json()
    assert hass.bus.async_listeners() != listeners

    await websocket_client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": subscription}
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    assert hass.bus.async_listeners() == listeners


@pytest.mark.parametrize(
    ("template_str", "result"),
    [
        pytest.param(
            "{{ states('light.unreadable') }} {{ states('Light.Missing') }}",
            "off unknown",
            id="states_call",
        ),
        pytest.param(
            "{{ states.light.unreadable.state }} {{ states.light.missing }}",
            "off None",
            id="domain_attribute",
        ),
        pytest.param(
            "{{ state_translated('light.unreadable') }}"
            " {{ state_translated('light.missing') }}",
            "off unknown",
            id="state_translated",
        ),
    ],
)
async def test_render_template_listens_to_unreadable_entities(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    template_str: str,
    result: str,
) -> None:
    """Test unreadable entities are listened to like missing ones."""
    _restrict_to_readable_lights(hass_admin_user)
    hass.states.async_set(UNREADABLE_LIGHT, "on")

    await websocket_client.send_json_auto_id(
        {"type": "render_template", "template": template_str}
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert sorted(msg["event"]["listeners"]["entities"]) == [
        "light.missing",
        UNREADABLE_LIGHT,
    ]

    hass_admin_user.mock_policy({"entities": {"entity_ids": {UNREADABLE_LIGHT: True}}})
    hass.states.async_set(UNREADABLE_LIGHT, "off")
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == result


async def test_render_template_user_with_read_access(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test a non-admin user that can read all entities sees all of them."""
    hass.states.async_set(READABLE_LIGHT, "on")
    hass.states.async_set(UNREADABLE_LIGHT, "on")
    websocket_client = await hass_ws_client(hass, hass_read_only_access_token)

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": "{{ states('light.unreadable') }} {{ states.light | count }}",
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert msg["event"]["result"] == "on 2"


async def test_render_template_error_hides_unreadable_entities(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test template errors do not include the state of unreadable entities."""
    _restrict_to_readable_lights(hass_admin_user)
    hass.states.async_set(UNREADABLE_LIGHT, "secret_state")

    await websocket_client.send_json_auto_id(
        {
            "type": "render_template",
            "template": "{{ states('light.unreadable') | int }}",
            "report_errors": True,
            "timeout": 3,
        }
    )
    error = {
        "error": (
            "ValueError: Template error: int got invalid input 'unknown' when"
            " rendering template '{{ states('light.unreadable') | int }}'"
            " but no default was specified"
        ),
        "level": "ERROR",
    }
    msg = await websocket_client.receive_json()
    assert msg["event"] == error
    msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert msg["event"] == error


async def test_render_template_timeout_check_reports_no_outdated_permissions(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test errors don't show a state the user lost access to in the timeout check."""
    hass.states.async_set(UNREADABLE_LIGHT, "secret_state")

    def _restrict_user_and_create_thread(**kwargs: Any) -> ThreadWithException:
        _restrict_to_readable_lights(hass_admin_user)
        return ThreadWithException(**kwargs)

    with patch(
        "homeassistant.helpers.template.ThreadWithException",
        _restrict_user_and_create_thread,
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "render_template",
                "template": "{{ {}[states('light.unreadable')] }}",
                "report_errors": True,
                "timeout": 3,
            }
        )
        msg = await websocket_client.receive_json()
    assert msg["success"]
    msg = await websocket_client.receive_json()
    assert msg["event"] == {
        "error": "'dict object' has no attribute 'unknown'",
        "level": "WARNING",
    }


async def test_manifest_list(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test loading manifests."""
    http = await async_get_integration(hass, "http")
    websocket_api = await async_get_integration(hass, "websocket_api")

    await websocket_client.send_json_auto_id({"type": "manifest/list"})

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert sorted(msg["result"], key=lambda manifest: manifest["domain"]) == [
        http.manifest,
        websocket_api.manifest,
    ]


@pytest.mark.parametrize(
    "integrations",
    [
        ["hue", "websocket_api"],
        ["hue", "non_existing", "websocket_api"],
    ],
)
async def test_manifest_list_specific_integrations(
    hass: HomeAssistant, websocket_client, integrations: list[str]
) -> None:
    """Test loading manifests for specific integrations."""
    websocket_api = await async_get_integration(hass, "websocket_api")

    await websocket_client.send_json_auto_id(
        {"type": "manifest/list", "integrations": integrations}
    )
    hue = await async_get_integration(hass, "hue")

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert sorted(msg["result"], key=lambda manifest: manifest["domain"]) == [
        hue.manifest,
        websocket_api.manifest,
    ]


async def test_manifest_get(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test getting a manifest."""
    hue = await async_get_integration(hass, "hue")

    await websocket_client.send_json_auto_id(
        {"type": "manifest/get", "integration": "hue"}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == hue.manifest

    # Non existing
    await websocket_client.send_json_auto_id(
        {"type": "manifest/get", "integration": "non_existing"}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == "not_found"


async def test_entity_source_admin(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Check that we fetch sources correctly."""
    platform = MockEntityPlatform(hass)

    await platform.async_add_entities(
        [MockEntity(name="Entity 1"), MockEntity(name="Entity 2")]
    )

    # Fetch all
    await websocket_client.send_json_auto_id({"type": "entity/source"})

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {
        "test_domain.entity_1": {"domain": "test_platform"},
        "test_domain.entity_2": {"domain": "test_platform"},
    }

    # Mock policy
    hass_admin_user.groups = []
    hass_admin_user.mock_policy(
        {"entities": {"entity_ids": {"test_domain.entity_2": True}}}
    )

    # Fetch all
    await websocket_client.send_json_auto_id({"type": "entity/source"})

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {
        "test_domain.entity_2": {"domain": "test_platform"},
    }


async def test_subscribe_trigger(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test subscribing to a trigger."""
    init_count = sum(hass.bus.async_listeners().values())

    await websocket_client.send_json_auto_id(
        {
            "type": "subscribe_trigger",
            "trigger": {"platform": "event", "event_type": "test_event"},
            "variables": {"hello": "world"},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    # Verify we have a new listener
    assert sum(hass.bus.async_listeners().values()) == init_count + 1

    context = Context()

    hass.bus.async_fire("ignore_event")
    hass.bus.async_fire("test_event", {"hello": "world"}, context=context)
    hass.bus.async_fire("ignore_event")

    async with asyncio.timeout(3):
        msg = await websocket_client.receive_json()

    assert msg["type"] == "event"
    assert msg["event"]["context"]["id"] == context.id
    assert msg["event"]["variables"]["trigger"]["platform"] == "event"

    event = msg["event"]["variables"]["trigger"]["event"]

    assert event["event_type"] == "test_event"
    assert event["data"] == {"hello": "world"}
    assert event["origin"] == "LOCAL"

    await websocket_client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": msg["id"]}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    # Check our listener got unsubscribed
    assert sum(hass.bus.async_listeners().values()) == init_count


@pytest.mark.parametrize(
    ("trigger", "expected_error"),
    [
        # Unknown trigger platform
        (
            {"platform": "nonexistent"},
            {
                "code": "invalid_format",
                "message": "Invalid trigger 'nonexistent' specified at 'trigger[0]'",
            },
        ),
        # Missing mandatory config for the trigger platform
        (
            {"platform": "numeric_state"},
            {
                "code": "invalid_format",
                "message": "required key not provided at 'trigger[0].entity_id'",
            },
        ),
        # Unknown trigger platform in the second trigger
        (
            [
                {"platform": "event", "event_type": "test_event"},
                {"platform": "nonexistent"},
            ],
            {
                "code": "invalid_format",
                "message": "Invalid trigger 'nonexistent' specified at 'trigger[1]'",
            },
        ),
        # Unknown device, raised as an InvalidDeviceAutomationConfig
        (
            {"platform": "device", "domain": "light", "device_id": "nonexistent"},
            {
                "code": "invalid_format",
                "message": "Unknown device 'nonexistent' at 'trigger[0]'",
            },
        ),
        # Empty device or domain of a device trigger, raised as probatio.Invalid
        (
            {"platform": "device", "domain": "", "device_id": "abc123"},
            {
                "code": "invalid_format",
                "message": "required value is empty at 'trigger[0].domain'",
            },
        ),
        (
            {"platform": "device", "domain": "light", "device_id": ""},
            {
                "code": "invalid_format",
                "message": "required value is empty at 'trigger[0].device_id'",
            },
        ),
    ],
)
async def test_subscribe_trigger_config_error(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    trigger: dict | list[dict],
    expected_error: dict,
) -> None:
    """Test trigger config errors are reported to the client without logging."""
    caplog.set_level(logging.ERROR)

    await websocket_client.send_json_auto_id(
        {"type": "subscribe_trigger", "trigger": trigger}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"] == expected_error

    # The expected error is not logged by the default websocket error handler
    assert "Error handling message" not in caplog.text


async def test_subscribe_trigger_template_error_spams_log(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a failing trigger template spams the log.

    This documents unwanted behavior. Unlike subscribe_condition and
    test_condition, subscribe_trigger does not suppress repeated template
    variable errors: a trigger is evaluated event-driven by its platform (here
    via async_track_template_result), outside any trace context, so the
    trace-based suppression used for conditions does not apply. This should be
    fixed in the future so the error is suppressed/forwarded instead of being
    logged on every re-render.
    """
    caplog.set_level(logging.WARNING)
    hass.states.async_set("sensor.test", "1")

    await websocket_client.send_json_auto_id(
        {
            "type": "subscribe_trigger",
            "trigger": {
                "platform": "template",
                "value_template": "{{ states('sensor.test') }}{{ undefined_variable }}",
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    # Each re-render of the template logs the undefined variable error again
    for state in ("2", "3", "4"):
        hass.states.async_set("sensor.test", state)
        await hass.async_block_till_done()

    assert (
        caplog.text.count(
            "Template variable warning: 'undefined_variable' is undefined"
        )
        > 1
    )


async def test_test_condition(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test testing a condition."""
    await websocket_client.send_json_auto_id(
        {
            "type": "test_condition",
            "condition": {
                "condition": "state",
                "entity_id": "hello.world",
                "state": "paulus",
            },
            "variables": {"hello": "world"},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"] == {
        "code": "home_assistant_error",
        "message": "In 'state':\n  In 'state' condition: unknown entity hello.world",
    }

    hass.states.async_set("hello.world", "paulus")

    await websocket_client.send_json_auto_id(
        {
            "type": "test_condition",
            "condition": {
                "condition": "state",
                "entity_id": "hello.world",
                "state": "paulus",
            },
            "variables": {"hello": "world"},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["result"] is True

    await websocket_client.send_json_auto_id(
        {
            "type": "test_condition",
            "condition": {
                "condition": "template",
                "value_template": "{{ is_state('hello.world', 'paulus') }}",
            },
            "variables": {"hello": "world"},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["result"] is True

    await websocket_client.send_json_auto_id(
        {
            "type": "test_condition",
            "condition": {
                "condition": "template",
                "value_template": "{{ is_state('hello.world', 'frenck') }}",
            },
            "variables": {"hello": "world"},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["result"] is False


async def test_test_condition_requires_admin(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test testing a condition requires admin."""
    hass_admin_user.groups = []
    hass.states.async_set("hello.world", "paulus")

    await websocket_client.send_json_auto_id(
        {
            "type": "test_condition",
            "condition": {
                "condition": "state",
                "entity_id": "hello.world",
                "state": "paulus",
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_UNAUTHORIZED


@pytest.mark.parametrize(
    ("value_template", "expected_template_errors"),
    [
        ("{{ no_such_variable }}", ["'no_such_variable' is undefined"]),
        # A single render emitting multiple errors forwards all of them
        ("{{ foo }}{{ bar }}", ["'foo' is undefined", "'bar' is undefined"]),
    ],
)
async def test_test_condition_template_error(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    value_template: str,
    expected_template_errors: list[str],
) -> None:
    """Test template errors are forwarded in the result without being logged."""
    caplog.set_level(logging.WARNING)

    await websocket_client.send_json_auto_id(
        {
            "type": "test_condition",
            "condition": {"condition": "template", "value_template": value_template},
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {
        "result": False,
        "template_errors": expected_template_errors,
    }

    assert "Template variable" not in caplog.text


@pytest.mark.parametrize(
    ("condition", "expected_error"),
    [
        # Missing mandatory config, raised by async_validate_condition_config
        (
            {"condition": "sun"},
            {
                "code": "invalid_format",
                "message": (
                    "at least one of ['before', 'after'] is required at 'condition'"
                ),
            },
        ),
        # Unknown entity registry entry in a nested condition
        (
            {
                "condition": "or",
                "conditions": [
                    {"condition": "state", "entity_id": "light.a", "state": "on"},
                    {
                        "condition": "state",
                        "entity_id": "abcdabcdabcdabcdabcdabcdabcdabcd",
                        "state": "on",
                    },
                ],
            },
            {
                "code": "invalid_format",
                "message": (
                    "Unknown entity registry entry abcdabcdabcdabcdabcdabcdabcdabcd"
                    " at 'condition.conditions[1]'"
                ),
            },
        ),
        # Empty device or domain of a device condition, raised as probatio.Invalid
        (
            {"condition": "device", "domain": "", "device_id": "abc123"},
            {
                "code": "invalid_format",
                "message": "required value is empty at 'condition.domain'",
            },
        ),
        (
            {"condition": "device", "domain": "light", "device_id": ""},
            {
                "code": "invalid_format",
                "message": "required value is empty at 'condition.device_id'",
            },
        ),
        # Failing enabled template, raised by async_condition_from_config
        (
            {
                "condition": "template",
                "value_template": "{{ true }}",
                "enabled": "{{ 1 / 0 }}",
            },
            {
                "code": "home_assistant_error",
                "message": (
                    "Error rendering condition enabled template: "
                    "ZeroDivisionError: division by zero"
                ),
            },
        ),
    ],
)
async def test_test_condition_config_error(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    condition: dict,
    expected_error: dict,
) -> None:
    """Test condition config errors are reported to the client without logging."""
    caplog.set_level(logging.ERROR)

    await websocket_client.send_json_auto_id(
        {"type": "test_condition", "condition": condition}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"] == expected_error

    # The expected error is not logged by the default websocket error handler
    assert "Error handling message" not in caplog.text


async def test_test_condition_check_error_not_logged(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test errors raised while checking the condition are not logged.

    The condition is valid and instantiates fine, but checking it raises (here
    the entity does not exist). The error is reported to the client without
    being logged by the default websocket error handler.
    """
    caplog.set_level(logging.ERROR)

    await websocket_client.send_json_auto_id(
        {
            "type": "test_condition",
            "condition": {
                "condition": "state",
                "entity_id": "hello.world",
                "state": "paulus",
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"] == {
        "code": "home_assistant_error",
        "message": "In 'state':\n  In 'state' condition: unknown entity hello.world",
    }

    assert "Error handling message" not in caplog.text


@pytest.mark.usefixtures("freezer")
async def test_subscribe_condition(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test subscribing to a condition."""
    hass.states.async_set("hello.world", "paulus")

    await websocket_client.send_json_auto_id(
        {
            "type": "subscribe_condition",
            "condition": {
                "condition": "state",
                "entity_id": "hello.world",
                "state": "paulus",
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    subscription_id = msg["id"]

    msg = await websocket_client.receive_json()
    assert msg == {"id": subscription_id, "type": "event", "event": {"result": True}}

    caller_trace = trace.trace_get()
    hass.states.async_set("hello.world", "frenck")
    # The evaluation must not replace the trace of whoever changed the state
    assert trace.trace_get(clear=False) is caller_trace

    msg = await websocket_client.receive_json()
    assert msg == {"id": subscription_id, "type": "event", "event": {"result": False}}

    hass.states.async_remove("hello.world")

    msg = await websocket_client.receive_json()
    assert msg == {
        "id": subscription_id,
        "type": "event",
        "event": {
            "error": "In 'state':\n  In 'state' condition: unknown entity hello.world",
        },
    }


async def test_subscribe_condition_untracked_entity(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test changes to entities used only in a template are polled."""
    hass.states.async_set("hello.world", "paulus")
    hass.states.async_set("hello.other", "on")

    await websocket_client.send_json_auto_id(
        {
            "type": "subscribe_condition",
            "condition": {
                "condition": "and",
                "conditions": [
                    {
                        "condition": "state",
                        "entity_id": "hello.world",
                        "state": "paulus",
                    },
                    {
                        "condition": "template",
                        "value_template": "{{ is_state('hello.other', 'on') }}",
                    },
                ],
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    subscription_id = msg["id"]

    msg = await websocket_client.receive_json()
    assert msg == {"id": subscription_id, "type": "event", "event": {"result": True}}

    hass.states.async_set("hello.other", "off")

    # A pong as the next message shows the change did not send an event
    await websocket_client.send_json_auto_id({"type": "ping"})
    msg = await websocket_client.receive_json()
    assert msg["type"] == "pong"

    freezer.tick(1.1)

    msg = await websocket_client.receive_json()
    assert msg == {"id": subscription_id, "type": "event", "event": {"result": False}}


@pytest.mark.parametrize(
    ("condition", "needs_polling"),
    [
        pytest.param(
            {"condition": "state", "entity_id": "hello.world", "state": "paulus"},
            False,
            id="state",
        ),
        pytest.param(
            {
                "condition": "template",
                "value_template": "{{ is_state('hello.world', 'paulus') }}",
            },
            True,
            id="template",
        ),
    ],
)
async def test_subscribe_condition_polling(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    condition: dict[str, Any],
    needs_polling: bool,
) -> None:
    """Test a condition is only polled when it can change without a state change."""
    hass.states.async_set("hello.world", "paulus")

    with patch(
        "homeassistant.components.websocket_api.commands.async_track_time_interval",
        wraps=async_track_time_interval,
    ) as mock_track_time_interval:
        await websocket_client.send_json_auto_id(
            {"type": "subscribe_condition", "condition": condition}
        )
        msg = await websocket_client.receive_json()

    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert mock_track_time_interval.called is needs_polling


async def test_unsubscribe_condition(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test unsubscribing from a condition removes its listeners."""
    area = area_registry.async_create("Kitchen")
    light = entity_registry.async_get_or_create("light", "test", "kitchen")
    entity_registry.async_update_entity(light.entity_id, area_id=area.id)
    hass.states.async_set(light.entity_id, "on")
    hass.states.async_set("hello.world", "paulus")
    init_count = sum(hass.bus.async_listeners().values())

    await websocket_client.send_json_auto_id(
        {
            "type": "subscribe_condition",
            "condition": {
                "condition": "or",
                "conditions": [
                    {
                        "condition": "state",
                        "entity_id": "hello.world",
                        "state": "paulus",
                    },
                    {"condition": "light.is_on", "target": {"area_id": area.id}},
                ],
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    subscription_id = msg["id"]
    assert sum(hass.bus.async_listeners().values()) > init_count

    msg = await websocket_client.receive_json()
    assert msg == {"id": subscription_id, "type": "event", "event": {"result": True}}

    await websocket_client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": subscription_id}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    assert sum(hass.bus.async_listeners().values()) == init_count


async def test_subscribe_condition_non_admin(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test subscribing to a condition does not require admin."""
    hass_admin_user.groups = []
    hass.states.async_set("hello.world", "paulus")

    await websocket_client.send_json_auto_id(
        {
            "type": "subscribe_condition",
            "condition": {
                "condition": "state",
                "entity_id": "hello.world",
                "state": "paulus",
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    subscription_id = msg["id"]

    msg = await websocket_client.receive_json()
    assert msg == {"id": subscription_id, "type": "event", "event": {"result": True}}


@pytest.mark.parametrize(
    ("value_template", "expected_event"),
    [
        # Undefined variable used in a way that raises: forwarded as an error,
        # with the underlying template error included.
        (
            "{{ trigger.to_state.attributes.event_type == 'double_press' }}",
            {
                "error": "In 'template' condition: UndefinedError: 'trigger' is undefined",
                "template_errors": ["'trigger' is undefined"],
            },
        ),
        # Undefined variable used in a way that only warns: the condition still
        # evaluates to a result, but the template error is forwarded alongside it.
        (
            "{{ no_such_variable }}",
            {"result": False, "template_errors": ["'no_such_variable' is undefined"]},
        ),
        # A single render emitting multiple errors forwards all of them.
        (
            "{{ foo }}{{ bar }}",
            {
                "result": False,
                "template_errors": ["'foo' is undefined", "'bar' is undefined"],
            },
        ),
    ],
)
async def test_subscribe_condition_template_error(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    value_template: str,
    expected_event: dict[str, Any],
) -> None:
    """Test template errors are forwarded as events and don't spam the log."""
    caplog.set_level(logging.WARNING)

    await websocket_client.send_json_auto_id(
        {
            "type": "subscribe_condition",
            "condition": {
                "condition": "template",
                "value_template": value_template,
            },
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    subscription_id = msg["id"]

    msg = await websocket_client.receive_json()
    assert msg == {
        "id": subscription_id,
        "type": "event",
        "event": expected_event,
    }

    # Let the condition be evaluated a few more times
    for _ in range(5):
        freezer.tick(1.1)
        await hass.async_block_till_done()

    # The unchanged result/error is not re-sent; a ping is the next message
    await websocket_client.send_json_auto_id({"type": "ping"})
    msg = await websocket_client.receive_json()
    assert msg["type"] == "pong"

    # The template error is forwarded, not logged
    assert "Template variable warning" not in caplog.text
    assert "Template variable error" not in caplog.text


@pytest.mark.parametrize(
    ("condition", "expected_error"),
    [
        # Validated by the websocket command's schema
        (
            {"blaba": "invalid"},
            {
                "code": "invalid_format",
                "message": (
                    "Unexpected value for condition: 'None'. Expected a condition, "
                    "a list of conditions or a valid template at 'condition'. Got "
                    "{'blaba': 'invalid'}"
                ),
            },
        ),
        (
            {"condition": "state", "entity_id": "hello.world"},
            {
                "code": "invalid_format",
                "message": ("required key not provided at 'condition.state'. Got None"),
            },
        ),
    ],
)
async def test_subscribe_condition_error(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    condition: dict,
    expected_error: dict,
) -> None:
    """Test subscribing to a condition."""
    hass.states.async_set("hello.world", "paulus")

    await websocket_client.send_json_auto_id(
        {"type": "subscribe_condition", "condition": condition}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"] == expected_error


@pytest.mark.parametrize(
    ("condition", "expected_error"),
    [
        # Missing mandatory config, raised by async_validate_condition_config
        (
            {"condition": "sun"},
            {
                "code": "invalid_format",
                "message": (
                    "at least one of ['before', 'after'] is required at 'condition'"
                ),
            },
        ),
        # Unknown entity registry entry in a nested condition
        (
            {
                "condition": "or",
                "conditions": [
                    {"condition": "state", "entity_id": "light.a", "state": "on"},
                    {
                        "condition": "state",
                        "entity_id": "abcdabcdabcdabcdabcdabcdabcdabcd",
                        "state": "on",
                    },
                ],
            },
            {
                "code": "invalid_format",
                "message": (
                    "Unknown entity registry entry abcdabcdabcdabcdabcdabcdabcdabcd"
                    " at 'condition.conditions[1]'"
                ),
            },
        ),
        # Empty device or domain of a device condition, raised as probatio.Invalid
        (
            {"condition": "device", "domain": "", "device_id": "abc123"},
            {
                "code": "invalid_format",
                "message": "required value is empty at 'condition.domain'",
            },
        ),
        (
            {"condition": "device", "domain": "light", "device_id": ""},
            {
                "code": "invalid_format",
                "message": "required value is empty at 'condition.device_id'",
            },
        ),
        # Failing enabled template, raised by async_condition_from_config
        (
            {
                "condition": "template",
                "value_template": "{{ true }}",
                "enabled": "{{ 1 / 0 }}",
            },
            {
                "code": "home_assistant_error",
                "message": (
                    "Error rendering condition enabled template: "
                    "ZeroDivisionError: division by zero"
                ),
            },
        ),
    ],
)
async def test_subscribe_condition_config_error(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    condition: dict,
    expected_error: dict,
) -> None:
    """Test condition config errors are reported to the client without logging."""
    caplog.set_level(logging.ERROR)

    await websocket_client.send_json_auto_id(
        {"type": "subscribe_condition", "condition": condition}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"] == expected_error

    # The expected error is not logged by the default websocket error handler
    assert "Error handling message" not in caplog.text


@pytest.mark.parametrize(
    ("config", "error"),
    [
        (
            {"condition": "state", "entity_id": "sensor.fixture_", "state": "on"},
            "Entity sensor.fixture_ is neither a valid entity ID nor a valid UUID"
            " at 'condition.entity_id'. Got 'sensor.fixture_'",
        ),
        (
            {
                "condition": "state",
                "entity_id": "sensor.fixture",
                "state": "on",
                "password": "fixture-secret",
            },
            "not a valid option at 'condition.password'. Got '**REDACTED**'",
        ),
        (
            "{{ states(",
            "Expected a dictionary at 'condition'. Got '{{ states('",
        ),
    ],
    ids=["incomplete_entity_id", "redacted_invalid_value", "incomplete_template"],
)
async def test_subscribe_condition_schema_error_logging(
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    config: dict[str, str] | str,
    error: str,
) -> None:
    """Report invalid conditions with details while logging only at debug."""
    logger = "homeassistant.components.websocket_api.commands"
    caplog.set_level(logging.DEBUG, logger=logger)
    await websocket_client.send_json_auto_id(
        {"type": "subscribe_condition", "condition": config}
    )
    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"] == {"code": const.ERR_INVALID_FORMAT, "message": error}
    assert [
        record.levelno
        for record in caplog.records
        if record.name == logger
        and record.getMessage() == f"Invalid condition subscription: {error}"
    ] == [logging.DEBUG]
    assert "Error handling message" not in caplog.text


async def test_subscribe_condition_shorthand_template(
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test subscribing to a shorthand template condition."""
    await websocket_client.send_json_auto_id(
        {"type": "subscribe_condition", "condition": "{{ true }}"}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = await websocket_client.receive_json()
    assert msg["event"] == {"result": True}


@pytest.mark.parametrize(
    ("message", "error"),
    [
        pytest.param({}, "required key not provided", id="missing"),
        pytest.param(
            {"condition": 5}, "expected dict or str at 'condition'", id="invalid_type"
        ),
    ],
)
async def test_subscribe_condition_invalid_envelope(
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
    message: dict[str, Any],
    error: str,
) -> None:
    """A malformed envelope still uses the generic error handler."""
    await websocket_client.send_json_auto_id({"type": "subscribe_condition", **message})
    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_INVALID_FORMAT
    assert error in msg["error"]["message"]
    assert [
        record.levelno
        for record in caplog.records
        if "Error handling message" in record.getMessage()
    ] == [logging.ERROR]


async def test_execute_script(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test testing a condition."""
    calls = async_mock_service(
        hass, "domain_test", "test_service", response={"hello": "world"}
    )

    await websocket_client.send_json_auto_id(
        {
            "type": "execute_script",
            "sequence": [
                {
                    "service": "domain_test.test_service",
                    "data": {"hello": "world"},
                    "response_variable": "service_result",
                },
                {"stop": "done", "response_variable": "service_result"},
            ],
        }
    )

    msg_no_var = await websocket_client.receive_json()
    assert msg_no_var["type"] == const.TYPE_RESULT
    assert msg_no_var["success"]
    assert msg_no_var["result"]["response"] == {"hello": "world"}

    await websocket_client.send_json_auto_id(
        {
            "type": "execute_script",
            "sequence": {
                "service": "domain_test.test_service",
                "data": {"hello": "{{ name }}"},
            },
            "variables": {"name": "From variable"},
        }
    )

    msg_var = await websocket_client.receive_json()
    assert msg_var["type"] == const.TYPE_RESULT
    assert msg_var["success"]

    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert len(calls) == 2

    call = calls[0]
    assert call.domain == "domain_test"
    assert call.service == "test_service"
    assert call.data == {"hello": "world"}
    assert call.context.as_dict() == msg_no_var["result"]["context"]

    call = calls[1]
    assert call.domain == "domain_test"
    assert call.service == "test_service"
    assert call.data == {"hello": "From variable"}
    assert call.context.as_dict() == msg_var["result"]["context"]


@pytest.mark.parametrize(
    ("raise_exception", "err_code"),
    [
        (
            HomeAssistantError(
                "Some error",
                translation_domain="test",
                translation_key="test_error",
                translation_placeholders={"option": "bla"},
            ),
            "home_assistant_error",
        ),
        (
            ServiceValidationError(
                "Some error",
                translation_domain="test",
                translation_key="test_error",
                translation_placeholders={"option": "bla"},
            ),
            "service_validation_error",
        ),
    ],
)
@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
async def test_execute_script_err_localization(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    raise_exception: HomeAssistantError,
    err_code: str,
) -> None:
    """Test testing a condition."""
    async_mock_service(
        hass, "domain_test", "test_service", raise_exception=raise_exception
    )

    await websocket_client.send_json_auto_id(
        {
            "type": "execute_script",
            "sequence": [
                {
                    "service": "domain_test.test_service",
                    "data": {"hello": "world"},
                },
                {"stop": "done", "response_variable": "service_result"},
            ],
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"] is False
    assert msg["error"]["code"] == err_code
    assert msg["error"]["message"] == "Some error"
    assert msg["error"]["translation_key"] == "test_error"
    assert msg["error"]["translation_domain"] == "test"
    assert msg["error"]["translation_placeholders"] == {"option": "bla"}


async def test_execute_script_complex_response(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test testing a condition."""
    await async_setup_component(hass, "homeassistant", {})
    await async_setup_component(hass, "calendar", {"calendar": {"platform": "demo"}})
    await hass.async_block_till_done()
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id(
        {
            "type": "execute_script",
            "sequence": [
                {
                    "service": "calendar.get_events",
                    "data": {"duration": {"hours": 24, "minutes": 0, "seconds": 0}},
                    "target": {"entity_id": "calendar.calendar_1"},
                    "response_variable": "service_result",
                },
                {"stop": "done", "response_variable": "service_result"},
            ],
        }
    )

    msg_no_var = await ws_client.receive_json()
    assert msg_no_var["type"] == const.TYPE_RESULT
    assert msg_no_var["success"]
    assert msg_no_var["result"]["response"] == {
        "calendar.calendar_1": {
            "events": [
                {
                    "start": ANY,
                    "end": ANY,
                    "summary": "Future Event",
                    "description": "Future Description",
                    "location": "Future Location",
                }
            ]
        }
    }


async def test_execute_script_with_dynamically_validated_action(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    fake_integration,
) -> None:
    """Test executing a script with an action which is dynamically validated."""

    ws_client = await hass_ws_client(hass)

    module_cache = hass.data[loader.DATA_COMPONENTS]
    module = module_cache["fake_integration.device_action"]
    module.async_call_action_from_config = AsyncMock()
    module.async_validate_action_config = AsyncMock(
        side_effect=lambda hass, config: config
    )

    config_entry = MockConfigEntry(domain="fake_integration", data={})
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )

    await ws_client.send_json_auto_id(
        {
            "type": "execute_script",
            "sequence": [
                {
                    "device_id": device_entry.id,
                    "domain": "fake_integration",
                },
            ],
        }
    )

    msg_no_var = await ws_client.receive_json()
    assert msg_no_var["type"] == const.TYPE_RESULT
    assert msg_no_var["success"]
    assert msg_no_var["result"]["response"] is None

    module.async_validate_action_config.assert_awaited_once()
    module.async_call_action_from_config.assert_awaited_once()


@pytest.mark.parametrize(
    ("sequence", "expected_error"),
    [
        pytest.param(
            [
                {"event": "test_event"},
                {
                    "wait_for_trigger": [
                        {"platform": "event", "event_type": "test_event"},
                        {"platform": "nonexistent"},
                    ]
                },
            ],
            {
                "code": "invalid_format",
                "message": (
                    "Invalid trigger 'nonexistent' specified at "
                    "'sequence[1].wait_for_trigger[1]'. "
                    "Got {'platform': 'nonexistent'}"
                ),
            },
            id="invalid",
        ),
        pytest.param(
            [
                {"event": "test_event"},
                {"device_id": "nonexistent", "domain": "light"},
            ],
            {
                "code": "invalid_format",
                "message": (
                    "Unknown device 'nonexistent' at 'sequence[1]'. "
                    "Got {'device_id': 'nonexistent', 'domain': 'light'}"
                ),
            },
            id="device_automation_error",
        ),
    ],
)
async def test_execute_script_config_error(
    websocket_client: MockHAClientWebSocket,
    sequence: list[dict[str, Any]],
    expected_error: dict[str, str],
) -> None:
    """Test the error when the sequence is rejected by a platform."""
    await websocket_client.send_json_auto_id(
        {"type": "execute_script", "sequence": sequence}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert msg["error"] == expected_error


def _raise_copy(error: Exception) -> Callable[..., None]:
    """Return a side effect which raises a new copy of error on each call."""

    def raise_copy(*args: Any) -> None:
        raise copy(error)

    return raise_copy


@pytest.mark.parametrize(
    ("error", "expected_message"),
    [
        pytest.param(
            InvalidDeviceAutomationConfig("Device has no such trigger"),
            "Device has no such trigger",
            id="untranslated",
        ),
        pytest.param(
            InvalidDeviceAutomationConfig(
                translation_domain="homeassistant",
                translation_key="service_not_found",
                translation_placeholders={"domain": "test", "service": "missing"},
            ),
            "Action test.missing not found",
            id="translated",
        ),
    ],
)
@pytest.mark.parametrize(
    ("command", "validator", "expected_location"),
    [
        pytest.param(
            {
                "type": "subscribe_trigger",
                "trigger": {
                    "platform": "device",
                    "domain": "light",
                    "device_id": "abc",
                },
            },
            "trigger",
            " at 'trigger[0]'",
            id="subscribe_trigger",
        ),
        pytest.param(
            {
                "type": "test_condition",
                "condition": {
                    "condition": "device",
                    "domain": "light",
                    "device_id": "abc",
                },
            },
            "condition",
            " at 'condition'",
            id="test_condition",
        ),
        pytest.param(
            {
                "type": "subscribe_condition",
                "condition": {
                    "condition": "device",
                    "domain": "light",
                    "device_id": "abc",
                },
            },
            "condition",
            " at 'condition'",
            id="subscribe_condition",
        ),
        pytest.param(
            {
                "type": "execute_script",
                "sequence": [{"device_id": "abc", "domain": "light"}],
            },
            "action",
            " at 'sequence[0]'. Got {'device_id': 'abc', 'domain': 'light'}",
            id="execute_script",
        ),
    ],
)
async def test_device_automation_config_error(
    websocket_client: MockHAClientWebSocket,
    command: dict[str, Any],
    validator: str,
    expected_location: str,
    error: InvalidDeviceAutomationConfig,
    expected_message: str,
) -> None:
    """Test a device automation config error is reported as invalid format."""
    with patch(
        f"homeassistant.components.device_automation.{validator}"
        ".async_validate_device_automation_config",
        side_effect=_raise_copy(error),
    ):
        await websocket_client.send_json_auto_id(command)
        msg = await websocket_client.receive_json()

    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    # An invalid format error carries no translation
    assert msg["error"] == {
        "code": "invalid_format",
        "message": f"{expected_message}{expected_location}",
    }


@pytest.mark.parametrize(
    ("error", "expected_error"),
    [
        pytest.param(
            InvalidDeviceAutomationConfig("Device has no such trigger"),
            {
                "message": "Device has no such trigger",
                "path": [0],
                "code": None,
                "translation_key": None,
                "translation_domain": None,
                "translation_placeholders": {},
            },
            id="untranslated",
        ),
        pytest.param(
            InvalidDeviceAutomationConfig(
                path=["device_id"],
                translation_domain="homeassistant",
                translation_key="service_not_found",
                translation_placeholders={"domain": "test", "service": "missing"},
            ),
            {
                "message": "Action test.missing not found",
                "path": [0, "device_id"],
                "code": None,
                "translation_key": "service_not_found",
                "translation_domain": "homeassistant",
                "translation_placeholders": {"domain": "test", "service": "missing"},
            },
            id="translated",
        ),
    ],
)
async def test_validate_config_device_automation_error(
    websocket_client: MockHAClientWebSocket,
    error: InvalidDeviceAutomationConfig,
    expected_error: dict[str, Any],
) -> None:
    """Test a device automation config error keeps its translation and path."""
    with patch(
        "homeassistant.components.device_automation.trigger"
        ".async_validate_device_automation_config",
        side_effect=_raise_copy(error),
    ):
        await websocket_client.send_json_auto_id(
            {
                "type": "validate_config",
                "triggers": [
                    {"platform": "device", "domain": "light", "device_id": "abc"}
                ],
            }
        )
        msg = await websocket_client.receive_json()

    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"]["triggers"]["errors"] == [expected_error]


async def test_subscribe_bootstrap_progress(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test bootstrap progress updates are forwarded."""
    await websocket_client.send_json_auto_id({"type": "subscribe_bootstrap_progress"})
    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["success"]

    message = BootstrapProgress(
        phase=BootstrapPhase.SETUP,
        elapsed=1.5,
        integrations=BootstrapIntegrationsProgress(total=3, done=1, failed=["fail"]),
        active={"slow": 1.0},
    )
    _async_set_bootstrap_progress_source(hass, lambda: message)
    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "phase": "setup",
        "elapsed": 1.5,
        "integrations": {"total": 3, "done": 1, "failed": ["fail"]},
        "active": {"slow": 1.0},
    }


async def test_subscribe_bootstrap_progress_sends_current_progress(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test a (re)connecting client gets the current progress right away."""
    progress = {"phase": "setup"}
    _async_set_bootstrap_progress_source(hass, progress.copy)
    first = await hass_ws_client(hass)
    await first.send_json_auto_id({"type": "subscribe_bootstrap_progress"})
    assert (await first.receive_json())["success"]
    assert (await first.receive_json())["event"] == {"phase": "setup"}
    await first.close()

    progress["phase"] = "wrap_up"
    reconnected = await hass_ws_client(hass)
    await reconnected.send_json_auto_id({"type": "subscribe_bootstrap_progress"})
    assert (await reconnected.receive_json())["success"]
    assert (await reconnected.receive_json())["event"] == {"phase": "wrap_up"}


async def test_subscribe_system_state(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test subscribing to the system state."""
    system_state.async_set_home_assistant_restart_required(hass, "hacs")

    await websocket_client.send_json_auto_id({"type": "subscribe_system_state"})

    msg = await websocket_client.receive_json()
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "home_assistant_restart_dismissed": False,
        "home_assistant_restart_required": True,
        "home_assistant_restart_sources": ["hacs"],
        "host_reboot_dismissed": False,
        "host_reboot_required": False,
    }

    system_state.async_set_home_assistant_restart_required(hass, "demo")

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["event"] == {
        "home_assistant_restart_dismissed": False,
        "home_assistant_restart_required": True,
        "home_assistant_restart_sources": ["demo", "hacs"],
        "host_reboot_dismissed": False,
        "host_reboot_required": False,
    }


async def test_dismiss_system_state(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test dismissing the pending restart reaches every subscriber."""
    system_state.async_set_home_assistant_restart_required(hass, "hacs")

    await websocket_client.send_json_auto_id({"type": "subscribe_system_state"})
    subscription = (await websocket_client.receive_json())["id"]
    msg = await websocket_client.receive_json()
    assert msg["event"]["home_assistant_restart_dismissed"] is False

    await websocket_client.send_json_auto_id({"type": "dismiss_system_state"})

    msg = await websocket_client.receive_json()
    assert msg["id"] == subscription
    assert msg["event"] == {
        "home_assistant_restart_dismissed": True,
        "home_assistant_restart_required": True,
        "home_assistant_restart_sources": ["hacs"],
        "host_reboot_dismissed": False,
        "host_reboot_required": False,
    }

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]


@pytest.mark.parametrize("command", ["subscribe_system_state", "dismiss_system_state"])
async def test_system_state_requires_admin(
    websocket_client: MockHAClientWebSocket, hass_admin_user: MockUser, command: str
) -> None:
    """Test the system state commands are for admins only."""
    hass_admin_user.groups = []
    await websocket_client.send_json_auto_id({"type": command})

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == const.ERR_UNAUTHORIZED


async def test_integration_setup_info(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test integration setup info."""
    with patch(
        "homeassistant.components.websocket_api.commands.async_get_setup_timings",
        return_value={
            "august": 12.5,
            "isy994": 12.8,
        },
    ):
        await websocket_client.send_json_auto_id({"type": "integration/setup_info"})
        msg = await websocket_client.receive_json()

    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == [
        {"domain": "august", "seconds": 12.5},
        {"domain": "isy994", "seconds": 12.8},
    ]


@pytest.mark.parametrize(
    ("key", "config"),
    [
        ("triggers", {"platform": "event", "event_type": "hello"}),
        ("triggers", [{"platform": "event", "event_type": "hello"}]),
        (
            "conditions",
            {"condition": "state", "entity_id": "hello.world", "state": "paulus"},
        ),
        (
            "conditions",
            [{"condition": "state", "entity_id": "hello.world", "state": "paulus"}],
        ),
        (
            "conditions",
            [
                {
                    "condition": "state",
                    "options": {"entity_id": "hello.world", "state": "paulus"},
                },
                {
                    "or": [
                        {
                            "condition": "numeric_state",
                            "options": {"entity_id": "hello.world", "above": 5},
                        },
                        {
                            "condition": "template",
                            "enabled": "{{ true }}",
                            "options": {"value_template": "{{ true }}"},
                        },
                        {"condition": "time", "options": {"after": "10:00"}},
                        {"condition": "trigger", "options": {"id": "hello"}},
                    ]
                },
            ],
        ),
        (
            "actions",
            [
                {
                    "if": [
                        {
                            "condition": "state",
                            "options": {"entity_id": "hello.world", "state": "paulus"},
                        }
                    ],
                    "then": [
                        {
                            "condition": "state",
                            "options": {"entity_id": "hello.world", "state": "paulus"},
                        }
                    ],
                }
            ],
        ),
        ("actions", {"service": "domain_test.test_service"}),
        ("actions", [{"service": "domain_test.test_service"}]),
    ],
)
async def test_validate_config_works(
    websocket_client: MockHAClientWebSocket,
    key: str,
    config: dict[str, Any] | list[dict[str, Any]],
) -> None:
    """Test config validation."""
    await websocket_client.send_json_auto_id({"type": "validate_config", key: config})

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {key: {"valid": True, "error": None, "errors": []}}


_UNKNOWN_DEVICE_CONDITION = {
    "condition": "device",
    "device_id": "a51a57e5af051eb403d56eb9e6fd691c",
    "domain": "sensor",
    "entity_id": "7d18a157b7c00adbf2982ea7de0d0362",
    "type": "is_carbon_dioxide",
    "above": 50,
}
_UNKNOWN_DEVICE_ACTION = {
    "device_id": "a51a57e5af051eb403d56eb9e6fd691c",
    "domain": "light",
    "entity_id": "7d18a157b7c00adbf2982ea7de0d0362",
    "type": "turn_on",
}
_UNKNOWN_TRIGGER = {"platform": "non_existing"}
_VALID_TRIGGER = {"platform": "event", "event_type": "hello"}
_VALID_ACTION = {"delay": 1}


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(
            {"triggers": {"platform": "non_existing", "event_type": "hello"}},
            id="single_trigger",
        ),
        pytest.param({"triggers": [5]}, id="trigger_list_not_a_mapping"),
        pytest.param({"triggers": [_UNKNOWN_TRIGGER]}, id="trigger_list"),
        pytest.param(
            {"triggers": {"platform": "state"}},
            id="single_trigger_with_path",
        ),
        pytest.param(
            {"triggers": [{"platform": "state"}]},
            id="trigger_list_with_path",
        ),
        pytest.param(
            {"triggers": [{"platform": "time_pattern", "hours": None}]},
            id="time_pattern_wrong_value_type",
        ),
        pytest.param(
            {"triggers": {"triggers": [_VALID_TRIGGER, {"platform": "x"}]}},
            id="single_trigger_sublist",
        ),
        pytest.param(
            {
                "conditions": {
                    "condition": "state",
                    "entity_id": "abcd" * 8,
                    "state": "on",
                }
            },
            id="single_condition",
        ),
        pytest.param(
            {
                "conditions": [
                    {"condition": "state", "entity_id": "abcd" * 8, "state": "on"}
                ]
            },
            id="condition_list",
        ),
        pytest.param(
            {
                "conditions": {
                    "condition": "and",
                    "conditions": {
                        "condition": "state",
                        "entity_id": "abcd" * 8,
                        "state": "on",
                    },
                }
            },
            id="single_condition_nested_single_condition",
        ),
        pytest.param(
            {"actions": {"wait_for_trigger": _UNKNOWN_TRIGGER}},
            id="single_action_nested_single_trigger",
        ),
        pytest.param(
            {"actions": [{"wait_for_trigger": [_UNKNOWN_TRIGGER]}]},
            id="action_list",
        ),
        pytest.param(
            {
                "conditions": {
                    "condition": "non_existing",
                    "entity_id": "hello.world",
                    "state": "paulus",
                }
            },
            id="single_condition_unknown_condition",
        ),
        pytest.param(
            {"conditions": _UNKNOWN_DEVICE_CONDITION},
            id="single_condition_home_assistant_error",
        ),
        pytest.param(
            {"actions": {"non_existing": "domain_test.test_service"}},
            id="single_action_unknown_action",
        ),
        pytest.param(
            {"actions": [_VALID_ACTION, {"delay": 1, "bogus": 2}, {"delay": "abc"}]},
            id="schema_errors",
        ),
        pytest.param(
            {
                "triggers": [
                    _VALID_TRIGGER,
                    {"platform": "state"},
                    _UNKNOWN_TRIGGER,
                ]
            },
            id="platform_errors",
        ),
        pytest.param(
            {"conditions": [_UNKNOWN_DEVICE_CONDITION]},
            id="home_assistant_error",
        ),
        pytest.param(
            {
                "actions": [
                    {
                        "if": [_UNKNOWN_DEVICE_CONDITION],
                        "then": [{"wait_for_trigger": [_UNKNOWN_TRIGGER]}],
                        "else": [
                            {
                                "choose": [
                                    {
                                        "conditions": [_UNKNOWN_DEVICE_CONDITION],
                                        "sequence": [
                                            _VALID_ACTION,
                                            _UNKNOWN_DEVICE_ACTION,
                                        ],
                                    }
                                ],
                                "default": [_UNKNOWN_DEVICE_ACTION],
                            }
                        ],
                    }
                ]
            },
            id="nested_blocks",
        ),
        pytest.param(
            {"actions": {"repeat": {"count": 2, "sequence": _UNKNOWN_DEVICE_ACTION}}},
            id="nested_single_items",
        ),
        pytest.param(
            {
                "conditions": [
                    {"or": [_UNKNOWN_DEVICE_CONDITION]},
                    {"not": _UNKNOWN_DEVICE_CONDITION},
                ]
            },
            id="condition_shorthand",
        ),
        pytest.param(
            {
                "triggers": [
                    _VALID_TRIGGER,
                    {"triggers": [_VALID_TRIGGER, _UNKNOWN_TRIGGER]},
                ]
            },
            id="trigger_sublist",
        ),
        pytest.param(
            {
                "actions": [
                    {
                        "parallel": [
                            _UNKNOWN_DEVICE_ACTION,
                            [_VALID_ACTION, _UNKNOWN_DEVICE_ACTION],
                            {"sequence": [_UNKNOWN_DEVICE_ACTION]},
                        ]
                    }
                ]
            },
            id="parallel",
        ),
        pytest.param(
            {
                "actions": [
                    {"delay": 1, "bogus": 2},
                    _UNKNOWN_DEVICE_ACTION,
                    {"wait_for_trigger": [_UNKNOWN_TRIGGER]},
                ]
            },
            id="schema_and_platform_errors",
        ),
        pytest.param(
            {
                "triggers": [_UNKNOWN_TRIGGER],
                "conditions": [_UNKNOWN_DEVICE_CONDITION],
                "actions": [_VALID_ACTION],
            },
            id="errors_in_two_keys",
        ),
        pytest.param(
            {
                "triggers": [
                    {
                        "trigger": "state",
                        "alias": "outer",
                        "options": {
                            "entity_id": "light.test",
                            "alias": "inner",
                            "id": "inner",
                        },
                    },
                    {
                        "triggers": [
                            {
                                "trigger": "state",
                                "options": {"platform": "time", "at": "10:00:00"},
                            }
                        ]
                    },
                ],
                "actions": [
                    {
                        "wait_for_trigger": [
                            {
                                "trigger": "time",
                                "options": {"at": "10:00:00", "enabled": False},
                            }
                        ]
                    }
                ],
            },
            id="trigger_base_keys_in_options",
        ),
        pytest.param(
            {
                "triggers": [{"trigger": 5}, {"triggers": [{"trigger": 5}]}],
                "actions": [{"wait_for_trigger": [{"trigger": 5}]}],
            },
            id="trigger_not_string",
        ),
        pytest.param(
            {
                "conditions": [
                    {"condition": "state", "options": {"state": "on"}},
                    {
                        "and": [
                            {
                                "condition": "numeric_state",
                                "options": {
                                    "entity_id": "sensor.test",
                                    "above": "invalid",
                                },
                            }
                        ]
                    },
                    {
                        "condition": "state",
                        "options": {
                            "entity_id": "7d18a157b7c00adbf2982ea7de0d0362",
                            "state": "on",
                        },
                    },
                ],
                "actions": [
                    {
                        "if": [{"condition": "template", "options": {}}],
                        "then": [
                            {"condition": "time", "options": {"after": "invalid"}}
                        ],
                    }
                ],
            },
            id="condition_options",
        ),
    ],
)
async def test_validate_config_invalid(
    websocket_client: MockHAClientWebSocket,
    snapshot: SnapshotAssertion,
    config: dict[str, Any],
) -> None:
    """Test the errors of each key are returned, with their paths."""
    await websocket_client.send_json_auto_id({"type": "validate_config", **config})

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == snapshot


@pytest.mark.parametrize(
    ("key", "base_config"),
    [
        pytest.param("triggers", {"platform": "device"}, id="trigger"),
        pytest.param("conditions", {"condition": "device"}, id="condition"),
        pytest.param("actions", {}, id="action"),
    ],
)
async def test_validate_config_device_automation_non_string_entity_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    websocket_client: MockHAClientWebSocket,
    snapshot: SnapshotAssertion,
    key: str,
    base_config: dict[str, Any],
) -> None:
    """Test a device automation with a non-string entity ID is a validation error."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )
    config = base_config | {
        "device_id": device.id,
        "domain": "light",
        "entity_id": 5,
        "type": "turn_on",
    }

    await websocket_client.send_json_auto_id({"type": "validate_config", key: [config]})

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == snapshot


async def test_validate_config_validator_unexpected_error(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test a validator raising an unexpected exception gives a validation error."""
    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass,
        "test.trigger",
        Mock(
            spec=["async_validate_trigger_config"],
            async_validate_trigger_config=AsyncMock(side_effect=KeyError("subtype")),
        ),
    )

    await websocket_client.send_json_auto_id(
        {"type": "validate_config", "triggers": [{"trigger": "test"}]}
    )

    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]
    assert msg["result"] == {
        "triggers": {
            "valid": False,
            "error": (
                "Unexpected error during validation: KeyError('subtype') at '[0]'"
            ),
            "errors": [
                {
                    "message": (
                        "Unexpected error during validation: KeyError('subtype')"
                    ),
                    "path": [0],
                    "code": None,
                    "translation_key": None,
                    "translation_domain": None,
                    "translation_placeholders": {},
                }
            ],
        }
    }


async def test_message_coalescing(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test enabling message coalescing."""
    await websocket_client.send_json(
        {
            "id": 1,
            "type": "supported_features",
            "features": {FEATURE_COALESCE_MESSAGES: 1},
        }
    )
    hass.states.async_set("light.permitted", "on", {"color": "red"})

    data = await websocket_client.receive_str()
    msg = json_loads(data)
    assert msg["id"] == 1
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    await websocket_client.send_json({"id": 7, "type": "subscribe_entities"})

    data = await websocket_client.receive_str()
    msgs = json_loads(data)
    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "a": {
            "light.permitted": {"a": {"color": "red"}, "c": ANY, "lc": ANY, "s": "on"}
        }
    }

    hass.states.async_set("light.permitted", "on", {"color": "yellow"})
    hass.states.async_set("light.permitted", "on", {"color": "green"})
    hass.states.async_set("light.permitted", "on", {"color": "blue"})

    data = await websocket_client.receive_str()
    msgs = json_loads(data)

    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {"light.permitted": {"+": {"a": {"color": "yellow"}, "c": ANY, "lu": ANY}}}
    }

    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {"light.permitted": {"+": {"a": {"color": "green"}, "c": ANY, "lu": ANY}}}
    }

    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {"light.permitted": {"+": {"a": {"color": "blue"}, "c": ANY, "lu": ANY}}}
    }

    hass.states.async_set("light.permitted", "on", {"color": "yellow"})
    hass.states.async_set("light.permitted", "on", {"color": "green"})
    hass.states.async_set("light.permitted", "on", {"color": "blue"})
    await websocket_client.close()
    await hass.async_block_till_done()


async def test_message_coalescing_not_supported_by_websocket_client(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test enabling message coalescing not supported by websocket client."""
    await websocket_client.send_json({"id": 7, "type": "subscribe_entities"})

    data = await websocket_client.receive_str()
    msg = json_loads(data)
    assert msg["id"] == 7
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    hass.states.async_set("light.permitted", "on", {"color": "red"})
    hass.states.async_set("light.permitted", "on", {"color": "blue"})

    data = await websocket_client.receive_str()
    msg = json_loads(data)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {"a": {}}

    data = await websocket_client.receive_str()
    msg = json_loads(data)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "a": {
            "light.permitted": {"a": {"color": "red"}, "c": ANY, "lc": ANY, "s": "on"}
        }
    }

    data = await websocket_client.receive_str()
    msg = json_loads(data)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {"light.permitted": {"+": {"a": {"color": "blue"}, "c": ANY, "lu": ANY}}}
    }
    await websocket_client.close()
    await hass.async_block_till_done()


async def test_client_message_coalescing(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test client message coalescing."""
    await websocket_client.send_json(
        [
            {
                "id": 1,
                "type": "supported_features",
                "features": {FEATURE_COALESCE_MESSAGES: 1},
            },
            {"id": 7, "type": "subscribe_entities"},
        ]
    )
    hass.states.async_set("light.permitted", "on", {"color": "red"})

    data = await websocket_client.receive_str()
    msgs = json_loads(data)

    msg = msgs.pop(0)
    assert msg["id"] == 1
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "a": {
            "light.permitted": {"a": {"color": "red"}, "c": ANY, "lc": ANY, "s": "on"}
        }
    }

    hass.states.async_set("light.permitted", "on", {"color": "yellow"})
    hass.states.async_set("light.permitted", "on", {"color": "green"})
    hass.states.async_set("light.permitted", "on", {"color": "blue"})

    data = await websocket_client.receive_str()
    msgs = json_loads(data)

    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {"light.permitted": {"+": {"a": {"color": "yellow"}, "c": ANY, "lu": ANY}}}
    }

    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {"light.permitted": {"+": {"a": {"color": "green"}, "c": ANY, "lu": ANY}}}
    }

    msg = msgs.pop(0)
    assert msg["id"] == 7
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {"light.permitted": {"+": {"a": {"color": "blue"}, "c": ANY, "lu": ANY}}}
    }

    hass.states.async_set("light.permitted", "on", {"color": "yellow"})
    hass.states.async_set("light.permitted", "on", {"color": "green"})
    hass.states.async_set("light.permitted", "on", {"color": "blue"})
    await websocket_client.close()
    await hass.async_block_till_done()


async def test_integration_descriptions(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can get integration descriptions."""
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "integration/descriptions"})
    response = await ws_client.receive_json()

    assert response["success"]
    assert response["result"]


async def test_subscribe_entities_chained_state_change(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
) -> None:
    """Test chaining state changed events.

    Ensure the websocket sends the off state after
    the on state.
    """

    @callback
    def auto_off_listener(event):
        hass.states.async_set("light.permitted", "off")

    async_track_state_change_event(hass, ["light.permitted"], auto_off_listener)

    await websocket_client.send_json_auto_id({"type": "subscribe_entities"})

    data = await websocket_client.receive_str()
    msg = json_loads(data)
    subscription = msg["id"]
    assert msg["type"] == const.TYPE_RESULT
    assert msg["success"]

    data = await websocket_client.receive_str()
    msg = json_loads(data)
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {"a": {}}

    hass.states.async_set("light.permitted", "on")
    data = await websocket_client.receive_str()
    msg = json_loads(data)
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "a": {"light.permitted": {"a": {}, "c": ANY, "lc": ANY, "s": "on"}}
    }
    data = await websocket_client.receive_str()
    msg = json_loads(data)
    assert msg["id"] == subscription
    assert msg["type"] == "event"
    assert msg["event"] == {
        "c": {"light.permitted": {"+": {"c": ANY, "lc": ANY, "s": "off"}}}
    }

    await websocket_client.close()
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("domain", "result"),
    [
        ("config", {"integration_loaded": True}),
        ("non_existing_domain", {"integration_loaded": False}),
    ],
)
async def test_wait_integration(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    domain: str,
    result: dict[str, Any],
) -> None:
    """Test we can get wait for an integration to load."""
    assert await async_setup_component(hass, "config", {})
    ws_client = await hass_ws_client(hass)

    await ws_client.send_json_auto_id({"type": "integration/wait", "domain": domain})
    response = await ws_client.receive_json()
    assert response == {
        "id": ANY,
        "result": result,
        "success": True,
        "type": "result",
    }


async def test_wait_integration_startup(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can get wait for an integration to load during startup."""
    ws_client = await hass_ws_client(hass)

    setup_stall = asyncio.Event()
    setup_started = asyncio.Event()

    async def mock_setup(hass: HomeAssistant, _) -> bool:
        setup_started.set()
        await setup_stall.wait()
        return True

    mock_integration(hass, MockModule("test", async_setup=mock_setup))

    # The integration is not loaded, and is also not scheduled to load
    await ws_client.send_json_auto_id({"type": "integration/wait", "domain": "test"})
    response = await ws_client.receive_json()
    assert response == {
        "id": ANY,
        "result": {"integration_loaded": False},
        "success": True,
        "type": "result",
    }

    # Mark the component as scheduled to be loaded
    async_set_domains_to_be_loaded(hass, {"test"})

    # Start loading the component, including its config entries
    hass.async_create_task(async_setup_component(hass, "test", {}))
    await setup_started.wait()

    # The component is not yet loaded
    assert "test" not in hass.config.components

    # Allow setup to proceed
    setup_stall.set()

    # The component is scheduled to load, this will block until
    # the config entry is loaded
    await ws_client.send_json_auto_id({"type": "integration/wait", "domain": "test"})
    response = await ws_client.receive_json()
    assert response == {
        "id": ANY,
        "result": {"integration_loaded": True},
        "success": True,
        "type": "result",
    }

    # The component has been loaded
    assert "test" in hass.config.components


async def test_extract_from_target(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test extract_from_target command with mixed target types."""

    async def call_command(target: dict[str, list[str]]) -> Any:
        await websocket_client.send_json_auto_id(
            {"type": "extract_from_target", "target": target}
        )
        return await websocket_client.receive_json()

    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    device1 = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "device1")},
    )

    device2 = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "device2")},
    )

    area_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "device3")},
    )

    label2_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "device4")},
    )

    kitchen_area = area_registry.async_create("Kitchen")
    living_room_area = area_registry.async_create("Living Room")
    label_area = area_registry.async_create("Bathroom")
    label1 = label_registry.async_create("Test Label 1")
    label2 = label_registry.async_create("Test Label 2")

    # Associate devices with areas and labels
    device_registry.async_update_device(area_device.id, area_id=kitchen_area.id)
    device_registry.async_update_device(label2_device.id, labels={label2.label_id})
    area_registry.async_update(label_area.id, labels={label1.label_id})

    # Setup entities with targets
    device1_entity1 = entity_registry.async_get_or_create(
        "light", "test", "unique1", device_id=device1.id
    )
    device1_entity2 = entity_registry.async_get_or_create(
        "switch", "test", "unique2", device_id=device1.id
    )
    device2_entity = entity_registry.async_get_or_create(
        "sensor", "test", "unique3", device_id=device2.id
    )
    area_device_entity = entity_registry.async_get_or_create(
        "light", "test", "unique4", device_id=area_device.id
    )
    area_entity = entity_registry.async_get_or_create("switch", "test", "unique5")
    label_device_entity = entity_registry.async_get_or_create(
        "light", "test", "unique6", device_id=label2_device.id
    )
    label_entity = entity_registry.async_get_or_create("switch", "test", "unique7")

    # Associate entities with areas and labels
    entity_registry.async_update_entity(
        area_entity.entity_id, area_id=living_room_area.id
    )
    entity_registry.async_update_entity(
        label_entity.entity_id, labels={label1.label_id}
    )

    msg = await call_command({"entity_id": ["light.unknown_entity"]})
    _assert_extract_from_target_command_result(msg, entities={"light.unknown_entity"})

    msg = await call_command({"device_id": [device1.id, device2.id]})
    _assert_extract_from_target_command_result(
        msg,
        entities={
            device1_entity1.entity_id,
            device1_entity2.entity_id,
            device2_entity.entity_id,
        },
        devices={device1.id, device2.id},
    )

    msg = await call_command({"area_id": [kitchen_area.id, living_room_area.id]})
    _assert_extract_from_target_command_result(
        msg,
        entities={area_device_entity.entity_id, area_entity.entity_id},
        areas={kitchen_area.id, living_room_area.id},
        devices={area_device.id},
    )

    msg = await call_command({"label_id": [label1.label_id, label2.label_id]})
    _assert_extract_from_target_command_result(
        msg,
        entities={label_device_entity.entity_id, label_entity.entity_id},
        devices={label2_device.id},
        areas={label_area.id},
    )

    # Test multiple mixed targets
    msg = await call_command(
        {
            "entity_id": ["light.direct"],
            "device_id": [device1.id],
            "area_id": [kitchen_area.id],
            "label_id": [label1.label_id],
        },
    )
    _assert_extract_from_target_command_result(
        msg,
        entities={
            "light.direct",
            device1_entity1.entity_id,
            device1_entity2.entity_id,
            area_device_entity.entity_id,
            label_entity.entity_id,
        },
        devices={device1.id, area_device.id},
        areas={kitchen_area.id, label_area.id},
    )

    # Test excluding from mixed targets
    msg = await call_command(
        {
            "entity_id": ["light.direct"],
            "device_id": [device1.id],
            "area_id": [kitchen_area.id],
            "label_id": [label1.label_id],
            "exclude": {
                "entity_id": [device1_entity2.entity_id],
                "area_id": [kitchen_area.id],
            },
        },
    )
    _assert_extract_from_target_command_result(
        msg,
        entities={
            "light.direct",
            device1_entity1.entity_id,
            label_entity.entity_id,
        },
        devices={device1.id},
        areas={label_area.id},
    )

    # A target which only has an exclude block is accepted while editing
    msg = await call_command({"exclude": {"entity_id": ["light.direct"]}})
    _assert_extract_from_target_command_result(msg)


async def test_extract_from_target_expand_group(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test extract_from_target command with expand_group parameter."""
    await async_setup_component(
        hass,
        "group",
        {
            "group": {
                "test_group": {
                    "name": "Test Group",
                    "entities": ["light.kitchen", "light.living_room"],
                }
            }
        },
    )

    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("light.living_room", "off")

    # Test without expand_group (default False)
    await websocket_client.send_json_auto_id(
        {
            "type": "extract_from_target",
            "target": {"entity_id": ["group.test_group"]},
        }
    )
    msg = await websocket_client.receive_json()
    _assert_extract_from_target_command_result(msg, entities={"group.test_group"})

    # Test with expand_group=True
    await websocket_client.send_json_auto_id(
        {
            "type": "extract_from_target",
            "target": {"entity_id": ["group.test_group"]},
            "expand_group": True,
        }
    )
    msg = await websocket_client.receive_json()
    _assert_extract_from_target_command_result(
        msg,
        entities={"light.kitchen", "light.living_room"},
    )


async def test_extract_from_target_primary_entities_only(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test extract_from_target command with primary_entities_only parameter."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)

    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "device1")},
    )

    primary_entity = entity_registry.async_get_or_create(
        "light", "test", "unique1", device_id=device.id
    )
    diagnostic_entity = entity_registry.async_get_or_create(
        "sensor",
        "test",
        "unique2",
        device_id=device.id,
        entity_category=EntityCategory.DIAGNOSTIC,
    )
    config_entity = entity_registry.async_get_or_create(
        "switch",
        "test",
        "unique3",
        device_id=device.id,
        entity_category=EntityCategory.CONFIG,
    )

    # Default (primary_entities_only=True): config/diagnostic entities excluded
    await websocket_client.send_json_auto_id(
        {
            "type": "extract_from_target",
            "target": {"device_id": [device.id]},
        }
    )
    msg = await websocket_client.receive_json()
    _assert_extract_from_target_command_result(
        msg,
        entities={primary_entity.entity_id},
        devices={device.id},
    )

    # Explicit primary_entities_only=True
    await websocket_client.send_json_auto_id(
        {
            "type": "extract_from_target",
            "target": {"device_id": [device.id]},
            "primary_entities_only": True,
        }
    )
    msg = await websocket_client.receive_json()
    _assert_extract_from_target_command_result(
        msg,
        entities={primary_entity.entity_id},
        devices={device.id},
    )

    # primary_entities_only=False: config/diagnostic entities included
    await websocket_client.send_json_auto_id(
        {
            "type": "extract_from_target",
            "target": {"device_id": [device.id]},
            "primary_entities_only": False,
        }
    )
    msg = await websocket_client.receive_json()
    _assert_extract_from_target_command_result(
        msg,
        entities={
            primary_entity.entity_id,
            diagnostic_entity.entity_id,
            config_entity.entity_id,
        },
        devices={device.id},
    )


async def test_extract_from_target_missing_entities(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test extract_from_target command with missing device IDs, area IDs, etc."""
    await websocket_client.send_json_auto_id(
        {
            "type": "extract_from_target",
            "target": {
                "device_id": ["non_existent_device"],
                "area_id": ["non_existent_area"],
                "label_id": ["non_existent_label"],
            },
        }
    )

    msg = await websocket_client.receive_json()
    # Non-existent devices/areas are still referenced but reported as missing
    _assert_extract_from_target_command_result(
        msg,
        devices={"non_existent_device"},
        areas={"non_existent_area"},
        missing_areas={"non_existent_area"},
        missing_devices={"non_existent_device"},
        missing_labels={"non_existent_label"},
    )


async def test_extract_from_target_empty_target(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test extract_from_target command with empty target."""
    await websocket_client.send_json_auto_id(
        {
            "type": "extract_from_target",
            "target": {},
        }
    )

    msg = await websocket_client.receive_json()
    _assert_extract_from_target_command_result(msg)


async def test_extract_from_target_validation_error(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test extract_from_target command with invalid target data."""
    await websocket_client.send_json_auto_id(
        {
            "type": "extract_from_target",
            "target": "invalid",  # Should be a dict, not string
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["type"] == const.TYPE_RESULT
    assert not msg["success"]
    assert "error" in msg


async def test_explain_target(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test explain_target command."""
    kitchen = area_registry.async_create("Kitchen")
    in_kitchen = entity_registry.async_get_or_create("light", "test", "unique1")
    entity_registry.async_update_entity(in_kitchen.entity_id, area_id=kitchen.id)
    other = entity_registry.async_get_or_create("light", "test", "unique2")

    await websocket_client.send_json_auto_id(
        {
            "type": "explain_target",
            "target": {
                "area_id": [kitchen.id],
                "entity_id": [other.entity_id],
                "exclude": {"entity_id": [in_kitchen.entity_id, "light.not_targeted"]},
            },
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "includes": [
            {
                "type": "entity",
                "id": other.entity_id,
                "entities": [other.entity_id],
                "referenced_areas": [],
                "referenced_devices": [],
            },
            {
                "type": "area",
                "id": kitchen.id,
                "entities": [in_kitchen.entity_id],
                "referenced_areas": [kitchen.id],
                "referenced_devices": [],
            },
        ],
        "excludes": [
            {
                "type": "entity",
                "id": "light.not_targeted",
                "removed": [],
            },
            {
                "type": "entity",
                "id": in_kitchen.entity_id,
                "removed": [
                    {
                        "type": "area",
                        "id": kitchen.id,
                        "entities": [in_kitchen.entity_id],
                    }
                ],
            },
        ],
    }


async def test_explain_target_all_entities(
    hass: HomeAssistant, websocket_client: MockHAClientWebSocket
) -> None:
    """Test explain_target command when all entities are targeted."""
    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("light.hallway", "on")

    await websocket_client.send_json_auto_id(
        {
            "type": "explain_target",
            "target": {"entity_id": "all", "exclude": {"entity_id": "light.kitchen"}},
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "includes": [
            {
                "type": "entity",
                "id": "all",
                "entities": ["light.hallway", "light.kitchen"],
                "referenced_areas": [],
                "referenced_devices": [],
            }
        ],
        "excludes": [
            {
                "type": "entity",
                "id": "light.kitchen",
                "removed": [
                    {"type": "entity", "id": "all", "entities": ["light.kitchen"]}
                ],
            }
        ],
    }


async def test_explain_target_filters_unreadable_entities(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    hass_admin_user: MockUser,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test explain_target only returns entities the user can read."""
    hass_admin_user.groups = []
    hass_admin_user.mock_policy({"entities": {"entity_ids": {"light.permitted": True}}})

    kitchen = area_registry.async_create("Kitchen")
    for unique_id, object_id in (
        ("unique1", "permitted"),
        ("unique2", "not_permitted"),
    ):
        entry = entity_registry.async_get_or_create(
            "light", "test", unique_id, suggested_object_id=object_id
        )
        entity_registry.async_update_entity(entry.entity_id, area_id=kitchen.id)

    await websocket_client.send_json_auto_id(
        {
            "type": "explain_target",
            "target": {
                "area_id": [kitchen.id],
                "entity_id": ["light.not_permitted"],
                "exclude": {
                    "area_id": [kitchen.id],
                    "entity_id": ["light.not_permitted"],
                },
            },
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]
    assert msg["result"] == {
        "includes": [
            {
                "type": "entity",
                "id": "light.not_permitted",
                "entities": [],
                "referenced_areas": [],
                "referenced_devices": [],
            },
            {
                "type": "area",
                "id": kitchen.id,
                "entities": ["light.permitted"],
                "referenced_areas": [kitchen.id],
                "referenced_devices": [],
            },
        ],
        "excludes": [
            {"type": "entity", "id": "light.not_permitted", "removed": []},
            {
                "type": "area",
                "id": kitchen.id,
                "removed": [
                    {
                        "type": "area",
                        "id": kitchen.id,
                        "entities": ["light.permitted"],
                    }
                ],
            },
        ],
    }


@pytest.mark.usefixtures("target_entities")
@patch("annotatedyaml.loader.load_yaml")
@pytest.mark.parametrize("automation_component", ["trigger", "condition"])
async def test_get_triggers_conditions_for_target(
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    automation_component: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test get triggers/conditions for target with mixed types."""

    async def async_get_triggers_conditions(hass: HomeAssistant) -> dict[str, type]:
        return {
            "turned_on": Mock,
            "non_target": Mock,
        }

    common_mock = Mock(
        **{f"async_get_{automation_component}s": async_get_triggers_conditions}
    )

    mock_platform(hass, f"light.{automation_component}", common_mock)
    mock_platform(hass, f"switch.{automation_component}", common_mock)
    mock_platform(hass, f"sensor.{automation_component}", common_mock)
    mock_platform(
        hass,
        f"component1.{automation_component}",
        Mock(
            **{
                f"async_get_{automation_component}s": AsyncMock(
                    return_value={
                        "_": Mock,
                        "light_message": Mock,
                        "light_flash": Mock,
                        "light_dance": Mock,
                    }
                )
            }
        ),
    )
    mock_platform(
        hass,
        f"component2.{automation_component}",
        Mock(
            **{
                f"async_get_{automation_component}s": AsyncMock(
                    return_value={
                        "match_all": Mock,
                        "other_integration_lights": Mock,
                        "non_primary_sensor": Mock,
                    }
                )
            }
        ),
    )

    def get_common_descriptions(domain: str):
        return f"""
        turned_on:
          target:
            entity:
              domain: {domain}
          fields:
            behavior:
              required: true
              default: any
              selector:
                select:
                  options:
                    - first
                    - last
                    - any
        non_target:
          fields:
            behavior:
              required: true
              default: any
              selector:
                select:
                  options:
                    - first
                    - last
                    - any
    """

    component1_descriptions = """
        _:
          target:
            entity:
              integration: component1
        light_message:
          target:
            entity:
              - domain: light
                integration: component1
              - domain: sensor
                integration: component1
                device_class: illuminance
        light_flash:
          target:
            entity:
              domain: light
              integration: component1
              supported_features:
                - light.LightEntityFeature.FLASH
                - light.LightEntityFeature.EFFECT
        light_dance:
          target:
            entity:
              domain: light
              integration: component1
              supported_features: # both required features
                - - light.LightEntityFeature.FLASH
                  - light.LightEntityFeature.TRANSITION
    """

    component2_descriptions = """
        match_all:
          target:

        other_integration_lights:
          target:
            entity:
              - domain: light
                supported_features:
                  - light.LightEntityFeature.EFFECT
              - integration: test
                domain: light

        non_primary_sensor:
          target:
            entity:
              domain: sensor
            primary_entities_only: false
    """

    def _load_yaml(fname, secrets=None):
        if fname.endswith(f"component1/{automation_component}s.yaml"):
            descriptions = component1_descriptions
        elif fname.endswith(f"component2/{automation_component}s.yaml"):
            descriptions = component2_descriptions
        else:
            descriptions = get_common_descriptions(fname.split("/")[-2])
        with io.StringIO(descriptions) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml
    with patch.object(Integration, f"has_{automation_component}s", return_value=True):
        assert await async_setup_component(hass, "light", {})
        assert await async_setup_component(hass, "switch", {})
        assert await async_setup_component(hass, "sensor", {})
        assert await async_setup_component(hass, "component1", {})
        assert await async_setup_component(hass, "component2", {})
        await hass.async_block_till_done()

        async def assert_command(
            target: dict[str, list[str]],
            expected: list[str],
            expect_lookup_cache: bool = True,
        ) -> Any:
            """Call the command and assert expected triggers/conditions."""
            await websocket_client.send_json_auto_id(
                {"type": f"get_{automation_component}s_for_target", "target": target}
            )
            msg = await websocket_client.receive_json()

            assert msg["type"] == const.TYPE_RESULT
            assert msg["success"]
            assert sorted(msg["result"]) == sorted(expected)

            assert ("has no cache yet" not in caplog.text) == expect_lookup_cache
            caplog.clear()

        # Test entity target - unknown entity
        await assert_command(
            {"entity_id": ["light.unknown_entity"]}, [], expect_lookup_cache=False
        )

        # Test entity target - entity not in registry
        await assert_command(
            {"entity_id": ["light.not_registry"]},
            [
                "component2.match_all",
                "component2.other_integration_lights",
                "light.turned_on",
            ],
        )

        # Test entity targets
        await assert_command(
            {"entity_id": ["light.component1_light", "switch.component1_switch"]},
            [
                "component1",
                "component1.light_message",
                "component2.match_all",
                "light.turned_on",
                "switch.turned_on",
            ],
        )
        await assert_command(
            {"entity_id": ["light.component1_flash_light"]},
            [
                "component1",
                "component1.light_flash",
                "component1.light_message",
                "component2.match_all",
                "light.turned_on",
            ],
        )
        await assert_command(
            {"entity_id": ["light.component1_effect_flash_light"]},
            [
                "component1",
                "component1.light_flash",
                "component1.light_message",
                "component2.match_all",
                "component2.other_integration_lights",
                "light.turned_on",
            ],
        )
        await assert_command(
            {"entity_id": ["light.component1_flash_transition_light"]},
            [
                "component1",
                "component1.light_dance",
                "component1.light_flash",
                "component1.light_message",
                "component2.match_all",
                "light.turned_on",
            ],
        )

        # Test device target - multiple devices
        await assert_command(
            {"device_id": ["device1", "device2"]},
            [
                "component1",
                "component1.light_message",
                "component2.match_all",
                "component2.non_primary_sensor",
                "component2.other_integration_lights",
                "light.turned_on",
                "sensor.turned_on",
                "switch.turned_on",
            ],
        )

        # Test area target - multiple areas
        await assert_command(
            {"area_id": ["kitchen", "living_room"]},
            [
                "component2.match_all",
                "component2.non_primary_sensor",
                "component2.other_integration_lights",
                "light.turned_on",
                "switch.turned_on",
            ],
        )

        # Test label target - multiple labels
        await assert_command(
            {"label_id": ["label_1", "label_2"]},
            [
                "light.turned_on",
                "component1",
                "component2.match_all",
                "component2.non_primary_sensor",
                "component2.other_integration_lights",
                "switch.turned_on",
            ],
        )

        # Test direct targeting of a non-primary entity - even
        # primary_entities_only=True components match
        await assert_command(
            {"entity_id": ["sensor.test7"]},
            [
                "component2.match_all",
                "component2.non_primary_sensor",
                "sensor.turned_on",
            ],
        )

        # Test indirect targeting (device/area/label) with a target that only
        # contains non-primary entities. Components with no entity filter and
        # the default primary_entities_only=True (e.g. component2.match_all)
        # must NOT match.
        await assert_command(
            {"device_id": ["diag_only_device"]},
            ["component2.non_primary_sensor"],
        )
        await assert_command(
            {"area_id": ["garage"]},
            ["component2.non_primary_sensor"],
        )
        await assert_command(
            {"label_id": ["label_3"]},
            ["component2.non_primary_sensor"],
        )

        # Test directly targeting a non-primary entity combined
        # with an indirect device that ONLY contains non-primary entities.
        # The direct entity must still produce sensor.turned_on and match
        # primary_entities_only=True components (e.g. component2.match_all).
        await assert_command(
            {"entity_id": ["sensor.test7"], "device_id": ["diag_only_device"]},
            [
                "component2.match_all",
                "component2.non_primary_sensor",
                "sensor.turned_on",
            ],
        )

        # Test mixed target types
        await assert_command(
            {
                "entity_id": ["light.test1"],
                "device_id": ["device2"],
                "area_id": ["kitchen"],
                "label_id": ["label_1"],
            },
            [
                "component1",
                "component1.light_message",
                "component2.match_all",
                "component2.non_primary_sensor",
                "component2.other_integration_lights",
                "light.turned_on",
                "sensor.turned_on",
                "switch.turned_on",
            ],
        )


@patch("annotatedyaml.loader.load_yaml")
@pytest.mark.parametrize("automation_component", ["trigger", "condition"])
@pytest.mark.parametrize(
    ("capability_attributes", "expected"),
    [
        pytest.param({}, ["component1.match_all"], id="no_capabilities"),
        pytest.param(
            {"event_types": None}, ["component1.match_all"], id="capability_is_none"
        ),
        pytest.param(
            {"event_types": ["other"]}, ["component1.match_all"], id="other_value"
        ),
        pytest.param(
            {"event_types": ["press_start"]},
            ["component1.any_value", "component1.match_all"],
            id="one_of_any",
        ),
        pytest.param(
            {"event_types": ["long_press_start"]},
            ["component1.match_all"],
            id="one_of_all",
        ),
        pytest.param(
            {"event_types": ["long_press_start", "long_press_end", "other"]},
            ["component1.all_values", "component1.match_all"],
            id="all_of_all",
        ),
        pytest.param(
            {"mode": "auto"},
            ["component1.match_all", "component1.scalar_value"],
            id="scalar",
        ),
        pytest.param({"mode": "other"}, ["component1.match_all"], id="other_scalar"),
        pytest.param(
            {"mode": {"auto": "Auto"}},
            ["component1.match_all"],
            id="unhashable_scalar",
        ),
        pytest.param(
            {"event_types": ["single_press", {"press_start": "Press start"}]},
            ["component1.any_value", "component1.match_all"],
            id="unhashable_in_list",
        ),
        pytest.param(
            {"event_types": ["single_press"], "mode": "auto"},
            [
                "component1.any_value",
                "component1.match_all",
                "component1.multiple_capabilities",
                "component1.scalar_value",
            ],
            id="multiple_capabilities",
        ),
    ],
)
async def test_get_triggers_conditions_for_target_capabilities(
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    automation_component: str,
    capability_attributes: dict[str, Any],
    expected: list[str],
) -> None:
    """Test get triggers/conditions for target with a capabilities filter."""
    mock_platform(
        hass,
        f"component1.{automation_component}",
        Mock(
            **{
                f"async_get_{automation_component}s": AsyncMock(
                    return_value={
                        "match_all": Mock,
                        "any_value": Mock,
                        "all_values": Mock,
                        "scalar_value": Mock,
                        "multiple_capabilities": Mock,
                    }
                )
            }
        ),
    )

    descriptions = """
        match_all:
          target:
            entity:
              domain: event
        any_value:
          target:
            entity:
              domain: event
              capabilities:
                event_types:
                  - single_press
                  - press_start
        all_values:
          target:
            entity:
              domain: event
              capabilities:
                event_types: # both required values
                  - - long_press_start
                    - long_press_end
        scalar_value:
          target:
            entity:
              domain: event
              capabilities:
                mode:
                  - auto
                  - manual
        multiple_capabilities:
          target:
            entity:
              domain: event
              capabilities: # both required capabilities
                event_types:
                  - single_press
                mode:
                  - auto
    """

    def _load_yaml(fname: str, secrets: Any = None) -> JSON_TYPE:
        with io.StringIO(descriptions) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml

    event_platform = MockEntityPlatform(hass, domain="event", platform_name="test")
    await event_platform.async_add_entities(
        [
            MockEntity(
                entity_id="event.test", capability_attributes=capability_attributes
            )
        ]
    )

    with patch.object(Integration, f"has_{automation_component}s", return_value=True):
        assert await async_setup_component(hass, "component1", {})
        await hass.async_block_till_done()

        await websocket_client.send_json_auto_id(
            {
                "type": f"get_{automation_component}s_for_target",
                "target": {"entity_id": ["event.test"]},
            }
        )
        msg = await websocket_client.receive_json()

    assert msg["success"]
    assert sorted(msg["result"]) == expected


@pytest.mark.usefixtures("target_entities")
@patch("annotatedyaml.loader.load_yaml")
@patch.object(Integration, "has_services", return_value=True)
async def test_get_services_for_target(
    mock_has_services: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test get_services_for_target command with mixed target types."""

    def get_common_service_descriptions(domain: str):
        return f"""
        turn_on:
          target:
            entity:
              domain: {domain}
          fields:
            behavior:
              required: true
              default: any
              selector:
                select:
                  options:
                    - first
                    - last
                    - any
        non_target_service:
          fields:
            behavior:
              required: true
              default: any
              selector:
                select:
                  options:
                    - first
                    - last
                    - any
    """

    component1_service_descriptions = """
        light_message:
          target:
            entity:
              - domain: light
                integration: component1
              - domain: sensor
                integration: component1
                device_class: illuminance
        light_flash:
          target:
            entity:
              domain: light
              integration: component1
              supported_features:
                - light.LightEntityFeature.FLASH
                - light.LightEntityFeature.EFFECT
        light_dance:
          target:
            entity:
              domain: light
              integration: component1
              supported_features: # both required features
                - - light.LightEntityFeature.FLASH
                  - light.LightEntityFeature.TRANSITION
    """

    component2_service_descriptions = """
        match_all:
          target:

        other_integration_lights:
          target:
            entity:
              - domain: light
                supported_features:
                  - light.LightEntityFeature.EFFECT
              - integration: test
                domain: light

        non_primary_sensor:
          target:
            entity:
              domain: sensor
            primary_entities_only: false
    """

    def _load_yaml(fname, secrets=None):
        if fname.endswith("component1/services.yaml"):
            service_descriptions = component1_service_descriptions
        elif fname.endswith("component2/services.yaml"):
            service_descriptions = component2_service_descriptions
        else:
            service_descriptions = get_common_service_descriptions(fname.split("/")[-2])
        with io.StringIO(service_descriptions) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml
    mock_integration(hass, MockModule("light"))
    assert await async_setup_component(hass, "light", {})
    mock_integration(hass, MockModule("switch"))
    assert await async_setup_component(hass, "switch", {})
    mock_integration(hass, MockModule("sensor"))
    assert await async_setup_component(hass, "sensor", {})
    mock_integration(hass, MockModule("component1"))
    assert await async_setup_component(hass, "component1", {})
    mock_integration(hass, MockModule("component2"))
    assert await async_setup_component(hass, "component2", {})
    await hass.async_block_till_done()

    hass.services.async_register("light", "turn_on", lambda call: None)
    hass.services.async_register("light", "non_target_service", lambda call: None)
    hass.services.async_register("switch", "turn_on", lambda call: None)
    hass.services.async_register("switch", "non_target_service", lambda call: None)
    hass.services.async_register("sensor", "turn_on", lambda call: None)
    hass.services.async_register("sensor", "non_target_service", lambda call: None)
    hass.services.async_register("component1", "light_message", lambda call: None)
    hass.services.async_register("component1", "light_flash", lambda call: None)
    hass.services.async_register("component1", "light_dance", lambda call: None)
    hass.services.async_register("component2", "match_all", lambda call: None)
    hass.services.async_register(
        "component2", "other_integration_lights", lambda call: None
    )
    hass.services.async_register("component2", "non_primary_sensor", lambda call: None)
    await hass.async_block_till_done()

    async def assert_services(
        target: dict[str, list[str]],
        expected: list[str],
        expect_lookup_cache: bool = True,
    ) -> Any:
        """Call the command and assert expected services."""
        await websocket_client.send_json_auto_id(
            {"type": "get_services_for_target", "target": target}
        )
        msg = await websocket_client.receive_json()

        assert msg["type"] == const.TYPE_RESULT
        assert msg["success"]
        assert sorted(msg["result"]) == sorted(expected)

        assert ("has no cache yet" not in caplog.text) == expect_lookup_cache
        caplog.clear()

    # Test entity target - unknown entity
    await assert_services(
        {"entity_id": ["light.unknown_entity"]}, [], expect_lookup_cache=False
    )

    # Test entity target - entity not in registry
    await assert_services(
        {"entity_id": ["light.not_registry"]},
        [
            "component2.match_all",
            "component2.other_integration_lights",
            "light.turn_on",
        ],
    )

    # Test entity targets
    await assert_services(
        {"entity_id": ["light.component1_light", "switch.component1_switch"]},
        [
            "component1.light_message",
            "component2.match_all",
            "light.turn_on",
            "switch.turn_on",
        ],
    )
    await assert_services(
        {"entity_id": ["light.component1_flash_light"]},
        [
            "component1.light_flash",
            "component1.light_message",
            "component2.match_all",
            "light.turn_on",
        ],
    )
    await assert_services(
        {"entity_id": ["light.component1_effect_flash_light"]},
        [
            "component1.light_flash",
            "component1.light_message",
            "component2.match_all",
            "component2.other_integration_lights",
            "light.turn_on",
        ],
    )
    await assert_services(
        {"entity_id": ["light.component1_flash_transition_light"]},
        [
            "component1.light_dance",
            "component1.light_flash",
            "component1.light_message",
            "component2.match_all",
            "light.turn_on",
        ],
    )

    # Test device target - multiple devices
    await assert_services(
        {"device_id": ["device1", "device2"]},
        [
            "component1.light_message",
            "component2.match_all",
            "component2.non_primary_sensor",
            "component2.other_integration_lights",
            "light.turn_on",
            "sensor.turn_on",
            "switch.turn_on",
        ],
    )

    # Test area target - multiple areas
    await assert_services(
        {"area_id": ["kitchen", "living_room"]},
        [
            "component2.match_all",
            "component2.non_primary_sensor",
            "component2.other_integration_lights",
            "light.turn_on",
            "switch.turn_on",
        ],
    )

    # Test label target - multiple labels
    await assert_services(
        {"label_id": ["label_1", "label_2"]},
        [
            "light.turn_on",
            "component2.match_all",
            "component2.non_primary_sensor",
            "component2.other_integration_lights",
            "switch.turn_on",
        ],
    )

    # Test direct targeting of a non-primary entity - even
    # primary_entities_only=True components match
    await assert_services(
        {"entity_id": ["sensor.test7"]},
        [
            "component2.match_all",
            "component2.non_primary_sensor",
            "sensor.turn_on",
        ],
    )

    # Test indirect targeting (device/area/label) with a target that only
    # contains non-primary entities. Services with no entity filter and
    # the default primary_entities_only=True (e.g. component2.match_all)
    # must NOT match.
    await assert_services(
        {"device_id": ["diag_only_device"]},
        ["component2.non_primary_sensor"],
    )
    await assert_services(
        {"area_id": ["garage"]},
        ["component2.non_primary_sensor"],
    )
    await assert_services(
        {"label_id": ["label_3"]},
        ["component2.non_primary_sensor"],
    )

    # Test directly targeting a non-primary entity combined
    # with an indirect device that ONLY contains non-primary entities.
    # The direct entity must still produce sensor.turned_on and match
    # primary_entities_only=True services (e.g. component2.match_all).
    await assert_services(
        {"entity_id": ["sensor.test7"], "device_id": ["diag_only_device"]},
        [
            "component2.match_all",
            "component2.non_primary_sensor",
            "sensor.turn_on",
        ],
    )

    # Test mixed target types
    await assert_services(
        {
            "entity_id": ["light.test1"],
            "device_id": ["device2"],
            "area_id": ["kitchen"],
            "label_id": ["label_1"],
        },
        [
            "component1.light_message",
            "component2.match_all",
            "component2.non_primary_sensor",
            "component2.other_integration_lights",
            "light.turn_on",
            "sensor.turn_on",
            "switch.turn_on",
        ],
    )


@patch("annotatedyaml.loader.load_yaml")
@patch.object(Integration, "has_services", return_value=True)
async def test_get_services_for_target_caching(
    mock_has_services: Mock,
    mock_load_yaml: Mock,
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
) -> None:
    """Test that flattened service descriptions are cached and reused."""

    def get_common_service_descriptions(domain: str):
        return f"""
        turn_on:
          target:
            entity:
              domain: {domain}
        """

    def _load_yaml(fname, secrets=None):
        domain = fname.split("/")[-2]
        with io.StringIO(get_common_service_descriptions(domain)) as file:
            return parse_yaml(file)

    mock_load_yaml.side_effect = _load_yaml
    await hass.async_block_till_done()

    hass.services.async_register("light", "turn_on", lambda call: None)
    hass.services.async_register("switch", "turn_on", lambda call: None)
    await hass.async_block_till_done()

    async def call_command():
        await websocket_client.send_json_auto_id(
            {
                "type": "get_services_for_target",
                "target": {"entity_id": ["light.test1"]},
            }
        )
        msg = await websocket_client.receive_json()
        assert msg["success"]

    with patch(
        "homeassistant.components.websocket_api.automation._async_get_automation_components_for_target",
        return_value=set(),
    ) as mock_get_components:
        # First call: should create and cache flat descriptions
        await call_command()

        assert mock_get_components.call_count == 1
        first_flat_descriptions = mock_get_components.call_args_list[0][0][4]
        assert first_flat_descriptions == {
            "light.turn_on": {
                "fields": {},
                "target": {"entity": [{"domain": ["light"]}]},
            },
            "switch.turn_on": {
                "fields": {},
                "target": {"entity": [{"domain": ["switch"]}]},
            },
        }

        # Second call: should reuse cached flat descriptions
        await call_command()
        assert mock_get_components.call_count == 2
        second_flat_descriptions = mock_get_components.call_args_list[1][0][4]
        assert first_flat_descriptions is second_flat_descriptions

        # Register a new service to invalidate cache
        hass.services.async_register("new_domain", "new_service", lambda call: None)
        await hass.async_block_till_done()

        # Third call: cache should be rebuilt
        await call_command()
        assert mock_get_components.call_count == 3
        third_flat_descriptions = mock_get_components.call_args_list[2][0][4]
        assert "new_domain.new_service" in third_flat_descriptions
        assert third_flat_descriptions is not first_flat_descriptions


async def test_get_automation_component_lookup_table_cache(
    hass: HomeAssistant,
) -> None:
    """Test that _get_automation_component_lookup_table caches and rotates properly."""
    triggers: dict[str, dict[str, Any] | None] = {
        "light.turned_on": {"target": {"entity": [{"domain": ["light"]}]}},
        "switch.turned_on": {"target": {"entity": [{"domain": ["switch"]}]}},
    }
    conditions: dict[str, dict[str, Any] | None] = {
        "light.is_on": {"target": {"entity": [{"domain": ["light"]}]}},
        "sensor.is_above": {"target": {"entity": [{"domain": ["sensor"]}]}},
    }
    services: dict[str, dict[str, Any] | None] = {
        "light.turn_on": {"target": {"entity": [{"domain": ["light"]}]}},
        "climate.set_temperature": {"target": {"entity": [{"domain": ["climate"]}]}},
    }

    # First call with triggers - cache should be created with 1 entry
    trigger_result1 = _get_automation_component_lookup_table(hass, "triggers", triggers)
    assert AUTOMATION_COMPONENT_LOOKUP_CACHE in hass.data
    cache = hass.data[AUTOMATION_COMPONENT_LOOKUP_CACHE]
    assert len(cache) == 1

    # Second call with same triggers - should return cached result
    trigger_result2 = _get_automation_component_lookup_table(hass, "triggers", triggers)
    assert trigger_result1 is trigger_result2
    assert len(cache) == 1

    # Call with conditions
    condition_result1 = _get_automation_component_lookup_table(
        hass, "conditions", conditions
    )
    assert condition_result1 is not trigger_result1
    assert len(cache) == 2

    # Call with services
    service_result1 = _get_automation_component_lookup_table(hass, "services", services)
    assert service_result1 is not trigger_result1
    assert service_result1 is not condition_result1
    assert len(cache) == 3

    # Verify all 3 return cached results
    assert (
        _get_automation_component_lookup_table(hass, "triggers", triggers)
        is trigger_result1
    )
    assert (
        _get_automation_component_lookup_table(hass, "conditions", conditions)
        is condition_result1
    )
    assert (
        _get_automation_component_lookup_table(hass, "services", services)
        is service_result1
    )
    assert len(cache) == 3

    # Add a new triggers description dict - replaces previous triggers cache
    new_triggers: dict[str, dict[str, Any] | None] = {
        "fan.turned_on": {"target": {"entity": [{"domain": ["fan"]}]}},
    }
    _get_automation_component_lookup_table(hass, "triggers", new_triggers)
    assert len(cache) == 3

    # Initial trigger cache entry should have been replaced
    trigger_result3 = _get_automation_component_lookup_table(hass, "triggers", triggers)
    assert trigger_result3 is not trigger_result1
    assert len(cache) == 3

    # Verify all 3 return cached results again
    assert (
        _get_automation_component_lookup_table(hass, "triggers", triggers)
        is trigger_result3
    )
    assert (
        _get_automation_component_lookup_table(hass, "conditions", conditions)
        is condition_result1
    )
    assert (
        _get_automation_component_lookup_table(hass, "services", services)
        is service_result1
    )


@pytest.mark.parametrize(
    ("side_effect", "expect_success"),
    [(Exception("error"), False), (None, True)],
)
async def test_execute_script_unloads_script(
    hass: HomeAssistant,
    websocket_client: MockHAClientWebSocket,
    side_effect: Exception | None,
    expect_success: bool,
) -> None:
    """Test that execute_script unloads the script after execution."""
    with patch("homeassistant.helpers.script.Script", autospec=True) as script_mock:
        script_mock.return_value.async_run.return_value = None
        script_mock.return_value.async_run.side_effect = side_effect
        await websocket_client.send_json_auto_id(
            {
                "type": "execute_script",
                "sequence": [{"service": "domain_test.test_service"}],
            }
        )
        msg = await websocket_client.receive_json()
        assert msg["success"] == expect_success

    script_mock.return_value.async_unload.assert_called_once()
