"""Test the error handling of Fully Kiosk Browser actions."""

import traceback
from typing import Any
from unittest.mock import MagicMock

from aiohttp import ClientConnectionError, ConnectionTimeoutError
from fullykiosk import FullyKioskError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.camera import async_get_image
from homeassistant.components.fully_kiosk.const import DOMAIN
from homeassistant.components.fully_kiosk.services import (
    FullyKioskService,
    FullyKioskServiceArgument,
)
from homeassistant.components.image import DATA_COMPONENT as IMAGE_DATA_COMPONENT
from homeassistant.const import ATTR_ENTITY_ID, CommonServiceArgument
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

ERRORS = pytest.mark.parametrize(
    ("side_effect", "translation_key"),
    [
        pytest.param(
            FullyKioskError("error", "status"), "device_error", id="device_error"
        ),
        pytest.param(ClientConnectionError(), "communication_error", id="client_error"),
        pytest.param(
            ConnectionTimeoutError(), "communication_error", id="connection_timeout"
        ),
        pytest.param(TimeoutError(), "communication_error", id="timeout"),
    ],
)


@ERRORS
@pytest.mark.parametrize(
    ("domain", "service", "data", "method"),
    [
        pytest.param(
            "switch",
            "turn_on",
            {ATTR_ENTITY_ID: "switch.amazon_fire_screen"},
            "screenOn",
            id="switch_turn_on",
        ),
        pytest.param(
            "switch",
            "turn_off",
            {ATTR_ENTITY_ID: "switch.amazon_fire_screen"},
            "screenOff",
            id="switch_turn_off",
        ),
        pytest.param(
            "button",
            "press",
            {ATTR_ENTITY_ID: "button.amazon_fire_restart_browser"},
            "restartApp",
            id="button_press",
        ),
        pytest.param(
            "number",
            "set_value",
            {ATTR_ENTITY_ID: "number.amazon_fire_screen_brightness", "value": 100},
            "setConfigurationString",
            id="number_set_value",
        ),
        pytest.param(
            "camera",
            "turn_on",
            {ATTR_ENTITY_ID: "camera.amazon_fire"},
            "enableMotionDetection",
            id="camera_turn_on",
        ),
        pytest.param(
            "camera",
            "turn_off",
            {ATTR_ENTITY_ID: "camera.amazon_fire"},
            "disableMotionDetection",
            id="camera_turn_off",
        ),
        pytest.param(
            "media_player",
            "play_media",
            {
                ATTR_ENTITY_ID: "media_player.amazon_fire",
                "media_content_type": "music",
                "media_content_id": "test.mp3",
            },
            "playSound",
            id="media_player_play_media",
        ),
        pytest.param(
            "media_player",
            "media_stop",
            {ATTR_ENTITY_ID: "media_player.amazon_fire"},
            "stopSound",
            id="media_player_media_stop",
        ),
        pytest.param(
            "media_player",
            "volume_set",
            {ATTR_ENTITY_ID: "media_player.amazon_fire", "volume_level": 0.5},
            "setAudioVolume",
            id="media_player_volume_set",
        ),
        pytest.param(
            "notify",
            "send_message",
            {ATTR_ENTITY_ID: "notify.amazon_fire_text_to_speech", "message": "Hi"},
            "sendCommand",
            id="notify_send_message",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_entity_action_errors(
    hass: HomeAssistant,
    mock_fully_kiosk: MagicMock,
    domain: str,
    service: str,
    data: dict[str, Any],
    method: str,
    side_effect: Exception,
    translation_key: str,
) -> None:
    """Test entity actions raise a translated error when the request fails."""
    getattr(mock_fully_kiosk, method).side_effect = side_effect

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(domain, service, data, blocking=True)

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key


@ERRORS
@pytest.mark.parametrize(
    ("service", "data", "method"),
    [
        pytest.param(
            FullyKioskService.LOAD_URL,
            {FullyKioskServiceArgument.URL: "https://example.com"},
            "loadUrl",
            id="load_url",
        ),
        pytest.param(
            FullyKioskService.START_APPLICATION,
            {FullyKioskServiceArgument.APPLICATION: "de.ozerov.fully"},
            "startApplication",
            id="start_application",
        ),
        pytest.param(
            FullyKioskService.SET_CONFIG,
            {
                FullyKioskServiceArgument.KEY: "test_key",
                FullyKioskServiceArgument.VALUE: "test_value",
            },
            "setConfigurationString",
            id="set_config",
        ),
    ],
)
async def test_service_errors(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_fully_kiosk: MagicMock,
    init_integration: MockConfigEntry,
    service: FullyKioskService,
    data: dict[str, Any],
    method: str,
    side_effect: Exception,
    translation_key: str,
) -> None:
    """Test the integration actions raise a translated error when the request fails."""
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "abcdef-123456"), init_integration.entry_id
    )
    assert device_entry
    getattr(mock_fully_kiosk, method).side_effect = side_effect

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: [device_entry.id], **data},
            blocking=True,
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key


@ERRORS
@pytest.mark.usefixtures("init_integration")
async def test_camera_image_errors(
    hass: HomeAssistant,
    mock_fully_kiosk: MagicMock,
    side_effect: Exception,
    translation_key: str,
) -> None:
    """Test the camera image raises a translated error when the request fails."""
    mock_fully_kiosk.getSettings.return_value = {"motionDetection": True}
    await hass.services.async_call(
        "camera", "turn_on", {ATTR_ENTITY_ID: "camera.amazon_fire"}, blocking=True
    )
    mock_fully_kiosk.getCamshot.side_effect = side_effect

    with pytest.raises(HomeAssistantError) as err:
        await async_get_image(hass, "camera.amazon_fire")

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key


@ERRORS
@pytest.mark.usefixtures("init_integration")
async def test_image_errors(
    hass: HomeAssistant,
    mock_fully_kiosk: MagicMock,
    side_effect: Exception,
    translation_key: str,
) -> None:
    """Test the screenshot image raises a translated error when the request fails."""
    mock_fully_kiosk.getScreenshot.side_effect = side_effect
    entity = hass.data[IMAGE_DATA_COMPONENT].get_entity("image.amazon_fire_screenshot")
    assert entity

    with pytest.raises(HomeAssistantError) as err:
        await entity.async_image()

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(
            ConnectionTimeoutError(
                "Connection timeout to host "
                "http://192.168.1.234:2323/?cmd=screenOn&password=mocked-password"
            ),
            id="connection_timeout",
        ),
        pytest.param(
            ClientConnectionError("mocked-password"), id="client_connection_error"
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_transport_error_not_chained(
    hass: HomeAssistant,
    mock_fully_kiosk: MagicMock,
    side_effect: Exception,
) -> None:
    """Test transport errors are not chained, as they can contain the password."""
    mock_fully_kiosk.screenOn.side_effect = side_effect

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "switch",
            "turn_on",
            {ATTR_ENTITY_ID: "switch.amazon_fire_screen"},
            blocking=True,
        )

    assert err.value.__cause__ is None
    assert err.value.__suppress_context__
    assert "mocked-password" not in "".join(traceback.format_exception(err.value))


@pytest.mark.usefixtures("init_integration")
async def test_device_error_chained(
    hass: HomeAssistant,
    mock_fully_kiosk: MagicMock,
) -> None:
    """Test device errors keep the original error as cause."""
    device_error = FullyKioskError("error", "status")
    mock_fully_kiosk.screenOn.side_effect = device_error

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "switch",
            "turn_on",
            {ATTR_ENTITY_ID: "switch.amazon_fire_screen"},
            blocking=True,
        )

    assert err.value.__cause__ is device_error
