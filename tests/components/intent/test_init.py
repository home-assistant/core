"""Tests for Intent component."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockUser, async_mock_service
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components import conversation
from homeassistant.components.button import ButtonService
from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverDeviceClass,
    CoverEntityFeature,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.components.intent import DOMAIN
from homeassistant.components.light import LightService
from homeassistant.components.lock import LockService
from homeassistant.components.valve import (
    DOMAIN as VALVE_DOMAIN,
    ValveService,
    ValveState,
)
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import area_registry as ar, entity_registry as er, intent
from homeassistant.setup import async_setup_component

TILT_ONLY_FEATURES = (
    CoverEntityFeature.OPEN_TILT
    | CoverEntityFeature.CLOSE_TILT
    | CoverEntityFeature.STOP_TILT
    | CoverEntityFeature.SET_TILT_POSITION
)


async def test_http_handle_intent(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, hass_admin_user: MockUser
) -> None:
    """Test handle intent via HTTP API."""

    class TestIntentHandler(intent.IntentHandler):
        """Test Intent Handler."""

        intent_type = "OrderBeer"

        async def async_handle(self, intent_obj):
            """Handle the intent."""
            assert intent_obj.context.user_id == hass_admin_user.id
            response = intent_obj.create_response()
            response.async_set_speech(
                f"I've ordered a {intent_obj.slots['type']['value']}!"
            )
            response.async_set_card(
                "Beer ordered",
                f"You chose a {intent_obj.slots['type']['value']}.",
            )
            return response

    intent.async_register(hass, TestIntentHandler())

    result = await async_setup_component(hass, DOMAIN, {})
    assert result

    client = await hass_client()
    resp = await client.post(
        "/api/intent/handle", json={"name": "OrderBeer", "data": {"type": "Belgian"}}
    )

    assert resp.status == 200
    data = await resp.json()

    assert data == {
        "card": {
            "simple": {"content": "You chose a Belgian.", "title": "Beer ordered"}
        },
        "speech": {
            "plain": {
                "extra_data": None,
                "speech": "I've ordered a Belgian!",
            }
        },
        "language": hass.config.language,
        "response_type": intent.IntentResponseType.ACTION_DONE.value,
        "data": {"success": [], "failed": []},
    }


async def test_http_language_device_satellite_id(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, hass_admin_user: MockUser
) -> None:
    """Test handle intent with language, device id, and satellite id."""
    device_id = "test-device-id"
    satellite_id = "test-satellite-id"
    language = "en-GB"

    class TestIntentHandler(intent.IntentHandler):
        """Test Intent Handler."""

        intent_type = "TestIntent"

        async def async_handle(self, intent_obj: intent.Intent):
            """Handle the intent."""
            assert intent_obj.context.user_id == hass_admin_user.id
            # Verify language, device id, and satellite id were passed through.
            assert intent_obj.language == language
            assert intent_obj.device_id == device_id
            assert intent_obj.satellite_id == satellite_id

            response = intent_obj.create_response()
            response.async_set_speech("Test response")
            response.async_set_speech_slots({"slot1": "value 1", "slot2": 2})
            return response

    intent.async_register(hass, TestIntentHandler())

    result = await async_setup_component(hass, DOMAIN, {})
    assert result

    client = await hass_client()
    resp = await client.post(
        "/api/intent/handle",
        json={
            "name": "TestIntent",
            "language": language,
            "device_id": device_id,
            "satellite_id": satellite_id,
        },
    )

    assert resp.status == 200
    data = await resp.json()

    # Also check speech slots.
    assert data == {
        "card": {},
        "speech": {
            "plain": {
                "extra_data": None,
                "speech": "Test response",
            }
        },
        "speech_slots": {
            "slot1": "value 1",
            "slot2": 2,
        },
        "language": language,
        "response_type": "action_done",
        "data": {"success": [], "failed": []},
    }


async def test_http_handle_intent_match_failure(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, hass_admin_user: MockUser
) -> None:
    """Test handle intent match failure via HTTP API."""

    assert await async_setup_component(hass, DOMAIN, {})

    hass.states.async_set(
        "cover.garage_door_1",
        "closed",
        {EntityStateAttribute.FRIENDLY_NAME: "Garage Door"},
    )
    hass.states.async_set(
        "cover.garage_door_2",
        "closed",
        {EntityStateAttribute.FRIENDLY_NAME: "Garage Door"},
    )
    async_mock_service(hass, "cover", CoverService.OPEN)

    client = await hass_client()
    resp = await client.post(
        "/api/intent/handle",
        json={"name": "HassTurnOn", "data": {"name": "Garage Door"}},
    )
    assert resp.status == 200
    data = await resp.json()

    # The API speaks the failure, so it must be a sentence and not a repr
    assert data["speech"]["plain"]["speech"] == (
        "Multiple entities share the name (given name 'Garage Door')"
    )


async def test_http_handle_intent_unauthorized(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a permission denial is returned as an intent error."""

    class TestIntentHandler(intent.IntentHandler):
        """Test Intent Handler."""

        intent_type = "OrderBeer"

        async def async_handle(self, intent_obj):
            """Handle the intent."""
            raise Unauthorized(context=intent_obj.context)

    intent.async_register(hass, TestIntentHandler())
    assert await async_setup_component(hass, DOMAIN, {})

    client = await hass_client(hass_read_only_access_token)
    resp = await client.post("/api/intent/handle", json={"name": "OrderBeer"})

    assert resp.status == 200
    data = await resp.json()
    assert data["response_type"] == intent.IntentResponseType.ERROR.value
    assert data["data"]["code"] == intent.IntentResponseErrorCode.FAILED_TO_HANDLE.value
    assert data["speech"]["plain"]["speech"] == "Not authorized to handle OrderBeer"
    assert "Error handling OrderBeer" not in caplog.text


async def test_http_assistant(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, hass_admin_user: MockUser
) -> None:
    """Test handle intent only targets exposed entities with 'assistant' set."""

    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})

    hass.states.async_set(
        "cover.garage_door_1",
        "closed",
        {EntityStateAttribute.FRIENDLY_NAME: "Garage Door 1"},
    )
    async_mock_service(hass, "cover", CoverService.OPEN)

    client = await hass_client()

    # Exposed
    async_expose_entity(hass, conversation.DOMAIN, "cover.garage_door_1", True)
    resp = await client.post(
        "/api/intent/handle",
        json={
            "name": "HassTurnOn",
            "data": {"name": "Garage Door 1"},
            "assistant": conversation.DOMAIN,
        },
    )
    assert resp.status == 200
    data = await resp.json()
    assert data["response_type"] == intent.IntentResponseType.ACTION_DONE.value

    # Not exposed
    async_expose_entity(hass, conversation.DOMAIN, "cover.garage_door_1", False)
    resp = await client.post(
        "/api/intent/handle",
        json={
            "name": "HassTurnOn",
            "data": {"name": "Garage Door 1"},
            "assistant": conversation.DOMAIN,
        },
    )
    assert resp.status == 200
    data = await resp.json()
    assert data["response_type"] == intent.IntentResponseType.ERROR.value
    assert data["data"]["code"] == intent.IntentResponseErrorCode.FAILED_TO_HANDLE.value

    # No assistant (exposure is irrelevant)
    resp = await client.post(
        "/api/intent/handle",
        json={"name": "HassTurnOn", "data": {"name": "Garage Door 1"}},
    )
    assert resp.status == 200
    data = await resp.json()
    assert data["response_type"] == intent.IntentResponseType.ACTION_DONE.value


async def test_cover_intents_loading(hass: HomeAssistant) -> None:
    """Test Cover Intents Loading."""
    assert await async_setup_component(hass, DOMAIN, {})

    with pytest.raises(intent.UnknownIntent):
        await intent.async_handle(
            hass, "test", "HassOpenCover", {"name": {"value": "garage door"}}
        )

    assert await async_setup_component(hass, "cover", {})
    await hass.async_block_till_done()

    hass.states.async_set("cover.garage_door", "closed")
    calls = async_mock_service(hass, "cover", CoverService.OPEN)

    await intent.async_handle(
        hass, "test", "HassOpenCover", {"name": {"value": "garage door"}}
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "cover"
    assert call.service == "open_cover"
    assert call.data == {"entity_id": "cover.garage_door"}


async def test_turn_on_intent(hass: HomeAssistant) -> None:
    """Test HassTurnOn intent."""
    result = await async_setup_component(hass, "homeassistant", {})
    result = await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert result

    hass.states.async_set("light.test_light", "off")
    calls = async_mock_service(hass, "light", LightService.TURN_ON)

    await intent.async_handle(
        hass, "test", "HassTurnOn", {"name": {"value": "test light"}}
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "light"
    assert call.service == "turn_on"
    assert call.data == {"entity_id": ["light.test_light"]}


@pytest.mark.parametrize("domain", ["button", "input_button"])
async def test_turn_on_intent_button(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, domain
) -> None:
    """Test HassTurnOn intent on button domains."""
    assert await async_setup_component(hass, DOMAIN, {})

    button = entity_registry.async_get_or_create(domain, "test", "button_uid")

    hass.states.async_set(button.entity_id, "unknown")
    button_service_calls = async_mock_service(hass, domain, ButtonService.PRESS)

    with pytest.raises(intent.IntentHandleError):
        await intent.async_handle(
            hass, "test", "HassTurnOff", {"name": {"value": button.entity_id}}
        )

    await intent.async_handle(
        hass, "test", "HassTurnOn", {"name": {"value": button.entity_id}}
    )

    assert len(button_service_calls) == 1
    call = button_service_calls[0]
    assert call.domain == domain
    assert call.service == ButtonService.PRESS
    assert call.data == {"entity_id": button.entity_id}


async def test_turn_on_off_intent_valve(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test HassTurnOn/Off intent on valve domains."""
    assert await async_setup_component(hass, DOMAIN, {})

    valve = entity_registry.async_get_or_create("valve", "test", "valve_uid")

    hass.states.async_set(valve.entity_id, "closed")
    open_calls = async_mock_service(hass, "valve", ValveService.OPEN)
    close_calls = async_mock_service(hass, "valve", ValveService.CLOSE)

    await intent.async_handle(
        hass, "test", "HassTurnOn", {"name": {"value": valve.entity_id}}
    )

    assert len(open_calls) == 1
    call = open_calls[0]
    assert call.domain == "valve"
    assert call.service == ValveService.OPEN
    assert call.data == {"entity_id": valve.entity_id}

    await intent.async_handle(
        hass, "test", "HassTurnOff", {"name": {"value": valve.entity_id}}
    )

    assert len(close_calls) == 1
    call = close_calls[0]
    assert call.domain == "valve"
    assert call.service == ValveService.CLOSE
    assert call.data == {"entity_id": valve.entity_id}


async def test_turn_on_off_intent_cover(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test HassTurnOn/Off intent on cover domains."""
    assert await async_setup_component(hass, DOMAIN, {})

    cover = entity_registry.async_get_or_create("cover", "test", "cover_uid")

    hass.states.async_set(cover.entity_id, "closed")
    open_calls = async_mock_service(hass, "cover", CoverService.OPEN)
    close_calls = async_mock_service(hass, "cover", CoverService.CLOSE)

    await intent.async_handle(
        hass, "test", "HassTurnOn", {"name": {"value": cover.entity_id}}
    )

    assert len(open_calls) == 1
    call = open_calls[0]
    assert call.domain == "cover"
    assert call.service == CoverService.OPEN
    assert call.data == {"entity_id": cover.entity_id}

    await intent.async_handle(
        hass, "test", "HassTurnOff", {"name": {"value": cover.entity_id}}
    )

    assert len(close_calls) == 1
    call = close_calls[0]
    assert call.domain == "cover"
    assert call.service == CoverService.CLOSE
    assert call.data == {"entity_id": cover.entity_id}


@pytest.mark.parametrize(
    (
        "supported_features",
        "expected_open_service",
        "expected_close_service",
        "unexpected_services",
    ),
    [
        pytest.param(
            TILT_ONLY_FEATURES,
            CoverService.OPEN_TILT,
            CoverService.CLOSE_TILT,
            (CoverService.OPEN, CoverService.CLOSE),
            id="tilt_only",
        ),
        pytest.param(
            CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | TILT_ONLY_FEATURES,
            CoverService.OPEN,
            CoverService.CLOSE,
            (CoverService.OPEN_TILT, CoverService.CLOSE_TILT),
            id="lift_and_tilt",
        ),
    ],
)
async def test_turn_on_off_intent_cover_services(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    supported_features: CoverEntityFeature,
    expected_open_service: CoverService,
    expected_close_service: CoverService,
    unexpected_services: tuple[CoverService, ...],
) -> None:
    """Covers that support lift use the lift services, tilt-only covers use tilt."""
    assert await async_setup_component(hass, DOMAIN, {})

    cover = entity_registry.async_get_or_create("cover", "test", "cover_uid")
    hass.states.async_set(
        cover.entity_id,
        CoverState.CLOSED,
        attributes={
            EntityStateAttribute.SUPPORTED_FEATURES: supported_features,
        },
    )
    open_calls = async_mock_service(hass, COVER_DOMAIN, expected_open_service)
    close_calls = async_mock_service(hass, COVER_DOMAIN, expected_close_service)
    unexpected_calls = [
        async_mock_service(hass, COVER_DOMAIN, service)
        for service in unexpected_services
    ]

    await intent.async_handle(
        hass, "test", "HassTurnOn", {"name": {"value": cover.entity_id}}
    )
    await intent.async_handle(
        hass, "test", "HassTurnOff", {"name": {"value": cover.entity_id}}
    )

    assert len(open_calls) == 1
    assert open_calls[0].data == {"entity_id": cover.entity_id}
    assert len(close_calls) == 1
    assert close_calls[0].data == {"entity_id": cover.entity_id}
    for calls in unexpected_calls:
        assert not calls


@pytest.mark.parametrize(
    (
        "supported_features",
        "expected_service",
        "expected_position_argument",
        "unexpected_service",
    ),
    [
        pytest.param(
            TILT_ONLY_FEATURES,
            CoverService.SET_TILT_POSITION,
            CoverServiceArgument.TILT_POSITION,
            CoverService.SET_POSITION,
            id="tilt_only",
        ),
        pytest.param(
            CoverEntityFeature.SET_POSITION | TILT_ONLY_FEATURES,
            CoverService.SET_POSITION,
            CoverServiceArgument.POSITION,
            CoverService.SET_TILT_POSITION,
            id="lift_and_tilt",
        ),
        pytest.param(
            CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.STOP
            | TILT_ONLY_FEATURES,
            CoverService.SET_POSITION,
            CoverServiceArgument.POSITION,
            CoverService.SET_TILT_POSITION,
            id="lift_and_tilt_no_set_position",
        ),
    ],
)
async def test_set_position_intent_cover_services(
    hass: HomeAssistant,
    supported_features: CoverEntityFeature,
    expected_service: CoverService,
    expected_position_argument: CoverServiceArgument,
    unexpected_service: CoverService,
) -> None:
    """Covers that support lift set the lift position, tilt-only covers set tilt."""
    assert await async_setup_component(hass, DOMAIN, {})

    entity_id = f"{COVER_DOMAIN}.bathroom_blinds"
    hass.states.async_set(
        entity_id,
        CoverState.CLOSED,
        attributes={
            EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.BLIND,
            EntityStateAttribute.SUPPORTED_FEATURES: supported_features,
        },
    )
    expected_calls = async_mock_service(hass, COVER_DOMAIN, expected_service)
    unexpected_calls = async_mock_service(hass, COVER_DOMAIN, unexpected_service)

    response = await intent.async_handle(
        hass,
        "test",
        intent.INTENT_SET_POSITION,
        {"name": {"value": "bathroom blinds"}, "position": {"value": 50}},
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(expected_calls) == 1
    assert expected_calls[0].data == {
        "entity_id": entity_id,
        expected_position_argument: 50,
    }
    assert not unexpected_calls


@pytest.mark.parametrize(
    (
        "supported_features",
        "expected_service",
        "unexpected_service",
    ),
    [
        pytest.param(
            TILT_ONLY_FEATURES,
            CoverService.STOP_TILT,
            CoverService.STOP,
            id="tilt_only",
        ),
        pytest.param(
            CoverEntityFeature.STOP | TILT_ONLY_FEATURES,
            CoverService.STOP,
            CoverService.STOP_TILT,
            id="lift_and_tilt",
        ),
    ],
)
async def test_stop_moving_intent_cover_services(
    hass: HomeAssistant,
    supported_features: CoverEntityFeature,
    expected_service: CoverService,
    unexpected_service: CoverService,
) -> None:
    """Covers that support lift use the lift service, tilt-only covers use tilt."""
    assert await async_setup_component(hass, DOMAIN, {})

    entity_id = f"{COVER_DOMAIN}.bathroom_blinds"
    hass.states.async_set(
        entity_id,
        CoverState.OPENING,
        attributes={
            EntityStateAttribute.DEVICE_CLASS: CoverDeviceClass.BLIND,
            EntityStateAttribute.SUPPORTED_FEATURES: supported_features,
        },
    )
    calls = async_mock_service(hass, COVER_DOMAIN, expected_service)
    unexpected_calls = async_mock_service(hass, COVER_DOMAIN, unexpected_service)

    response = await intent.async_handle(
        hass, "test", intent.INTENT_STOP_MOVING, {"name": {"value": "bathroom blinds"}}
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    assert calls[0].data == {"entity_id": entity_id}
    assert not unexpected_calls


async def test_turn_on_off_intent_lock(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test HassTurnOn/Off intent on lock domains."""
    assert await async_setup_component(hass, DOMAIN, {})

    lock = entity_registry.async_get_or_create("lock", "test", "lock_uid")

    hass.states.async_set(lock.entity_id, "locked")
    unlock_calls = async_mock_service(hass, "lock", LockService.UNLOCK)
    lock_calls = async_mock_service(hass, "lock", LockService.LOCK)

    await intent.async_handle(
        hass, "test", "HassTurnOn", {"name": {"value": lock.entity_id}}
    )

    assert len(lock_calls) == 1
    call = lock_calls[0]
    assert call.domain == "lock"
    assert call.service == LockService.LOCK
    assert call.data == {"entity_id": lock.entity_id}

    await intent.async_handle(
        hass, "test", "HassTurnOff", {"name": {"value": lock.entity_id}}
    )

    assert len(unlock_calls) == 1
    call = unlock_calls[0]
    assert call.domain == "lock"
    assert call.service == LockService.UNLOCK
    assert call.data == {"entity_id": lock.entity_id}


async def test_turn_off_intent(hass: HomeAssistant) -> None:
    """Test HassTurnOff intent."""
    result = await async_setup_component(hass, "homeassistant", {})
    result = await async_setup_component(hass, DOMAIN, {})
    assert result

    hass.states.async_set("light.test_light", "on")
    calls = async_mock_service(hass, "light", LightService.TURN_OFF)

    await intent.async_handle(
        hass, "test", "HassTurnOff", {"name": {"value": "test light"}}
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "light"
    assert call.service == "turn_off"
    assert call.data == {"entity_id": ["light.test_light"]}


async def test_toggle_intent(hass: HomeAssistant) -> None:
    """Test HassToggle intent."""
    result = await async_setup_component(hass, "homeassistant", {})
    result = await async_setup_component(hass, DOMAIN, {})
    assert result

    hass.states.async_set("light.test_light", "off")
    calls = async_mock_service(hass, "light", LightService.TOGGLE)

    await intent.async_handle(
        hass, "test", "HassToggle", {"name": {"value": "test light"}}
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "light"
    assert call.service == "toggle"
    assert call.data == {"entity_id": ["light.test_light"]}


async def test_turn_on_multiple_intent(hass: HomeAssistant) -> None:
    """Test HassTurnOn intent with multiple similar entities.

    This tests that matching finds the proper entity among similar names.
    """
    result = await async_setup_component(hass, "homeassistant", {})
    result = await async_setup_component(hass, DOMAIN, {})
    assert result

    hass.states.async_set("light.test_light", "off")
    hass.states.async_set("light.test_lights_2", "off")
    hass.states.async_set("light.test_lighter", "off")
    calls = async_mock_service(hass, "light", LightService.TURN_ON)

    await intent.async_handle(
        hass, "test", "HassTurnOn", {"name": {"value": "test lights 2"}}
    )
    await hass.async_block_till_done()

    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "light"
    assert call.service == "turn_on"
    assert call.data == {"entity_id": ["light.test_lights_2"]}


async def test_turn_on_all(hass: HomeAssistant) -> None:
    """Test HassTurnOn intent with "all" name."""
    result = await async_setup_component(hass, "homeassistant", {})
    result = await async_setup_component(hass, DOMAIN, {})
    assert result

    hass.states.async_set("light.test_light", "off")
    hass.states.async_set("light.test_light_2", "off")
    calls = async_mock_service(hass, "light", LightService.TURN_ON)

    await intent.async_handle(
        hass,
        "test",
        "HassTurnOn",
        {"name": {"value": "all"}, "domain": {"value": "light"}},
    )
    await hass.async_block_till_done()

    # All lights should be on now
    assert len(calls) == 2
    entity_ids = set()
    for call in calls:
        assert call.domain == "light"
        assert call.service == "turn_on"
        entity_ids.update(call.data.get("entity_id", []))

    assert entity_ids == {"light.test_light", "light.test_light_2"}


async def test_get_state_intent(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test HassGetState intent.

    This tests name, area, domain, device class, and state constraints.
    """
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})

    bedroom = area_registry.async_get_or_create("bedroom")
    kitchen = area_registry.async_get_or_create("kitchen")
    office = area_registry.async_get_or_create("office")

    # 1 light in bedroom (off)
    # 1 light in kitchen (on)
    # 1 sensor in kitchen (50)
    # 2 binary sensors in the office (problem, moisture, on)
    bedroom_light = entity_registry.async_get_or_create(
        "light", "demo", "1", original_name="bedroom light"
    )
    entity_registry.async_update_entity(bedroom_light.entity_id, area_id=bedroom.id)

    kitchen_sensor = entity_registry.async_get_or_create(
        "sensor", "demo", "2", original_name="kitchen sensor"
    )
    entity_registry.async_update_entity(kitchen_sensor.entity_id, area_id=kitchen.id)

    kitchen_light = entity_registry.async_get_or_create(
        "light", "demo", "3", original_name="kitchen light"
    )
    entity_registry.async_update_entity(kitchen_light.entity_id, area_id=kitchen.id)

    kitchen_sensor = entity_registry.async_get_or_create(
        "sensor", "demo", "4", original_name="kitchen sensor"
    )
    entity_registry.async_update_entity(kitchen_sensor.entity_id, area_id=kitchen.id)

    problem_sensor = entity_registry.async_get_or_create(
        "binary_sensor", "demo", "5", original_name="problem sensor"
    )
    entity_registry.async_update_entity(problem_sensor.entity_id, area_id=office.id)

    moisture_sensor = entity_registry.async_get_or_create(
        "binary_sensor", "demo", "6", original_name="moisture sensor"
    )
    entity_registry.async_update_entity(moisture_sensor.entity_id, area_id=office.id)

    hass.states.async_set(
        bedroom_light.entity_id,
        "off",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "bedroom light"},
    )
    hass.states.async_set(
        kitchen_light.entity_id,
        "on",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "kitchen light"},
    )
    hass.states.async_set(
        kitchen_sensor.entity_id,
        "50.0",
        attributes={EntityStateAttribute.FRIENDLY_NAME: "kitchen sensor"},
    )
    hass.states.async_set(
        problem_sensor.entity_id,
        "on",
        attributes={
            EntityStateAttribute.FRIENDLY_NAME: "problem sensor",
            EntityStateAttribute.DEVICE_CLASS: "problem",
        },
    )
    hass.states.async_set(
        moisture_sensor.entity_id,
        "on",
        attributes={
            EntityStateAttribute.FRIENDLY_NAME: "moisture sensor",
            EntityStateAttribute.DEVICE_CLASS: "moisture",
        },
    )

    # ---
    # is bedroom light off?
    result = await intent.async_handle(
        hass,
        "test",
        "HassGetState",
        {"name": {"value": "bedroom light"}, "state": {"value": "off"}},
    )

    # yes
    assert result.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert result.matched_states and (
        result.matched_states[0].entity_id == bedroom_light.entity_id
    )
    assert not result.unmatched_states

    # ---
    # is light in kitchen off?
    result = await intent.async_handle(
        hass,
        "test",
        "HassGetState",
        {
            "area": {"value": "kitchen"},
            "domain": {"value": "light"},
            "state": {"value": "off"},
        },
    )

    # no, it's on
    assert result.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert not result.matched_states
    assert result.unmatched_states and (
        result.unmatched_states[0].entity_id == kitchen_light.entity_id
    )

    # ---
    # what is the value of the kitchen sensor?
    result = await intent.async_handle(
        hass,
        "test",
        "HassGetState",
        {
            "name": {"value": "kitchen sensor"},
        },
    )

    assert result.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert result.matched_states and (
        result.matched_states[0].entity_id == kitchen_sensor.entity_id
    )
    assert not result.unmatched_states

    # ---
    # is there a problem in the office?
    result = await intent.async_handle(
        hass,
        "test",
        "HassGetState",
        {
            "area": {"value": "office"},
            "device_class": {"value": "problem"},
            "state": {"value": "on"},
        },
    )

    # yes
    assert result.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert result.matched_states and (
        result.matched_states[0].entity_id == problem_sensor.entity_id
    )
    assert not result.unmatched_states

    # ---
    # is there a problem or a moisture sensor in the office?
    result = await intent.async_handle(
        hass,
        "test",
        "HassGetState",
        {
            "area": {"value": "office"},
            "device_class": {"value": ["problem", "moisture"]},
        },
    )

    # yes, 2 of them
    assert result.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert len(result.matched_states) == 2 and {
        state.entity_id for state in result.matched_states
    } == {problem_sensor.entity_id, moisture_sensor.entity_id}
    assert not result.unmatched_states

    # ---
    # are there any binary sensors in the kitchen?
    result = await intent.async_handle(
        hass,
        "test",
        "HassGetState",
        {
            "area": {"value": "kitchen"},
            "domain": {"value": "binary_sensor"},
        },
    )

    # no
    assert result.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert not result.matched_states and not result.unmatched_states

    # Test unknown area failure
    with pytest.raises(intent.MatchFailedError):
        await intent.async_handle(
            hass,
            "test",
            "HassGetState",
            {
                "area": {"value": "does-not-exist"},
                "domain": {"value": "light"},
            },
        )


async def test_get_state_intent_empty_domain_list(hass: HomeAssistant) -> None:
    """Test that an empty domain list in HassGetState means no domain filter."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})
    hass.states.async_set("switch.bedroom", "off")

    result = await intent.async_handle(
        hass,
        "test",
        "HassGetState",
        {"name": {"value": "bedroom"}, "domain": {"value": []}},
    )

    assert result.response_type is intent.IntentResponseType.QUERY_ANSWER
    assert [s.entity_id for s in result.matched_states] == ["switch.bedroom"]


async def test_set_position_intent_unsupported_domain(hass: HomeAssistant) -> None:
    """Test that HassSetPosition intent fails with unsupported domain."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})

    # Can't set position of lights
    hass.states.async_set("light.test_light", "off")

    with pytest.raises(intent.IntentHandleError):
        await intent.async_handle(
            hass,
            "test",
            "HassSetPosition",
            {"name": {"value": "test light"}, "position": {"value": 100}},
        )


async def test_intents_with_no_responses(hass: HomeAssistant) -> None:
    """Test intents that should not return a response during handling."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})

    # The "respond" intent gets its response text from home-assistant-intents
    for intent_name in (intent.INTENT_NEVERMIND, intent.INTENT_RESPOND):
        response = await intent.async_handle(hass, "test", intent_name, {})
        assert not response.speech


async def test_intents_respond_intent(hass: HomeAssistant) -> None:
    """Test HassRespond intent with a response slot value."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})

    response = await intent.async_handle(
        hass, "test", intent.INTENT_RESPOND, {"response": {"value": "Hello World"}}
    )
    assert response.speech["plain"]["speech"] == "Hello World"


async def test_stop_moving_valve(hass: HomeAssistant) -> None:
    """Test HassStopMoving intent for valves."""
    assert await async_setup_component(hass, DOMAIN, {})

    entity_id = f"{VALVE_DOMAIN}.test_valve"
    hass.states.async_set(entity_id, ValveState.OPEN)
    calls = async_mock_service(hass, VALVE_DOMAIN, ValveService.STOP)

    response = await intent.async_handle(
        hass, "test", intent.INTENT_STOP_MOVING, {"name": {"value": "test valve"}}
    )
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == VALVE_DOMAIN
    assert call.service == ValveService.STOP
    assert call.data == {"entity_id": entity_id}


@pytest.mark.parametrize(
    ("slots"),
    [
        ({"name": {"value": "test cover"}}),
        ({"device_class": {"value": "shade"}}),
    ],
)
async def test_stop_moving_cover(hass: HomeAssistant, slots: dict[str, Any]) -> None:
    """Test HassStopMoving intent for covers."""
    assert await async_setup_component(hass, DOMAIN, {})

    entity_id = f"{COVER_DOMAIN}.test_cover"
    hass.states.async_set(
        entity_id, CoverState.OPEN, attributes={"device_class": "shade"}
    )
    calls = async_mock_service(hass, COVER_DOMAIN, CoverService.STOP)

    response = await intent.async_handle(hass, "test", intent.INTENT_STOP_MOVING, slots)
    await hass.async_block_till_done()

    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == COVER_DOMAIN
    assert call.service == CoverService.STOP
    assert call.data == {"entity_id": entity_id}


async def test_stop_moving_intent_unsupported_domain(hass: HomeAssistant) -> None:
    """Test that HassStopMoving intent fails with unsupported domain."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, DOMAIN, {})

    # Can't stop lights
    hass.states.async_set("light.test_light", "on")

    with pytest.raises(intent.IntentHandleError):
        await intent.async_handle(
            hass, "test", intent.INTENT_STOP_MOVING, {"name": {"value": "test light"}}
        )
