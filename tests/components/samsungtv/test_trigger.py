"""The tests for WebOS TV automation triggers."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockEntity, MockEntityPlatform

from homeassistant.components import automation
from homeassistant.components.automation import AutomationService
from homeassistant.components.media_player import MediaPlayerService
from homeassistant.components.remote import RemoteService
from homeassistant.components.samsungtv.const import DOMAIN
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from . import setup_samsungtv_entry
from .const import ENTRYDATA_ENCRYPTED_WEBSOCKET


@pytest.mark.usefixtures("remote_encrypted_websocket", "rest_api")
@pytest.mark.parametrize(
    ("entity_domain", "turn_on_service"),
    [
        pytest.param("media_player", MediaPlayerService.TURN_ON, id="media_player"),
        pytest.param("remote", RemoteService.TURN_ON, id="remote"),
    ],
)
async def test_turn_on_trigger_device_id(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    entity_domain: str,
    turn_on_service: str,
) -> None:
    """Test for turn_on triggers by device_id firing."""
    entry = await setup_samsungtv_entry(hass, ENTRYDATA_ENCRYPTED_WEBSOCKET)

    entity_id = f"{entity_domain}.mock_title"

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "be9554b9-c9fb-41f4-8920-22da015376a4"), entry.entry_id
    )
    assert device, repr(device_registry._devices)

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "samsungtv.turn_on",
                        "device_id": device.id,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": device.id,
                            "id": "{{ trigger.id }}",
                        },
                    },
                },
            ],
        },
    )

    await hass.services.async_call(
        entity_domain, turn_on_service, {"entity_id": entity_id}, blocking=True
    )
    await hass.async_block_till_done()

    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == device.id
    assert service_calls[1].data["id"] == 0

    with patch("homeassistant.config.load_yaml_dict", return_value={}):
        await hass.services.async_call(
            automation.DOMAIN, AutomationService.RELOAD, blocking=True
        )

    service_calls.clear()

    # Turn on fails when trigger not present
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            entity_domain, turn_on_service, {"entity_id": entity_id}, blocking=True
        )
    await hass.async_block_till_done()

    # Only the turn_on call itself was recorded, the automation did not fire
    assert len(service_calls) == 1


@pytest.mark.usefixtures("remote_encrypted_websocket", "rest_api")
@pytest.mark.parametrize(
    ("entity_domain", "turn_on_service"),
    [
        pytest.param("media_player", MediaPlayerService.TURN_ON, id="media_player"),
        pytest.param("remote", RemoteService.TURN_ON, id="remote"),
    ],
)
async def test_turn_on_trigger_entity_id(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    entity_domain: str,
    turn_on_service: str,
) -> None:
    """Test for turn_on triggers by entity_id firing."""
    await setup_samsungtv_entry(hass, ENTRYDATA_ENCRYPTED_WEBSOCKET)

    entity_id = f"{entity_domain}.mock_title"

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "samsungtv.turn_on",
                        "entity_id": entity_id,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": entity_id,
                            "id": "{{ trigger.id }}",
                        },
                    },
                },
            ],
        },
    )

    await hass.services.async_call(
        entity_domain, turn_on_service, {"entity_id": entity_id}, blocking=True
    )
    await hass.async_block_till_done()

    assert len(service_calls) == 2
    assert service_calls[1].data["some"] == entity_id
    assert service_calls[1].data["id"] == 0


@pytest.mark.usefixtures("remote_encrypted_websocket", "rest_api")
@pytest.mark.parametrize("entity_domain", ["media_player", "remote"])
async def test_wrong_trigger_platform_type(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, entity_domain: str
) -> None:
    """Test wrong trigger platform type."""
    await setup_samsungtv_entry(hass, ENTRYDATA_ENCRYPTED_WEBSOCKET)
    entity_id = f"{entity_domain}.fake"

    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "samsungtv.wrong_type",
                        "entity_id": entity_id,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": entity_id,
                            "id": "{{ trigger.id }}",
                        },
                    },
                },
            ],
        },
    )

    assert (
        "ValueError: Unknown Samsung TV trigger platform samsungtv.wrong_type"
        in caplog.text
    )


@pytest.mark.usefixtures("remote_encrypted_websocket", "rest_api")
@pytest.mark.parametrize("entity_domain", ["media_player", "remote"])
async def test_trigger_invalid_entity_id(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, entity_domain: str
) -> None:
    """Test turn on trigger using invalid entity_id."""
    await setup_samsungtv_entry(hass, ENTRYDATA_ENCRYPTED_WEBSOCKET)
    entity_id = f"{entity_domain}.fake"

    platform = MockEntityPlatform(hass)

    invalid_entity = f"{DOMAIN}.invalid"
    await platform.async_add_entities([MockEntity(name=invalid_entity)])

    await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "samsungtv.turn_on",
                        "entity_id": invalid_entity,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": entity_id,
                            "id": "{{ trigger.id }}",
                        },
                    },
                },
            ],
        },
    )

    assert (
        f"ValueError: Entity {invalid_entity} is not a valid samsungtv entity"
        in caplog.text
    )
