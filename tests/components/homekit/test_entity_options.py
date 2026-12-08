"""Tests for the HomeKit options form of an entity."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.homekit.const import (
    CONF_ENTITY_CONFIG,
    CONF_RULES,
    CONF_UNIQUE_LINKED_SENSORS,
    DOMAIN,
    MANAGEMENT_MANUAL,
)
from homeassistant.components.homekit.rules import Rules
from homeassistant.components.homekit.store import STORAGE_KEY
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.switch import SwitchDeviceClass
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_SUPPORTED_FEATURES,
    CONF_NAME,
    CONF_PORT,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .util import AppleHomeClient, async_set_up_apple_home, async_setup_homekit

pytestmark = pytest.mark.usefixtures("mock_homekit_runtime")

SPEAKER = "media_player.speaker"
CAMERA = "camera.porch"


@pytest.mark.parametrize(
    ("features", "options"),
    [
        pytest.param(
            MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.VOLUME_MUTE,
            ["play_pause", "play_stop", "toggle_mute"],
            id="play_and_mute",
        ),
        pytest.param(
            MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF,
            ["on_off"],
            id="power_only",
        ),
    ],
)
async def test_media_player_features(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    features: MediaPlayerEntityFeature,
    options: list[str],
) -> None:
    """Test the feature list offers only what the media player supports."""
    hass.states.async_set(SPEAKER, "on", {ATTR_SUPPORTED_FEATURES: features})
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id=SPEAKER
    )
    fields = {field["name"]: field for field in result["fields"]}

    assert fields["feature_list"]["selector"]["select"]["options"] == options


async def test_media_player_without_features(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a media player that supports no feature has no feature list."""
    hass.states.async_set(SPEAKER, "on", {ATTR_SUPPORTED_FEATURES: 0})
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id=SPEAKER
    )

    assert "feature_list" not in {field["name"] for field in result["fields"]}


@pytest.mark.parametrize(
    ("entity_id", "attributes", "picked"),
    [
        pytest.param(
            "switch.outlet",
            {ATTR_DEVICE_CLASS: SwitchDeviceClass.OUTLET},
            "switch",
            id="switch_for_an_outlet",
        ),
        pytest.param("fan.purifier", {}, "fan", id="fan"),
    ],
)
async def test_picked_type_is_kept(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_id: str,
    attributes: dict[str, str],
    picked: str,
) -> None:
    """Test a picked type is kept even when it is the schema's default type.

    Without a type the accessory detects one, like an outlet or an air purifier.
    """
    hass.states.async_set(entity_id, "on", attributes)
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id=entity_id
    )
    assert "type" not in result["defaults"]

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=entity_id,
        config={"type": picked},
    )
    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id=entity_id
    )

    assert result["values"] == {"type": picked}


async def test_video_profile_names_need_all_three(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test the camera's encoder profile names are edited as three in order."""
    hass.states.async_set(CAMERA, "idle")
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    fields = {field["name"]: field for field in result["fields"]}
    assert fields["video_profile_names"]["selector"] == {
        "text": {"multiline": False, "multiple": True}
    }

    # Streaming picks a name by profile number, so two would fail
    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id=CAMERA,
            config={"video_profile_names": ["baseline", "main"]},
        )
        == "invalid_format"
    )
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        config={"video_profile_names": ["66", "77", "100"]},
    )
    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)

    assert result["values"]["video_profile_names"] == ["66", "77", "100"]


def _add_device_entity(
    entity_registry: er.EntityRegistry,
    device: dr.DeviceEntry,
    domain: str,
    unique_id: str,
    device_class: str | None = None,
) -> str:
    entry = entity_registry.async_get_or_create(
        domain,
        "test",
        unique_id,
        device_id=device.id,
        original_device_class=device_class,
        suggested_object_id=unique_id,
    )
    return entry.entity_id


@pytest.mark.parametrize(
    ("data", "minor_version", "detected"),
    [
        pytest.param(
            {}, 1, {"linked_battery_sensor": "sensor.battery_2"}, id="links_the_last"
        ),
        pytest.param(
            {CONF_UNIQUE_LINKED_SENSORS: True}, 2, {}, id="links_only_a_single"
        ),
    ],
)
async def test_detected_sensors_follow_the_bridge(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    data: dict[str, bool],
    minor_version: int,
    detected: dict[str, str],
) -> None:
    """Test the page shows the battery a bridge links to a light with two.

    Bridges from before the linking rule link the last one, newer ones none.
    """
    device_entry = MockConfigEntry(domain="test")
    device_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=device_entry.entry_id, identifiers={("test", "lamp")}
    )
    light = _add_device_entity(entity_registry, device, "light", "lamp")
    hass.states.async_set(light, "on")
    first = _add_device_entity(
        entity_registry, device, "sensor", "battery_1", SensorDeviceClass.BATTERY
    )
    second = _add_device_entity(
        entity_registry, device, "sensor", "battery_2", SensorDeviceClass.BATTERY
    )
    hass.states.async_set(first, "50")
    hass.states.async_set(second, "50")
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Bridge", CONF_PORT: 21063, **data},
        minor_version=minor_version,
    ).add_to_hass(hass)
    await async_setup_homekit(hass)

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=light)

    assert result["detected"] == detected


async def test_editing_keeps_options_of_a_bridge_not_loaded(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
) -> None:
    """Test editing one entity keeps the others' options of a disabled bridge.

    A bridge that was not set up since it got options from YAML still has
    them in its data.
    """
    hass.states.async_set("light.kitchen", "on")
    bridge = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "Bridge",
            CONF_PORT: 21063,
            CONF_ENTITY_CONFIG: {
                "light.kitchen": {CONF_NAME: "Kitchen"},
                "light.porch": {CONF_NAME: "Porch"},
            },
        },
        options={CONF_RULES: Rules().as_dict()},
        disabled_by=ConfigEntryDisabler.USER,
    )
    bridge.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            "management": MANAGEMENT_MANUAL,
            "main_bridge": bridge.entry_id,
            "bridges": {bridge.entry_id: ["light.kitchen"]},
            "dismissed_suggestions": [],
            "known_suggestions": None,
            "new_accessories": [],
            "imported_yaml": [],
        },
    }
    await async_setup_homekit(hass)

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="light.kitchen",
        config={CONF_NAME: "Kitchen light"},
    )

    assert bridge.options[CONF_ENTITY_CONFIG] == {
        "light.kitchen": {CONF_NAME: "Kitchen light"},
        "light.porch": {CONF_NAME: "Porch"},
    }
