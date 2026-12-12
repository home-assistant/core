"""Tests for the HomeKit options form of an entity."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.homekit.const import (
    CONF_ENTITY_CONFIG,
    CONF_FILTER,
    CONF_RULES,
    CONF_UNIQUE_LINKED_SENSORS,
    DATA_MANAGER,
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
from homeassistant.helpers.entityfilter import (
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITIES,
)

from .util import (
    AppleHomeClient,
    async_set_up_apple_home,
    async_setup_homekit,
    stored_apple_home,
)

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


async def test_media_player_needs_a_control(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test clearing every control is refused, as the player would get them all."""
    hass.states.async_set(
        SPEAKER, "on", {ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.PLAY}
    )
    await async_set_up_apple_home(hass, "empty")

    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id=SPEAKER,
            changes={"feature_list": []},
        )
        == "invalid_format"
    )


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


async def test_receiver_has_no_feature_list_default(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a receiver, whose accessory has controls of its own, lists none."""
    hass.states.async_set(
        "media_player.receiver",
        "on",
        {
            ATTR_DEVICE_CLASS: "receiver",
            ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.TURN_OFF,
        },
    )
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id="media_player.receiver"
    )

    assert "feature_list" not in result["defaults"]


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
        changes={"type": picked},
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

    # Streaming picks a name by profile number, so two would fail, and so
    # would a blank one, where it encodes
    for names in (["baseline", "main"], ["baseline", " ", "high"]):
        assert (
            await ws_client.error(
                type="homekit/entity_config/update",
                entity_id=CAMERA,
                changes={"video_codec": "libx264", "video_profile_names": names},
            )
            == "invalid_format"
        )
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={"video_codec": "libx264", "video_profile_names": ["66", "77", "100"]},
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
    ("data", "version", "detected"),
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
    version: int,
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
        version=version,
    ).add_to_hass(hass)
    await async_setup_homekit(hass)

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=light)

    assert result["detected"] == detected


async def test_editing_keeps_options_of_a_bridge_not_loaded(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
) -> None:
    """Test a disabled bridge's options from YAML are kept, and can be edited.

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
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id,
        {bridge.entry_id: ["light.kitchen"]},
        management=MANAGEMENT_MANUAL,
    )
    await async_setup_homekit(hass)

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="light.kitchen",
        changes={CONF_NAME: "Kitchen light"},
    )

    assert hass.data[DATA_MANAGER].data.entity_config == {
        "light.kitchen": {CONF_NAME: "Kitchen light"},
        "light.porch": {CONF_NAME: "Porch"},
    }
    assert CONF_ENTITY_CONFIG not in bridge.data


@pytest.mark.parametrize(
    ("entity_id", "attributes", "option", "default"),
    [
        pytest.param(
            SPEAKER,
            {
                ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.PLAY
                | MediaPlayerEntityFeature.PAUSE
            },
            "feature_list",
            ["play_pause", "play_stop"],
            id="media_controls",
        ),
        pytest.param(
            "sensor.garage_co",
            {ATTR_DEVICE_CLASS: SensorDeviceClass.CO},
            "co_threshold",
            25,
            id="carbon_monoxide",
        ),
        pytest.param(
            "sensor.office",
            {ATTR_DEVICE_CLASS: SensorDeviceClass.CO2},
            "co2_threshold",
            1000,
            id="carbon_dioxide",
        ),
        pytest.param(
            "sensor.office_co2", {}, "co2_threshold", 1000, id="carbon_dioxide_by_id"
        ),
    ],
)
async def test_defaults_are_what_the_accessory_uses(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_id: str,
    attributes: dict[str, Any],
    option: str,
    default: Any,
) -> None:
    """Test an option nobody set shows the value the accessory uses."""
    hass.states.async_set(entity_id, "1", attributes)
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id=entity_id
    )

    assert option in {field["name"] for field in result["fields"]}
    assert result["defaults"][option] == default


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"feature_list": False}, id="feature_list_not_a_list"),
        pytest.param({"video_profile_names": 1}, id="profiles_not_a_list"),
        pytest.param({"max_width": 160}, id="narrower_than_any_resolution"),
        pytest.param({"max_height": 120}, id="lower_than_any_resolution"),
        pytest.param({"max_fps": 0}, id="no_frame_rate"),
        pytest.param({"video_packet_size": 0}, id="empty_video_packets"),
        pytest.param({"audio_packet_size": 0}, id="empty_audio_packets"),
        pytest.param({"low_battery_threshold": 101}, id="above_a_full_battery"),
    ],
)
async def test_invalid_options_are_refused(
    hass: HomeAssistant, ws_client: AppleHomeClient, config: dict[str, Any]
) -> None:
    """Test options of the wrong type, or a camera without resolutions, are refused."""
    hass.states.async_set(CAMERA, "idle")
    await async_set_up_apple_home(hass, "empty")

    assert (
        await ws_client.error(
            type="homekit/entity_config/update", entity_id=CAMERA, changes=config
        )
        == "invalid_format"
    )


async def test_camera_size_starts_at_the_smallest_resolution(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test the form does not offer a camera size below every resolution."""
    hass.states.async_set(CAMERA, "idle")
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    fields = {field["name"]: field for field in result["fields"]}

    assert fields["max_width"]["selector"]["number"]["min"] == 320
    assert fields["max_height"]["selector"]["number"]["min"] == 180


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(
            {"video_codec": "libx264", "camera_mode": "standard"},
            id="explicit_defaults",
        ),
        pytest.param(
            {"video_codec": "copy", "video_profile_names": ["main"]},
            id="short_profile_list_when_copying",
        ),
    ],
)
async def test_camera_choices_are_kept(
    hass: HomeAssistant, ws_client: AppleHomeClient, config: dict[str, Any]
) -> None:
    """Test a camera keeps the codec and mode picked, and older profile lists.

    Without them, pairing it on its own picks its own; and copying the stream
    uses no encoder profile.
    """
    hass.states.async_set(CAMERA, "idle")
    await async_set_up_apple_home(hass, "empty")

    await ws_client.command(
        type="homekit/entity_config/update", entity_id=CAMERA, changes=config
    )
    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)

    assert result["values"] == config


async def test_unshared_camera_detects_as_its_own_accessory(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an unshared camera detects sensors as it would paired on its own.

    An older main bridge links the last of two motion sensors; the camera's
    own accessory links neither.
    """
    device_entry = MockConfigEntry(domain="test")
    device_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=device_entry.entry_id, identifiers={("test", "porch")}
    )
    camera = _add_device_entity(entity_registry, device, "camera", "porch")
    hass.states.async_set(camera, "idle")
    for unique_id in ("motion_1", "motion_2"):
        motion = _add_device_entity(
            entity_registry, device, "binary_sensor", unique_id, "motion"
        )
        hass.states.async_set(motion, "off")
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Bridge", CONF_PORT: 21063},
        options={CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["light"]}},
        minor_version=1,
    ).add_to_hass(hass)
    await async_setup_homekit(hass)

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=camera)

    assert result["entry_id"] is None
    assert result["detected"] == {}


async def test_changes_keep_other_changes(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a change keeps one saved before it, and None removes an option."""
    hass.states.async_set(CAMERA, "idle")
    await async_set_up_apple_home(hass, "empty")

    for changes in ({CONF_NAME: "Porch"}, {"support_audio": True}):
        await ws_client.command(
            type="homekit/entity_config/update", entity_id=CAMERA, changes=changes
        )
    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    # Not shared yet, it keeps copying the stream, as sharing it starts with
    assert result["values"] == {
        CONF_NAME: "Porch",
        "support_audio": True,
        "video_codec": "copy",
    }

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={CONF_NAME: None},
    )
    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    assert result["values"] == {"support_audio": True, "video_codec": "copy"}


async def test_yaml_media_player_without_controls_can_be_edited(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test the empty control list YAML stores is unset, and does not block a change."""
    hass.states.async_set("media_player.tv", "on", {ATTR_DEVICE_CLASS: "tv"})
    # YAML stored its options with an empty control list
    MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "Main",
            CONF_PORT: 21063,
            CONF_ENTITY_CONFIG: {
                "media_player.tv": {CONF_NAME: "TV", "feature_list": {}}
            },
        },
        options={CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["media_player.tv"]}},
    ).add_to_hass(hass)
    await async_setup_homekit(hass)

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id="media_player.tv"
    )
    assert result["values"] == {CONF_NAME: "TV"}
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="media_player.tv",
        changes={CONF_NAME: "Telly"},
    )

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id="media_player.tv"
    )
    assert result["values"] == {CONF_NAME: "Telly"}


async def test_bridged_camera_cannot_record(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a camera on a bridge has no Secure Video, one on its own has."""
    hass.states.async_set(CAMERA, "idle")
    # A bridge from before Apple Home can share a camera
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063},
        options={CONF_FILTER: {CONF_INCLUDE_ENTITIES: [CAMERA]}},
    ).add_to_hass(hass)
    await async_setup_homekit(hass)

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    assert "camera_mode" not in {field["name"] for field in result["fields"]}
    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id=CAMERA,
            changes={"camera_mode": "secure_video"},
        )
        == "not_supported"
    )

    await ws_client.command(type="homekit/accessory/create", entity_id=CAMERA)
    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    assert "camera_mode" in {field["name"] for field in result["fields"]}
    # It records only with a motion sensor
    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id=CAMERA,
            changes={"camera_mode": "secure_video"},
        )
        == "invalid_format"
    )
    hass.states.async_set(
        "binary_sensor.porch_motion", "off", {"device_class": "motion"}
    )
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={
            "camera_mode": "secure_video",
            "linked_motion_sensor": "binary_sensor.porch_motion",
        },
    )


async def test_options_bridges_disagree_on_are_chosen_in_repairs(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test options two bridges had of their own are not edited on the page.

    The page would change both, so the repair picks one set first.
    """
    hass.states.async_set("light.kitchen", "on")
    entries = [
        MockConfigEntry(
            domain=DOMAIN,
            data={CONF_NAME: name, CONF_PORT: port},
            options={
                CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["light.kitchen"]},
                CONF_ENTITY_CONFIG: entity_config,
            },
        )
        for name, port, entity_config in (
            ("First", 21063, {"light.kitchen": {CONF_NAME: "Lamp"}}),
            ("Second", 21064, {}),
        )
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    await async_setup_homekit(hass)

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id="light.kitchen"
    )
    assert result["conflict"] is True
    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id="light.kitchen",
            changes={CONF_NAME: "Kitchen"},
        )
        == "option_conflict"
    )

    # Its own accessory would take the shared options
    assert (
        await ws_client.error(
            type="homekit/accessory/create", entity_id="light.kitchen"
        )
        == "option_conflict"
    )
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2

    await hass.data[DATA_MANAGER].async_resolve_option_conflict(
        "light.kitchen", entries[1].entry_id
    )

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id="light.kitchen"
    )
    assert result["conflict"] is False
    assert result["values"] == {}


async def test_controls_the_player_lacks_are_refused(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test controls a media player does not support are refused, keeping the saved ones."""
    hass.states.async_set(
        SPEAKER,
        "on",
        {
            ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.TURN_OFF
        },
    )
    await async_set_up_apple_home(hass, "empty")
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=SPEAKER,
        changes={"feature_list": ["on_off"]},
    )

    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id=SPEAKER,
            changes={"feature_list": ["on_off", "play_pause"]},
        )
        == "invalid_format"
    )
    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id=SPEAKER
    )
    assert result["values"] == {"feature_list": ["on_off"]}


async def test_new_camera_shows_the_codec_it_starts_with(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test an unshared camera shows it copies its stream, as sharing it does."""
    hass.states.async_set(CAMERA, "idle")
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    assert result["defaults"]["video_codec"] == "copy"

    await ws_client.command(type="homekit/accessory/create", entity_id=CAMERA)

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    assert result["values"]["video_codec"] == "copy"


async def test_options_of_an_entity_not_there_are_refused(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test no options are saved for an entity that is not there."""
    await async_set_up_apple_home(hass, "empty")

    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id="light.gone",
            changes={CONF_NAME: "Gone"},
        )
        == "not_found"
    )


async def test_new_camera_stops_copying_its_stream(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test copying the stream of an unshared camera can be switched off, and stays off."""
    hass.states.async_set(CAMERA, "idle")
    await async_set_up_apple_home(hass, "empty")

    # The page clears the codec to switch copying off
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={"video_codec": None},
    )
    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    assert result["values"]["video_codec"] == "libx264"

    await ws_client.command(type="homekit/accessory/create", entity_id=CAMERA)

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    assert result["values"]["video_codec"] == "libx264"


async def test_secret_options_are_not_sent_back(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test the page learns only which secrets are set, and keeps them on updates."""
    hass.states.async_set(CAMERA, "idle")
    await async_set_up_apple_home(hass, "empty")
    source = "rtsp://user:secret@192.168.1.5/stream"
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={"stream_source": source},
    )

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    assert "stream_source" not in result["values"]
    assert result["set_secrets"] == ["stream_source"]

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={"support_audio": True},
    )
    assert hass.data[DATA_MANAGER].data.entity_config[CAMERA]["stream_source"] == (
        source
    )


async def test_camera_set_to_copy_goes_back_to_the_default_codec(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test clearing the codec of an unshared camera set to copy before pairing."""
    hass.states.async_set(CAMERA, "idle")
    await async_set_up_apple_home(hass, "empty")
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={"video_codec": "copy", "support_audio": True},
    )
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={"support_audio": None},
    )

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={"video_codec": None},
    )
    await ws_client.command(type="homekit/accessory/create", entity_id=CAMERA)

    result = await ws_client.command(type="homekit/entity_config/get", entity_id=CAMERA)
    assert result["values"]["video_codec"] == "libx264"


async def test_controls_of_a_player_not_loaded_are_refused(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test controls are not saved unchecked while the player has no state."""
    await async_set_up_apple_home(hass, "empty")

    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id=SPEAKER,
            changes={"feature_list": ["play_pause"]},
        )
        == "not_found"
    )
    assert SPEAKER not in hass.data[DATA_MANAGER].data.entity_config


async def test_saved_controls_the_player_lost_are_refused(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a change is refused while the saved controls list one the player lost."""
    hass.states.async_set(
        SPEAKER,
        "on",
        {
            ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PAUSE
        },
    )
    await async_set_up_apple_home(hass, "empty")
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=SPEAKER,
        changes={"feature_list": ["on_off", "play_pause"]},
    )
    hass.states.async_set(
        SPEAKER,
        "on",
        {
            ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.TURN_OFF
        },
    )

    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id=SPEAKER,
            changes={CONF_NAME: "Kitchen speaker"},
        )
        == "invalid_format"
    )
    # Unavailable, it looks like it supports nothing, which does not count
    hass.states.async_set(SPEAKER, "unavailable")
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=SPEAKER,
        changes={CONF_NAME: "Kitchen speaker"},
    )


async def test_saving_options_drops_those_a_bridge_had_of_its_own(
    hass: HomeAssistant, hass_storage: dict[str, Any], ws_client: AppleHomeClient
) -> None:
    """Test the saved options are the ones an entity uses, also on an old bridge."""
    hass.states.async_set(CAMERA, "idle")
    bridge = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Bridge", CONF_PORT: 21063},
        options={CONF_RULES: Rules().as_dict()},
    )
    bridge.add_to_hass(hass)
    # The bridge kept options of its own while the camera was not shared
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id,
        {bridge.entry_id: []},
        entity_config_overrides={bridge.entry_id: {CAMERA: {CONF_NAME: "Old porch"}}},
    )
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    assert manager.entity_config_for(bridge.entry_id)[CAMERA][CONF_NAME] == "Old porch"

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id=CAMERA,
        changes={CONF_NAME: "Porch"},
    )

    assert manager.entity_config_for(bridge.entry_id)[CAMERA][CONF_NAME] == "Porch"


async def test_yaml_tv_with_controls_it_does_not_use_can_be_edited(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a TV with controls from YAML it does not report can still be edited.

    A TV does not use the control list, so the form hides it.
    """
    hass.states.async_set("media_player.tv", "on", {ATTR_DEVICE_CLASS: "tv"})
    MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_NAME: "Main",
            CONF_PORT: 21063,
            CONF_ENTITY_CONFIG: {
                "media_player.tv": {
                    CONF_NAME: "TV",
                    "feature_list": [{"feature": "play_pause"}],
                }
            },
        },
        options={CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["media_player.tv"]}},
    ).add_to_hass(hass)
    await async_setup_homekit(hass)

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="media_player.tv",
        changes={CONF_NAME: "Telly"},
    )

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id="media_player.tv"
    )
    assert result["values"][CONF_NAME] == "Telly"
