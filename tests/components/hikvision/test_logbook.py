"""Test the logbook descriptions of Hikvision."""

from unittest.mock import MagicMock

from pyhik.image import ImageWriteResult
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.hikvision.const import DOMAIN, EVENT_IMAGE_SETTING_CHANGED
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import ATTR_DEVICE_ID, ATTR_ENTITY_ID, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import setup_integration
from .conftest import TEST_DEVICE_ID

from tests.components.logbook.common import MockRow, mock_humanify

HLC = "switch.front_camera_highlight_compensation"
SMART_LIGHT = "switch.front_camera_smart_supplement_light"
MESSAGE = (
    "was turned off automatically so that Front Camera Smart supplement light could"
    " be changed"
)


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to load during test."""
    return [Platform.SWITCH]


@pytest.mark.usefixtures("mock_hikcamera")
async def test_an_image_setting_change_is_described(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the entry shows the name and the message, linked to its entity."""
    await setup_integration(hass, mock_config_entry)
    hass.config.components.add("recorder")
    assert await async_setup_component(hass, "logbook", {})
    await hass.async_block_till_done()

    linked, unlinked = mock_humanify(
        hass,
        [
            MockRow(
                EVENT_IMAGE_SETTING_CHANGED,
                {
                    "name": "Front Camera Highlight compensation",
                    "message": "was turned off automatically",
                    ATTR_ENTITY_ID: HLC,
                    ATTR_DEVICE_ID: "device",
                },
            ),
            MockRow(
                EVENT_IMAGE_SETTING_CHANGED,
                {"name": "WDR/mode", "message": "was turned off automatically"},
            ),
        ],
    )

    assert (linked["domain"], linked["name"], linked["message"]) == (
        DOMAIN,
        "Front Camera Highlight compensation",
        "was turned off automatically",
    )
    assert linked["entity_id"] == HLC
    assert (unlinked["domain"], unlinked["name"], unlinked["message"]) == (
        DOMAIN,
        "WDR/mode",
        "was turned off automatically",
    )
    assert "entity_id" not in unlinked


@pytest.mark.usefixtures("recorder_mock", "mock_hikcamera")
async def test_a_setting_changed_to_make_room_is_in_the_logbook(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the entry is recorded, and shown for its entity and for the camera."""
    start = dt_util.utcnow()
    assert await async_setup_component(hass, "logbook", {})
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.return_value = ImageWriteResult(
        True, 200, "ok", {"HLC/enabled": "false"}
    )

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: SMART_LIGHT},
        blocking=True,
    )
    await async_wait_recording_done(hass)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_ID), mock_config_entry.entry_id
    )
    client = await hass_ws_client()
    for query in ({"entity_ids": [HLC]}, {"device_ids": [device.id]}):
        await client.send_json_auto_id(
            {"type": "logbook/get_events", "start_time": start.isoformat(), **query}
        )
        response = await client.receive_json()
        assert response["success"]
        entries = [
            (entry["name"], entry.get("entity_id"), entry["domain"])
            for entry in response["result"]
            if entry.get("message") == MESSAGE
        ]
        assert entries == [("Front Camera Highlight compensation", HLC, DOMAIN)], query


@pytest.mark.usefixtures("recorder_mock", "mock_hikcamera")
async def test_a_setting_no_entity_has_is_logged_as_the_camera_spells_it(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a path no setting of the camera has keeps its spelling in the logbook."""
    start = dt_util.utcnow()
    assert await async_setup_component(hass, "logbook", {})
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_image_setting.return_value = ImageWriteResult(
        True, 200, "ok", {"VendorFeature/NewMode": "off"}
    )

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: SMART_LIGHT},
        blocking=True,
    )
    await async_wait_recording_done(hass)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_ID), mock_config_entry.entry_id
    )
    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "logbook/get_events",
            "start_time": start.isoformat(),
            "device_ids": [device.id],
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert "VendorFeature/NewMode" in {
        entry["name"] for entry in response["result"] if entry["domain"] == DOMAIN
    }
