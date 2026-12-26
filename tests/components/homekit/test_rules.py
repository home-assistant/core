"""Test the rules that decide what Apple Home shares."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.homekit.rules import (
    LocationLookup,
    Rules,
    async_match_state,
    async_matching_states,
    async_merge_exceptions,
    async_preview_rules,
    async_rules_from_legacy_config,
    async_state_is_bridgeable,
    rules_from_filter,
)
from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntityFeature,
)
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)
from homeassistant.helpers.entityfilter import FILTER_SCHEMA

TV_ATTRIBUTES = {
    EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
    EntityStateAttribute.SUPPORTED_FEATURES: 1,
}


@pytest.fixture
def states(hass: HomeAssistant) -> None:
    """Set up a few entities of different types."""
    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("light.porch", "on")
    hass.states.async_set("switch.fountain", "off")
    hass.states.async_set("binary_sensor.door", "off")
    hass.states.async_set("sensor.unsupported", "1")
    hass.states.async_set("media_player.tv", "on", TV_ATTRIBUTES)


@pytest.mark.usefixtures("states")
@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        pytest.param(
            Rules(),
            {
                "light.kitchen",
                "light.porch",
                "switch.fountain",
            },
            id="default_domains",
        ),
        pytest.param(Rules.empty(), set(), id="empty"),
        pytest.param(
            Rules(domains=frozenset({"light"}), never=("light.porch",)),
            {"light.kitchen"},
            id="never",
        ),
        pytest.param(
            Rules.empty().with_always(["binary_sensor.door"]),
            {"binary_sensor.door"},
            id="always",
        ),
        pytest.param(
            Rules(always_globs=("light.k*",), never_globs=("switch.*",)),
            {
                "light.kitchen",
                "light.porch",
            },
            id="globs",
        ),
        pytest.param(
            Rules.empty().with_always(["media_player.tv"]),
            {"media_player.tv"},
            id="tv_kept_on_bridge_by_exception",
        ),
        pytest.param(
            Rules(domains=frozenset({"media_player"})),
            set(),
            id="tv_never_bridged_by_domain",
        ),
    ],
)
async def test_matching(hass: HomeAssistant, rules: Rules, expected: set[str]) -> None:
    """Test which entities the rules share."""
    assert async_matching_states(hass, rules) == expected


async def test_where_follows_device_area_and_floor(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test places match on the area, a floor's areas, and labels."""
    config_entry = MockConfigEntry(domain="demo")
    config_entry.add_to_hass(hass)
    ground = floor_registry.async_create("Ground")
    kitchen = area_registry.async_create("Kitchen", floor_id=ground.floor_id)
    garden = area_registry.async_create("Garden")
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("demo", "1")}
    )
    device_registry.async_update_device(device.id, area_id=kitchen.id)
    on_device = entity_registry.async_get_or_create(
        "light", "demo", "1", device_id=device.id, suggested_object_id="kitchen"
    )
    in_garden = entity_registry.async_get_or_create(
        "light", "demo", "2", suggested_object_id="garden"
    )
    entity_registry.async_update_entity(in_garden.entity_id, area_id=garden.id)
    hidden = entity_registry.async_get_or_create(
        "light",
        "demo",
        "3",
        suggested_object_id="config",
        entity_category=EntityCategory.CONFIG,
    )
    for entry in (on_device, in_garden, hidden):
        hass.states.async_set(entry.entity_id, "on")

    lookup = LocationLookup(hass)
    by_floor = Rules(areas=frozenset(), floors=frozenset({ground.floor_id}))
    assert async_match_state(by_floor, hass.states.get(on_device.entity_id), lookup)
    assert not async_match_state(by_floor, hass.states.get(in_garden.entity_id), lookup)
    by_area = Rules(areas=frozenset({garden.id}))
    assert async_matching_states(hass, by_area) == {in_garden.entity_id}
    outdoor = label_registry.async_create("Outdoor")
    entity_registry.async_update_entity(on_device.entity_id, labels={outdoor.label_id})
    by_label = Rules(areas=frozenset(), labels=frozenset({outdoor.label_id}))
    assert async_matching_states(hass, by_label) == {on_device.entity_id}
    assert async_matching_states(hass, Rules()) == {
        on_device.entity_id,
        in_garden.entity_id,
    }


def test_rules_round_trip() -> None:
    """Test rules survive storage and the websocket API."""
    rules = Rules(
        domains=frozenset({"light"}),
        labels=frozenset({"outdoor"}),
        areas=frozenset({"kitchen"}),
        floors=frozenset({"ground"}),
        always=("switch.a",),
        never=("light.b",),
        always_globs=("light.c*",),
        never_globs=("light.d*",),
    )
    assert Rules.from_dict(rules.as_dict()) == rules
    assert Rules.from_dict({}) == Rules()


@pytest.mark.usefixtures("states")
@pytest.mark.parametrize(
    "entity_filter",
    [
        pytest.param({}, id="empty"),
        pytest.param({"include_domains": ["light"]}, id="include_domain"),
        pytest.param(
            {"include_domains": ["light"], "exclude_entities": ["light.porch"]},
            id="include_domain_exclude_entity",
        ),
        pytest.param(
            {"include_entities": ["light.kitchen", "binary_sensor.door"]},
            id="include_entities",
        ),
        pytest.param({"exclude_domains": ["light"]}, id="exclude_domain"),
        pytest.param(
            {"include_entity_globs": ["light.*"], "exclude_entities": ["light.porch"]},
            id="globs",
        ),
        pytest.param(
            {"include_entities": ["light.porch"], "exclude_entities": ["light.porch"]},
            id="entity_included_and_excluded",
        ),
    ],
)
async def test_rules_from_filter_share_the_same(
    hass: HomeAssistant, entity_filter: dict[str, Any]
) -> None:
    """Test converted filters share what the filter included, TVs aside."""
    legacy = FILTER_SCHEMA(entity_filter)
    expected = {
        state.entity_id
        for state in hass.states.async_all()
        if legacy(state.entity_id)
        and state.entity_id not in ("sensor.unsupported", "media_player.tv")
    }
    assert set(async_matching_states(hass, rules_from_filter(entity_filter))) == (
        expected
    )


@pytest.mark.parametrize(
    "entity_filter",
    [
        pytest.param({"include_domains": ["switch"]}, id="include_domain"),
        pytest.param({"include_domains": ["binary_sensor"]}, id="include_sensors"),
        pytest.param({"exclude_domains": ["remote"]}, id="exclude_domain"),
        # Included entities alone don't stop excluded domains sharing the rest
        pytest.param(
            {"include_entities": ["light.kitchen"], "exclude_domains": ["remote"]},
            id="include_entity_and_exclude_domain",
        ),
        # Included domains win over excluded ones
        pytest.param(
            {"include_domains": ["switch"], "exclude_domains": ["switch"]},
            id="include_and_exclude_domain",
        ),
        pytest.param(
            {"include_domains": ["switch"], "include_entity_globs": ["input_*.guest"]},
            id="include_glob_next_to_domain",
        ),
    ],
)
async def test_rules_from_filter_share_later_entities_the_same(
    hass: HomeAssistant, entity_filter: dict[str, Any]
) -> None:
    """Test converted filters share entities that appear later as the filter did.

    The states are set after the conversion.
    """
    rules = rules_from_filter(entity_filter)
    hass.states.async_set("switch.fountain", "off")
    hass.states.async_set("input_boolean.guest", "off")
    hass.states.async_set("input_boolean.alarm_armed", "off")
    hass.states.async_set("remote.hall", "on")
    hass.states.async_set(
        "binary_sensor.door", "off", {"device_class": BinarySensorDeviceClass.DOOR}
    )
    hass.states.async_set(
        "sensor.temperature", "20", {"device_class": SensorDeviceClass.TEMPERATURE}
    )
    legacy = FILTER_SCHEMA(entity_filter)

    assert async_matching_states(hass, rules) == {
        state.entity_id for state in hass.states.async_all() if legacy(state.entity_id)
    }


@pytest.mark.parametrize(
    ("attributes", "bridgeable"),
    [
        pytest.param(
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV},
            True,
            id="tv",
        ),
        pytest.param(
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.RECEIVER},
            True,
            id="receiver",
        ),
        pytest.param(
            {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.PROJECTOR},
            True,
            id="projector",
        ),
        pytest.param({}, False, id="player_without_features"),
        pytest.param(
            {EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.PLAY},
            True,
            id="player_with_features",
        ),
    ],
)
async def test_media_player_bridgeable(
    hass: HomeAssistant, attributes: dict[str, Any], bridgeable: bool
) -> None:
    """Test TVs, receivers and projectors need no media player features."""
    hass.states.async_set("media_player.living_room", "on", attributes)
    state = hass.states.get("media_player.living_room")
    assert state is not None

    assert async_state_is_bridgeable(state) is bridgeable


async def test_preview_rules(hass: HomeAssistant) -> None:
    """Test a preview lists what the rules add, and what they no longer share."""
    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("light.porch", "on")
    hass.states.async_set("switch.fountain", "off")
    hass.states.async_set("media_player.speaker", "unavailable")
    bridges = {
        "main": ["light.kitchen", "media_player.speaker"],
        "other": ["switch.fountain"],
    }

    lights = Rules(domains=frozenset({"light"}))

    preview = async_preview_rules(
        hass,
        Rules(domains=frozenset({"light", "media_player"})),
        Rules(),
        bridges,
        ["main", "other"],
        set(),
    )

    assert preview.added == ["light.porch"]
    # One unavailable can look unsupported, so it is not judged on that
    assert preview.no_longer_matching == ["switch.fountain"]
    # but the rules still decide on it, when they leave its domain out
    preview = async_preview_rules(hass, lights, Rules(), bridges, ["main"], set())
    assert preview.no_longer_matching == ["media_player.speaker"]
    # or never share it
    preview = async_preview_rules(
        hass,
        Rules(domains=frozenset({"light", "media_player"})).with_never(
            ["media_player.speaker"]
        ),
        Rules(),
        bridges,
        ["main"],
        set(),
    )
    assert preview.no_longer_matching == ["media_player.speaker"]
    # Only the bridges in scope are checked, and accessories are never added
    preview = async_preview_rules(
        hass,
        Rules(domains=frozenset({"light", "media_player"})),
        Rules(),
        bridges,
        ["main"],
        {"light.porch"},
    )
    assert preview.added == []
    assert preview.no_longer_matching == []
    # An entity the current rules already don't share is not lost by the change
    preview = async_preview_rules(
        hass,
        lights.with_always(["light.porch"]),
        lights,
        bridges,
        ["main", "other"],
        set(),
    )
    assert preview.no_longer_matching == []


async def test_merge_exceptions(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test merging keeps what other bridges share or pick, but not accessories.

    An entity whose integration has not loaded yet stays too, while one that
    is gone does not.
    """
    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("switch.fountain", "off")
    hass.states.async_set("switch.pump", "off")
    hass.states.async_set("cover.garage", "closed")
    entity_registry.async_get_or_create(
        "switch", "test", "heater", suggested_object_id="heater"
    )
    bridges = {
        "main": ["light.kitchen"],
        "other": ["switch.fountain", "switch.heater", "switch.removed"],
    }

    exceptions = async_merge_exceptions(
        hass,
        Rules(domains=frozenset({"light"})),
        [Rules(domains=frozenset({"switch"}))],
        bridges,
        {"switch.pump"},
    )

    assert exceptions == ["switch.fountain", "switch.heater"]


def test_exceptions() -> None:
    """Test adding, removing and renaming the exceptions of an entity."""
    rules = Rules(always=("light.kitchen",), never=("light.porch",))

    assert rules.with_never(["light.kitchen"]) == Rules(
        never=("light.porch", "light.kitchen")
    )
    assert rules.with_always(["light.porch"]) == Rules(
        always=("light.kitchen", "light.porch")
    )
    assert rules.without_exception("light.kitchen") == Rules(never=("light.porch",))
    assert rules.with_renamed("light.porch", "light.front_porch") == Rules(
        always=("light.kitchen",), never=("light.front_porch",)
    )


@pytest.fixture
def legacy_states(hass: HomeAssistant, entity_registry: er.EntityRegistry) -> None:
    """Set up entities, with a hidden one and a configuration one."""
    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("light.porch", "on")
    hass.states.async_set("switch.fountain", "off")
    hass.states.async_set("media_player.tv", "on", TV_ATTRIBUTES)
    hidden = entity_registry.async_get_or_create(
        "light",
        "test",
        "hidden",
        suggested_object_id="hidden",
        hidden_by=er.RegistryEntryHider.USER,
    )
    hass.states.async_set(hidden.entity_id, "on")
    config = entity_registry.async_get_or_create(
        "switch",
        "test",
        "config",
        suggested_object_id="config",
        entity_category=EntityCategory.CONFIG,
    )
    hass.states.async_set(config.entity_id, "off")


@pytest.mark.usefixtures("legacy_states")
@pytest.mark.parametrize(
    ("config", "shared"),
    [
        pytest.param(
            {"filter": {"include_domains": ["light", "switch"]}},
            ["light.kitchen", "light.porch", "switch.fountain"],
            id="hidden_and_config_left_out",
        ),
        pytest.param(
            {"filter": {"include_entities": ["light.hidden", "switch.config"]}},
            ["light.hidden", "switch.config"],
            id="included_by_name",
        ),
        pytest.param(
            {"filter": {"exclude_domains": ["light", "switch"]}},
            ["media_player.tv"],
            id="tv_on_the_bridge",
        ),
        pytest.param(
            {
                "filter": {"exclude_domains": ["light", "switch"]},
                "exclude_accessory_mode": True,
            },
            [],
            id="tv_paired_on_its_own",
        ),
    ],
)
async def test_rules_from_legacy_config(
    hass: HomeAssistant, config: dict[str, Any], shared: list[str]
) -> None:
    """Test a legacy bridge's rules share exactly what its filter shared."""
    rules, legacy_shared = async_rules_from_legacy_config(hass, config)

    assert sorted(legacy_shared) == shared
    assert async_matching_states(hass, rules) == set(shared)


@pytest.mark.usefixtures("legacy_states")
async def test_rules_from_legacy_config_over_the_limit(hass: HomeAssistant) -> None:
    """Test entities over the bridge's limit stay matched, to go to another bridge."""
    config = {"filter": {"include_domains": ["light", "switch"]}}

    with patch("homeassistant.components.homekit.rules.MAX_DEVICES", 3):
        rules, shared = async_rules_from_legacy_config(hass, config)

    assert len(shared) == 2
    assert async_matching_states(hass, rules) == {
        "light.kitchen",
        "light.porch",
        "switch.fountain",
    }


@pytest.mark.usefixtures("legacy_states")
async def test_rules_from_legacy_config_unloaded_keep_their_slots(
    hass: HomeAssistant,
) -> None:
    """Test entities not loaded yet keep their place, and loaded ones over the limit wait."""
    config = {"filter": {"include_domains": ["light", "lock"]}}

    with patch("homeassistant.components.homekit.rules.MAX_DEVICES", 3):
        _, shared = async_rules_from_legacy_config(hass, config, ["lock.front_door"])

    assert shared == ["lock.front_door", "light.kitchen"]


async def test_merge_keeps_a_bridged_entity_that_is_also_an_accessory(
    hass: HomeAssistant,
) -> None:
    """Test an entity a bridge shares stays shared, though it has an accessory too."""
    hass.states.async_set("switch.fountain", "off")

    exceptions = async_merge_exceptions(
        hass,
        Rules(domains=frozenset({"light"})),
        [],
        {"other": ["switch.fountain"]},
        {"switch.fountain"},
    )

    assert exceptions == ["switch.fountain"]


@pytest.mark.usefixtures("legacy_states")
async def test_rules_from_legacy_config_leaves_room_for_devices(
    hass: HomeAssistant,
) -> None:
    """Test new entities wait where buttons and doorbells take the slots."""
    config = {"filter": {"include_domains": ["light", "switch"]}}

    rules, shared = async_rules_from_legacy_config(
        hass, config, ["switch.fountain", "light.kitchen"], capacity=1
    )

    # What it paired stays, also over the capacity
    assert sorted(shared) == ["light.kitchen", "switch.fountain"]
    assert async_matching_states(hass, rules) == {
        "light.kitchen",
        "light.porch",
        "switch.fountain",
    }


async def test_rules_from_legacy_config_skips_disabled_cameras(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a disabled camera without a state takes no slot."""
    entity_registry.async_get_or_create(
        "camera", "test", "porch", suggested_object_id="porch"
    )
    entity_registry.async_get_or_create(
        "camera",
        "test",
        "garage",
        suggested_object_id="garage",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    _, shared = async_rules_from_legacy_config(hass, {})

    assert shared == ["camera.porch"]


@pytest.mark.usefixtures("legacy_states")
async def test_rules_from_legacy_config_lets_gone_entities_wait(
    hass: HomeAssistant,
) -> None:
    """Test an entity known only by an old accessory ID does not take a live one's place."""
    config = {"filter": {"include_domains": ["light", "switch"]}}

    with patch("homeassistant.components.homekit.rules.MAX_DEVICES", 3):
        _, shared = async_rules_from_legacy_config(
            hass, config, ["light.gone", "light.kitchen", "switch.fountain"]
        )

    assert sorted(shared) == ["light.kitchen", "switch.fountain"]


@pytest.mark.usefixtures("legacy_states")
async def test_rules_from_legacy_config_gone_entities_go_before_new_ones(
    hass: HomeAssistant,
) -> None:
    """Test an entity known only by an old accessory ID still goes before a new one."""
    config = {"filter": {"include_domains": ["light", "lock"]}}

    with patch("homeassistant.components.homekit.rules.MAX_DEVICES", 3):
        _, shared = async_rules_from_legacy_config(
            hass, config, ["light.kitchen", "lock.front_door"]
        )

    assert shared == ["light.kitchen", "lock.front_door"]


@pytest.mark.parametrize(
    ("exclude_accessory_mode", "shared"),
    [
        pytest.param(
            False,
            {"camera.garden", "light.attic", "lock.back_door", "media_player.tv"},
            id="bridges_accessory_mode",
        ),
        pytest.param(True, {"light.attic"}, id="excludes_accessory_mode"),
    ],
)
async def test_rules_from_legacy_config_named_entities_not_there_yet(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    exclude_accessory_mode: bool,
    shared: set[str],
) -> None:
    """Test named entities that are not there yet are shared later as the filter did.

    Only the TV is in the registry already; the camera and lock are known by domain.
    """
    entity_registry.async_get_or_create(
        "media_player",
        "test",
        "tv",
        suggested_object_id="tv",
        original_device_class=MediaPlayerDeviceClass.TV,
    )
    config = {
        "filter": {
            "include_entities": [
                "camera.garden",
                "light.attic",
                "lock.back_door",
                "media_player.tv",
            ]
        },
        "exclude_accessory_mode": exclude_accessory_mode,
    }

    rules, _ = async_rules_from_legacy_config(hass, config)
    hass.states.async_set("camera.garden", "idle")
    hass.states.async_set("light.attic", "on")
    hass.states.async_set("lock.back_door", "locked")
    hass.states.async_set(
        "media_player.tv",
        "on",
        {EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV},
    )

    assert async_matching_states(hass, rules) == shared
