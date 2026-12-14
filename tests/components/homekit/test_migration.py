"""Test existing HomeKit setups move to Apple Home without changing what they share.

The config entries here are as the integration left them before Apple Home:
bridges with an include and exclude filter, accessory mode entries, entity
options per entry and imports from YAML. What legacy HomeKit did is computed
from its filter semantics, so each case checks the bridges share exactly that.
"""

from collections.abc import Iterable
from copy import deepcopy
from datetime import timedelta
import os
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from freezegun.api import FrozenDateTimeFactory
from pyhap.accessory_driver import AccessoryDriver
from pyhap.const import STANDALONE_AID
from pyhap.encoder import AccessoryEncoder
from pyhap.state import State
from pyhap.util import uuid_to_hap_type
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.homekit import CONFIG_SCHEMA
from homeassistant.components.homekit.accessories import HomeAccessory
from homeassistant.components.homekit.const import (
    BRIDGE_NAME,
    CONF_ADVERTISE_IP,
    CONF_ENTITY_CONFIG,
    CONF_ENTRY_INDEX,
    CONF_EXCLUDE_ACCESSORY_MODE,
    CONF_FILTER,
    CONF_HOMEKIT_MODE,
    CONF_RULES,
    CONF_UNIQUE_LINKED_SENSORS,
    CONFIG_OPTIONS,
    DATA_MANAGER,
    DEFAULT_PORT,
    DOMAIN,
    HOMEKIT_MODE_ACCESSORY,
    HOMEKIT_MODE_BRIDGE,
    MANAGEMENT_MANUAL,
)
from homeassistant.components.homekit.manager import SuggestionReason
from homeassistant.components.homekit.rules import Rules
from homeassistant.components.homekit.store import STORAGE_KEY, AppleHomeStore
from homeassistant.components.homekit.type_triggers import DeviceTriggerAccessory
from homeassistant.components.homekit.util import (
    get_persist_fullpath_for_entry_id,
    validate_entity_config,
)
from homeassistant.components.lawn_mower import LawnMowerEntityFeature
from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntityFeature,
)
from homeassistant.components.remote import RemoteEntityFeature
from homeassistant.components.vacuum import VacuumEntityFeature
from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_IMPORT,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_DEVICES,
    CONF_ENTITY_ID,
    CONF_IP_ADDRESS,
    CONF_NAME,
    CONF_PORT,
    EVENT_HOMEASSISTANT_STARTED,
    EntityCategory,
    EntityStateAttribute,
    UnitOfTemperature,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITIES,
    CONF_EXCLUDE_ENTITY_GLOBS,
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITIES,
    CONF_INCLUDE_ENTITY_GLOBS,
    FILTER_SCHEMA,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .util import (
    async_reconcile,
    async_setup_homekit,
    bridged_entities,
    mock_device_triggers,
    store_aids,
    stored_apple_home,
)

pytestmark = pytest.mark.usefixtures("mock_homekit_runtime")

REAL_PERSIST = AccessoryDriver.persist

TV = {
    EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
    EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.TURN_ON,
}
SPEAKER = {
    EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
}
TEMPERATURE = {
    EntityStateAttribute.DEVICE_CLASS: "temperature",
    EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
}

DEFAULT_LISTEN = ["0.0.0.0", "::"]

# The domains legacy HomeKit's config flow offered by default
LEGACY_DEFAULT_DOMAINS = [
    "alarm_control_panel",
    "climate",
    "camera",
    "cover",
    "humidifier",
    "fan",
    "light",
    "lock",
    "media_player",
    "remote",
    "switch",
    "vacuum",
    "lawn_mower",
    "water_heater",
]


def _set_home(hass: HomeAssistant, entity_registry: er.EntityRegistry) -> None:
    """Set up a home with an entity of each kind a filter can tell apart."""
    for entity_id, state, attributes in (
        ("light.kitchen", "on", {}),
        ("light.porch", "on", {}),
        ("light.desk_test", "off", {}),
        ("switch.fountain", "off", {}),
        ("switch.porch_outlet", "on", {}),
        ("sensor.temperature", "21", TEMPERATURE),
        ("sensor.porch_temperature", "12", TEMPERATURE),
        ("sensor.unsupported", "1", {}),
        (
            "binary_sensor.front_door",
            "off",
            {EntityStateAttribute.DEVICE_CLASS: "door"},
        ),
        ("media_player.tv", "on", TV),
        ("media_player.speaker", "playing", SPEAKER),
        ("media_player.no_features", "on", {}),
        ("camera.porch", "idle", {}),
        ("lock.front_door", "locked", {}),
        (
            "remote.living_room",
            "on",
            {EntityStateAttribute.SUPPORTED_FEATURES: RemoteEntityFeature.ACTIVITY},
        ),
        ("remote.plain", "on", {}),
        ("input_boolean.guest_mode", "off", {}),
        ("scene.movie", "scening", {}),
        ("script.goodnight", "off", {}),
        ("automation.morning", "on", {}),
        ("button.restart", "unknown", {}),
        ("alarm_control_panel.home", "disarmed", {}),
        ("device_tracker.phone", "home", {}),
        ("person.anna", "home", {}),
        ("climate.living_room", "heat", {}),
        (
            "cover.garage",
            "closed",
            {
                EntityStateAttribute.DEVICE_CLASS: "garage",
                EntityStateAttribute.SUPPORTED_FEATURES: 3,
            },
        ),
        (
            "vacuum.robot",
            "docked",
            {EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.START},
        ),
        (
            "lawn_mower.lawn",
            "docked",
            {
                EntityStateAttribute.SUPPORTED_FEATURES: LawnMowerEntityFeature.DOCK
                | LawnMowerEntityFeature.START_MOWING
            },
        ),
        ("zone.home", "0", {}),
        ("sun.sun", "above_horizon", {}),
        ("weather.home", "sunny", {}),
    ):
        hass.states.async_set(entity_id, state, attributes)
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


def _legacy_bridge(
    title: str,
    port: int,
    entity_filter: dict[str, list[str]] | None = None,
    *,
    exclude_accessory_mode: bool = False,
    entity_config: dict[str, Any] | None = None,
    source: str = SOURCE_USER,
    options_devices: list[str] | None = None,
    **kwargs: Any,
) -> MockConfigEntry:
    """Return a bridge entry as legacy HomeKit left it once it had been set up."""
    data: dict[str, Any] = {CONF_NAME: title, CONF_PORT: port}
    if exclude_accessory_mode:
        data[CONF_EXCLUDE_ACCESSORY_MODE] = True
    return MockConfigEntry(
        domain=DOMAIN,
        source=source,
        title=title,
        data=data,
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_BRIDGE,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: [],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
                **(entity_filter or {}),
            },
            CONF_ENTITY_CONFIG: entity_config or {},
            **({CONF_DEVICES: options_devices} if options_devices else {}),
        },
        **kwargs,
    )


def _legacy_accessory(
    entity_id: str,
    port: int,
    entity_config: dict[str, Any] | None = None,
    **kwargs: Any,
) -> MockConfigEntry:
    """Return an accessory mode entry as legacy HomeKit left it once it had been set up."""
    title = entity_id.split(".")[1]
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"{title}:{port}",
        data={CONF_NAME: title, CONF_PORT: port},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: [entity_id],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
            CONF_ENTITY_CONFIG: entity_config or {},
        },
        **kwargs,
    )


# Of the entities these tests set up, what legacy HomeKit had no accessory for, and
# what it paired only on its own; fixed, so a change to either is caught
LEGACY_UNSUPPORTED = frozenset(
    {
        "media_player.no_features",
        "sensor.unsupported",
        "sun.sun",
        "weather.home",
        "zone.home",
    }
)
LEGACY_ACCESSORY_MODE = frozenset(
    {
        "camera.garden",
        "camera.porch",
        "lock.back_door",
        "lock.front_door",
        "media_player.bedroom_tv",
        "media_player.tv",
        "remote.living_room",
    }
)


def _legacy_shares(
    hass: HomeAssistant,
    entity_filter: dict[str, list[str]],
    exclude_accessory_mode: bool = False,
    entity_ids: Iterable[str] | None = None,
) -> set[str]:
    """Return what a legacy HomeKit bridge with the filter shared, as its start did.

    Mirrors HomeKit.async_configure_accessories and add_bridge_accessory of
    legacy HomeKit: the filter, hidden and configuration entities only when named,
    accessory mode entities unless excluded, and only entities with an
    accessory.
    """
    compiled = FILTER_SCHEMA(entity_filter)
    ent_reg = er.async_get(hass)
    shared: set[str] = set()
    for state in hass.states.async_all():
        entity_id = state.entity_id
        if entity_ids is not None and entity_id not in entity_ids:
            continue
        if not compiled(entity_id):
            continue
        if (
            (entry := ent_reg.async_get(entity_id))
            and (entry.entity_category is not None or entry.hidden_by is not None)
            and not compiled.explicitly_included(entity_id)
        ):
            continue
        if exclude_accessory_mode and entity_id in LEGACY_ACCESSORY_MODE:
            continue
        if entity_id in LEGACY_UNSUPPORTED:
            continue
        shared.add(entity_id)
    return shared


def _shared(hass: HomeAssistant, entry: MockConfigEntry) -> set[str]:
    """Return what a running bridge or accessory shares."""
    homekit = entry.runtime_data.homekit
    if homekit.bridge is None:
        return {homekit.driver.accessory.entity_id}
    return bridged_entities(hass, entry.entry_id)


def _aids(hass: HomeAssistant, entry_id: str) -> dict[str, int]:
    """Return the accessory ID each entity has on a running bridge."""
    entry = hass.config_entries.async_get_entry(entry_id)
    assert entry is not None
    bridge = entry.runtime_data.homekit.bridge
    assert bridge is not None
    return {
        acc.entity_id: aid
        for aid, acc in bridge.accessories.items()
        if isinstance(acc, HomeAccessory) and acc.entity_id
    }


FILTERS = [
    pytest.param({}, id="empty_shares_everything"),
    pytest.param({CONF_INCLUDE_DOMAINS: ["light"]}, id="include_domain"),
    pytest.param(
        {CONF_INCLUDE_DOMAINS: ["light", "switch", "media_player", "sensor"]},
        id="include_domains",
    ),
    pytest.param(
        {CONF_INCLUDE_DOMAINS: ["camera", "lock", "media_player", "remote"]},
        id="include_accessory_mode_domains",
    ),
    pytest.param(
        {CONF_INCLUDE_DOMAINS: LEGACY_DEFAULT_DOMAINS}, id="legacy_default_domains"
    ),
    pytest.param(
        {CONF_INCLUDE_DOMAINS: ["input_boolean", "scene", "script", "automation"]},
        id="include_domains_off_by_default",
    ),
    pytest.param(
        {CONF_INCLUDE_DOMAINS: ["sun", "weather", "zone"]},
        id="include_unsupported_domains",
    ),
    pytest.param({CONF_EXCLUDE_DOMAINS: ["light"]}, id="exclude_domain"),
    pytest.param(
        {CONF_EXCLUDE_DOMAINS: ["light", "switch", "sensor", "media_player"]},
        id="exclude_domains",
    ),
    pytest.param(
        {CONF_INCLUDE_DOMAINS: ["light", "switch"], CONF_EXCLUDE_DOMAINS: ["switch"]},
        id="include_and_exclude_domains",
    ),
    pytest.param(
        {CONF_INCLUDE_ENTITIES: ["light.kitchen", "media_player.tv", "camera.porch"]},
        id="include_entities",
    ),
    pytest.param(
        {CONF_INCLUDE_ENTITIES: ["light.hidden", "switch.config"]},
        id="include_hidden_and_config_entities",
    ),
    pytest.param(
        {CONF_INCLUDE_ENTITIES: ["sensor.unsupported", "media_player.no_features"]},
        id="include_entities_without_accessory",
    ),
    pytest.param(
        {CONF_INCLUDE_ENTITIES: ["light.missing"]}, id="include_missing_entity"
    ),
    pytest.param(
        {CONF_EXCLUDE_ENTITIES: ["light.kitchen", "media_player.tv"]},
        id="exclude_entities",
    ),
    pytest.param(
        {
            CONF_INCLUDE_ENTITIES: ["light.kitchen", "light.porch"],
            CONF_EXCLUDE_ENTITIES: ["light.porch", "switch.fountain"],
        },
        id="include_and_exclude_entities",
    ),
    pytest.param(
        {CONF_INCLUDE_DOMAINS: ["light"], CONF_EXCLUDE_ENTITIES: ["light.porch"]},
        id="include_domain_exclude_entity",
    ),
    pytest.param(
        {
            CONF_INCLUDE_DOMAINS: ["light"],
            CONF_INCLUDE_ENTITIES: ["switch.fountain", "light.porch"],
            CONF_EXCLUDE_ENTITIES: ["light.porch"],
        },
        id="include_domain_and_entities_named_on_both_lists",
    ),
    pytest.param(
        {CONF_EXCLUDE_DOMAINS: ["light"], CONF_INCLUDE_ENTITIES: ["light.kitchen"]},
        id="exclude_domain_include_entity",
    ),
    pytest.param(
        {
            CONF_EXCLUDE_DOMAINS: ["light"],
            CONF_INCLUDE_ENTITIES: ["light.kitchen"],
            CONF_EXCLUDE_ENTITIES: ["switch.fountain"],
        },
        id="exclude_domain_and_entity_include_entity",
    ),
    pytest.param(
        {CONF_INCLUDE_ENTITY_GLOBS: ["light.*_test", "sensor.porch_*"]},
        id="include_globs",
    ),
    pytest.param(
        {CONF_INCLUDE_ENTITY_GLOBS: ["light.hid*"]}, id="include_glob_of_hidden"
    ),
    pytest.param(
        {CONF_EXCLUDE_ENTITY_GLOBS: ["*_test", "sensor.*"]}, id="exclude_globs"
    ),
    pytest.param(
        {CONF_INCLUDE_DOMAINS: ["light"], CONF_EXCLUDE_ENTITY_GLOBS: ["*_test"]},
        id="include_domain_exclude_glob",
    ),
    pytest.param(
        {
            CONF_INCLUDE_ENTITY_GLOBS: ["light.*"],
            CONF_EXCLUDE_ENTITY_GLOBS: ["*_test"],
        },
        id="include_and_exclude_glob_overlap",
    ),
    pytest.param(
        {CONF_INCLUDE_ENTITY_GLOBS: ["switch.*"], CONF_EXCLUDE_DOMAINS: ["switch"]},
        id="include_glob_exclude_its_domain",
    ),
    pytest.param(
        {
            CONF_EXCLUDE_ENTITY_GLOBS: ["light.*"],
            CONF_INCLUDE_ENTITIES: ["light.porch"],
        },
        id="exclude_glob_include_entity",
    ),
    pytest.param(
        {
            CONF_INCLUDE_DOMAINS: ["switch"],
            CONF_INCLUDE_ENTITY_GLOBS: ["light.*_test"],
            CONF_INCLUDE_ENTITIES: ["media_player.tv"],
            CONF_EXCLUDE_DOMAINS: ["light"],
            CONF_EXCLUDE_ENTITIES: ["switch.porch_outlet"],
            CONF_EXCLUDE_ENTITY_GLOBS: ["sensor.*"],
        },
        id="everything_mixed",
    ),
]


@pytest.mark.parametrize("entity_filter", FILTERS)
@pytest.mark.parametrize(
    "exclude_accessory_mode",
    [
        pytest.param(False, id="bridges_accessory_mode"),
        pytest.param(True, id="excludes_accessory_mode"),
    ],
)
async def test_bridge_shares_what_legacy_homekit_shared(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    entity_filter: dict[str, list[str]],
    exclude_accessory_mode: bool,
) -> None:
    """Test a bridge from legacy HomeKit shares exactly what its filter shared, nothing more."""
    _set_home(hass, entity_registry)
    bridge = _legacy_bridge(
        "Bridge", 21063, entity_filter, exclude_accessory_mode=exclude_accessory_mode
    )
    bridge.add_to_hass(hass)
    expected = _legacy_shares(hass, entity_filter, exclude_accessory_mode)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == expected
    assert set(hass.data[DATA_MANAGER].data.bridges[bridge.entry_id]) == expected
    assert CONF_RULES in bridge.options


# Tested on its own, as it is where the rules differ from legacy HomeKit on purpose
NEW_ENTITY_FILTERS = [
    param for param in FILTERS if param.id != "include_and_exclude_glob_overlap"
]


def _add_new_entities(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> set[str]:
    """Add entities after the migration, returning the TVs, cameras and locks."""
    for entity_id, state, attributes in (
        ("light.garage", "on", {}),
        ("light.attic_test", "on", {}),
        ("switch.new_plug", "off", {}),
        ("sensor.porch_outdoor", "9", TEMPERATURE),
        ("sensor.bedroom", "20", TEMPERATURE),
        ("binary_sensor.window", "off", {EntityStateAttribute.DEVICE_CLASS: "window"}),
        ("input_boolean.vacation", "off", {}),
        ("script.wakeup", "off", {}),
        ("alarm_control_panel.garage", "disarmed", {}),
        ("media_player.kitchen_speaker", "idle", SPEAKER),
        ("button.reboot", "unknown", {}),
        ("media_player.bedroom_tv", "on", TV),
        ("lock.back_door", "locked", {}),
        ("camera.garden", "idle", {}),
    ):
        hass.states.async_set(entity_id, state, attributes)
    hidden = entity_registry.async_get_or_create(
        "light",
        "test",
        "hidden_new",
        suggested_object_id="hidden_new",
        hidden_by=er.RegistryEntryHider.USER,
    )
    hass.states.async_set(hidden.entity_id, "on")
    return {"media_player.bedroom_tv", "lock.back_door", "camera.garden"}


@pytest.mark.parametrize("entity_filter", NEW_ENTITY_FILTERS)
@pytest.mark.parametrize(
    "exclude_accessory_mode",
    [
        pytest.param(False, id="bridges_accessory_mode"),
        pytest.param(True, id="excludes_accessory_mode"),
    ],
)
async def test_new_entities_follow_the_legacy_filter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    entity_filter: dict[str, list[str]],
    exclude_accessory_mode: bool,
) -> None:
    """Test entities added after the migration join the bridge as legacy HomeKit's filter took them.

    Legacy HomeKit took them at its next start. New TVs, cameras and locks are suggested
    to pair on their own instead, also for bridges that took them before, unless the
    filter names them.
    """
    _set_home(hass, entity_registry)
    bridge = _legacy_bridge(
        "Bridge", 21063, entity_filter, exclude_accessory_mode=exclude_accessory_mode
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    accessory_mode = _add_new_entities(hass, entity_registry)
    await async_reconcile(hass, freezer)

    expected = _legacy_shares(hass, entity_filter, exclude_accessory_mode)
    assert bridged_entities(hass, bridge.entry_id) == expected - accessory_mode
    # No filter here names them, so they are suggested to pair on their own
    assert set(hass.data[DATA_MANAGER].data.new_accessories) == accessory_mode


@pytest.mark.parametrize(
    ("exclude_accessory_mode", "bridged", "suggested"),
    [
        pytest.param(
            False,
            {
                "light.garage",
                "media_player.bedroom_tv",
                "lock.back_door",
                "camera.garden",
            },
            set(),
            id="bridges_accessory_mode",
        ),
        pytest.param(
            True,
            {"light.garage"},
            {"media_player.bedroom_tv", "lock.back_door", "camera.garden"},
            id="excludes_accessory_mode",
        ),
    ],
)
async def test_named_new_entities_follow_the_legacy_filter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    exclude_accessory_mode: bool,
    bridged: set[str],
    suggested: set[str],
) -> None:
    """Test TVs, cameras and locks the filter names, added after the migration, go where legacy HomeKit put them.

    Legacy HomeKit bridged them unless it paired those on their own; then they are
    suggested to pair on their own. The TV's integration has not loaded yet, so only its
    registry entry tells it is a TV; cameras and locks are known by their domain.
    """
    _set_home(hass, entity_registry)
    entity_registry.async_get_or_create(
        "media_player",
        "test",
        "bedroom_tv",
        suggested_object_id="bedroom_tv",
        original_device_class=MediaPlayerDeviceClass.TV,
    )
    names = [
        "light.garage",
        "media_player.bedroom_tv",
        "lock.back_door",
        "camera.garden",
    ]
    bridge = _legacy_bridge(
        "Bridge",
        21063,
        {CONF_INCLUDE_ENTITIES: names},
        exclude_accessory_mode=exclude_accessory_mode,
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    _add_new_entities(hass, entity_registry)
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == bridged
    assert {
        suggestion[CONF_ENTITY_ID]
        for suggestion in hass.data[DATA_MANAGER].async_suggestions()
        if suggestion["reason"] == SuggestionReason.NOT_SHARED
    }.intersection(names) == suggested


async def test_never_share_pattern_wins_for_new_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new entity both an included and an excluded pattern match is not shared.

    Legacy HomeKit shared it, as an included pattern won there; Apple Home lets a never
    share pattern win, as on the Exceptions page. Ones shared before stay.
    """
    _set_home(hass, entity_registry)
    hass.states.async_set("light.kitchen_test", "on")
    bridge = _legacy_bridge(
        "Bridge",
        21063,
        {
            CONF_INCLUDE_ENTITY_GLOBS: ["light.*"],
            CONF_EXCLUDE_ENTITY_GLOBS: ["*_test"],
        },
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    assert "light.kitchen_test" in bridged_entities(hass, bridge.entry_id)

    hass.states.async_set("light.attic_test", "on")
    hass.states.async_set("light.attic", "on")
    await async_reconcile(hass, freezer)

    shared = bridged_entities(hass, bridge.entry_id)
    assert "light.attic" in shared
    assert "light.attic_test" not in shared
    assert "light.kitchen_test" in shared


async def test_overlapping_bridges_keep_what_each_shared(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test bridges whose filters overlap keep sharing the same entity each.

    The oldest bridge becomes the main one, whatever order the entries load in.
    """
    _set_home(hass, entity_registry)
    now = dt_util.utcnow()
    filters = {
        "Newest": {CONF_EXCLUDE_DOMAINS: ["light"]},
        "Oldest": {CONF_INCLUDE_DOMAINS: ["light", "switch"]},
        "Middle": {
            CONF_INCLUDE_ENTITIES: [
                "light.kitchen",
                "switch.fountain",
                "media_player.tv",
            ]
        },
    }
    ages = {"Newest": 1, "Oldest": 30, "Middle": 10}
    bridges = {
        title: _legacy_bridge(
            title,
            21063 + index,
            entity_filter,
            created_at=now - timedelta(days=ages[title]),
        )
        for index, (title, entity_filter) in enumerate(filters.items())
    }
    for bridge in bridges.values():
        bridge.add_to_hass(hass)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    manager = hass.data[DATA_MANAGER]
    for title, bridge in bridges.items():
        assert bridged_entities(hass, bridge.entry_id) == _legacy_shares(
            hass, filters[title]
        )
    assert manager.data.main_bridge == bridges["Oldest"].entry_id
    assert manager.data.management == MANAGEMENT_MANUAL
    assert set(manager.bridges_sharing("light.kitchen")) == {
        bridges["Oldest"].entry_id,
        bridges["Middle"].entry_id,
    }
    assert set(manager.bridges_sharing("switch.fountain")) == {
        bridge.entry_id for bridge in bridges.values()
    }


async def test_new_entity_joins_one_bridge(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new light joins one of the bridges that include lights.

    Legacy HomeKit put it on each; Apple Home shares an entity once.
    """
    _set_home(hass, entity_registry)
    first = _legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    second = _legacy_bridge(
        "Second", 21064, {CONF_INCLUDE_DOMAINS: ["light", "switch"]}
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    hass.states.async_set("light.garage", "on")
    await async_reconcile(hass, freezer)

    assert [
        "light.garage" in bridged_entities(hass, entry.entry_id)
        for entry in (first, second)
    ].count(True) == 1


@pytest.mark.parametrize(
    "entity_id",
    [
        "media_player.tv",
        "camera.porch",
        "lock.front_door",
        "remote.living_room",
    ],
)
@pytest.mark.parametrize(
    ("exclude_accessory_mode", "also_bridged"),
    [
        pytest.param(True, False, id="bridge_from_the_config_flow"),
        pytest.param(False, True, id="bridge_that_took_it_too"),
    ],
)
async def test_accessory_entries_stay_as_they_were(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    exclude_accessory_mode: bool,
    also_bridged: bool,
) -> None:
    """Test an entity paired on its own keeps its entry, and its bridge copy only if legacy HomeKit had one."""
    _set_home(hass, entity_registry)
    bridge = _legacy_bridge(
        "Bridge", 21063, exclude_accessory_mode=exclude_accessory_mode
    )
    bridge.add_to_hass(hass)
    accessory = _legacy_accessory(entity_id, 21080)
    accessory.add_to_hass(hass)
    data, options = dict(accessory.data), deepcopy(dict(accessory.options))
    title = accessory.title

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    assert accessory.title == title
    assert accessory.data[CONF_NAME] == data[CONF_NAME]
    assert accessory.data[CONF_PORT] == data[CONF_PORT]
    assert accessory.options[CONF_FILTER] == options[CONF_FILTER]
    assert accessory.options[CONF_HOMEKIT_MODE] == HOMEKIT_MODE_ACCESSORY
    assert CONF_RULES not in accessory.options
    driver = accessory.runtime_data.homekit.driver
    assert driver is not None
    assert driver.accessory.entity_id == entity_id
    assert driver.accessory.aid == STANDALONE_AID
    manager = hass.data[DATA_MANAGER]
    assert accessory.entry_id not in manager.data.bridges
    assert (entity_id in bridged_entities(hass, bridge.entry_id)) is also_bridged
    assert manager.data.main_bridge == bridge.entry_id
    assert _homekit_issues(issue_registry) == []


async def test_accessory_entry_keeps_its_instance_ids(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity paired on its own runs with the IDs Apple Home knows its controls by."""
    _set_home(hass, entity_registry)
    accessory = _legacy_accessory("lock.front_door", 21080)
    accessory.add_to_hass(hass)
    iids = {
        "3E__14_": 22,
        "3E__20_": 23,
        "3E__21_": 24,
        "3E__23_": 25,
        "3E__30_": 26,
        "3E__52_": 27,
        "A2___": 28,
        "A2__37_": 29,
        "45___": 30,
        "45__1D_": 31,
        "45__1E_": 32,
    }
    key = f"{DOMAIN}.{accessory.entry_id}.iids"
    hass_storage[key] = {
        "version": 2,
        "key": key,
        "data": {"allocations": {str(STANDALONE_AID): iids}},
    }

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    assert _running_iids(accessory, STANDALONE_AID) == iids


async def test_only_accessory_entries(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a setup with only accessories gets no bridge and shares nothing more."""
    _set_home(hass, entity_registry)
    accessory = _legacy_accessory("media_player.tv", 21080)
    accessory.add_to_hass(hass)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    manager = hass.data[DATA_MANAGER]
    assert manager.data.bridges == {}
    assert manager.data.main_bridge is None
    assert hass.config_entries.async_entries(DOMAIN) == [accessory]
    assert accessory.runtime_data.homekit.driver.accessory.entity_id == (
        "media_player.tv"
    )


@pytest.mark.parametrize(
    "entity_filter",
    [
        pytest.param({}, id="everything"),
        pytest.param(
            {CONF_INCLUDE_ENTITIES: ["media_player.tv", "camera.porch"]},
            id="named",
        ),
        pytest.param(
            {CONF_INCLUDE_DOMAINS: ["media_player", "camera", "lock", "remote"]},
            id="by_domain",
        ),
    ],
)
async def test_bridged_tvs_cameras_and_locks_stay_without_repairs(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    entity_filter: dict[str, list[str]],
) -> None:
    """Test TVs, cameras and locks a bridge shared stay on it, and are not asked about.

    Ones it did not share are not new either, so nothing asks about them.
    """
    _set_home(hass, entity_registry)
    bridge = _legacy_bridge("Bridge", 21063, entity_filter)
    bridge.add_to_hass(hass)
    expected = _legacy_shares(hass, entity_filter)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    # They stay after a restart of the bridge too
    await hass.config_entries.async_reload(bridge.entry_id)
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == expected
    assert _homekit_issues(issue_registry) == []
    assert hass.data[DATA_MANAGER].data.new_accessories == []


def _legacy_yaml_entries(bridges: list[dict[str, Any]]) -> list[MockConfigEntry]:
    """Return the entries of YAML bridges as legacy HomeKit left them after a start.

    Legacy HomeKit wrote the YAML into its entry at every start, the options apart.
    """
    entries = []
    config = CONFIG_SCHEMA({DOMAIN: deepcopy(bridges)})[DOMAIN]
    for index, conf in enumerate(config):
        data = {**conf, CONF_ENTRY_INDEX: index}
        options = {key: data.pop(key) for key in CONFIG_OPTIONS if key in data}
        entries.append(
            MockConfigEntry(
                domain=DOMAIN,
                source=SOURCE_IMPORT,
                title=f"{conf[CONF_NAME]}:{conf[CONF_PORT]}",
                data=data,
                options=options,
            )
        )
    return entries


def _homekit_issues(issue_registry: ir.IssueRegistry) -> list[str]:
    """Return the repairs of HomeKit."""
    return sorted(
        issue_id
        for (domain, issue_id), issue in issue_registry.issues.items()
        if DOMAIN in (domain, issue.issue_domain)
    )


async def _async_setup_yaml(
    hass: HomeAssistant, config: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """Set up HomeKit with YAML, as Home Assistant starts it."""
    assert await async_setup_component(hass, DOMAIN, deepcopy(config))
    await hass.async_block_till_done()
    await async_reconcile(hass, freezer)


YAML_TV_SPEAKER_CAMERA: list[dict[str, Any]] = [
    {
        CONF_NAME: "Living room",
        CONF_PORT: 21070,
        CONF_IP_ADDRESS: "192.168.1.5",
        CONF_ADVERTISE_IP: "10.0.0.9",
        CONF_FILTER: {
            CONF_INCLUDE_DOMAINS: ["light", "media_player"],
            CONF_INCLUDE_ENTITY_GLOBS: ["sensor.porch_*"],
            CONF_EXCLUDE_ENTITY_GLOBS: ["*_test"],
            CONF_EXCLUDE_ENTITIES: ["light.porch"],
        },
        CONF_ENTITY_CONFIG: {
            "light.kitchen": {CONF_NAME: "Kitchen lamp"},
            "media_player.speaker": {"feature_list": [{"feature": "play_pause"}]},
            "switch.not_there_yet": {"type": "outlet"},
        },
    },
    {
        CONF_NAME: "Television",
        CONF_PORT: 21071,
        CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
        CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["media_player.tv"]},
        CONF_ENTITY_CONFIG: {"media_player.tv": {CONF_NAME: "Television"}},
    },
    {
        CONF_NAME: "Porch camera",
        CONF_PORT: 21072,
        CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
        CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["camera.porch"]},
        CONF_ENTITY_CONFIG: {
            "camera.porch": {"video_codec": "copy", "support_audio": True}
        },
    },
    {CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["switch"]}},
]


@pytest.mark.parametrize(
    ("yaml", "conflicts"),
    [
        pytest.param(
            [{CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["light"]}}],
            [],
            id="default_name_and_port",
        ),
        pytest.param([{}], [], id="everything"),
        # The living room bridge shares the TV with the defaults, its
        # accessory with a name
        pytest.param(
            YAML_TV_SPEAKER_CAMERA, ["media_player.tv"], id="bridges_and_accessories"
        ),
    ],
)
async def test_legacy_yaml_entries_stay_as_they_are(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    yaml: list[dict[str, Any]],
    conflicts: list[str],
) -> None:
    """Test YAML bridges imported in legacy HomeKit keep their entries, network and options.

    Nothing is imported again, the YAML is asked to be removed, and the
    bridges share what their filter shared with the options YAML gave.
    """
    _set_home(hass, entity_registry)
    entries = _legacy_yaml_entries(yaml)
    for entry in entries:
        entry.add_to_hass(hass)
    before = {entry.entry_id: (entry.title, dict(entry.data)) for entry in entries}
    entity_config = {
        entity_id: options
        for entry in entries
        for entity_id, options in entry.options[CONF_ENTITY_CONFIG].items()
    }

    await _async_setup_yaml(hass, {DOMAIN: yaml}, freezer)

    assert hass.config_entries.async_entries(DOMAIN) == entries
    manager = hass.data[DATA_MANAGER]
    assert manager.data.entity_config == entity_config
    for entry in entries:
        title, data = before[entry.entry_id]
        assert entry.title == title
        assert entry.data == {**data, CONF_UNIQUE_LINKED_SENSORS: False}
        assert CONF_ENTITY_CONFIG not in entry.options
        # The driver listens and announces where it did before
        driver = entry.runtime_data.homekit.driver
        assert driver.listen_address() == data.get(CONF_IP_ADDRESS, DEFAULT_LISTEN)
        assert driver.state.addresses == data.get(CONF_ADVERTISE_IP, ["10.0.0.2"])
        assert _shared(hass, entry) == _legacy_shares(hass, entry.options[CONF_FILTER])
    assert manager.data.imported_yaml == {entry.title for entry in entries}
    assert _homekit_issues(issue_registry) == [
        f"deprecated_yaml_{DOMAIN}",
        *(f"option_conflict_{entity_id}" for entity_id in conflicts),
    ]


async def _async_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    config: dict[str, Any] | None = None,
) -> None:
    """Stop HomeKit with what it saved, and start it again as Home Assistant would."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)
    await _async_flush(hass, freezer)
    # Each entry starts with what is saved on disk, not what is in memory
    stored = {
        stored_entry["entry_id"]: stored_entry
        for stored_entry in hass_storage["core.config_entries"]["data"]["entries"]
        if stored_entry["domain"] == DOMAIN
    }
    entries = hass.config_entries.async_entries(DOMAIN)
    assert stored.keys() == {entry.entry_id for entry in entries}
    # What the restart below does not take from disk must be saved as it is
    for entry in entries:
        saved = stored[entry.entry_id]
        assert (
            saved["version"],
            saved["minor_version"],
            saved["unique_id"],
            saved["disabled_by"],
        ) == (entry.version, entry.minor_version, entry.unique_id, entry.disabled_by)
    for entry in entries:
        hass.config_entries.async_update_entry(
            entry,
            title=stored[entry.entry_id]["title"],
            data=stored[entry.entry_id]["data"],
            options=stored[entry.entry_id]["options"],
        )
    hass.data.pop(DATA_MANAGER).async_shutdown()
    hass.config.components.remove(DOMAIN)
    # Setting up again needs Home Assistant to forget it was set up
    hass.data.get("setup_tasks", {}).pop(DOMAIN, None)
    await _async_setup_yaml(hass, config or {}, freezer)


async def _async_flush(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the delayed saves run."""
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_yaml_changed_with_the_upgrade_is_ignored(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test YAML no longer changes a bridge it imported, and is asked to be removed."""
    _set_home(hass, entity_registry)
    old = {
        CONF_NAME: "Living room",
        CONF_PORT: 21070,
        CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["light"]},
        CONF_ENTITY_CONFIG: {"light.kitchen": {CONF_NAME: "Kitchen lamp"}},
    }
    [entry] = _legacy_yaml_entries([old])
    entry.add_to_hass(hass)

    new = {
        **old,
        CONF_IP_ADDRESS: "192.168.1.5",
        CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["switch"]},
        CONF_ENTITY_CONFIG: {"light.kitchen": {CONF_NAME: "Ceiling"}},
    }
    await _async_setup_yaml(hass, {DOMAIN: [new]}, freezer)

    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert bridged_entities(hass, entry.entry_id) == _legacy_shares(
        hass, old[CONF_FILTER]
    )
    assert CONF_IP_ADDRESS not in entry.data
    assert hass.data[DATA_MANAGER].data.entity_config == validate_entity_config(
        old[CONF_ENTITY_CONFIG]
    )
    assert _homekit_issues(issue_registry) == [f"deprecated_yaml_{DOMAIN}"]


async def test_yaml_renamed_with_the_upgrade_is_not_imported_twice(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a YAML bridge with a new name and port is reported, not added again.

    Starts of legacy HomeKit wrote the YAML into the entry without its place, so the
    entry can be this bridge renamed, or one removed from YAML.
    """
    _set_home(hass, entity_registry)
    old = {
        CONF_NAME: "Living room",
        CONF_PORT: 21070,
        CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["light"]},
    }
    [entry] = _legacy_yaml_entries([old])
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={k: v for k, v in entry.data.items() if k != CONF_ENTRY_INDEX}
    )

    await _async_setup_yaml(
        hass, {DOMAIN: [{**old, CONF_NAME: "Lounge", CONF_PORT: 21071}]}, freezer
    )

    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert _homekit_issues(issue_registry) == ["deprecated_yaml_import_issue_ambiguous"]


async def test_yaml_bridge_without_entry_is_imported_once(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a YAML bridge legacy HomeKit never imported is imported, sharing what its filter takes.

    Its options go to Apple Home, and a restart imports nothing more.
    """
    _set_home(hass, entity_registry)
    yaml = {
        DOMAIN: [
            {
                CONF_NAME: "Garden",
                CONF_PORT: 21070,
                CONF_FILTER: {
                    CONF_INCLUDE_ENTITY_GLOBS: ["light.*_test", "sensor.porch_*"],
                    CONF_INCLUDE_ENTITIES: ["media_player.tv"],
                },
                CONF_ENTITY_CONFIG: {"light.desk_test": {CONF_NAME: "Desk"}},
            }
        ]
    }

    await _async_setup_yaml(hass, yaml, freezer)

    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.title == "Garden:21070"
    assert entry.source == SOURCE_IMPORT
    assert bridged_entities(hass, entry.entry_id) == {
        "light.desk_test",
        "sensor.porch_temperature",
        "media_player.tv",
    }
    assert CONF_ENTITY_CONFIG not in entry.data | entry.options
    manager = hass.data[DATA_MANAGER]
    assert manager.data.entity_config == validate_entity_config(
        {"light.desk_test": {CONF_NAME: "Desk"}}
    )
    assert manager.data.imported_yaml == {"Garden:21070"}
    assert _homekit_issues(issue_registry) == [f"deprecated_yaml_{DOMAIN}"]

    await _async_restart(hass, hass_storage, freezer, yaml)

    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert bridged_entities(hass, entry.entry_id) == {
        "light.desk_test",
        "sensor.porch_temperature",
        "media_player.tv",
    }


async def test_yaml_removed_with_the_upgrade(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test bridges YAML imported keep running once the YAML is gone.

    The only repair asks about the TV, which its bridge and its accessory
    share with different options.
    """
    _set_home(hass, entity_registry)
    entries = _legacy_yaml_entries(YAML_TV_SPEAKER_CAMERA)
    for entry in entries:
        entry.add_to_hass(hass)

    await _async_setup_yaml(hass, {}, freezer)

    assert hass.config_entries.async_entries(DOMAIN) == entries
    assert {entry.state for entry in entries} == {ConfigEntryState.LOADED}
    assert bridged_entities(hass, entries[0].entry_id) == _legacy_shares(
        hass, entries[0].options[CONF_FILTER]
    )
    assert _homekit_issues(issue_registry) == ["option_conflict_media_player.tv"]


@pytest.mark.parametrize(
    "yaml",
    [
        pytest.param(
            {DOMAIN: [{CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["light"]}}]}, id="yaml"
        ),
        pytest.param({}, id="yaml_removed"),
    ],
)
async def test_disabled_yaml_entry_stays_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    yaml: dict[str, Any],
) -> None:
    """Test a YAML bridge the user disabled stays off, and YAML adds no second one.

    Once enabled, it shares what its filter took, as legacy HomeKit wrote the YAML into
    the entry at every start, also while disabled.
    """
    _set_home(hass, entity_registry)
    [entry] = _legacy_yaml_entries([{CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["light"]}}])
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title=entry.title,
        data=dict(entry.data),
        options=dict(entry.options),
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)

    await _async_setup_yaml(hass, yaml, freezer)

    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.disabled_by is ConfigEntryDisabler.USER
    assert entry.state is ConfigEntryState.NOT_LOADED
    manager = hass.data[DATA_MANAGER]
    # Switched off by the user, not by pausing Apple Home
    assert not manager.paused

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    await async_reconcile(hass, freezer)

    assert entry.data[CONF_NAME] == BRIDGE_NAME
    assert entry.data[CONF_PORT] == DEFAULT_PORT
    assert bridged_entities(hass, entry.entry_id) == _legacy_shares(
        hass, {CONF_INCLUDE_DOMAINS: ["light"]}
    )


def _never_set_up_dev_bridge(title: str, port: int) -> MockConfigEntry:
    """Return a bridge legacy HomeKit's config flow made, that never started since.

    Its filter is still in its data, where the config flow put it.
    """
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"{title}:{port}",
        data={
            CONF_NAME: title,
            CONF_PORT: port,
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_BRIDGE,
            CONF_EXCLUDE_ACCESSORY_MODE: True,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: ["switch"],
                CONF_INCLUDE_ENTITIES: [],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
        },
    )


async def test_entries_keep_their_identity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test every entry keeps its ID, title, name, port and settings.

    Only the entity options leave them, the bridges get rules, and the
    version records that sensors are linked as before.
    """
    _set_home(hass, entity_registry)
    entries = [
        _legacy_bridge(
            "Bridge",
            21063,
            {CONF_INCLUDE_DOMAINS: ["light"]},
            exclude_accessory_mode=True,
            entity_config={"light.kitchen": {CONF_NAME: "Kitchen lamp"}},
        ),
        _legacy_accessory(
            "camera.porch", 21064, {"camera.porch": {"video_codec": "copy"}}
        ),
        _never_set_up_dev_bridge("Garage", 21065),
        *_legacy_yaml_entries([{CONF_NAME: "Living room", CONF_PORT: 21070}]),
    ]
    before = {}
    for entry in entries:
        entry.add_to_hass(hass)
        before[entry.entry_id] = (
            entry.title,
            entry.source,
            entry.unique_id,
            {**entry.data, **entry.options},
        )

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    assert hass.config_entries.async_entries(DOMAIN) == entries
    for entry in entries:
        title, source, unique_id, config = before[entry.entry_id]
        assert (entry.title, entry.source, entry.unique_id) == (
            title,
            source,
            unique_id,
        )
        assert (entry.version, entry.minor_version) == (2, 1)
        assert entry.state is ConfigEntryState.LOADED
        assert entry.data[CONF_UNIQUE_LINKED_SENSORS] is False
        migrated = {
            key: value
            for key, value in {**entry.data, **entry.options}.items()
            if key not in (CONF_RULES, CONF_UNIQUE_LINKED_SENSORS)
        }
        assert migrated == {
            key: value for key, value in config.items() if key != CONF_ENTITY_CONFIG
        }
        homekit = entry.runtime_data.homekit
        assert homekit.driver.state.port == config[CONF_PORT]
    assert {entry.entry_id for entry in entries if CONF_RULES in entry.options} == set(
        hass.data[DATA_MANAGER].data.bridges
    )


async def test_accessories_keep_their_ids(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test each accessory keeps the ID it had, also one on two bridges.

    A new ID is a new device in the Apple Home app, which loses its room,
    name and automations.
    """
    trigger_entry = MockConfigEntry(domain="test")
    trigger_entry.add_to_hass(hass)
    doorbell = device_registry.async_get_or_create(
        config_entry_id=trigger_entry.entry_id,
        identifiers={("test", "doorbell")},
        name="Doorbell",
    )
    kitchen = entity_registry.async_get_or_create(
        "light", "test", "kitchen_uid", suggested_object_id="kitchen"
    )
    porch = entity_registry.async_get_or_create(
        "light", "test", "porch_uid", suggested_object_id="porch"
    )
    hass.states.async_set(kitchen.entity_id, "on")
    hass.states.async_set(porch.entity_id, "on")
    # Without a unique ID, an accessory ID is kept by entity ID
    hass.states.async_set("switch.fountain", "off")
    first = _legacy_bridge(
        "First",
        21063,
        {CONF_INCLUDE_DOMAINS: ["light", "switch"]},
        options_devices=[doorbell.id],
    )
    second = _legacy_bridge("Second", 21064, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    aids = {
        first.entry_id: {
            "test.light.kitchen_uid": 1001,
            "test.light.porch_uid": 2002,
            "switch.fountain": 3003,
            "test.light.removed_uid": 4004,
            doorbell.id: 5005,
        },
        second.entry_id: {"test.light.kitchen_uid": 7007},
    }
    for entry in (first, second):
        entry.add_to_hass(hass)
        store_aids(hass_storage, entry, aids[entry.entry_id])
    hass.config.components.add("test")
    mock_device_triggers(hass, {doorbell.id: [{"event_type": "ring"}]})

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    await _async_flush(hass, freezer)

    assert _aids(hass, first.entry_id) == {
        "light.kitchen": 1001,
        "light.porch": 2002,
        "switch.fountain": 3003,
    }
    assert _aids(hass, second.entry_id) == {"light.kitchen": 7007}
    bridge = first.runtime_data.homekit.bridge
    assert {
        aid
        for aid, acc in bridge.accessories.items()
        if isinstance(acc, DeviceTriggerAccessory)
    } == {5005}
    # Nothing is dropped, so an entity that comes back gets its ID back
    for entry in (first, second):
        stored = hass_storage[f"{DOMAIN}.{entry.entry_id}.aids"]["data"]
        assert stored["allocations"] == aids[entry.entry_id]


async def test_restart_after_the_migration_changes_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the next start leaves the entries, Apple Home and the accessories alone."""
    _set_home(hass, entity_registry)
    yaml_entries = _legacy_yaml_entries(YAML_TV_SPEAKER_CAMERA)
    entries = [
        _legacy_bridge(
            "First",
            21066,
            {CONF_INCLUDE_DOMAINS: ["light", "switch", "media_player"]},
            entity_config={"switch.fountain": {"type": "valve"}},
        ),
        _legacy_bridge("Second", 21064, {CONF_INCLUDE_ENTITY_GLOBS: ["light.*"]}),
        _legacy_accessory("lock.front_door", 21065),
        *yaml_entries,
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    yaml = {DOMAIN: YAML_TV_SPEAKER_CAMERA}
    # IDs Apple Home knows the valve and its services and characteristics by
    first = entries[0].entry_id
    iids = {
        "3E__14_": 12,
        "3E__20_": 13,
        "3E__21_": 14,
        "3E__23_": 15,
        "3E__30_": 16,
        "3E__52_": 17,
        "D0___": 20,
        "D0__B0_": 21,
        "D0__D2_": 22,
        "D0__D5_": 23,
    }
    for kind, data, version in (
        ("aids", {"allocations": {"switch.fountain": 3003}}, 1),
        ("iids", {"allocations": {"3003": iids}}, 2),
    ):
        key = f"{DOMAIN}.{first}.{kind}"
        hass_storage[key] = {"version": version, "key": key, "data": data}

    def _saved() -> dict[str, Any]:
        return {
            "entries": [
                (entry.entry_id, entry.title, dict(entry.data), dict(entry.options))
                for entry in hass.config_entries.async_entries(DOMAIN)
            ],
            "storage": {
                key: deepcopy(value["data"])
                for key, value in hass_storage.items()
                if key.startswith(f"{DOMAIN}.")
            },
            "accessories": {
                entry.entry_id: _accessories(entry)
                for entry in hass.config_entries.async_entries(DOMAIN)
            },
        }

    await _async_setup_yaml(hass, yaml, freezer)
    await _async_flush(hass, freezer)
    migrated = _saved()
    storage = migrated["storage"]
    assert storage[f"{DOMAIN}.{first}.aids"]["allocations"]["switch.fountain"] == 3003
    assert storage[f"{DOMAIN}.{first}.iids"]["allocations"]["3003"] == iids
    # The valve runs with them, its services and characteristics alike
    assert _running_iids(entries[0], 3003) == iids

    await _async_restart(hass, hass_storage, freezer, yaml)
    await _async_flush(hass, freezer)
    assert _running_iids(entries[0], 3003) == iids

    assert _saved() == migrated
    for key in (STORAGE_KEY, *(f"{DOMAIN}.{e.entry_id}.iids" for e in entries)):
        assert key in migrated["storage"]


def _running_iids(entry: MockConfigEntry, aid: int) -> dict[str, int]:
    """Return the instance IDs a running accessory has, keyed as they are stored."""
    homekit = entry.runtime_data.homekit
    acc = (
        homekit.bridge.accessories[aid] if homekit.bridge else homekit.driver.accessory
    )
    iids: dict[str, int] = {}
    for service in acc.services:
        service_key = f"{uuid_to_hap_type(service.type_id)}_{service.unique_id or ''}"
        if (iid := acc.iid_manager.get_iid(service)) != 1:
            iids[f"{service_key}__"] = iid
        for char in service.characteristics:
            char_key = f"{uuid_to_hap_type(char.type_id)}_{char.unique_id or ''}"
            iids[f"{service_key}_{char_key}"] = acc.iid_manager.get_iid(char)
    return iids


def _write_paired_state(hass: HomeAssistant, entry_id: str) -> State:
    """Write the state file of an entry that one admin and one user paired with."""
    state = State(address="10.0.0.2", port=21063)
    state.add_paired_client(str(uuid4()).encode(), os.urandom(32), b"\x01")
    state.add_paired_client(str(uuid4()).encode(), os.urandom(32), b"\x00")
    state.config_version = 7
    path = get_persist_fullpath_for_entry_id(hass, entry_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf8") as file:
        AccessoryEncoder.persist(file, state)
    return state


def _pairing(state: State) -> tuple[Any, ...]:
    """Return what Apple Home knows the bridge or accessory by."""
    return (
        state.mac,
        state.private_key.private_bytes_raw(),
        state.paired_clients,
        state.client_properties,
    )


def _stored_pairing(hass: HomeAssistant, entry_id: str) -> tuple[Any, ...]:
    """Return the pairing the state file of an entry holds."""
    state = State(address="10.0.0.2")
    with open(
        get_persist_fullpath_for_entry_id(hass, entry_id), encoding="utf8"
    ) as file:
        AccessoryEncoder.load_into(file, state)
    return _pairing(state)


async def test_pairings_survive_the_migration_and_a_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    tmp_path: Path,
) -> None:
    """Test bridges and accessories keep who they are paired with and their identity.

    Otherwise the Home app would have to pair them again.
    """
    hass.config.config_dir = str(tmp_path)
    _set_home(hass, entity_registry)
    yaml_entries = _legacy_yaml_entries(YAML_TV_SPEAKER_CAMERA)
    entries = [
        _legacy_bridge("First", 21066, {CONF_INCLUDE_DOMAINS: ["light", "switch"]}),
        _legacy_accessory("lock.front_door", 21065),
        *yaml_entries,
    ]
    paired: dict[str, tuple[Any, ...]] = {}
    for entry in entries:
        entry.add_to_hass(hass)
        paired[entry.entry_id] = _pairing(_write_paired_state(hass, entry.entry_id))
    yaml = {DOMAIN: YAML_TV_SPEAKER_CAMERA}

    async def _assert_paired() -> None:
        """Check each one runs with its pairing, and saves it as it is."""
        for entry in entries:
            assert entry.state is ConfigEntryState.LOADED
            driver = entry.runtime_data.homekit.driver
            assert _pairing(driver.state) == paired[entry.entry_id]
            # The file is checked as it is first, as saving it would repair it
            assert _stored_pairing(hass, entry.entry_id) == paired[entry.entry_id]
            await hass.async_add_executor_job(driver.persist)
            assert _stored_pairing(hass, entry.entry_id) == paired[entry.entry_id]

    with (
        patch("pyhap.accessory_driver.AccessoryEncoder", AccessoryEncoder),
        patch.object(AccessoryDriver, "persist", REAL_PERSIST),
    ):
        await _async_setup_yaml(hass, yaml, freezer)
        await _async_flush(hass, freezer)
        await _assert_paired()

        await _async_restart(hass, hass_storage, freezer, yaml)
        await _async_flush(hass, freezer)
        await _assert_paired()


def _accessories(entry: MockConfigEntry) -> dict[int, tuple[str, str, Any]]:
    """Return the type, name and services of each accessory an entry runs."""
    driver = entry.runtime_data.homekit.driver
    accessories = (
        driver.accessory.accessories.values()
        if entry.runtime_data.homekit.bridge
        else [driver.accessory]
    )
    return {
        acc.aid: (
            type(acc).__name__,
            acc.display_name,
            sorted(
                (service.display_name, iid)
                for service in acc.services
                if (iid := acc.iid_manager.get_iid(service))
            ),
        )
        for acc in accessories
    }


async def test_sensors_are_linked_as_before(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge from legacy HomeKit links the last sensor of each kind, as it did.

    New bridges only link a kind the device has once.
    """
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "lamp")}
    )
    lamp = entity_registry.async_get_or_create(
        "light", "test", "lamp", suggested_object_id="lamp", device_id=device.id
    )
    hass.states.async_set(lamp.entity_id, "on")
    for unique_id in ("battery_1", "battery_2"):
        battery = entity_registry.async_get_or_create(
            "sensor",
            "test",
            unique_id,
            suggested_object_id=unique_id,
            device_id=device.id,
            original_device_class="battery",
        )
        hass.states.async_set(battery.entity_id, "50")
    bridge = _legacy_bridge("Bridge", 21063, {CONF_INCLUDE_ENTITIES: ["light.lamp"]})
    bridge.add_to_hass(hass)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    [lamp] = [
        acc
        for acc in bridge.runtime_data.homekit.bridge.accessories.values()
        if acc.entity_id == "light.lamp"
    ]
    assert lamp.config["linked_battery_sensor"] == "sensor.battery_2"


async def test_climate_keeps_its_accessory_type(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a climate entity a bridge had stays a thermostat.

    One shared for the first time could be a heater cooler instead.
    """
    hass.states.async_set(
        "climate.living_room",
        "heat",
        {
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.TARGET_TEMPERATURE,
            "fan_modes": ["low", "medium", "high"],
            "hvac_modes": ["off", "heat", "cool"],
        },
    )
    bridge = _legacy_bridge("Bridge", 21063, {CONF_INCLUDE_DOMAINS: ["climate"]})
    bridge.add_to_hass(hass)
    store_aids(hass_storage, bridge, {"climate.living_room": 42})

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    acc = bridge.runtime_data.homekit.bridge.accessories[42]
    assert type(acc).__name__ == "Thermostat"


def _accessory_of(entry: MockConfigEntry, entity_id: str) -> tuple[str, str]:
    """Return the type and name of an entity's accessory on a bridge or its own."""
    homekit = entry.runtime_data.homekit
    accessories = (
        homekit.bridge.accessories.values()
        if homekit.bridge
        else [homekit.driver.accessory]
    )
    [acc] = [acc for acc in accessories if acc.entity_id == entity_id]
    return type(acc).__name__, acc.display_name


@pytest.mark.parametrize(
    ("first_config", "second_config", "accessory_config", "expected"),
    [
        pytest.param(
            {},
            {"light.kitchen": {CONF_NAME: "Ceiling"}},
            {},
            [
                ("First", "light.kitchen", "Light", "kitchen"),
                ("Second", "light.kitchen", "Light", "Ceiling"),
                ("Accessory", "media_player.tv", "TelevisionMediaPlayer", "tv"),
            ],
            id="options_on_one_bridge",
        ),
        pytest.param(
            {"light.kitchen": {CONF_NAME: "Kitchen lamp"}},
            {"light.kitchen": {CONF_NAME: "Ceiling"}},
            {},
            [
                ("First", "light.kitchen", "Light", "Kitchen lamp"),
                ("Second", "light.kitchen", "Light", "Ceiling"),
                ("Accessory", "media_player.tv", "TelevisionMediaPlayer", "tv"),
            ],
            id="different_names",
        ),
        pytest.param(
            {"switch.fountain": {CONF_NAME: "Fountain"}},
            {"switch.fountain": {"type": "valve"}},
            {},
            [
                ("First", "switch.fountain", "Switch", "Fountain"),
                ("Second", "switch.fountain", "ValveSwitch", "fountain"),
                ("Accessory", "media_player.tv", "TelevisionMediaPlayer", "tv"),
            ],
            id="name_on_one_type_on_other",
        ),
        pytest.param(
            {},
            {},
            {"media_player.tv": {CONF_NAME: "Television"}},
            [
                ("First", "media_player.tv", "TelevisionMediaPlayer", "tv"),
                ("Second", "media_player.tv", "TelevisionMediaPlayer", "tv"),
                ("Accessory", "media_player.tv", "TelevisionMediaPlayer", "Television"),
            ],
            id="accessory_keeps_its_options",
        ),
    ],
)
async def test_entity_options_stay_per_bridge(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    first_config: dict[str, Any],
    second_config: dict[str, Any],
    accessory_config: dict[str, Any],
    expected: list[tuple[str, str, str, str]],
) -> None:
    """Test each bridge keeps showing an entity it shares as it did in legacy HomeKit.

    Each entry had its own entity options there, so the same entity could
    have another name or accessory type on each bridge.
    """
    _set_home(hass, entity_registry)
    shared = {
        CONF_INCLUDE_ENTITIES: ["light.kitchen", "switch.fountain", "media_player.tv"]
    }
    entries = {
        "First": _legacy_bridge("First", 21063, shared, entity_config=first_config),
        "Second": _legacy_bridge("Second", 21064, shared, entity_config=second_config),
        "Accessory": _legacy_accessory("media_player.tv", 21080, accessory_config),
    }
    for entry in entries.values():
        entry.add_to_hass(hass)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    assert [
        (title, entity_id, *_accessory_of(entries[title], entity_id))
        for title, entity_id, _, _ in expected
    ] == expected


ENTITY_CONFIG = {
    "light.kitchen": {CONF_NAME: "Kitchen lamp"},
    "switch.not_there_yet": {"type": "outlet"},
    "alarm_control_panel.home": {"code": "1234"},
    "camera.porch": {"video_codec": "copy", "support_audio": True},
}
LIGHTS = {
    CONF_HOMEKIT_MODE: HOMEKIT_MODE_BRIDGE,
    CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["light"]},
}


@pytest.mark.parametrize(
    ("data", "options"),
    [
        pytest.param(
            {CONF_NAME: "Bridge", CONF_PORT: 21063},
            {**LIGHTS, CONF_ENTITY_CONFIG: ENTITY_CONFIG},
            id="in_options",
        ),
        pytest.param(
            {
                CONF_NAME: "Bridge",
                CONF_PORT: 21063,
                **LIGHTS,
                CONF_ENTITY_CONFIG: ENTITY_CONFIG,
            },
            {},
            id="in_data_never_set_up",
        ),
    ],
)
async def test_entity_options_move_to_apple_home_without_loss(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    data: dict[str, Any],
    options: dict[str, Any],
) -> None:
    """Test entity options leave the entries only once saved, also for entities not there."""
    _set_home(hass, entity_registry)
    entity_config = deepcopy(ENTITY_CONFIG)
    entry = MockConfigEntry(
        domain=DOMAIN, title="Bridge", data=deepcopy(data), options=deepcopy(options)
    )
    entry.add_to_hass(hass)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    assert hass_storage[STORAGE_KEY]["data"]["entity_config"] == entity_config
    assert hass.data[DATA_MANAGER].data.entity_config == entity_config
    assert CONF_ENTITY_CONFIG not in entry.data | entry.options
    assert _accessory_of(entry, "light.kitchen") == ("Light", "Kitchen lamp")


async def test_entity_options_stay_in_the_entry_when_saving_fails(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test entity options leave an entry only after the store saved them.

    Otherwise a save that fails, or is cut short, would lose them.
    """
    _set_home(hass, entity_registry)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Bridge",
        data={CONF_NAME: "Bridge", CONF_PORT: 21063},
        options={**LIGHTS, CONF_ENTITY_CONFIG: deepcopy(ENTITY_CONFIG)},
    )
    entry.add_to_hass(hass)

    with patch.object(
        AppleHomeStore, "async_save", side_effect=OSError("Disk full")
    ) as save:
        await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()

    save.assert_called()
    assert entry.options[CONF_ENTITY_CONFIG] == ENTITY_CONFIG


@pytest.mark.parametrize(
    ("unique_ids", "states", "aid_key"),
    [
        pytest.param(
            ["speaker_uid"], [], "test.media_player.speaker_uid", id="not_loaded"
        ),
        pytest.param(
            ["speaker_uid"],
            [("unavailable", {})],
            "test.media_player.speaker_uid",
            id="unavailable_without_features",
        ),
        pytest.param(
            ["speaker_uid"],
            [("unavailable", SPEAKER)],
            "test.media_player.speaker_uid",
            id="unavailable",
        ),
    ],
)
async def test_entity_not_ready_at_the_upgrade_stays_on_each_bridge(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    unique_ids: list[str],
    states: list[tuple[str, dict[str, Any]]],
    aid_key: str,
) -> None:
    """Test an entity both bridges had, not ready when Home Assistant starts, stays on both.

    Its integration may still be setting up, or retrying.
    """
    for unique_id in unique_ids:
        entity_registry.async_get_or_create(
            "media_player", "test", unique_id, suggested_object_id="speaker"
        )
    for state, attributes in states:
        hass.states.async_set("media_player.speaker", state, attributes)
    hass.states.async_set("light.kitchen", "on")
    first = _legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["media_player"]})
    second = _legacy_bridge(
        "Second", 21064, {CONF_INCLUDE_DOMAINS: ["light", "media_player"]}
    )
    for index, entry in enumerate((first, second)):
        entry.add_to_hass(hass)
        store_aids(hass_storage, entry, {aid_key: 100 + index})
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    hass.states.async_set("media_player.speaker", "playing", SPEAKER)
    await async_reconcile(hass, freezer)
    # One a bridge could not add when it started is added at its next
    # start, as in legacy HomeKit
    for entry in (first, second):
        await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert _aids(hass, first.entry_id) == {"media_player.speaker": 100}
    assert _aids(hass, second.entry_id) == {
        "media_player.speaker": 101,
        "light.kitchen": _aids(hass, second.entry_id)["light.kitchen"],
    }


@pytest.mark.parametrize(
    "entity_filter",
    [
        pytest.param({CONF_INCLUDE_ENTITIES: ["light.porch"]}, id="named"),
        pytest.param({CONF_INCLUDE_DOMAINS: ["light"]}, id="by_domain"),
        pytest.param({CONF_INCLUDE_ENTITY_GLOBS: ["light.po*"]}, id="by_pattern"),
    ],
)
async def test_entity_new_since_the_upgrade_is_shared(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_filter: dict[str, list[str]],
) -> None:
    """Test an entity a filter takes, that is not there at the upgrade, is shared once it is."""
    hass.states.async_set("light.kitchen", "on")
    bridge = _legacy_bridge(
        "Bridge",
        21063,
        # Only the named case names the porch light, so the others take it by
        # their domain or pattern
        {
            **entity_filter,
            CONF_INCLUDE_ENTITIES: [
                "light.kitchen",
                *entity_filter.get(CONF_INCLUDE_ENTITIES, []),
            ],
        },
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen"}

    hass.states.async_set("light.porch", "on")
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen", "light.porch"}


@pytest.mark.parametrize(
    "entity_filter",
    [
        pytest.param({CONF_INCLUDE_ENTITIES: ["camera.garden"]}, id="named"),
        pytest.param({CONF_INCLUDE_DOMAINS: ["camera"]}, id="by_domain"),
        pytest.param({CONF_INCLUDE_ENTITY_GLOBS: ["camera.*"]}, id="by_pattern"),
    ],
)
async def test_camera_not_loaded_at_the_upgrade_joins_its_bridge(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    entity_filter: dict[str, list[str]],
) -> None:
    """Test a camera the bridge never had, not loaded at the upgrade, joins it later.

    Legacy HomeKit took it at its next start; the rules alone take no camera.
    """
    entity_registry.async_get_or_create(
        "camera", "test", "garden", suggested_object_id="garden"
    )
    hass.states.async_set("light.kitchen", "on")
    bridge = _legacy_bridge(
        "Bridge",
        21063,
        {
            **entity_filter,
            CONF_INCLUDE_ENTITIES: [
                "light.kitchen",
                *entity_filter.get(CONF_INCLUDE_ENTITIES, []),
            ],
        },
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    hass.states.async_set("camera.garden", "idle")
    await async_reconcile(hass, freezer)
    await hass.config_entries.async_reload(bridge.entry_id)
    await hass.async_block_till_done()

    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen", "camera.garden"}
    assert _homekit_issues(issue_registry) == []


@pytest.mark.parametrize(
    "entity_filter",
    [
        pytest.param({CONF_INCLUDE_ENTITIES: ["light.porch"]}, id="named"),
        pytest.param({CONF_INCLUDE_DOMAINS: ["light"]}, id="by_domain"),
        pytest.param(
            {CONF_EXCLUDE_ENTITIES: ["light.porch"]}, id="excluded_stays_excluded"
        ),
    ],
)
async def test_renamed_entity_keeps_its_accessory(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    entity_filter: dict[str, list[str]],
) -> None:
    """Test an entity renamed after the upgrade keeps its accessory and how it is shared."""
    entity_registry.async_get_or_create(
        "light", "test", "porch_uid", suggested_object_id="porch"
    )
    hass.states.async_set("light.porch", "on")
    hass.states.async_set("switch.fountain", "off")
    bridge = _legacy_bridge("Bridge", 21063, entity_filter)
    bridge.add_to_hass(hass)
    expected = _legacy_shares(hass, entity_filter)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    aids = _aids(hass, bridge.entry_id)

    entity_registry.async_update_entity("light.porch", new_entity_id="light.terrace")
    hass.states.async_remove("light.porch")
    hass.states.async_set("light.terrace", "on")
    await async_reconcile(hass, freezer)

    renamed = {
        "light.terrace" if entity_id == "light.porch" else entity_id: aid
        for entity_id, aid in aids.items()
    }
    assert _aids(hass, bridge.entry_id) == renamed
    assert set(renamed) == {
        "light.terrace" if entity_id == "light.porch" else entity_id
        for entity_id in expected
    }


async def test_disabled_and_ignored_entries_stay_as_they_are(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge and an accessory switched off stay off, and an ignored entry stays ignored.

    They do not pause Apple Home, and pausing and resuming leaves them off.
    """
    _set_home(hass, entity_registry)
    enabled = _legacy_bridge("Enabled", 21063, {CONF_INCLUDE_DOMAINS: ["switch"]})
    disabled = _legacy_bridge(
        "Disabled",
        21064,
        {CONF_INCLUDE_DOMAINS: ["light"]},
        disabled_by=ConfigEntryDisabler.USER,
    )
    accessory = _legacy_accessory(
        "media_player.tv", 21065, disabled_by=ConfigEntryDisabler.USER
    )
    ignored = MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, data={})
    for entry in (enabled, disabled, accessory, ignored):
        entry.add_to_hass(hass)
    ignored_options = dict(ignored.options)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    hass.states.async_set("light.garage", "on")
    await async_reconcile(hass, freezer)

    manager = hass.data[DATA_MANAGER]
    assert disabled.disabled_by is ConfigEntryDisabler.USER
    assert accessory.disabled_by is ConfigEntryDisabler.USER
    assert disabled.state is ConfigEntryState.NOT_LOADED
    assert set(manager.data.bridges[disabled.entry_id]) == _legacy_shares(
        hass, {CONF_INCLUDE_DOMAINS: ["light"]}
    ) - {"light.garage"}
    assert ignored.entry_id not in manager.data.bridges
    assert dict(ignored.options) == ignored_options
    assert not manager.paused
    assert bridged_entities(hass, enabled.entry_id) == _legacy_shares(
        hass, {CONF_INCLUDE_DOMAINS: ["switch"]}
    )
    assert _homekit_issues(issue_registry) == []

    await manager.async_set_enabled(False)
    await manager.async_set_enabled(True)

    assert enabled.disabled_by is None
    assert disabled.disabled_by is ConfigEntryDisabler.USER
    assert accessory.disabled_by is ConfigEntryDisabler.USER


async def test_conversion_cut_short_converts_again(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge whose conversion did not finish converts again on the next start.

    Home Assistant can stop after Apple Home saved what the bridge shares,
    before the bridge got its rules.
    """
    _set_home(hass, entity_registry)
    entity_filter = {CONF_INCLUDE_DOMAINS: ["light", "media_player"]}
    bridge = _legacy_bridge("Bridge", 21063, entity_filter)
    bridge.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id,
        {bridge.entry_id: ["light.kitchen"]},
        management=MANAGEMENT_MANUAL,
    )

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == _legacy_shares(
        hass, entity_filter
    )
    assert CONF_RULES in bridge.options


async def test_legacy_bridge_next_to_apple_home_keeps_what_it_shared(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge without rules next to a setup Home Assistant manages keeps its filter.

    It can come back with a downgrade and upgrade, or a restored backup.
    Home Assistant then leaves the bridges to the user, as for YAML.
    """
    _set_home(hass, entity_registry)
    main = MockConfigEntry(
        domain=DOMAIN,
        title="Home Assistant",
        data={
            CONF_NAME: "Home Assistant",
            CONF_PORT: 21064,
            CONF_UNIQUE_LINKED_SENSORS: True,
        },
        options={CONF_RULES: Rules().as_dict()},
        version=2,
    )
    main.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id, {main.entry_id: ["light.kitchen", "light.porch"]}
    )
    entity_filter = {CONF_INCLUDE_ENTITIES: ["switch.fountain", "media_player.tv"]}
    legacy = _legacy_bridge("Legacy", 21063, entity_filter)
    legacy.add_to_hass(hass)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    hass.states.async_set("light.garage", "on")
    await async_reconcile(hass, freezer)

    manager = hass.data[DATA_MANAGER]
    assert bridged_entities(hass, legacy.entry_id) == _legacy_shares(
        hass, entity_filter
    )
    assert manager.data.management == MANAGEMENT_MANUAL
    assert manager.no_longer_matching == {}


async def test_tv_loading_after_the_upgrade_is_not_new(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a TV that was there before the upgrade, but loads late, is not asked about.

    Its integration can take a while after Home Assistant started.
    """
    # Its integration registered it as a TV the last time it loaded
    entity_registry.async_get_or_create(
        "media_player",
        "test",
        "bedroom_tv",
        suggested_object_id="bedroom_tv",
        original_device_class=MediaPlayerDeviceClass.TV,
    )
    hass.states.async_set("light.kitchen", "on")
    bridge = _legacy_bridge(
        "Bridge", 21063, {CONF_INCLUDE_DOMAINS: ["light"]}, exclude_accessory_mode=True
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    hass.states.async_set("media_player.bedroom_tv", "on", TV)
    await async_reconcile(hass, freezer)

    assert _homekit_issues(issue_registry) == []


async def test_migrated_setup(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test what Apple Home stores for a typical setup from legacy HomeKit, and the rules of each bridge."""
    _set_home(hass, entity_registry)
    entries = [
        _legacy_bridge(
            "Main",
            21066,
            {CONF_INCLUDE_DOMAINS: LEGACY_DEFAULT_DOMAINS},
            exclude_accessory_mode=True,
            entity_config={"light.kitchen": {CONF_NAME: "Kitchen lamp"}},
        ),
        _legacy_bridge(
            "Sensors",
            21064,
            {
                CONF_INCLUDE_DOMAINS: ["sensor", "binary_sensor"],
                CONF_INCLUDE_ENTITY_GLOBS: ["light.*_test"],
                CONF_EXCLUDE_ENTITIES: ["sensor.temperature"],
            },
        ),
        _legacy_accessory(
            "camera.porch", 21065, {"camera.porch": {"video_codec": "copy"}}
        ),
        *_legacy_yaml_entries(YAML_TV_SPEAKER_CAMERA),
    ]
    for entry in entries:
        entry.add_to_hass(hass)

    await _async_setup_yaml(hass, {DOMAIN: YAML_TV_SPEAKER_CAMERA}, freezer)
    await _async_flush(hass, freezer)

    titles = {entry.entry_id: entry.title for entry in entries}

    def _named(data: Any) -> Any:
        if isinstance(data, dict):
            return {titles.get(key, key): _named(value) for key, value in data.items()}
        if isinstance(data, list):
            return [_named(value) for value in data]
        return titles.get(data, data)

    assert _named(hass_storage[STORAGE_KEY]["data"]) == snapshot(name="apple_home")
    assert {
        entry.title: entry.options.get(CONF_RULES) for entry in entries
    } == snapshot(name="rules")


async def test_two_accessories_of_an_entity_keep_their_own_names(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test two entries pairing the same TV each keep the name they had.

    Only one had a name of its own, so the repair asks which to keep.
    """
    _set_home(hass, entity_registry)
    named = _legacy_accessory(
        "media_player.tv", 21080, {"media_player.tv": {CONF_NAME: "Television"}}
    )
    plain = _legacy_accessory("media_player.tv", 21081)
    for entry in (named, plain):
        entry.add_to_hass(hass)

    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    assert _accessory_of(named, "media_player.tv") == (
        "TelevisionMediaPlayer",
        "Television",
    )
    assert _accessory_of(plain, "media_player.tv") == ("TelevisionMediaPlayer", "tv")
    assert _homekit_issues(issue_registry) == ["option_conflict_media_player.tv"]


async def test_camera_loading_before_the_start_joins_its_bridge(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a camera without a registry entry that loads while starting joins its bridge.

    The bridge is converted once Home Assistant started, so the camera counts
    as one it had, not as a new one to suggest.
    """
    hass.states.async_set("light.kitchen", "on")
    bridge = _legacy_bridge(
        "Bridge", 21063, {CONF_INCLUDE_DOMAINS: ["light", "camera"]}
    )
    bridge.add_to_hass(hass)
    hass.set_state(CoreState.not_running)
    await async_setup_homekit(hass)

    hass.states.async_set("camera.garden", "idle")
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen", "camera.garden"}
    assert _homekit_issues(issue_registry) == []


async def test_named_tv_unknown_at_the_upgrade_joins_the_bridge(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a TV the filter names joins its bridge, which left out accessory mode, if unknown at the upgrade.

    With no state or registry entry, nothing tells it from a speaker, which has
    to stay on the bridge, so it stays an exception there.
    """
    hass.states.async_set("light.kitchen", "on")
    bridge = _legacy_bridge(
        "Bridge",
        21063,
        {CONF_INCLUDE_ENTITIES: ["light.kitchen", "media_player.tv"]},
        exclude_accessory_mode=True,
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    hass.states.async_set("media_player.tv", "on", TV)
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == {
        "light.kitchen",
        "media_player.tv",
    }


async def test_entity_without_unique_id_missing_at_the_upgrade_is_removed(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity neither in the registry nor loaded once started leaves the bridges.

    Nothing tells it apart from one deleted while Home Assistant was off.
    When it comes back, it joins one bridge, like a new one.
    """
    hass.states.async_set("light.kitchen", "on")
    first = _legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["media_player"]})
    second = _legacy_bridge(
        "Second", 21064, {CONF_INCLUDE_DOMAINS: ["light", "media_player"]}
    )
    for index, entry in enumerate((first, second)):
        entry.add_to_hass(hass)
        store_aids(hass_storage, entry, {"media_player.speaker": 100 + index})
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    bridges = hass.data[DATA_MANAGER].data.bridges
    assert "media_player.speaker" not in bridges[first.entry_id]
    assert "media_player.speaker" not in bridges[second.entry_id]

    hass.states.async_set("media_player.speaker", "playing", SPEAKER)
    await async_reconcile(hass, freezer)

    assert (
        len(
            [
                entry
                for entry in (first, second)
                if "media_player.speaker" in bridges[entry.entry_id]
                and "media_player.speaker" in bridged_entities(hass, entry.entry_id)
            ]
        )
        == 1
    )
