"""Test the Apple Home websocket API."""

import asyncio
from collections.abc import Callable, Coroutine
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, PropertyMock, patch
from uuid import UUID

from freezegun.api import FrozenDateTimeFactory
from pyhap.accessory_driver import AccessoryDriver
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.homekit import HomeKit
from homeassistant.components.homekit.accessories import HomeAccessory, get_accessory
from homeassistant.components.homekit.aidmanager import (
    AID_MANAGER_SAVE_DELAY,
    AccessoryAidStorage,
)
from homeassistant.components.homekit.config_flow import HomeKitConfigFlow
from homeassistant.components.homekit.const import (
    BRIDGE_NAME,
    CONF_ENTITY_CONFIG,
    CONF_FILTER,
    CONF_HOMEKIT_MODE,
    CONF_RULES,
    CONF_UNIQUE_LINKED_SENSORS,
    DATA_MANAGER,
    DEFAULT_PORT,
    DOMAIN,
    HOMEKIT_MODE_ACCESSORY,
    HOMEKIT_MODE_BRIDGE,
    MANAGEMENT_AUTO,
    MANAGEMENT_MANUAL,
    STATUS_READY,
    STATUS_RUNNING,
    STATUS_STOPPED,
    STATUS_WAIT,
    TYPE_OUTLET,
    TYPE_VALVE,
    Unmatched,
)
from homeassistant.components.homekit.iidmanager import AccessoryIIDStorage
from homeassistant.components.homekit.manager import AppleHomeManager
from homeassistant.components.homekit.models import (
    ChangeNotApplied,
    EntryNotCreated,
    HomeKitConfigEntry,
)
from homeassistant.components.homekit.repairs import async_create_new_bridge_issue
from homeassistant.components.homekit.rules import Rules, async_rules_from_legacy_config
from homeassistant.components.homekit.store import STORAGE_KEY, AppleHomeStore
from homeassistant.components.homekit.takeover import async_keep_climate_types
from homeassistant.components.homekit.util import async_import_new_bridges_from_yaml
from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntityFeature,
)
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import (
    CONF_DEVICES,
    CONF_NAME,
    CONF_PORT,
    CONF_TYPE,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    issue_registry as ir,
    label_registry as lr,
)
from homeassistant.helpers.entityfilter import (
    CONF_EXCLUDE_DOMAINS,
    CONF_EXCLUDE_ENTITIES,
    CONF_INCLUDE_DOMAINS,
    CONF_INCLUDE_ENTITIES,
)
from homeassistant.setup import async_setup_component

from .util import (
    AppleHomeClient,
    apple_home_matcher,
    async_notify,
    async_reconcile,
    async_set_up_apple_home,
    async_setup_homekit,
    bridged_entities,
    legacy_bridge,
    mock_device_triggers,
    store_aids,
    stored_apple_home,
)

pytestmark = pytest.mark.usefixtures("mock_homekit_runtime")

SHARED_BY_DEFAULT = {"light.kitchen", "light.porch", "switch.fountain"}
SPEAKER = {
    EntityStateAttribute.SUPPORTED_FEATURES: MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
}


def _entity_config(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """Return the HomeKit options Apple Home keeps per entity."""
    return hass.data[DATA_MANAGER].data.entity_config


def _set_states(hass: HomeAssistant) -> None:
    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("light.porch", "on")
    hass.states.async_set("switch.fountain", "off")
    hass.states.async_set("sensor.unsupported", "1")
    hass.states.async_set(
        "media_player.tv",
        "on",
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 1,
        },
    )


def _set_office_climate(hass: HomeAssistant, entity_id: str = "climate.office") -> None:
    """Set a climate entity a bridge from before has as a Thermostat."""
    hass.states.async_set(
        entity_id,
        "cool",
        {
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
            "fan_modes": ["low", "high"],
            "hvac_modes": ["off", "cool", "heat"],
        },
    )


def _add_device(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, name: str
) -> dr.DeviceEntry:
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    hass.config.components.add("test")
    return device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", name)}, name=name
    )


async def _set_up_recommended(hass: HomeAssistant, ws_client: AppleHomeClient) -> str:
    """Set up Apple Home as the onboarding dialog does, returning the bridge.

    With the recommended setup, the onboarding dialog then pairs the suggested
    TV on its own.
    """
    bridge_id = await async_set_up_apple_home(hass, "recommended")
    await ws_client.command(
        type="homekit/accessory/create", entity_id="media_player.tv"
    )
    return bridge_id


async def _shared(ws_client: AppleHomeClient) -> dict[str, str]:
    """Return the bridge each entity is shared on."""
    entities = await ws_client.command(type="homekit/entities")
    return {
        entity_id: info["entry_id"]
        for entity_id, info in entities.items()
        if info["kind"] == "bridge"
    }


async def test_subscribe_pushes_changes(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the subscription sends the overview again when something changes."""
    _set_states(hass)
    await async_setup_homekit(hass)
    subscription = await ws_client.subscribe()
    overview = (await ws_client.event(subscription))["overview"]
    assert overview["bridges"] == []
    # Nothing is paused before Apple Home is set up
    assert overview["enabled"] is True

    await async_set_up_apple_home(hass, "empty")
    await async_notify(hass, freezer)

    bridge = (await ws_client.event(subscription))["overview"]["bridges"][0]
    assert bridge["status"] == "running"
    assert bridge["main"] is True
    assert bridge["title"] == "Home Assistant"
    assert bridge["paired"] is False
    assert len(bridge["setup_code"]) == 10


async def test_subscribe_pushes_management_switch(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an open page learns who manages the bridges, also when nothing else changes."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")
    subscription = await ws_client.subscribe()
    event = await ws_client.event(subscription)
    assert event["overview"]["management"] == MANAGEMENT_AUTO

    await ws_client.command(type="homekit/management/set", management=MANAGEMENT_MANUAL)
    await async_notify(hass, freezer)

    event = await ws_client.event(subscription)
    assert event["overview"]["management"] == MANAGEMENT_MANUAL
    # The counts did not change, so the catalog is not sent again
    assert "catalog" not in event

    await ws_client.command(type="homekit/management/set", management=MANAGEMENT_AUTO)
    await async_notify(hass, freezer)

    event = await ws_client.event(subscription)
    assert event["overview"]["management"] == MANAGEMENT_AUTO
    assert "catalog" not in event


async def test_subscribe_pushes_catalog_changes(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an open page gets the catalog and entities again when entities change."""
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    # Let the updates of setting up go out before subscribing
    await async_reconcile(hass, freezer)
    subscription = await ws_client.subscribe()
    event = await ws_client.event(subscription)
    lights = next(d for d in event["catalog"]["domains"] if d["id"] == "light")
    assert "light.hall" not in event["entities"]

    hass.states.async_set("light.hall", "on")
    await async_reconcile(hass, freezer)

    event = await ws_client.event(subscription)
    assert (
        next(d for d in event["catalog"]["domains"] if d["id"] == "light")["count"]
        == lights["count"] + 1
    )
    assert event["entities"]["light.hall"]["kind"] == "bridge"


async def test_onboarding_recommended(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    snapshot: SnapshotAssertion,
) -> None:
    """Test onboarding shares the default domains and pairs the TV on its own."""
    _set_states(hass)

    bridge_id = await _set_up_recommended(hass, ws_client)

    event = await ws_client.first_event()
    matcher = apple_home_matcher(hass)
    assert event["overview"] == snapshot(name="overview", matcher=matcher)
    assert event["entities"] == snapshot(name="entities", matcher=matcher)
    entry = hass.config_entries.async_get_entry(bridge_id)
    assert entry is not None
    assert entry.options[CONF_RULES] == Rules().as_dict()
    assert bridged_entities(hass, bridge_id) == SHARED_BY_DEFAULT


async def test_onboarding_empty(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    snapshot: SnapshotAssertion,
) -> None:
    """Test starting empty shares nothing and suggests the TV."""
    _set_states(hass)

    bridge_id = await async_set_up_apple_home(hass, "empty")

    assert bridged_entities(hass, bridge_id) == set()
    event = await ws_client.first_event()
    matcher = apple_home_matcher(hass)
    assert event["overview"] == snapshot(name="overview", matcher=matcher)
    assert event["entities"] == snapshot(name="entities", matcher=matcher)


async def test_new_entity_joins_and_sticks(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new entity is added live and stays when the rules drop it."""
    _set_states(hass)
    bridge_id = await _set_up_recommended(hass, ws_client)

    hass.states.async_set("light.garage", "off")
    await async_reconcile(hass, freezer)
    assert "light.garage" in bridged_entities(hass, bridge_id)

    rules = Rules(domains=frozenset({"switch"}))
    preview = await ws_client.command(
        type="homekit/rules/preview", rules=rules.as_dict()
    )
    assert preview == {
        "added": [],
        "no_longer_matching": ["light.garage", "light.kitchen", "light.porch"],
        "moved": [],
        "removed_bridges": [],
        "exceptions": [],
        "removed_duplicates": [],
        "moved_devices": [],
        "token": ANY,
    }
    await ws_client.command(
        type="homekit/rules/update",
        rules=rules.as_dict(),
        unmatched="keep",
        preview=preview["token"],
    )
    overview = await ws_client.overview()
    assert overview["rules"]["always"] == [
        "light.garage",
        "light.kitchen",
        "light.porch",
    ]
    assert "light.garage" in bridged_entities(hass, bridge_id)

    await ws_client.command(
        type="homekit/rules/update",
        rules=rules.as_dict(),
        unmatched="remove",
    )
    assert bridged_entities(hass, bridge_id) == {"switch.fountain"}


@pytest.mark.parametrize("command", ["homekit/rules/preview", "homekit/rules/update"])
async def test_rules_of_unknown_bridge(
    hass: HomeAssistant, ws_client: AppleHomeClient, command: str
) -> None:
    """Test rules can only be read and saved for an existing bridge."""
    await async_setup_homekit(hass)

    assert (
        await ws_client.error(
            type=command,
            entry_id="unknown",
            rules=Rules().as_dict(),
        )
        == "not_found"
    )


async def test_area_change_raises_repair(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a paired entity that moves out of the shared area stays, with a repair."""
    kitchen = area_registry.async_create("Kitchen")
    garden = area_registry.async_create("Garden")
    lamp = entity_registry.async_get_or_create(
        "light", "demo", "1", suggested_object_id="lamp"
    )
    entity_registry.async_update_entity(lamp.entity_id, area_id=kitchen.id)
    hass.states.async_set(lamp.entity_id, "on")
    bridge_id = await async_set_up_apple_home(hass, "recommended")
    await ws_client.command(
        type="homekit/rules/update",
        rules=Rules(areas=frozenset({kitchen.id})).as_dict(),
    )
    assert bridged_entities(hass, bridge_id) == {"light.lamp"}

    entity_registry.async_update_entity(lamp.entity_id, area_id=garden.id)
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge_id) == {"light.lamp"}
    issue = issue_registry.async_get_issue(DOMAIN, f"no_longer_matches_{bridge_id}")
    assert issue is not None
    # Disabling or removing the bridge hides or removes it too
    assert issue.config_entry_id == bridge_id
    overview = await ws_client.overview()
    assert overview["bridges"][0]["no_longer_matching"] == ["light.lamp"]


async def test_rules_change_leaves_out_what_the_rules_already_dropped(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a change does not ask about an entity the rules dropped before it.

    The repair for it asks instead, and removing what the change drops keeps it.
    """
    kitchen = area_registry.async_create("Kitchen")
    garden = area_registry.async_create("Garden")
    lamp = entity_registry.async_get_or_create(
        "light", "demo", "1", suggested_object_id="lamp"
    )
    entity_registry.async_update_entity(lamp.entity_id, area_id=kitchen.id)
    hass.states.async_set(lamp.entity_id, "on")
    bridge_id = await async_set_up_apple_home(hass, "recommended")
    rules = Rules(areas=frozenset({kitchen.id}))
    await ws_client.command(type="homekit/rules/update", rules=rules.as_dict())
    entity_registry.async_update_entity(lamp.entity_id, area_id=garden.id)
    await async_reconcile(hass, freezer)

    rules = replace(rules, always_globs=("light.nothing_*",))
    preview = await ws_client.command(
        type="homekit/rules/preview", rules=rules.as_dict()
    )
    assert preview["no_longer_matching"] == []
    await ws_client.command(
        type="homekit/rules/update",
        rules=rules.as_dict(),
        unmatched="remove",
        preview=preview["token"],
    )
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge_id) == {"light.lamp"}


async def test_removing_after_an_area_change_keeps_it_off_bridges(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing an entity that moved keeps the bridge of its new area off.

    The user chose to remove it from Apple Home, not to move it.
    """
    kitchen = area_registry.async_create("Kitchen")
    garden = area_registry.async_create("Garden")
    lamp = entity_registry.async_get_or_create(
        "light", "demo", "1", suggested_object_id="lamp"
    )
    entity_registry.async_update_entity(lamp.entity_id, area_id=kitchen.id)
    hass.states.async_set(lamp.entity_id, "on")
    main = await async_set_up_apple_home(hass, "recommended")
    await ws_client.command(
        type="homekit/rules/update",
        rules=Rules(areas=frozenset({kitchen.id})).as_dict(),
    )
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second,
        rules=Rules(
            domains=frozenset({"light"}), areas=frozenset({garden.id})
        ).as_dict(),
    )
    entity_registry.async_update_entity(lamp.entity_id, area_id=garden.id)
    await async_reconcile(hass, freezer)

    await hass.data[DATA_MANAGER].async_resolve_no_longer_matching(
        main, Unmatched.REMOVE
    )
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, main) == set()
    assert bridged_entities(hass, second) == set()


async def test_legacy_bridges_migrate_unchanged(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test existing bridges keep exactly what their filters shared, overlap included."""
    _set_states(hass)
    first = legacy_bridge(
        "First",
        21063,
        {CONF_INCLUDE_DOMAINS: ["light"], CONF_EXCLUDE_ENTITIES: ["light.porch"]},
    )
    second = legacy_bridge(
        "Second", 21070, {CONF_INCLUDE_ENTITIES: ["light.kitchen", "media_player.tv"]}
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)

    await async_setup_homekit(hass)

    event = await ws_client.first_event()
    matcher = apple_home_matcher(hass)
    assert event["overview"] == snapshot(name="overview", matcher=matcher)
    assert event["entities"] == snapshot(name="entities", matcher=matcher)
    assert bridged_entities(hass, first.entry_id) == {"light.kitchen"}
    assert bridged_entities(hass, second.entry_id) == {
        "light.kitchen",
        "media_player.tv",
    }

    # A new light follows the first bridge's rules; the second only takes its own
    hass.states.async_set("light.garage", "off")
    await async_reconcile(hass, freezer)
    assert bridged_entities(hass, first.entry_id) == {"light.kitchen", "light.garage"}
    assert bridged_entities(hass, second.entry_id) == {
        "light.kitchen",
        "media_player.tv",
    }


@pytest.mark.usefixtures("bridge_size")
async def test_auto_mode_adds_bridge_when_full(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Home Assistant adds a bridge when the last one is full, and removes it when unused."""
    entity_registry.async_get_or_create(
        "switch", "demo", "fountain", suggested_object_id="fountain"
    )
    _set_states(hass)
    await async_setup_homekit(hass)
    main = await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)

    overview = await ws_client.overview()
    assert [bridge["title"] for bridge in overview["bridges"]] == [
        "Home Assistant",
        "Golden Gate bridge",
    ]
    extra = overview["bridges"][1]["entry_id"]
    assert bridged_entities(hass, main) == {"light.kitchen", "light.porch"}
    assert bridged_entities(hass, extra) == {"switch.fountain"}
    issue = issue_registry.async_get_issue(DOMAIN, f"new_bridge_to_pair_{extra}")
    assert issue is not None
    assert issue.config_entry_id == extra

    # Once it shares nothing, the extra bridge goes away
    entity_registry.async_remove("switch.fountain")
    hass.states.async_remove("switch.fountain")
    await async_reconcile(hass, freezer)

    overview = await ws_client.overview()
    assert [bridge["entry_id"] for bridge in overview["bridges"]] == [main]
    assert hass.config_entries.async_get_entry(extra) is None


@pytest.mark.usefixtures("bridge_size")
async def test_manual_mode_full_bridge_raises_repair(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a full bridge you manage yourself asks to add one or share less."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    hass.states.async_set("light.garage", "off")
    await async_reconcile(hass, freezer)
    overview = await ws_client.overview()

    assert len(overview["bridges"]) == 1
    assert overview["bridges"][0]["waiting"] == ["light.garage"]
    assert issue_registry.async_get_issue(DOMAIN, f"bridge_full_{bridge.entry_id}")


async def test_management_switch(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test managing bridges yourself moves nothing, and switching back packs them."""
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)

    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    overview = await ws_client.overview()
    assert overview["management"] == MANAGEMENT_MANUAL
    assert bridged_entities(hass, second) == set()
    assert bridged_entities(hass, main) == SHARED_BY_DEFAULT

    # The second bridge picks lights from now on, but paired ones stay
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second,
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )
    hass.states.async_set("light.garage", "off")
    await async_reconcile(hass, freezer)
    assert bridged_entities(hass, second) == {"light.garage"}

    preview = await ws_client.command(
        type="homekit/management/preview", management="auto"
    )
    assert preview == {
        "added": [],
        "no_longer_matching": [],
        "moved": ["light.garage"],
        "removed_bridges": [second],
        "exceptions": [],
        "removed_duplicates": [],
        "moved_devices": [],
        "token": ANY,
    }
    await ws_client.command(
        type="homekit/management/set", management="auto", preview=preview["token"]
    )

    overview = await ws_client.overview()
    assert overview["management"] == MANAGEMENT_AUTO
    # Everything fits on the main bridge, so the second one goes away
    assert [bridge["entry_id"] for bridge in overview["bridges"]] == [main]
    assert bridged_entities(hass, main) == {*SHARED_BY_DEFAULT, "light.garage"}
    assert hass.config_entries.async_get_entry(second) is None


@pytest.mark.parametrize(
    ("source", "expected_name"),
    [
        pytest.param(SOURCE_USER, "Home Assistant", id="renamed"),
        # YAML is imported once, so its bridges can take the name too
        pytest.param(SOURCE_IMPORT, "Home Assistant", id="yaml_renamed"),
    ],
)
async def test_ha_names_the_main_bridge(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    source: str,
    expected_name: str,
) -> None:
    """Test the main bridge takes Home Assistant's name once Home Assistant manages it."""
    _set_states(hass)
    entry = legacy_bridge(
        "Living room bridge", 21063, {CONF_INCLUDE_DOMAINS: ["light"]}, source=source
    )
    entry.add_to_hass(hass)
    await async_setup_homekit(hass)

    # A bridge the user manages keeps its name
    overview = await ws_client.overview()
    assert overview["management"] == MANAGEMENT_MANUAL
    assert overview["bridges"][0]["name"] == "Living room bridge"

    await ws_client.command(type="homekit/management/set", management="auto")

    overview = await ws_client.overview()
    assert overview["bridges"][0]["name"] == expected_name
    assert entry.state is ConfigEntryState.LOADED


async def test_merging_keeps_other_bridges_as_exceptions(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the main bridge's rules apply after merging, and the rest stays as exceptions."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "empty")
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=main,
        rules=Rules(domains=frozenset({"switch"})).as_dict(),
    )
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second,
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )
    await async_reconcile(hass, freezer)
    assert bridged_entities(hass, second) == {"light.kitchen", "light.porch"}

    preview = await ws_client.command(
        type="homekit/management/preview", management="auto"
    )
    assert preview["no_longer_matching"] == []
    assert preview["exceptions"] == ["light.kitchen", "light.porch"]
    await ws_client.command(type="homekit/management/set", management="auto")

    overview = await ws_client.overview()
    assert overview["rules"]["domains"] == ["switch"]
    assert overview["rules"]["always"] == ["light.kitchen", "light.porch"]
    assert bridged_entities(hass, main) == SHARED_BY_DEFAULT

    # New lights follow the main bridge's rules, so they are not shared
    hass.states.async_set("light.garage", "off")
    await async_reconcile(hass, freezer)
    assert bridged_entities(hass, main) == SHARED_BY_DEFAULT


async def test_merging_keeps_asking_about_what_a_bridge_dropped(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test merging leaves what a bridge's rules dropped to its repair."""
    kitchen = area_registry.async_create("Kitchen")
    garden = area_registry.async_create("Garden")
    lamp = entity_registry.async_get_or_create(
        "light", "demo", "1", suggested_object_id="lamp"
    )
    entity_registry.async_update_entity(lamp.entity_id, area_id=kitchen.id)
    hass.states.async_set(lamp.entity_id, "on")
    main = await async_set_up_apple_home(hass, "empty")
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second,
        rules=Rules(areas=frozenset({kitchen.id})).as_dict(),
    )
    entity_registry.async_update_entity(lamp.entity_id, area_id=garden.id)
    await async_reconcile(hass, freezer)
    assert bridged_entities(hass, second) == {"light.lamp"}

    preview = await ws_client.command(
        type="homekit/management/preview", management="auto"
    )
    assert preview["exceptions"] == []
    await ws_client.command(
        type="homekit/management/set", management="auto", preview=preview["token"]
    )
    await async_reconcile(hass, freezer)

    assert (await ws_client.overview())["rules"]["always"] == []
    assert bridged_entities(hass, main) == {"light.lamp"}
    assert issue_registry.async_get_issue(DOMAIN, f"no_longer_matches_{main}")


@pytest.mark.parametrize("bridge_size", [3], indirect=True)
@pytest.mark.usefixtures("bridge_size")
async def test_managing_yourself_keeps_asking_about_what_the_rules_dropped(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switching to managing yourself leaves what the rules dropped to the repair."""
    kitchen = area_registry.async_create("Kitchen")
    garden = area_registry.async_create("Garden")
    for index in range(3):
        lamp = entity_registry.async_get_or_create(
            "light", "demo", str(index), suggested_object_id=f"lamp_{index}"
        )
        entity_registry.async_update_entity(lamp.entity_id, area_id=kitchen.id)
        hass.states.async_set(lamp.entity_id, "on")
    main = await async_set_up_apple_home(hass, "recommended")
    await ws_client.command(
        type="homekit/rules/update",
        rules=Rules(areas=frozenset({kitchen.id})).as_dict(),
    )
    overview = await ws_client.overview()
    (other,) = (
        bridge["entry_id"]
        for bridge in overview["bridges"]
        if bridge["entry_id"] != main
    )
    (moved,) = bridged_entities(hass, other)
    entity_registry.async_update_entity(moved, area_id=garden.id)
    await async_reconcile(hass, freezer)

    await ws_client.command(type="homekit/management/set", management="manual")
    await async_reconcile(hass, freezer)

    assert hass.data[DATA_MANAGER].bridge_rules(other).always == ()
    assert bridged_entities(hass, other) == {moved}
    assert issue_registry.async_get_issue(DOMAIN, f"no_longer_matches_{other}")


@pytest.mark.parametrize("bridge_size", [4], indirect=True)
@pytest.mark.usefixtures("bridge_size")
async def test_switch_to_ha_keeps_the_fullest_bridges(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test switching back keeps the bridges that need the fewest moves."""
    for index in range(5):
        hass.states.async_set(f"light.lamp_{index}", "on")
    empty = legacy_bridge("Empty", 21063, {CONF_INCLUDE_ENTITIES: ["light.none"]})
    small = legacy_bridge(
        "Small",
        21064,
        {CONF_INCLUDE_ENTITIES: ["light.lamp_0"]},
        {"light.lamp_0": {"name": "Reading lamp"}},
    )
    big = legacy_bridge(
        "Big",
        21065,
        {CONF_INCLUDE_ENTITIES: ["light.lamp_1", "light.lamp_2", "light.lamp_3"]},
    )
    empty.add_to_hass(hass)
    small.add_to_hass(hass)
    big.add_to_hass(hass)
    await async_setup_homekit(hass)
    overview = await ws_client.overview()
    assert overview["bridges"][0]["entry_id"] == empty.entry_id
    assert overview["bridges"][0]["main"] is True

    preview = await ws_client.command(
        type="homekit/management/preview", management="auto"
    )
    assert preview["moved"] == ["light.lamp_0"]
    assert preview["removed_bridges"] == [small.entry_id]
    assert preview["exceptions"] == [
        "light.lamp_0",
        "light.lamp_1",
        "light.lamp_2",
        "light.lamp_3",
    ]
    await ws_client.command(type="homekit/management/set", management="auto")

    # Three fit per bridge: the main bridge and the big one are enough
    assert bridged_entities(hass, big.entry_id) == {
        "light.lamp_1",
        "light.lamp_2",
        "light.lamp_3",
    }
    assert bridged_entities(hass, empty.entry_id) == {"light.lamp_0"}
    assert hass.config_entries.async_get_entry(small.entry_id) is None
    # Its options stay with it
    assert _entity_config(hass) == {"light.lamp_0": {"name": "Reading lamp"}}


async def test_bridge_create_with_name(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test adding a named bridge next to an empty one, sharing the default domains."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(type="homekit/bridge/create", name="Garden bridge")
    await async_reconcile(hass, freezer)

    entry = hass.config_entries.async_get_entry(result["entry_id"])
    assert entry is not None
    assert entry.title == "Garden bridge"
    assert bridged_entities(hass, entry.entry_id) == SHARED_BY_DEFAULT


async def test_entry_update(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test renaming a bridge, changing its network and making another one main."""
    _set_states(hass)
    doorbell = _add_device(hass, device_registry, "doorbell")
    mock_device_triggers(hass, {doorbell.id: [{"event_type": "ring"}]})
    main = await async_set_up_apple_home(hass, "empty")
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    second_entry = hass.config_entries.async_get_entry(second)
    assert second_entry is not None

    await ws_client.command(
        type="homekit/entry/update",
        entry_id=second,
        name="Garden bridge",
        port=21099,
        ip_address="10.0.0.5",
        advertise_ip=["10.0.0.6"],
        devices=[doorbell.id],
        main=True,
    )

    assert second_entry.title == "Garden bridge"
    assert second_entry.data[CONF_PORT] == 21099
    assert second_entry.data["ip_address"] == "10.0.0.5"
    assert second_entry.data["advertise_ip"] == ["10.0.0.6"]
    assert second_entry.options["devices"] == [doorbell.id]
    assert second_entry.state is ConfigEntryState.LOADED
    overview = await ws_client.overview()
    assert [bridge["main"] for bridge in overview["bridges"]] == [False, True]

    # An empty address falls back to the ones Home Assistant finds itself
    await ws_client.command(
        type="homekit/entry/update",
        entry_id=second,
        ip_address=None,
        advertise_ip=[],
    )
    assert "ip_address" not in second_entry.data
    assert "advertise_ip" not in second_entry.data

    main_entry = hass.config_entries.async_get_entry(main)
    assert main_entry is not None
    assert (
        await ws_client.error(
            type="homekit/entry/update",
            entry_id=second,
            name=main_entry.data[CONF_NAME],
        )
        == "name_in_use"
    )
    assert (
        await ws_client.error(
            type="homekit/entry/update",
            entry_id=second,
            port=main_entry.data[CONF_PORT],
        )
        == "port_in_use"
    )
    with patch(
        "homeassistant.components.homekit.websocket_api.async_port_is_available",
        return_value=False,
    ):
        assert (
            await ws_client.error(
                type="homekit/entry/update", entry_id=second, port=21100
            )
            == "port_in_use"
        )
        # The port it holds itself stays fine
        await ws_client.command(
            type="homekit/entry/update", entry_id=second, name="Garden"
        )
    assert second_entry.data[CONF_PORT] == 21099
    assert (
        await ws_client.error(
            type="homekit/entry/update",
            entry_id="unknown",
            name="Anything",
        )
        == "not_found"
    )


@pytest.mark.usefixtures("bridge_size")
async def test_main_bridge_takes_the_rules_when_ha_manages(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Apple Home keeps its rules when another bridge becomes the main one."""
    _set_states(hass)
    await async_setup_homekit(hass)
    main = await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    overview = await ws_client.overview()
    extra = overview["bridges"][1]["entry_id"]
    rules = overview["rules"]

    await ws_client.command(type="homekit/entry/update", entry_id=extra, main=True)
    await async_reconcile(hass, freezer)

    overview = await ws_client.overview()
    assert [bridge["main"] for bridge in overview["bridges"]] == [False, True]
    # Apple Home knows the bridges by their names, so both keep them
    assert [bridge["title"] for bridge in overview["bridges"]] == [
        "Home Assistant",
        "Golden Gate bridge",
    ]
    assert overview["rules"] == rules
    assert all(not bridge["no_longer_matching"] for bridge in overview["bridges"])
    assert bridged_entities(hass, main) == {"light.kitchen", "light.porch"}
    assert bridged_entities(hass, extra) == {"switch.fountain"}


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"devices": ["device_1"]}, id="triggers"),
        pytest.param({"main": True}, id="main"),
    ],
)
async def test_accessory_cannot_be_main_or_share_triggers(
    hass: HomeAssistant, ws_client: AppleHomeClient, change: dict[str, Any]
) -> None:
    """Test an accessory has no buttons and doorbells, and cannot be the main bridge."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")
    accessory = (
        await ws_client.command(
            type="homekit/accessory/create",
            entity_id="media_player.tv",
        )
    )["entry_id"]

    assert (
        await ws_client.error(type="homekit/entry/update", entry_id=accessory, **change)
        == "not_supported"
    )


async def test_accessory_create_and_delete(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test pairing an entity on its own, and deleting it again."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")

    accessory = (
        await ws_client.command(
            type="homekit/accessory/create",
            entity_id="media_player.tv",
        )
    )["entry_id"]
    overview = await ws_client.overview()
    assert overview["accessories"][0]["entry_id"] == accessory
    assert overview["accessories"][0]["status"] == "running"
    assert overview["suggestions"] == []

    await hass.config_entries.async_remove(accessory)

    assert hass.config_entries.async_get_entry(accessory) is None
    assert (
        await ws_client.error(
            type="homekit/accessory/create",
            entity_id="media_player.unknown",
        )
        == "not_found"
    )
    # An accessory of it would never start
    assert (
        await ws_client.error(
            type="homekit/accessory/create",
            entity_id="sensor.unsupported",
        )
        == "not_supported"
    )


def _add_device_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device: dr.DeviceEntry,
    domain: str,
    unique_id: str,
    device_class: str | None,
) -> None:
    entry = entity_registry.async_get_or_create(
        domain,
        "test",
        unique_id,
        device_id=device.id,
        original_device_class=device_class,
        suggested_object_id=f"test_{unique_id}",
    )
    hass.states.async_set(entry.entity_id, "idle")


async def test_camera_links_the_only_motion_sensor(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a camera links what its device has one of, and streams as it is."""
    await async_set_up_apple_home(hass, "empty")
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "doorbell")},
    )
    _add_device_entity(hass, entity_registry, device, "camera", "camera", None)
    _add_device_entity(
        hass,
        entity_registry,
        device,
        "binary_sensor",
        "motion",
        BinarySensorDeviceClass.MOTION,
    )
    _add_device_entity(
        hass, entity_registry, device, "sensor", "battery_1", SensorDeviceClass.BATTERY
    )
    _add_device_entity(
        hass, entity_registry, device, "sensor", "battery_2", SensorDeviceClass.BATTERY
    )

    result = await ws_client.command(
        type="homekit/entity_config/get",
        entity_id="camera.test_camera",
    )
    # Two batteries, so neither is picked
    assert result["detected"] == {"linked_motion_sensor": "binary_sensor.test_motion"}

    accessory = (
        await ws_client.command(
            type="homekit/accessory/create",
            entity_id="camera.test_camera",
        )
    )["entry_id"]
    entry = hass.config_entries.async_get_entry(accessory)
    assert entry is not None
    # Secure Video stays off until the user turns it on
    assert _entity_config(hass) == {"camera.test_camera": {"video_codec": "copy"}}


async def test_entry_unpair(hass: HomeAssistant, ws_client: AppleHomeClient) -> None:
    """Test unpairing a running bridge, and that a stopped one cannot be unpaired."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "empty")

    with patch("homeassistant.components.homekit.HomeKit.async_unpair") as mock_unpair:
        await ws_client.command(type="homekit/entry/unpair", entry_id=main)
    mock_unpair.assert_called_once()

    await ws_client.command(type="homekit/set_enabled", enabled=False)
    assert (
        await ws_client.error(type="homekit/entry/unpair", entry_id=main)
        == "not_supported"
    )


async def test_entity_share_switch(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test the entity dialog switch adds exceptions and accessories."""
    _set_states(hass)
    await async_setup_homekit(hass)
    assert (
        await ws_client.error(
            type="homekit/entity/share",
            entity_id="light.porch",
            share=True,
        )
        == "not_set_up"
    )
    # Switching off what is not shared does nothing
    await ws_client.command(
        type="homekit/entity/share", entity_id="light.porch", share=False
    )
    main = await async_set_up_apple_home(hass, "empty")

    info = await ws_client.command(
        type="homekit/entity/share",
        entity_id="light.porch",
        share=True,
    )
    assert info == {
        "entry_id": main,
        "entry_ids": [main],
        "kind": "bridge",
        "show_as": None,
    }
    assert bridged_entities(hass, main) == {"light.porch"}

    await ws_client.command(
        type="homekit/entity/share",
        entity_id="light.porch",
        share=False,
    )
    assert bridged_entities(hass, main) == set()
    overview = await ws_client.overview()
    assert overview["rules"]["always"] == []

    info = await ws_client.command(
        type="homekit/entity/share",
        entity_id="media_player.tv",
        share=True,
    )
    assert info["kind"] == "accessory"
    assert await _shared(ws_client) == {}


async def test_stop_sharing_on_every_bridge_you_manage(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switching sharing off keeps another bridge whose rules pick it from taking it."""
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge(
        "Second", 21070, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]}
    )
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second.entry_id,
        rules=Rules(
            domains=frozenset({"light"}), always=("switch.fountain",)
        ).as_dict(),
    )
    await async_reconcile(hass, freezer)
    # The lights stay on the bridge they were first put on
    assert bridged_entities(hass, second.entry_id) == {"switch.fountain"}

    await ws_client.command(
        type="homekit/entity/share", entity_id="light.kitchen", share=False
    )
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, first.entry_id) == {"light.porch"}
    assert bridged_entities(hass, second.entry_id) == {"switch.fountain"}


async def test_entity_config_round_trip(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test changing how an entity shows reloads only that accessory."""
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    homekit = entry.runtime_data.homekit

    result = await ws_client.command(
        type="homekit/entity_config/get",
        entity_id="switch.fountain",
    )
    assert result["entry_id"] == main
    assert result["values"] == {}
    assert {field["name"] for field in result["fields"]} >= {"type", "name"}

    # A TV shows as a television until something else is picked
    result = await ws_client.command(
        type="homekit/entity_config/get",
        entity_id="media_player.tv",
    )
    assert result["defaults"]["type"] == "television"

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="switch.fountain",
        changes={"type": "sprinkler", "low_battery_threshold": 20},
    )

    # Values equal to the defaults are not stored
    assert _entity_config(hass) == {"switch.fountain": {"type": "sprinkler"}}
    # Only the accessory reloads, not the bridge
    assert entry.runtime_data.homekit is homekit
    bridge = homekit.bridge
    assert bridge is not None
    fountain = next(
        acc for acc in bridge.accessories.values() if acc.entity_id == "switch.fountain"
    )
    assert type(fountain).__name__ == "ValveSwitch"
    result = await ws_client.command(
        type="homekit/entity_config/get",
        entity_id="switch.fountain",
    )
    assert result["values"] == {"type": "sprinkler"}

    assert (
        await ws_client.error(
            type="homekit/entity_config/update",
            entity_id="switch.fountain",
            changes={"type": "not_a_type"},
        )
        == "invalid_format"
    )
    assert (
        await ws_client.error(
            type="homekit/entity_config/get",
            entity_id="switch.unknown",
        )
        == "not_found"
    )


async def test_entity_config_before_apple_home_is_set_up(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test entity options can be set before Apple Home shares anything."""
    _set_states(hass)
    await async_setup_homekit(hass)

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="switch.fountain",
        changes={"type": "sprinkler"},
    )

    assert _entity_config(hass) == {"switch.fountain": {"type": "sprinkler"}}


@pytest.mark.parametrize("bridges", [1, 2])
async def test_sharing_off_outlasts_a_speaker_without_features(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
    bridges: int,
) -> None:
    """Test switching off a speaker that lost its features keeps it off once they return.

    Without features HomeKit cannot bridge it, but the rules still pick it,
    as do the rules of another bridge.
    """
    hass.states.async_set("media_player.speaker", "playing", SPEAKER)
    entries = [
        legacy_bridge(name, port, {CONF_INCLUDE_DOMAINS: ["media_player"]})
        for name, port in (("First", 21063), ("Second", 21070))[:bridges]
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    [first, *_] = entries
    assert bridged_entities(hass, first.entry_id) == {"media_player.speaker"}

    hass.states.async_set("media_player.speaker", STATE_UNAVAILABLE)
    await ws_client.command(
        type="homekit/entity/share", entity_id="media_player.speaker", share=False
    )
    assert bridged_entities(hass, first.entry_id) == set()

    hass.states.async_set("media_player.speaker", "playing", SPEAKER)
    hass.states.async_set("light.other", "on")
    await async_reconcile(hass, freezer)

    manager = hass.data[DATA_MANAGER]
    for entry in entries:
        assert manager.rules_for(entry.entry_id).names_never("media_player.speaker")
        assert "media_player.speaker" not in bridged_entities(hass, entry.entry_id)
    await hass.config_entries.async_reload(first.entry_id)
    await async_reconcile(hass, freezer)
    assert "media_player.speaker" not in bridged_entities(hass, first.entry_id)

    await ws_client.command(
        type="homekit/entity/share", entity_id="media_player.speaker", share=True
    )
    await async_reconcile(hass, freezer)

    assert "media_player.speaker" in bridged_entities(hass, first.entry_id)


async def test_sharing_off_a_speaker_shared_by_name_leaves_no_exception(
    hass: HomeAssistant, ws_client: AppleHomeClient, freezer: FrozenDateTimeFactory
) -> None:
    """Test switching off a speaker only an exception shared drops the exception.

    The rules would not pick it once it has its features again, so keeping
    it off needs nothing more.
    """
    _set_states(hass)
    hass.states.async_set("media_player.speaker", "playing", SPEAKER)
    bridge = legacy_bridge(
        "First",
        21063,
        {
            CONF_INCLUDE_DOMAINS: ["light"],
            CONF_INCLUDE_ENTITIES: ["media_player.speaker"],
        },
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    assert "media_player.speaker" in bridged_entities(hass, bridge.entry_id)

    hass.states.async_set("media_player.speaker", STATE_UNAVAILABLE)
    await ws_client.command(
        type="homekit/entity/share", entity_id="media_player.speaker", share=False
    )
    hass.states.async_set("media_player.speaker", "playing", SPEAKER)
    await async_reconcile(hass, freezer)

    rules = hass.data[DATA_MANAGER].rules_for(bridge.entry_id)
    assert "media_player.speaker" not in rules.always
    assert "media_player.speaker" not in rules.never
    assert "media_player.speaker" not in bridged_entities(hass, bridge.entry_id)


async def test_failed_bridge_update_is_tried_again(
    hass: HomeAssistant, ws_client: AppleHomeClient, freezer: FrozenDateTimeFactory
) -> None:
    """Test a bridge that failed to take on its entities does on the next reconcile.

    Another bridge updated meanwhile is not held up by it.
    """
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second,
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )
    await async_reconcile(hass, freezer)
    manager = hass.data[DATA_MANAGER]
    failing = hass.config_entries.async_get_entry(second).runtime_data.homekit
    sync = HomeKit.async_sync_bridged_entities

    async def _failing_sync(homekit: HomeKit) -> None:
        if homekit is failing:
            raise RuntimeError("temporary")
        await sync(homekit)

    with patch.object(HomeKit, "async_sync_bridged_entities", _failing_sync):
        hass.states.async_set("light.garage", "off")
        hass.states.async_set("switch.pump", "off")
        await async_reconcile(hass, freezer)

    assert "light.garage" in manager.bridge_entities(second)
    assert "light.garage" not in bridged_entities(hass, second)
    assert "switch.pump" in bridged_entities(hass, main)

    await manager.async_reconcile()

    assert "light.garage" in bridged_entities(hass, second)

    with patch.object(HomeKit, "async_sync_bridged_entities", _failing_sync):
        await ws_client.command(
            type="homekit/entity/share", entity_id="light.garage", share=False
        )

    assert "light.garage" not in manager.bridge_entities(second)
    assert "light.garage" in bridged_entities(hass, second)

    await manager.async_reconcile()

    assert "light.garage" not in bridged_entities(hass, second)
    with patch.object(HomeKit, "async_sync_bridged_entities") as sync_again:
        await manager.async_reconcile()
    sync_again.assert_not_called()


async def test_show_as_is_the_one_of_the_bridge_sharing_it(
    hass: HomeAssistant, hass_storage: dict[str, Any], ws_client: AppleHomeClient
) -> None:
    """Test Show as is what the bridge sharing an entity uses, with its own options."""
    _set_states(hass)
    first, second = (
        MockConfigEntry(
            domain=DOMAIN,
            data={CONF_NAME: name, CONF_PORT: port},
            options={CONF_RULES: Rules.empty().as_dict()},
        )
        for name, port in (("First", 21063), ("Second", 21064))
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        first.entry_id,
        {first.entry_id: ["switch.fountain"], second.entry_id: ["switch.fountain"]},
        management=MANAGEMENT_MANUAL,
        entity_config={"switch.fountain": {CONF_TYPE: TYPE_OUTLET}},
        entity_config_overrides={
            first.entry_id: {"switch.fountain": {CONF_TYPE: TYPE_VALVE}}
        },
    )
    await async_setup_homekit(hass)

    info = (await ws_client.command(type="homekit/entities"))["switch.fountain"]

    assert info["entry_id"] == first.entry_id
    assert info["show_as"] == TYPE_VALVE


async def test_catalog_sent_again_when_support_changes(
    hass: HomeAssistant, ws_client: AppleHomeClient, freezer: FrozenDateTimeFactory
) -> None:
    """Test an open page hears when HomeKit starts supporting an entity.

    Ordinary state changes do not send the catalog again.
    """
    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("media_player.speaker", STATE_UNAVAILABLE)
    legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["media_player"]}).add_to_hass(
        hass
    )
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    subscription = await ws_client.subscribe()

    def _unsupported(event: dict[str, Any]) -> list[str]:
        return next(
            domain
            for domain in event["catalog"]["domains"]
            if domain["id"] == "media_player"
        )["unsupported_entities"]

    assert _unsupported(await ws_client.event(subscription)) == ["media_player.speaker"]

    hass.states.async_set("media_player.speaker", "playing", SPEAKER)
    await async_reconcile(hass, freezer)

    [update] = [
        event
        for event in await ws_client.received_events(subscription)
        if "catalog" in event
    ]
    assert _unsupported(update) == []

    hass.states.async_set("light.kitchen", "on", {"brightness": 100})
    hass.states.async_set("media_player.speaker", "paused", SPEAKER)
    await async_reconcile(hass, freezer)

    assert all(
        "catalog" not in event
        for event in await ws_client.received_events(subscription)
    )


async def test_store_survives_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
) -> None:
    """Test the stored entities and the rules of the entry are used as they are."""
    _set_states(hass)
    bridge = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "First", CONF_PORT: 21063},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    bridge.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id,
        {bridge.entry_id: ["light.kitchen"]},
        management=MANAGEMENT_MANUAL,
        dismissed_suggestions=["media_player.tv"],
    )
    await async_setup_homekit(hass)

    overview = await ws_client.overview()
    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen", "light.porch"}
    assert overview["suggestions"] == []


async def test_main_bridge_keeps_its_name_at_start(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
) -> None:
    """Test a main bridge with another name keeps it when Home Assistant starts."""
    _set_states(hass)
    bridge = MockConfigEntry(
        domain=DOMAIN,
        title="Golden Gate bridge",
        data={CONF_NAME: "Golden Gate bridge", CONF_PORT: 21063},
        options={CONF_RULES: Rules().as_dict()},
    )
    bridge.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id, {bridge.entry_id: []}
    )
    hass.set_state(CoreState.not_running)
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        await async_setup_homekit(hass)
        # The bridges start together with Home Assistant
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    reload.assert_not_called()
    assert bridge.title == "Golden Gate bridge"
    assert bridge.data[CONF_NAME] == "Golden Gate bridge"
    assert bridge.state is ConfigEntryState.LOADED
    overview = await ws_client.overview()
    assert overview["bridges"][0]["title"] == "Golden Gate bridge"


async def test_catalog_counts_domains(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
    label_registry: lr.LabelRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the catalog counts entities per domain and place, and which can be shared.

    The TV is paired on its own and a power sensor has no accessory in Apple
    Home, so neither counts in its place.
    """
    ground_floor = floor_registry.async_create("Ground floor")
    kitchen = area_registry.async_create("Kitchen", floor_id=ground_floor.floor_id)
    outside = label_registry.async_create("Outside")
    for domain, object_id in (
        ("light", "kitchen"),
        ("media_player", "tv"),
        ("sensor", "power"),
    ):
        entity = entity_registry.async_get_or_create(
            domain, "demo", object_id, suggested_object_id=object_id
        )
        entity_registry.async_update_entity(
            entity.entity_id, area_id=kitchen.id, labels={outside.label_id}
        )
    _set_states(hass)
    hass.states.async_set("sensor.power", "5", {"device_class": "power"})
    await async_setup_homekit(hass)

    assert (await ws_client.first_event())["catalog"] == snapshot


async def test_trigger_devices(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test listing the devices a bridge can share as buttons and doorbells.

    A device whose triggers all need more input than HomeKit gives, or that
    has none, and a child device, are left out, as the bridge skips them.
    """
    await async_setup_homekit(hass)
    doorbell = _add_device(hass, device_registry, "doorbell")
    bell = _add_device(hass, device_registry, "bell")
    device_registry.async_update_device(bell.id, name_by_user="Back door")
    dial = _add_device(hass, device_registry, "dial")
    _add_device(hass, device_registry, "plain")
    chime = device_registry.async_get_or_create_child(
        config_entry_id=doorbell.config_entry_id,
        identifiers={("test", "chime")},
        parent_device_id=doorbell.id,
    )
    mock_device_triggers(
        hass,
        {
            doorbell.id: [{"event_type": "ring"}],
            bell.id: [{"event_type": "ring"}],
            dial.id: [{}],
            chime.id: [{"event_type": "ring"}],
        },
    )

    result = await ws_client.command(type="homekit/trigger_devices")

    assert result == [
        {"device_id": bell.id, "name": "Back door"},
        {"device_id": doorbell.id, "name": "doorbell"},
    ]


async def test_entry_update_refuses_devices_the_bridge_skips(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a bridge only takes buttons and doorbells it can add.

    With none left, the bridge would ask for the triggers of every device.
    """
    parent = _add_device(hass, device_registry, "doorbell")
    child = device_registry.async_get_or_create_child(
        config_entry_id=parent.config_entry_id,
        identifiers={("test", "child")},
        parent_device_id=parent.id,
    )
    dial = _add_device(hass, device_registry, "dial")
    mock_device_triggers(
        hass,
        {
            parent.id: [{"event_type": "ring"}],
            child.id: [{"event_type": "ring"}],
            dial.id: [{}],
        },
    )
    main = await async_set_up_apple_home(hass, "empty")

    assert (
        await ws_client.error(
            type="homekit/entry/update", entry_id=main, devices=["missing"]
        )
        == "invalid_format"
    )
    assert (
        await ws_client.error(
            type="homekit/entry/update", entry_id=main, devices=[child.id]
        )
        == "invalid_format"
    )
    # Its only trigger needs more than HomeKit gives
    assert (
        await ws_client.error(
            type="homekit/entry/update", entry_id=main, devices=[dial.id]
        )
        == "invalid_format"
    )


@pytest.mark.usefixtures("bridge_size")
async def test_pause_apple_home(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switching Apple Home off stops every bridge and accessory.

    Nothing new may start and announce itself until it is switched on again.
    """
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    # The main bridge, the one added for the fountain, and the TV
    assert len(hass.config_entries.async_entries(DOMAIN)) == 3

    await ws_client.command(type="homekit/set_enabled", enabled=False)
    entries = hass.config_entries.async_entries(DOMAIN)
    # They stay set up, so the integration loads after a restart
    assert all(entry.disabled_by is None for entry in entries)
    assert all(entry.state is ConfigEntryState.LOADED for entry in entries)
    assert all(entry.runtime_data.homekit.status != STATUS_RUNNING for entry in entries)
    overview = await ws_client.overview()
    assert overview["enabled"] is False
    # Its pairing is not known while it does not run
    assert {entry["status"] for entry in overview["bridges"]} == {"paused"}
    assert {entry["status"] for entry in overview["accessories"]} == {"paused"}

    # The added bridge has room for one light, the other waits for a new bridge
    hass.states.async_set("light.hall", "on")
    hass.states.async_set("light.garage", "on")
    await async_reconcile(hass, freezer)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 3

    await ws_client.command(type="homekit/set_enabled", enabled=True)
    await async_reconcile(hass, freezer)
    assert all(entry.runtime_data.homekit.status == STATUS_RUNNING for entry in entries)
    assert (await ws_client.overview())["enabled"] is True
    assert len(hass.config_entries.async_entries(DOMAIN)) == 4


@pytest.mark.parametrize(
    "command",
    [
        pytest.param({"type": "homekit/bridge/create"}, id="bridge_create"),
        pytest.param(
            {"type": "homekit/accessory/create", "entity_id": "lock.front_door"},
            id="accessory_create",
        ),
        pytest.param(
            {
                "type": "homekit/entity/share",
                "entity_id": "lock.front_door",
                "share": True,
            },
            id="entity_share",
        ),
    ],
)
async def test_paused_apple_home_adds_nothing(
    hass: HomeAssistant, ws_client: AppleHomeClient, command: dict[str, Any]
) -> None:
    """Test no bridge or accessory is added while Apple Home is switched off."""
    _set_states(hass)
    hass.states.async_set("lock.front_door", "locked")
    await _set_up_recommended(hass, ws_client)
    await ws_client.command(type="homekit/set_enabled", enabled=False)

    assert await ws_client.error(**command) == "paused"


async def test_paused_apple_home_keeps_rule_changes(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test what to share can change while Apple Home is switched off.

    Nothing announces itself until it is switched on again.
    """
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await ws_client.command(type="homekit/set_enabled", enabled=False)

    await ws_client.command(
        type="homekit/entity/share", entity_id="light.porch", share=False
    )
    assert (await ws_client.overview())["rules"]["never"] == ["light.porch"]
    await ws_client.command(
        type="homekit/entity/share", entity_id="light.porch", share=True
    )

    assert (await ws_client.overview())["rules"]["never"] == []


async def test_commands_need_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test only admins can use the Apple Home commands."""
    await async_setup_homekit(hass)
    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json_auto_id({"type": "homekit/subscribe"})
    response = await client.receive_json()

    assert response["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    ("entity_filter", "paired"),
    [
        pytest.param(
            {CONF_INCLUDE_DOMAINS: ["media_player"]}, "media_player.tv", id="domain"
        ),
        # The first state the filter takes, not the first entity it names
        pytest.param(
            {CONF_INCLUDE_ENTITIES: ["media_player.bedroom_tv", "media_player.tv"]},
            "media_player.tv",
            id="several_named",
        ),
        pytest.param(
            {
                CONF_INCLUDE_DOMAINS: ["media_player"],
                CONF_INCLUDE_ENTITIES: ["media_player.bedroom_tv"],
            },
            "media_player.tv",
            id="named_and_domain",
        ),
        pytest.param(
            {CONF_INCLUDE_ENTITIES: ["media_player.old_tv", "media_player.bedroom_tv"]},
            "media_player.bedroom_tv",
            id="first_named_gone",
        ),
        # Excluding a domain lets it take what it does not name
        pytest.param(
            {
                CONF_INCLUDE_ENTITIES: ["media_player.bedroom_tv"],
                CONF_EXCLUDE_DOMAINS: ["light"],
            },
            "switch.fountain",
            id="named_and_excluded_domain",
        ),
    ],
)
async def test_yaml_accessory_pairs_what_it_paired_before(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_filter: dict[str, list[str]],
    paired: str,
) -> None:
    """Test a YAML accessory keeps pairing the entity it picked at every start."""
    _set_states(hass)
    hass.states.async_set(
        "media_player.bedroom_tv",
        "on",
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 1,
        },
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="TV:21080",
        data={CONF_NAME: "TV", CONF_PORT: 21080},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: [],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
                **entity_filter,
            },
        },
    )
    entry.add_to_hass(hass)
    with patch.object(
        hass.config_entries,
        "async_reload",
        wraps=hass.config_entries.async_reload,
    ) as reload:
        await async_setup_homekit(hass)

    assert entry.options[CONF_FILTER] == {
        CONF_INCLUDE_DOMAINS: [],
        CONF_INCLUDE_ENTITIES: [paired],
        CONF_EXCLUDE_DOMAINS: [],
        CONF_EXCLUDE_ENTITIES: [],
    }
    # It starts with the entity it pinned, without restarting
    reload.assert_not_called()
    driver = entry.runtime_data.homekit.driver
    assert driver is not None
    assert driver.accessory.entity_id == paired
    overview = await ws_client.overview()
    assert overview["accessories"][0]["entry_id"] == entry.entry_id


async def test_yaml_accessory_pinned_before_the_bridges_share(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    """Test a YAML accessory picking by domain keeps its entity off the bridges.

    Otherwise a bridge Home Assistant manages would share it too.
    """
    _set_states(hass)
    rules = Rules(domains=frozenset({"light", "switch"}))
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: rules.as_dict()},
    )
    main.add_to_hass(hass)
    accessory = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="Fountain:21080",
        data={CONF_NAME: "Fountain", CONF_PORT: 21080},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: ["switch"],
                CONF_INCLUDE_ENTITIES: [],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
        },
    )
    accessory.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id, {main.entry_id: ["light.kitchen"]}, rules=rules.as_dict()
    )
    hass.set_state(CoreState.not_running)
    await async_setup_homekit(hass)
    # The accessory and bridges start together with Home Assistant
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    await async_reconcile(hass, freezer)

    assert accessory.options[CONF_FILTER][CONF_INCLUDE_ENTITIES] == ["switch.fountain"]
    assert bridged_entities(hass, main.entry_id) == {"light.kitchen", "light.porch"}


async def test_yaml_bridges_keep_what_they_share(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test bridges YAML imports on the first start are managed by the user.

    A bridge that shares nothing yet stays too.
    """
    _set_states(hass)
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: [
                {
                    CONF_NAME: "First",
                    CONF_PORT: 21063,
                    CONF_FILTER: {CONF_INCLUDE_DOMAINS: ["light"]},
                },
                {
                    CONF_NAME: "Second",
                    CONF_PORT: 21070,
                    CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["switch.later"]},
                },
            ]
        },
    )
    await hass.async_block_till_done()
    await async_reconcile(hass, freezer)

    overview = await ws_client.overview()
    assert overview["management"] == MANAGEMENT_MANUAL
    assert sorted(bridge["name"] for bridge in overview["bridges"]) == [
        "First",
        "Second",
    ]


@pytest.mark.usefixtures("ws_client")
async def test_renamed_entity_follows_on_its_bridge(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a renamed entity replaces its old accessory on the bridge."""
    entity_registry.async_get_or_create(
        "light", "demo", "1", suggested_object_id="lamp"
    )
    hass.states.async_set("light.lamp", "on")
    bridge_id = await async_set_up_apple_home(hass, "recommended")
    assert bridged_entities(hass, bridge_id) == {"light.lamp"}

    entity_registry.async_update_entity(
        "light.lamp", new_entity_id="light.reading_lamp"
    )
    hass.states.async_remove("light.lamp")
    hass.states.async_set("light.reading_lamp", "on")
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge_id) == {"light.reading_lamp"}


@pytest.mark.usefixtures("bridge_size")
async def test_renamed_entity_stays_on_its_bridge(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a renamed entity stays on its bridge, though another has room.

    The Apple Home app knows its accessory on that bridge.
    """
    entity_registry.async_get_or_create(
        "switch", "demo", "fountain", suggested_object_id="fountain"
    )
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    assert bridged_entities(hass, extra) == {"switch.fountain"}
    entity_registry.async_remove("light.porch")
    hass.states.async_remove("light.porch")
    await async_reconcile(hass, freezer)

    entity_registry.async_update_entity(
        "switch.fountain", new_entity_id="switch.garden_fountain"
    )
    hass.states.async_remove("switch.fountain")
    hass.states.async_set("switch.garden_fountain", "off")
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, main) == {"light.kitchen"}
    assert bridged_entities(hass, extra) == {"switch.garden_fountain"}


async def test_renamed_entity_keeps_its_exception(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a renamed entity that is always shared stays shared."""
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "empty")
    await ws_client.command(
        type="homekit/entity/share", entity_id="light.porch", share=True
    )

    entity_registry.async_update_entity(
        "light.porch", new_entity_id="light.front_porch"
    )
    hass.states.async_remove("light.porch")
    hass.states.async_set("light.front_porch", "on")
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, main) == {"light.front_porch"}
    assert (await ws_client.overview())["rules"]["always"] == ["light.front_porch"]


async def test_changing_a_yaml_bridge_keeps_its_yaml_identity(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a bridge YAML imported keeps the name and port YAML gave it.

    Imports from before these were stored would otherwise be imported again
    once both change.
    """
    _set_states(hass)
    bridge = legacy_bridge(
        "Living room", 21063, {CONF_INCLUDE_DOMAINS: ["light"]}, source=SOURCE_IMPORT
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)

    await ws_client.command(
        type="homekit/entry/update",
        entry_id=bridge.entry_id,
        name="Lounge",
        port=21064,
    )

    assert (
        await async_import_new_bridges_from_yaml(
            hass, {DOMAIN: [{CONF_NAME: "Living room", CONF_PORT: 21063}]}
        )
        == set()
    )
    assert hass.config_entries.async_entries(DOMAIN) == [bridge]


async def test_yaml_bridge_with_new_name_and_port_is_reported(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a YAML bridge only the place of an entry matches is reported.

    It can be that bridge renamed, or a new one where one was removed.
    """
    bridge = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        data={CONF_NAME: "Living room", CONF_PORT: 21063, "index": 0},
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)

    config = {DOMAIN: [{CONF_NAME: "Lounge", CONF_PORT: 21064}]}
    assert await async_import_new_bridges_from_yaml(hass, config) == {"ambiguous"}
    assert hass.config_entries.async_entries(DOMAIN) == [bridge]
    # The issue does not name the bridge
    assert "Could not import the bridge Lounge from YAML" in caplog.text
    # Not taken as imported, so it is reported until the user resolves it
    assert await async_import_new_bridges_from_yaml(hass, config) == {"ambiguous"}


async def test_yaml_bridge_after_a_removed_one_is_imported(
    hass: HomeAssistant,
) -> None:
    """Test a new YAML bridge in the place of one that moved up is imported.

    The bridge that moved is found by its name, so its old place is free.
    """
    for index, name in enumerate(("First", "Second")):
        MockConfigEntry(
            domain=DOMAIN,
            source=SOURCE_IMPORT,
            title=name,
            data={CONF_NAME: name, CONF_PORT: 21063 + index, "index": index},
        ).add_to_hass(hass)
    await async_setup_homekit(hass)

    assert (
        await async_import_new_bridges_from_yaml(
            hass,
            {
                DOMAIN: [
                    {CONF_NAME: "Second", CONF_PORT: 21064},
                    {CONF_NAME: "Third", CONF_PORT: 21065},
                ]
            },
        )
        == set()
    )
    await hass.async_block_till_done()
    assert [entry.title for entry in hass.config_entries.async_entries(DOMAIN)] == [
        "First",
        "Second",
        "Third:21065",
    ]


async def test_entity_added_by_one_of_its_bridges(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test an entity two bridges share counts as shared when one added it."""
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["light.porch"]})
    first.add_to_hass(hass)
    second = legacy_bridge("Second", 21070, {CONF_INCLUDE_ENTITIES: ["light.porch"]})
    second.add_to_hass(hass)

    def _get_accessory(*args: Any) -> HomeAccessory | None:
        if args[1].state.port == 21063:
            raise ValueError("No accessory")
        return get_accessory(*args)

    with patch("homeassistant.components.homekit.get_accessory", _get_accessory):
        await async_setup_homekit(hass)

    entities = await ws_client.command(type="homekit/entities")
    assert entities["light.porch"]["kind"] == "bridge"
    assert entities["light.porch"]["entry_id"] == second.entry_id
    assert entities["light.porch"]["entry_ids"] == [first.entry_id, second.entry_id]


async def test_accessory_not_added_changes_nothing(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test an accessory that is not added leaves its bridge as it was."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)

    async def _abort(
        flow: HomeKitConfigFlow, _data: dict[str, Any]
    ) -> ConfigFlowResult:
        return flow.async_abort(reason="port_name_in_use")

    with patch.object(HomeKitConfigFlow, "async_step_accessory", _abort):
        assert (
            await ws_client.error(
                type="homekit/accessory/create", entity_id="media_player.tv"
            )
            == "port_name_in_use"
        )

    assert Rules.from_dict(bridge.options[CONF_RULES]).always == ("media_player.tv",)
    assert bridged_entities(hass, bridge.entry_id) == {"media_player.tv"}


async def test_entity_the_bridge_cannot_add(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test an entity the bridge fails to add is not reported as shared."""
    _set_states(hass)

    def _get_accessory(*args: Any) -> HomeAccessory | None:
        if args[2].entity_id == "light.porch":
            raise ValueError("No accessory")
        return get_accessory(*args)

    with patch("homeassistant.components.homekit.get_accessory", _get_accessory):
        main = await async_set_up_apple_home(hass, "recommended")

    overview = await ws_client.overview()
    assert overview["bridges"][0]["not_added"] == ["light.porch"]
    entities = await ws_client.command(type="homekit/entities")
    assert entities["light.porch"]["kind"] == "not_added"
    assert entities["light.kitchen"]["kind"] == "bridge"
    assert bridged_entities(hass, main) == {"light.kitchen", "switch.fountain"}


async def test_merging_reports_duplicates(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test merging bridges tells which entities lose their second accessory."""
    _set_states(hass)
    legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]}).add_to_hass(hass)
    legacy_bridge(
        "Second", 21070, {CONF_INCLUDE_ENTITIES: ["light.kitchen", "switch.fountain"]}
    ).add_to_hass(hass)
    await async_setup_homekit(hass)

    preview = await ws_client.command(
        type="homekit/management/preview", management="auto"
    )

    assert preview["removed_duplicates"] == ["light.kitchen"]


@pytest.mark.usefixtures("bridge_size")
async def test_merging_moves_trigger_devices(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the buttons and doorbells of a merged bridge move where they fit."""
    _set_states(hass)
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    doorbell = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "doorbell")}
    )
    main = legacy_bridge("Main", 21063, {CONF_INCLUDE_ENTITIES: ["light.none"]})
    other = legacy_bridge("Other", 21070, {CONF_INCLUDE_ENTITIES: ["light.porch"]})
    main.add_to_hass(hass)
    other.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        other, options={**other.options, "devices": [doorbell.id]}
    )
    await async_setup_homekit(hass)

    await ws_client.command(type="homekit/management/set", management="auto")

    assert hass.config_entries.async_get_entry(other.entry_id) is None
    assert main.options["devices"] == [doorbell.id]
    assert bridged_entities(hass, main.entry_id) == {"light.porch"}


async def test_accessory_takes_its_options_along(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test an entity paired on its own keeps the options it had."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="media_player.tv",
        changes={"name": "Telly"},
    )

    accessory = (
        await ws_client.command(
            type="homekit/accessory/create", entity_id="media_player.tv"
        )
    )["entry_id"]

    entry = hass.config_entries.async_get_entry(accessory)
    assert entry is not None
    assert _entity_config(hass) == {"media_player.tv": {"name": "Telly"}}
    driver = entry.runtime_data.homekit.driver
    assert driver is not None
    assert driver.accessory.display_name == "Telly"


async def test_options_set_before_sharing_are_used(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test options set before an entity is shared apply on the bridge that takes it."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="switch.fountain",
        changes={"type": "sprinkler"},
    )

    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second,
        rules=Rules(domains=frozenset({"switch"})).as_dict(),
    )

    second_entry = hass.config_entries.async_get_entry(second)
    assert second_entry is not None
    bridge = second_entry.runtime_data.homekit.bridge
    assert bridge is not None
    assert [type(acc).__name__ for acc in bridge.accessories.values()] == [
        "ValveSwitch"
    ]


@pytest.mark.usefixtures("ws_client")
async def test_entity_with_late_state_joins_its_bridge(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity of a running bridge is added once its state appears."""
    entity_registry.async_get_or_create(
        "light", "demo", "late", suggested_object_id="late"
    )
    hass.states.async_set("light.kitchen", "on")
    bridge = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "First", CONF_PORT: 21063},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    bridge.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id,
        {bridge.entry_id: ["light.kitchen", "light.late"]},
        known_suggestions=[],
    )
    await async_setup_homekit(hass)
    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen"}

    hass.states.async_set("light.late", "on")
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen", "light.late"}


async def test_stop_sharing_an_accessory_without_bridges(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a setup with only accessories can stop sharing one of them."""
    _set_states(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="TV:21080",
        data={CONF_NAME: "TV", CONF_PORT: 21080},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: ["media_player.tv"],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
        },
    )
    entry.add_to_hass(hass)
    await async_setup_homekit(hass)

    await ws_client.command(
        type="homekit/entity/share", entity_id="media_player.tv", share=False
    )

    assert hass.config_entries.async_get_entry(entry.entry_id) is None


@pytest.mark.usefixtures("bridge_size")
@pytest.mark.parametrize(
    "devices",
    [
        pytest.param([], id="none"),
        # The bridge skips it, so it takes no room
        pytest.param(["deleted_device"], id="deleted"),
    ],
)
async def test_buttons_need_room_on_the_bridge(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    devices: list[str],
) -> None:
    """Test buttons and doorbells are refused when the bridge is full.

    The entities on it stay, so a button would not fit and silently be missing.
    """
    _set_states(hass)
    doorbell = _add_device(hass, device_registry, "doorbell")
    mock_device_triggers(hass, {doorbell.id: [{"event_type": "ring"}]})
    await async_setup_homekit(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "devices": devices}
    )
    await hass.async_block_till_done()
    await async_reconcile(hass, freezer)
    assert len(bridged_entities(hass, main)) == 2

    assert (
        await ws_client.error(
            type="homekit/entry/update", entry_id=main, devices=[doorbell.id]
        )
        == "bridge_full"
    )
    assert entry.options.get("devices", []) == devices


@pytest.mark.usefixtures("bridge_size")
async def test_merged_bridge_takes_its_repairs_along(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge removed when Home Assistant takes over loses its repairs."""
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    assert issue_registry.async_get_issue(DOMAIN, f"new_bridge_to_pair_{extra}")
    await ws_client.command(type="homekit/management/set", management="manual")
    entity_registry.async_remove("light.porch")
    hass.states.async_remove("light.porch")
    await async_reconcile(hass, freezer)

    await ws_client.command(type="homekit/management/set", management="auto")

    assert hass.config_entries.async_get_entry(extra) is None
    assert not issue_registry.async_get_issue(DOMAIN, f"new_bridge_to_pair_{extra}")


@pytest.mark.usefixtures("bridge_size")
async def test_paired_extra_bridge_stays_when_empty(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an empty bridge Home Assistant added stays once it is paired.

    Removing it would leave a bridge in the Apple Home app that does not respond.
    """
    entity_registry.async_get_or_create(
        "switch", "demo", "fountain", suggested_object_id="fountain"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    entry = hass.config_entries.async_get_entry(extra)
    assert entry is not None
    driver = entry.runtime_data.homekit.driver
    assert driver is not None
    driver.state.paired_clients[UUID(int=1)] = b"key"

    entity_registry.async_remove("switch.fountain")
    hass.states.async_remove("switch.fountain")
    await async_reconcile(hass, freezer)

    assert hass.config_entries.async_get_entry(extra) is entry
    assert "no longer shares switch.fountain, which is gone" in caplog.text


async def test_unregistered_entity_keeps_its_bridge_while_unloaded(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity without a registry entry keeps its place while it has no state.

    Nothing tells whether it is gone or only unloaded.
    """
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)

    hass.states.async_remove("light.porch")
    await async_reconcile(hass, freezer)

    assert "light.porch" in hass.data[DATA_MANAGER].data.bridges[main]


async def test_legacy_bridges_wait_for_start(hass: HomeAssistant) -> None:
    """Test legacy bridges are converted once Home Assistant has started."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    hass.set_state(CoreState.starting)
    await async_setup_homekit(hass)

    assert CONF_RULES not in bridge.options

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    assert CONF_RULES in bridge.options


async def test_legacy_bridge_keeps_entities_not_loaded_yet(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a legacy bridge keeps an entity it had an accessory for, not loaded yet.

    Its integration may still retry setting up when Home Assistant starts.
    """
    entity_registry.async_get_or_create(
        "lock", "test", "front_door", suggested_object_id="front_door"
    )
    hass.states.async_set("light.kitchen", "on")
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light", "lock"]})
    bridge.add_to_hass(hass)
    hass_storage[f"{DOMAIN}.{bridge.entry_id}.aids"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{bridge.entry_id}.aids",
        "data": {"allocations": {"test.lock.front_door": 2}},
    }
    await async_setup_homekit(hass)

    hass.states.async_set("lock.front_door", "locked")
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == {
        "light.kitchen",
        "lock.front_door",
    }


async def test_legacy_duplicate_of_an_accessory_stays_on_its_bridge(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a TV that is on a bridge and paired on its own keeps both."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        title="TV",
        data={CONF_NAME: "TV", CONF_PORT: 21080},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: ["media_player.tv"],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
        },
    ).add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, bridge.entry_id) == {"media_player.tv"}


async def test_removing_on_one_bridge_keeps_the_others(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing what a bridge no longer shares leaves other bridges alone.

    Another bridge whose rules pick a removed entity does not take it either.
    """
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge("Second", 21070, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second.entry_id,
        rules=Rules(domains=frozenset({"light"}), always=("light.kitchen",)).as_dict(),
    )

    await ws_client.command(
        type="homekit/rules/update",
        entry_id=first.entry_id,
        rules=Rules(domains=frozenset({"switch"})).as_dict(),
        unmatched="remove",
    )
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, first.entry_id) == {"switch.fountain"}
    assert bridged_entities(hass, second.entry_id) == {"light.kitchen"}


async def test_switching_off_an_accessory_keeps_it_off_bridges(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switching off an entity paired on its own does not bridge it instead."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    await ws_client.command(type="homekit/accessory/create", entity_id="light.porch")
    assert "light.porch" not in bridged_entities(hass, main)

    await ws_client.command(
        type="homekit/entity/share", entity_id="light.porch", share=False
    )
    await async_reconcile(hass, freezer)

    assert "light.porch" not in bridged_entities(hass, main)
    assert (await ws_client.overview())["rules"]["never"] == ["light.porch"]


async def test_accessory_created_once_for_requests_at_once(
    hass: HomeAssistant,
) -> None:
    """Test two requests at once pair an entity on its own only once."""
    _set_states(hass)
    await async_setup_homekit(hass)
    await async_set_up_apple_home(hass, "empty")
    manager = hass.data[DATA_MANAGER]
    async_init = hass.config_entries.flow.async_init

    async def _async_init(*args: Any, **kwargs: Any) -> ConfigFlowResult:
        # Loading the flow handler can yield, letting the other request in
        await asyncio.sleep(0)
        return await async_init(*args, **kwargs)

    with patch.object(hass.config_entries.flow, "async_init", _async_init):
        first, second = await asyncio.gather(
            manager.async_create_accessory_entry("media_player.tv"),
            manager.async_create_accessory_entry("media_player.tv"),
        )
    await hass.async_block_till_done()

    assert first is second
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


async def test_bridge_retries_entity_after_its_options_change(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test changing an entity's options tries adding it again if it failed."""
    _set_states(hass)

    def _get_accessory(*args: Any) -> HomeAccessory | None:
        if args[2].entity_id == "light.porch" and "name" not in args[4]:
            raise ValueError("No accessory")
        return get_accessory(*args)

    with patch("homeassistant.components.homekit.get_accessory", _get_accessory):
        main = await async_set_up_apple_home(hass, "recommended")
        assert "light.porch" not in bridged_entities(hass, main)

        await ws_client.command(
            type="homekit/entity_config/update",
            entity_id="light.porch",
            changes={"name": "Porch lamp"},
        )
        await hass.async_block_till_done()

    assert "light.porch" in bridged_entities(hass, main)


async def test_renamed_entity_keeps_its_options_and_accessory(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a rename moves the entity's options, and what its accessory pairs."""
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    entity_registry.async_get_or_create(
        "media_player", "demo", "tv", suggested_object_id="tv"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="light.porch",
        changes={"name": "Porch lamp"},
    )

    for old, new in (
        ("light.porch", "light.front_porch"),
        ("media_player.tv", "media_player.living_room_tv"),
    ):
        state = hass.states.get(old)
        assert state is not None
        entity_registry.async_update_entity(old, new_entity_id=new)
        hass.states.async_remove(old)
        hass.states.async_set(new, state.state, state.attributes)
    await async_reconcile(hass, freezer)

    assert _entity_config(hass) == {"light.front_porch": {"name": "Porch lamp"}}
    overview = await ws_client.overview()
    assert [acc["entity_id"] for acc in overview["accessories"]] == [
        "media_player.living_room_tv"
    ]


async def test_new_accessory_repair_follows_a_rename(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the repair for a new lock follows it when renamed."""
    hass.states.async_set("lock.front_door", "locked")
    await async_setup_homekit(hass)
    await async_set_up_apple_home(hass, "empty")
    await async_reconcile(hass, freezer)
    entity_registry.async_get_or_create(
        "lock", "demo", "back", suggested_object_id="back_door"
    )
    hass.states.async_set("lock.back_door", "locked")
    await async_reconcile(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.back_door")

    entity_registry.async_update_entity(
        "lock.back_door", new_entity_id="lock.garden_door"
    )
    hass.states.async_remove("lock.back_door")
    hass.states.async_set("lock.garden_door", "locked")
    await async_reconcile(hass, freezer)

    assert not issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.back_door")
    assert issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.garden_door")


async def test_new_accessory_repairs_go_with_the_last_bridge(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing the last bridge removes the repairs about new locks."""
    hass.states.async_set("lock.front_door", "locked")
    await async_setup_homekit(hass)
    bridge = await async_set_up_apple_home(hass, "empty")
    await async_reconcile(hass, freezer)
    hass.states.async_set("lock.back_door", "locked")
    await async_reconcile(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.back_door")

    await hass.config_entries.async_remove(bridge)
    await async_reconcile(hass, freezer)

    assert not issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.back_door")


async def test_yaml_accessory_matching_nothing_warns(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a YAML accessory whose filter matches nothing says so."""
    MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="TV:21080",
        data={CONF_NAME: "TV", CONF_PORT: 21080},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: ["media_player"],
                CONF_INCLUDE_ENTITIES: [],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
        },
    ).add_to_hass(hass)

    await async_setup_homekit(hass)

    assert "pairs no entity, nothing matches its filter" in caplog.text


async def test_yaml_bridge_matches_one_entry(hass: HomeAssistant) -> None:
    """Test two YAML bridges that match the same entry import the second.

    Its import then reports the clash, instead of the YAML seeming imported.
    """
    bridge = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title="Old",
        data={CONF_NAME: "Old", CONF_PORT: 21063, "index": 0},
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)

    assert await async_import_new_bridges_from_yaml(
        hass,
        {
            DOMAIN: [
                {CONF_NAME: "Old", CONF_PORT: 21064},
                {CONF_NAME: "New", CONF_PORT: 21063},
            ]
        },
    ) == {"port_name_in_use"}
    assert hass.config_entries.async_entries(DOMAIN) == [bridge]


async def test_yaml_bridge_imported_once_also_when_deleted(hass: HomeAssistant) -> None:
    """Test a YAML bridge is not imported again after its entry is deleted."""
    await async_setup_homekit(hass)
    config = {DOMAIN: [{CONF_NAME: "Lounge", CONF_PORT: 21070}]}
    assert await async_import_new_bridges_from_yaml(hass, config) == set()
    await hass.async_block_till_done()
    [entry] = hass.config_entries.async_entries(DOMAIN)
    await hass.config_entries.async_remove(entry.entry_id)

    assert await async_import_new_bridges_from_yaml(hass, config) == set()
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_bridged_camera_keeps_its_stream_on_its_own(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a camera that was bridged without options keeps them when paired alone.

    New cameras copy their stream instead; this one did not before.
    """
    hass.states.async_set("camera.porch", "idle")
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["camera.porch"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)

    accessory = (
        await ws_client.command(
            type="homekit/accessory/create", entity_id="camera.porch"
        )
    )["entry_id"]

    entry = hass.config_entries.async_get_entry(accessory)
    assert entry is not None
    assert "entity_config" not in {**entry.data, **entry.options}


async def test_entity_leaves_its_bridge_once_its_state_goes(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity removed from the registry leaves once its state is gone too.

    Its state is removed after the registry entry, so a reconcile can run between.
    """
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    entity_registry.async_remove("light.porch")
    await async_reconcile(hass, freezer)

    hass.states.async_remove("light.porch")
    await async_reconcile(hass, freezer)

    assert "light.porch" not in hass.data[DATA_MANAGER].data.bridges[main]


async def test_stop_sharing_removes_every_copy(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test switching off a TV that is paired on its own and bridged removes both."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    accessory = MockConfigEntry(
        domain=DOMAIN,
        title="TV",
        data={CONF_NAME: "TV", CONF_PORT: 21080},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: ["media_player.tv"],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
        },
    )
    accessory.add_to_hass(hass)
    await async_setup_homekit(hass)

    await ws_client.command(
        type="homekit/entity/share", entity_id="media_player.tv", share=False
    )
    await async_reconcile(hass, freezer)

    assert hass.config_entries.async_get_entry(accessory.entry_id) is None
    assert bridged_entities(hass, bridge.entry_id) == set()


async def test_disabled_bridge_takes_no_new_entities(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new entity goes to a running bridge, not a disabled one."""
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge("Second", 21070, {CONF_INCLUDE_DOMAINS: ["light"]})
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    # The main bridge takes what no other bridge picks, so the first goes first
    await ws_client.command(
        type="homekit/entry/update", entry_id=second.entry_id, main=True
    )
    await hass.config_entries.async_set_disabled_by(
        first.entry_id, ConfigEntryDisabler.USER
    )

    hass.states.async_set("light.garage", "on")
    await async_reconcile(hass, freezer)

    manager = hass.data[DATA_MANAGER]
    assert "light.garage" not in manager.data.bridges[first.entry_id]
    assert "light.garage" in bridged_entities(hass, second.entry_id)


async def test_rename_updates_linked_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a camera keeps its motion sensor when the sensor is renamed."""
    entity_registry.async_get_or_create(
        "binary_sensor", "demo", "motion", suggested_object_id="porch_motion"
    )
    hass.states.async_set("camera.porch", "idle")
    hass.states.async_set("binary_sensor.porch_motion", "off")
    accessory = MockConfigEntry(
        domain=DOMAIN,
        title="Porch",
        data={CONF_NAME: "Porch", CONF_PORT: 21080},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: ["camera.porch"],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
            "entity_config": {
                "camera.porch": {"linked_motion_sensor": "binary_sensor.porch_motion"}
            },
        },
    )
    accessory.add_to_hass(hass)
    await async_setup_homekit(hass)

    entity_registry.async_update_entity(
        "binary_sensor.porch_motion", new_entity_id="binary_sensor.front_motion"
    )
    await async_reconcile(hass, freezer)

    assert _entity_config(hass) == {
        "camera.porch": {"linked_motion_sensor": "binary_sensor.front_motion"}
    }


async def test_rename_keeps_accessory_id_kept_by_entity(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity bridged before it had a unique ID keeps its accessory ID.

    Its ID was stored by entity ID, which a rename changes.
    """
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    bridge = entry.runtime_data.homekit.bridge
    assert bridge is not None
    aid = next(
        aid for aid, acc in bridge.accessories.items() if acc.entity_id == "light.porch"
    )
    # The state is in the way of the registry entry taking the same entity ID
    hass.states.async_remove("light.porch")
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    hass.states.async_set("light.porch", "on")

    entity_registry.async_update_entity(
        "light.porch", new_entity_id="light.front_porch"
    )
    hass.states.async_remove("light.porch")
    hass.states.async_set("light.front_porch", "on")
    await async_reconcile(hass, freezer)

    aid_storage = entry.runtime_data.homekit.aid_storage
    assert aid_storage.get_or_allocate_aid_for_entity_id("light.front_porch") == aid


@pytest.mark.usefixtures("bridge_size")
async def test_removed_bridge_leaves_options_to_its_entities(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test entities of a removed bridge keep their options where they go next."""
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="switch.fountain",
        changes={"type": "sprinkler"},
    )

    await hass.config_entries.async_remove(extra)
    await async_reconcile(hass, freezer)

    manager = hass.data[DATA_MANAGER]
    [holder] = [
        entry_id
        for entry_id, entities in manager.data.bridges.items()
        if "switch.fountain" in entities
    ]
    entry = hass.config_entries.async_get_entry(holder)
    assert entry is not None
    assert _entity_config(hass)["switch.fountain"] == {"type": "sprinkler"}


@pytest.mark.usefixtures("freezer")
async def test_legacy_bridge_starts_once_converted(hass: HomeAssistant) -> None:
    """Test a legacy bridge waits for its conversion to start, with its accessories."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    loading = asyncio.Event()
    release = asyncio.Event()
    initialize = AccessoryAidStorage.async_initialize

    async def _slow_storage(storage: AccessoryAidStorage) -> None:
        loading.set()
        await release.wait()
        await initialize(storage)

    hass.set_state(CoreState.not_running)
    with patch.object(AccessoryAidStorage, "async_initialize", _slow_storage):
        await async_setup_homekit(hass)
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        # The conversion reads the IDs of what the bridge paired
        async with asyncio.timeout(5):
            await loading.wait()

        assert bridge.runtime_data.homekit.status == STATUS_READY

        release.set()
        await hass.async_block_till_done()

    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen", "light.porch"}


async def test_unpair_action_updates_the_page(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test removing the pairings outside the page still shows on it."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    homekit = entry.runtime_data.homekit
    assert homekit.driver is not None
    homekit.driver.state.paired_clients[UUID(int=1)] = b"key"
    homekit.driver.state.client_properties[UUID(int=1)] = {}
    # Nothing else is left to send the page
    await async_reconcile(hass, freezer)
    await async_notify(hass, freezer)
    subscription = await ws_client.subscribe()
    event = await ws_client.event(subscription)
    assert event["overview"]["bridges"][0]["paired"] is True

    homekit.async_unpair()
    await async_notify(hass, freezer)

    event = await ws_client.event(subscription)
    assert event["overview"]["bridges"][0]["paired"] is False


async def test_yaml_added_to_a_managed_setup_keeps_its_rules(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a YAML bridge added to a setup Home Assistant manages keeps its filter.

    The user manages the bridges from then on, so the main bridge's rules
    do not send other entities to it.
    """
    _set_states(hass)
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Home Assistant", CONF_PORT: 21063},
        options={CONF_RULES: Rules().as_dict()},
    )
    main.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id, {main.entry_id: ["light.kitchen", "light.porch"]}
    )
    await async_setup_homekit(hass)

    await async_import_new_bridges_from_yaml(
        hass,
        {
            DOMAIN: [
                {
                    CONF_NAME: "Garden",
                    CONF_PORT: 21070,
                    CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["switch.fountain"]},
                }
            ]
        },
    )
    await hass.async_block_till_done()
    await async_reconcile(hass, freezer)

    assert (await ws_client.overview())["management"] == MANAGEMENT_MANUAL
    garden = next(
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.entry_id != main.entry_id
    )
    assert Rules.from_dict(garden.options[CONF_RULES]).always == ("switch.fountain",)


async def test_new_lock_is_new_again_after_a_reload(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new lock whose state went for a while is asked about again."""
    hass.states.async_set("lock.front_door", "locked")
    await async_setup_homekit(hass)
    await async_set_up_apple_home(hass, "empty")
    await async_reconcile(hass, freezer)
    hass.states.async_set("lock.back_door", "locked")
    await async_reconcile(hass, freezer)
    hass.states.async_remove("lock.back_door")
    await async_reconcile(hass, freezer)
    assert not issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.back_door")

    hass.states.async_set("lock.back_door", "locked")
    await async_reconcile(hass, freezer)

    assert issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.back_door")


async def test_stopped_sharing_raises_no_new_accessory_repair(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a TV shared before Apple Home is not new once it stops being shared."""
    _set_states(hass)
    bridge = legacy_bridge(
        "First", 21063, {CONF_INCLUDE_ENTITIES: ["light.kitchen", "media_player.tv"]}
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    await ws_client.command(
        type="homekit/entity/share", entity_id="media_player.tv", share=False
    )
    await async_reconcile(hass, freezer)

    assert "media_player.tv" not in bridged_entities(hass, bridge.entry_id)
    assert not issue_registry.async_get_issue(DOMAIN, "new_accessory_media_player.tv")


async def test_bridged_copy_stays_until_the_accessory_runs(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test pairing a bridged TV on its own keeps it bridged until the accessory runs.

    It leaves the bridge once the accessory starts, also when that is late.
    """
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)

    with (
        patch.object(HomeKit, "async_start"),
        patch.object(AppleHomeManager, "async_wait_running", return_value=False),
    ):
        result = await ws_client.command(
            type="homekit/accessory/create", entity_id="media_player.tv"
        )
    assert bridged_entities(hass, bridge.entry_id) == {"media_player.tv"}

    accessory = hass.config_entries.async_get_entry(result["entry_id"])
    assert accessory is not None
    await accessory.runtime_data.homekit.async_start()
    await hass.async_block_till_done()

    assert bridged_entities(hass, bridge.entry_id) == set()


async def test_move_to_an_accessory_finishes_after_a_restart(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a TV whose accessory did not start before a restart leaves its bridge."""
    _set_states(hass)
    bridge = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "First", CONF_PORT: 21063},
        options={
            CONF_RULES: Rules(
                domains=frozenset(), always=("media_player.tv",)
            ).as_dict()
        },
    )
    bridge.add_to_hass(hass)
    accessory = _legacy_accessory("media_player.tv", 21064)
    accessory.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id,
        {bridge.entry_id: ["media_player.tv"]},
        management=MANAGEMENT_MANUAL,
        pending_moves=[accessory.entry_id],
    )

    hass.set_state(CoreState.not_running)
    await async_setup_homekit(hass)
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    assert bridged_entities(hass, bridge.entry_id) == set()


async def test_move_to_an_accessory_follows_a_rename(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a TV renamed while its move waits for the bridges leaves them."""
    entity_registry.async_get_or_create(
        "media_player", "test", "tv", suggested_object_id="tv"
    )
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    with (
        patch.object(HomeKit, "async_start"),
        patch.object(AppleHomeManager, "async_wait_running", return_value=False),
    ):
        result = await ws_client.command(
            type="homekit/accessory/create", entity_id="media_player.tv"
        )
    accessory = hass.config_entries.async_get_entry(result["entry_id"])
    assert accessory is not None

    # As while the bridges sync
    async with manager._lock:
        await accessory.runtime_data.homekit.async_start()
        await asyncio.sleep(0)
        entity_registry.async_update_entity(
            "media_player.tv", new_entity_id="media_player.living_room"
        )
        # Its state moves along, as the entity writes it under the new ID
        tv = hass.states.get("media_player.tv")
        assert tv is not None
        hass.states.async_remove("media_player.tv")
        hass.states.async_set("media_player.living_room", tv.state, tv.attributes)
        await asyncio.sleep(0)
    await hass.async_block_till_done()

    assert bridged_entities(hass, bridge.entry_id) == set()


async def test_shared_again_links_the_current_sensors(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity shared again links the battery its device has now."""
    main = await async_set_up_apple_home(hass, "empty")
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "fan")}
    )
    _add_device_entity(hass, entity_registry, device, "fan", "fan", None)
    _add_device_entity(
        hass, entity_registry, device, "sensor", "old", SensorDeviceClass.BATTERY
    )
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    bridge = entry.runtime_data.homekit.bridge
    assert bridge is not None

    def _linked_battery() -> str | None:
        [accessory] = [
            acc
            for acc in bridge.accessories.values()
            if acc.entity_id == "fan.test_fan"
        ]
        return accessory.linked_battery_sensor

    await ws_client.command(
        type="homekit/entity/share", entity_id="fan.test_fan", share=True
    )
    await async_reconcile(hass, freezer)
    assert _linked_battery() == "sensor.test_old"
    await ws_client.command(
        type="homekit/entity/share", entity_id="fan.test_fan", share=False
    )
    await async_reconcile(hass, freezer)
    entity_registry.async_remove("sensor.test_old")
    hass.states.async_remove("sensor.test_old")
    _add_device_entity(
        hass, entity_registry, device, "sensor", "new", SensorDeviceClass.BATTERY
    )

    await ws_client.command(
        type="homekit/entity/share", entity_id="fan.test_fan", share=True
    )
    await async_reconcile(hass, freezer)

    assert _linked_battery() == "sensor.test_new"


async def test_missing_trigger_device_takes_no_slot(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    bridge_size: int,
) -> None:
    """Test a deleted device with triggers, or a child device, takes no slot."""
    main = await async_set_up_apple_home(hass, "empty")
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    doorbell = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "doorbell")}
    )
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None

    # The bridge cannot add a child device either
    chime = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={("test", "chime")},
        parent_device_id=doorbell.id,
    )
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, "devices": [doorbell.id, chime.id, "deleted"]},
    )
    await hass.async_block_till_done()

    # The bridge itself and the doorbell take a slot each
    assert hass.data[DATA_MANAGER].capacity(main) == bridge_size - 2


async def test_oldest_bridge_options_win(hass: HomeAssistant) -> None:
    """Test the oldest bridge's options win where bridges from before disagree."""
    _set_states(hass)
    first = legacy_bridge(
        "First",
        21063,
        {CONF_INCLUDE_DOMAINS: ["light"]},
        {"light.porch": {CONF_NAME: "First porch"}},
    )
    first.add_to_hass(hass)
    second = legacy_bridge(
        "Second",
        21070,
        {CONF_INCLUDE_DOMAINS: ["light"]},
        {
            "light.porch": {CONF_NAME: "Second porch"},
            "light.kitchen": {CONF_NAME: "Kitchen"},
        },
    )
    second.add_to_hass(hass)

    await async_setup_homekit(hass)

    assert _entity_config(hass) == {
        "light.porch": {CONF_NAME: "First porch"},
        "light.kitchen": {CONF_NAME: "Kitchen"},
    }
    # Apple Home keeps them from now on
    assert "entity_config" not in first.options
    assert "entity_config" not in second.options


async def test_tv_paired_on_its_own_before_apple_home_is_set_up(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test the entity dialog pairs a TV on its own, which needs no bridge."""
    _set_states(hass)
    await async_setup_homekit(hass)

    info = await ws_client.command(
        type="homekit/entity/share", entity_id="media_player.tv", share=True
    )

    assert info["kind"] == "accessory"


async def test_accessory_removed_on_integrations_page(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity paired on its own is shared on a bridge again once removed."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    accessory = (
        await ws_client.command(
            type="homekit/accessory/create", entity_id="switch.fountain"
        )
    )["entry_id"]
    await async_reconcile(hass, freezer)
    assert "switch.fountain" not in bridged_entities(hass, main)
    # One that never started has no device, whose removal reconciles too
    for device in dr.async_entries_for_config_entry(device_registry, accessory):
        device_registry.async_remove_device(device.id)
    await async_reconcile(hass, freezer)

    await hass.config_entries.async_remove(accessory)
    await async_reconcile(hass, freezer)

    assert "switch.fountain" in bridged_entities(hass, main)


async def test_full_legacy_bridge_keeps_what_it_paired(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a full bridge from before keeps the entity it paired.

    A new entity whose state comes first does not take its place.
    """
    hass.states.async_set("light.kitchen", "on")
    hass.states.async_set("light.porch", "on")
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    hass_storage[f"{DOMAIN}.{bridge.entry_id}.aids"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{bridge.entry_id}.aids",
        "data": {"allocations": {"light.porch": 2}},
    }
    with (
        patch("homeassistant.components.homekit.manager.MAX_DEVICES", 2),
        patch("homeassistant.components.homekit.rules.MAX_DEVICES", 2),
    ):
        await async_setup_homekit(hass)

    assert bridged_entities(hass, bridge.entry_id) == {"light.porch"}


@pytest.mark.parametrize(
    "failing", ["reading_what_it_paired", "converting", "writing_its_rules"]
)
async def test_bridge_failing_to_convert_does_not_start(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
    failing: str,
) -> None:
    """Test a bridge that fails to convert stays off, and the others start.

    Started without its accessories, Apple Home would lose them; as it is,
    the next start tries again.
    """
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge(
        "Second", 21070, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]}
    )
    second.add_to_hass(hass)
    paired = AppleHomeManager._async_paired
    convert = async_rules_from_legacy_config
    write_rules = AppleHomeManager._async_write_bridge_rules

    async def _paired(manager: AppleHomeManager, entry: MockConfigEntry) -> Any:
        if entry is first and failing == "reading_what_it_paired":
            raise ValueError("Unsupported storage version")
        return await paired(manager, entry)

    def _convert(hass: HomeAssistant, config: Any, *args: Any) -> Any:
        if config[CONF_NAME] == "First" and failing == "converting":
            raise ValueError("Unexpected filter")
        return convert(hass, config, *args)

    def _write_rules(manager: AppleHomeManager, entry_id: str, rules: Rules) -> None:
        if entry_id == first.entry_id and failing == "writing_its_rules":
            raise ValueError("Not JSON serializable")
        write_rules(manager, entry_id, rules)

    with (
        patch.object(AppleHomeManager, "_async_paired", _paired),
        patch(
            "homeassistant.components.homekit.manager.async_rules_from_legacy_config",
            _convert,
        ),
        patch.object(AppleHomeManager, "_async_write_bridge_rules", _write_rules),
    ):
        await async_setup_homekit(hass)

    assert "Could not move HomeKit bridge First to Apple Home" in caplog.text
    assert CONF_RULES not in first.options
    assert first.runtime_data.homekit.status == STATUS_READY
    # The page cannot show why it is off, so a repair does
    assert issue_registry.async_get_issue(DOMAIN, f"not_converted_{first.entry_id}")
    assert bridged_entities(hass, second.entry_id) == {"switch.fountain"}


async def test_pausing_keeps_what_was_switched_off_on_its_own(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test pausing and resuming leave an accessory switched off on its own off."""
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    accessory = (await ws_client.overview())["accessories"][0]["entry_id"]
    await hass.config_entries.async_set_disabled_by(accessory, ConfigEntryDisabler.USER)

    await ws_client.command(type="homekit/set_enabled", enabled=False)
    await ws_client.command(type="homekit/set_enabled", enabled=True)

    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    assert entry.runtime_data.homekit.status == STATUS_RUNNING
    assert (
        hass.config_entries.async_get_entry(accessory).disabled_by
        is ConfigEntryDisabler.USER
    )


async def _async_save_ids(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the saves of the accessory IDs, which wait a moment, write."""
    freezer.tick(timedelta(seconds=AID_MANAGER_SAVE_DELAY + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_rename_keeps_accessory_id_on_a_disabled_bridge(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge that is off keeps the accessory ID of a renamed entity."""
    hass.states.async_set("light.kitchen", "on")
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    key = f"{DOMAIN}.{bridge.entry_id}.aids"
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {"allocations": {"light.porch": 2}},
    }
    await async_setup_homekit(hass)
    await hass.config_entries.async_set_disabled_by(
        bridge.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )

    entity_registry.async_update_entity(
        "light.porch", new_entity_id="light.front_porch"
    )
    await _async_save_ids(hass, freezer)

    allocations = hass_storage[key]["data"]["allocations"]
    assert allocations["light.front_porch"] == 2
    assert "light.porch" not in allocations


async def test_deleted_trigger_device_leaves_the_bridge(hass: HomeAssistant) -> None:
    """Test the accessory of a deleted device with triggers goes with the next sync."""
    main = await async_set_up_apple_home(hass, "empty")
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    homekit = entry.runtime_data.homekit
    assert homekit.bridge is not None
    doorbell = MagicMock(spec=HomeAccessory, entity_id=None, device_id="deleted")
    homekit.bridge.accessories[99] = doorbell

    with patch.object(homekit, "_async_shutdown_accessory") as shutdown:
        await homekit.async_sync_bridged_entities()

    assert 99 not in homekit.bridge.accessories
    shutdown.assert_called_once_with(doorbell)


async def test_bridge_switched_to_accessory_mode_leaves_the_bridges(
    hass: HomeAssistant,
) -> None:
    """Test a bridge the options flow switches to accessory mode is no bridge."""
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge(
        "Second", 21070, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]}
    )
    second.add_to_hass(hass)
    await async_setup_homekit(hass)

    hass.config_entries.async_update_entry(
        second, options={**second.options, CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY}
    )
    await hass.async_block_till_done()

    assert second.entry_id not in hass.data[DATA_MANAGER].data.bridges


async def test_options_changed_while_starting_reach_the_accessory(
    hass: HomeAssistant,
) -> None:
    """Test options changed after the accessories were made, while starting, apply."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    release = asyncio.Event()
    aid_storage = AppleHomeManager.async_aid_storage

    async def _slow_storage(
        manager: AppleHomeManager, entry_id: str
    ) -> AccessoryAidStorage:
        await release.wait()
        return await aid_storage(manager, entry_id)

    with (
        patch.object(AppleHomeManager, "async_aid_storage", _slow_storage),
        patch.object(HomeKit, "async_reload_accessories", autospec=True) as reload,
    ):
        hass.async_create_task(hass.config_entries.async_reload(main))
        entry = hass.config_entries.async_get_entry(main)
        assert entry is not None
        for _ in range(10):
            await asyncio.sleep(0)
        assert entry.runtime_data.homekit.status == STATUS_WAIT

        await hass.data[DATA_MANAGER].async_set_entity_config(
            "light.porch", {CONF_NAME: "Porch lamp"}
        )
        release.set()
        await hass.async_block_till_done()

    reload.assert_called_once_with(entry.runtime_data.homekit, {"light.porch"})


async def test_options_flow_saves_all_entity_options(hass: HomeAssistant) -> None:
    """Test what the options flow saves replaces the entity options, also removals."""
    _set_states(hass)
    bridge = legacy_bridge(
        "First",
        21063,
        {CONF_INCLUDE_DOMAINS: ["light"]},
        {
            "light.kitchen": {CONF_NAME: "Kitchen"},
            "light.porch": {CONF_NAME: "Porch"},
        },
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)

    hass.config_entries.async_update_entry(
        bridge,
        options={
            **bridge.options,
            "entity_config": {"light.kitchen": {CONF_NAME: "Kitchen light"}},
        },
    )
    await hass.async_block_till_done()

    assert _entity_config(hass) == {"light.kitchen": {CONF_NAME: "Kitchen light"}}


async def test_legacy_bridge_added_while_running_keeps_what_it_paired(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a bridge from before set up later keeps an entity not loaded yet."""
    entity_registry.async_get_or_create(
        "lock", "test", "front_door", suggested_object_id="front_door"
    )
    hass.states.async_set("light.kitchen", "on")
    await async_setup_homekit(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light", "lock"]})
    bridge.add_to_hass(hass)
    hass_storage[f"{DOMAIN}.{bridge.entry_id}.aids"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{bridge.entry_id}.aids",
        "data": {"allocations": {"test.lock.front_door": 2}},
    }

    await hass.config_entries.async_setup(bridge.entry_id)
    await hass.async_block_till_done()

    assert hass.data[DATA_MANAGER].data.bridges[bridge.entry_id] == [
        "lock.front_door",
        "light.kitchen",
    ]


@pytest.mark.usefixtures("bridge_size")
async def test_extra_bridge_stays_while_it_starts(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty extra bridge stays while it starts, before it knows its pairing."""
    entity_registry.async_get_or_create(
        "switch", "demo", "fountain", suggested_object_id="fountain"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    entry = hass.config_entries.async_get_entry(extra)
    assert entry is not None
    entry.runtime_data.homekit.status = STATUS_WAIT

    entity_registry.async_remove("switch.fountain")
    hass.states.async_remove("switch.fountain")
    await async_reconcile(hass, freezer)

    assert hass.config_entries.async_get_entry(extra) is entry


@pytest.mark.usefixtures("bridge_size")
async def test_extra_bridge_with_a_deleted_device_goes_when_empty(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a deleted device with triggers keeps no extra bridge around."""
    entity_registry.async_get_or_create(
        "switch", "demo", "fountain", suggested_object_id="fountain"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    entry = hass.config_entries.async_get_entry(extra)
    assert entry is not None
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "devices": ["deleted"]}
    )
    await hass.async_block_till_done()

    entity_registry.async_remove("switch.fountain")
    hass.states.async_remove("switch.fountain")
    await async_reconcile(hass, freezer)

    assert hass.config_entries.async_get_entry(extra) is None


@pytest.mark.usefixtures("bridge_size")
async def test_added_bridge_announces_like_the_main_one(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge Home Assistant adds takes the main bridge's network settings."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "empty")
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "advertise_ip": ["10.0.0.2"]}
    )
    await hass.async_block_till_done()

    await ws_client.command(type="homekit/rules/update", rules=Rules().as_dict())
    await async_reconcile(hass, freezer)

    [extra] = [
        other
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != main
    ]
    assert extra.data["advertise_ip"] == ["10.0.0.2"]


@pytest.mark.usefixtures("bridge_size")
async def test_managing_yourself_waits_for_a_bridge_being_added(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test managing the bridges yourself waits for a bridge Home Assistant adds."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "empty")
    manager = hass.data[DATA_MANAGER]
    create = AppleHomeManager.async_create_bridge_entry
    switching: list[asyncio.Task[None]] = []

    async def _create(manager: AppleHomeManager, *args: Any) -> MockConfigEntry:
        switching.append(
            hass.async_create_task(manager.async_set_management(MANAGEMENT_MANUAL))
        )
        for _ in range(10):
            await asyncio.sleep(0)
        assert not switching[0].done()
        return await create(manager, *args)

    with patch.object(AppleHomeManager, "async_create_bridge_entry", _create):
        await ws_client.command(type="homekit/rules/update", rules=Rules().as_dict())
        await async_reconcile(hass, freezer)
        await switching[0]

    assert manager.data.management == MANAGEMENT_MANUAL
    added = [entry_id for entry_id in manager.data.bridges if entry_id != main]
    assert len(added) == 1
    assert hass.config_entries.async_get_entry(added[0]) is not None


@pytest.mark.usefixtures("bridge_size")
async def test_bridge_added_after_every_other_was_removed_goes_away(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge still being added when the user removes every other one is removed again."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "empty")
    create = AppleHomeManager.async_create_bridge_entry

    async def _create(manager: AppleHomeManager, *args: Any) -> MockConfigEntry:
        entry = await create(manager, *args)
        await hass.config_entries.async_remove(main)
        return entry

    with patch.object(AppleHomeManager, "async_create_bridge_entry", _create):
        await ws_client.command(type="homekit/rules/update", rules=Rules().as_dict())
        await async_reconcile(hass, freezer)

    assert hass.config_entries.async_entries(DOMAIN) == []
    assert not [
        issue_id
        for (domain, issue_id) in issue_registry.issues
        if domain == DOMAIN and issue_id.startswith("new_bridge_to_pair")
    ]


async def test_disabled_main_bridge_takes_nothing_when_taking_over(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a disabled main bridge takes no entities when Home Assistant takes over."""
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge(
        "Second", 21070, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]}
    )
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    await hass.config_entries.async_set_disabled_by(
        first.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()

    await ws_client.command(type="homekit/management/set", management="auto")

    assert hass.config_entries.async_get_entry(second.entry_id) is second
    bridges = hass.data[DATA_MANAGER].data.bridges
    assert bridges[first.entry_id] == ["light.kitchen", "light.porch"]
    assert bridges[second.entry_id] == ["switch.fountain"]


async def test_accessory_keeps_the_name_of_home_assistant(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test an accessory named after Home Assistant keeps the name when taking over."""
    _set_states(hass)
    bridge = legacy_bridge("Living room", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    accessory = MockConfigEntry(
        domain=DOMAIN,
        title="Home Assistant",
        data={CONF_NAME: "Home Assistant", CONF_PORT: 21080},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: ["media_player.tv"],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
        },
    )
    accessory.add_to_hass(hass)
    await async_setup_homekit(hass)

    await ws_client.command(type="homekit/management/set", management="auto")

    assert accessory.data[CONF_NAME] == "Home Assistant"
    assert bridge.data[CONF_NAME] == "Living room"


async def test_moved_climate_keeps_its_thermostat(
    hass: HomeAssistant, hass_storage: dict[str, Any], ws_client: AppleHomeClient
) -> None:
    """Test a climate entity a bridge has as a Thermostat stays one when it moves.

    The bridge it goes to has no history for it, so it would pick a HeaterCooler.
    Its own options stay as they are.
    """
    _set_states(hass)
    _set_office_climate(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge("Second", 21070, {CONF_INCLUDE_ENTITIES: ["climate.office"]})
    second.add_to_hass(hass)
    store_aids(hass_storage, second, {"climate.office": 2})
    await async_setup_homekit(hass)

    await ws_client.command(type="homekit/management/set", management="auto")

    assert hass.config_entries.async_get_entry(second.entry_id) is None
    bridge = first.runtime_data.homekit.bridge
    assert bridge is not None
    [accessory] = [
        acc
        for acc in bridge.accessories.values()
        if getattr(acc, "entity_id", None) == "climate.office"
    ]
    assert type(accessory).__name__ == "Thermostat"
    assert "climate.office" not in _entity_config(hass)


async def test_main_bridge_from_before_without_a_name(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a disabled main bridge from before with no stored name takes the name."""
    _set_states(hass)
    first = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        data={CONF_PORT: 21063},
        options={
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: ["light"],
                CONF_INCLUDE_ENTITIES: [],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            }
        },
        disabled_by=ConfigEntryDisabler.USER,
    )
    first.add_to_hass(hass)
    second = legacy_bridge(
        "Second", 21070, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]}
    )
    second.add_to_hass(hass)
    await async_setup_homekit(hass)

    await ws_client.command(type="homekit/management/set", management="auto")

    assert first.data[CONF_NAME] == "Home Assistant"


async def test_main_bridge_reloads_once_when_taking_over(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the main bridge takes its new name and the moved buttons in one go."""
    _set_states(hass)
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    doorbell = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "doorbell")}
    )
    main = legacy_bridge("Main", 21063, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    other = legacy_bridge("Other", 21070, {CONF_INCLUDE_ENTITIES: ["light.porch"]})
    main.add_to_hass(hass)
    other.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        other, options={**other.options, "devices": [doorbell.id]}
    )
    await async_setup_homekit(hass)

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        await ws_client.command(type="homekit/management/set", management="auto")

    assert main.data[CONF_NAME] == "Home Assistant"
    assert main.options["devices"] == [doorbell.id]
    assert [call.args for call in reload.call_args_list] == [(main.entry_id,)]


async def test_bridge_removed_while_it_starts(hass: HomeAssistant) -> None:
    """Test a bridge removed while it starts gives up starting."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    release = asyncio.Event()
    aid_storage = AppleHomeManager.async_aid_storage

    async def _slow_storage(
        manager: AppleHomeManager, entry_id: str
    ) -> AccessoryAidStorage:
        await release.wait()
        return await aid_storage(manager, entry_id)

    with (
        patch.object(AppleHomeManager, "async_aid_storage", _slow_storage),
        patch.object(HomeKit, "_async_register_bridge") as register,
        patch.object(
            HomeKit,
            "_async_stop_accessories",
            autospec=True,
            side_effect=HomeKit._async_stop_accessories,
        ) as stop_accessories,
    ):
        hass.async_create_task(hass.config_entries.async_reload(main))
        entry = hass.config_entries.async_get_entry(main)
        assert entry is not None
        for _ in range(10):
            await asyncio.sleep(0)
        homekit = entry.runtime_data.homekit
        assert homekit.status == STATUS_WAIT

        # Stopping waits for the start to give up
        stop = hass.async_create_task(homekit.async_stop())
        await asyncio.sleep(0)
        assert not stop.done()
        release.set()
        await stop
        await hass.async_block_till_done()

    register.assert_not_called()
    # Its buttons and doorbells let go of their triggers
    stop_accessories.assert_called_once_with(homekit)
    assert homekit.status == STATUS_STOPPED


@pytest.mark.usefixtures("bridge_size")
async def test_failing_to_add_a_bridge_is_logged(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an unexpected error adding a bridge is logged, and the entities wait."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")

    with patch.object(
        AppleHomeManager,
        "async_create_bridge_entry",
        side_effect=RuntimeError("boom"),
    ):
        await ws_client.command(type="homekit/rules/update", rules=Rules().as_dict())
        await async_reconcile(hass, freezer)

    assert "Could not add a bridge for the entities waiting for one" in caplog.text
    assert (await ws_client.overview())["waiting"] == ["switch.fountain"]


async def test_bridge_stopped_while_saving_its_first_start(hass: HomeAssistant) -> None:
    """Test a bridge stopped while it saves its first start does not run."""
    _set_states(hass)

    def _persist(_driver: AccessoryDriver) -> None:
        for entry in hass.config_entries.async_entries(DOMAIN):
            entry.runtime_data.homekit.status = STATUS_STOPPED

    with patch.object(AccessoryDriver, "persist", _persist):
        main = await async_set_up_apple_home(hass, "recommended")

    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    assert entry.runtime_data.homekit.status == STATUS_STOPPED


async def test_bridge_unloaded_while_it_waits_does_not_start(
    hass: HomeAssistant,
) -> None:
    """Test a bridge unloaded while it waits to be converted does not start."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    release = asyncio.Event()
    paired = AppleHomeManager._async_paired

    async def _slow_paired(
        manager: AppleHomeManager, entry: MockConfigEntry
    ) -> list[str]:
        await release.wait()
        return await paired(manager, entry)

    hass.set_state(CoreState.not_running)
    with (
        patch.object(AppleHomeManager, "_async_paired", _slow_paired),
        patch.object(HomeKit, "async_start", autospec=True) as start,
    ):
        await async_setup_homekit(hass)
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        for _ in range(5):
            await asyncio.sleep(0)
        await hass.config_entries.async_unload(bridge.entry_id)

        release.set()
        await hass.async_block_till_done()

    start.assert_not_called()


async def test_paused_apple_home_loads_after_a_restart(
    hass: HomeAssistant, hass_storage: dict[str, Any], ws_client: AppleHomeClient
) -> None:
    """Test Apple Home paused before a restart loads, stays stopped, and resumes."""
    _set_states(hass)
    bridge = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "First", CONF_PORT: 21063},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    bridge.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id,
        {bridge.entry_id: ["light.kitchen"]},
        management=MANAGEMENT_MANUAL,
        paused=True,
    )
    await async_setup_homekit(hass)

    assert (await ws_client.overview())["enabled"] is False
    assert bridge.state is ConfigEntryState.LOADED
    assert bridge.runtime_data.homekit.status != STATUS_RUNNING

    await ws_client.command(type="homekit/set_enabled", enabled=True)

    assert bridge.runtime_data.homekit.status == STATUS_RUNNING
    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen", "light.porch"}


async def test_bridge_reloaded_while_it_waits_starts_once(hass: HomeAssistant) -> None:
    """Test only the setup a bridge has now starts it, after a reload while it waited."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    release = asyncio.Event()
    paired = AppleHomeManager._async_paired

    async def _slow_paired(
        manager: AppleHomeManager, entry: MockConfigEntry
    ) -> list[str]:
        await release.wait()
        return await paired(manager, entry)

    hass.set_state(CoreState.not_running)
    with (
        patch.object(AppleHomeManager, "_async_paired", _slow_paired),
        patch.object(HomeKit, "async_start", autospec=True) as start,
    ):
        await async_setup_homekit(hass)
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        for _ in range(5):
            await asyncio.sleep(0)
        await hass.config_entries.async_reload(bridge.entry_id)

        release.set()
        await hass.async_block_till_done()

    start.assert_called_once_with(bridge.runtime_data.homekit)


@pytest.mark.usefixtures("ws_client")
async def test_second_switch_waits_for_the_first(hass: HomeAssistant) -> None:
    """Test switching back while Home Assistant takes over ends up switched back."""
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    taking_over = asyncio.Event()
    release = asyncio.Event()
    save = AppleHomeStore.async_save

    async def _slow_save(store: AppleHomeStore) -> None:
        taking_over.set()
        await release.wait()
        await save(store)

    with patch.object(AppleHomeStore, "async_save", _slow_save):
        take_over = hass.async_create_task(manager.async_set_management("auto"))
        async with asyncio.timeout(5):
            await taking_over.wait()
        switch_back = hass.async_create_task(manager.async_set_management("manual"))
        release.set()
        await take_over
        await switch_back
    # The bridges the switches reload start while the runtime is still mocked
    await hass.async_block_till_done()

    assert manager.data.management == MANAGEMENT_MANUAL


async def test_bridge_paired_meanwhile_is_not_removed(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test an empty bridge paired while another is removed stays."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")
    manager = hass.data[DATA_MANAGER]
    with patch.object(AppleHomeManager, "_unused_bridges", return_value=[]):
        first = await manager.async_create_bridge_entry(None, Rules.empty())
        second = await manager.async_create_bridge_entry(None, Rules.empty())
        await hass.async_block_till_done()
    remove = hass.config_entries.async_remove

    async def _remove(entry_id: str) -> Any:
        # The other one is paired while this one goes
        driver = second.runtime_data.homekit.driver
        driver.state.paired_clients[UUID(int=1)] = b"key"
        return await remove(entry_id)

    async_create_new_bridge_issue(hass, second)

    with patch.object(hass.config_entries, "async_remove", _remove):
        await manager.async_reconcile()

    assert hass.config_entries.async_get_entry(first.entry_id) is None
    assert hass.config_entries.async_get_entry(second.entry_id) is second
    assert second.entry_id in manager.data.bridges
    # Its pairing reminder stays too
    assert issue_registry.async_get_issue(
        DOMAIN, f"new_bridge_to_pair_{second.entry_id}"
    )


async def test_taking_over_saves_before_removing_bridges(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test the merged assignments are saved before a merged bridge goes."""
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge(
        "Second", 21070, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]}
    )
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    events: list[str] = []
    save = AppleHomeStore.async_save
    remove = hass.config_entries.async_remove

    async def _save(store: AppleHomeStore) -> None:
        events.append("save")
        await save(store)

    async def _remove(entry_id: str) -> Any:
        events.append("remove")
        return await remove(entry_id)

    with (
        patch.object(AppleHomeStore, "async_save", _save),
        patch.object(hass.config_entries, "async_remove", _remove),
    ):
        await ws_client.command(type="homekit/management/set", management="auto")

    assert events[:2] == ["save", "remove"]


async def test_rename_while_taking_over_is_kept(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test an entity renamed while Home Assistant takes over keeps its place.

    It is renamed while the bridges it moves between load, so only the
    move under its new ID is applied.
    """
    entity_registry.async_get_or_create(
        "climate", "demo", "office", suggested_object_id="office"
    )
    _set_states(hass)
    _set_office_climate(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge("Second", 21070, {CONF_INCLUDE_ENTITIES: ["climate.office"]})
    second.add_to_hass(hass)
    store_aids(hass_storage, second, {"climate.office": 2})
    await async_setup_homekit(hass)
    aid_storage = AppleHomeManager.async_aid_storage

    async def _renaming_storage(
        manager: AppleHomeManager, entry_id: str
    ) -> AccessoryAidStorage:
        if entity_registry.async_get("climate.office"):
            entity_registry.async_update_entity(
                "climate.office", new_entity_id="climate.study"
            )
        return await aid_storage(manager, entry_id)

    with patch.object(AppleHomeManager, "async_aid_storage", _renaming_storage):
        await ws_client.command(type="homekit/management/set", management="auto")

    manager = hass.data[DATA_MANAGER]
    shared = {
        entity_id
        for entities in manager.data.bridges.values()
        for entity_id in entities
    }
    assert "climate.study" in shared
    assert "climate.office" not in shared
    target = await manager.async_aid_storage(first.entry_id)
    assert target.get_accessory_type("climate.study") == "thermostat"
    assert target.get_accessory_type("climate.office") is None


async def test_buttons_reach_their_bridge_before_theirs_goes(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a merged bridge's buttons are on the kept bridge before it is removed."""
    _set_states(hass)
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    doorbell = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "doorbell")}
    )
    main = legacy_bridge("Main", 21063, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    other = legacy_bridge("Other", 21070, {CONF_INCLUDE_ENTITIES: ["light.porch"]})
    main.add_to_hass(hass)
    other.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        other, options={**other.options, "devices": [doorbell.id]}
    )
    await async_setup_homekit(hass)
    remove = hass.config_entries.async_remove
    devices_when_removed: list[list[str]] = []

    async def _remove(entry_id: str) -> Any:
        devices_when_removed.append(list(main.options.get("devices", [])))
        return await remove(entry_id)

    with patch.object(hass.config_entries, "async_remove", _remove):
        await ws_client.command(type="homekit/management/set", management="auto")

    assert devices_when_removed == [[doorbell.id]]


async def test_every_stop_waits_for_the_start(hass: HomeAssistant) -> None:
    """Test each of two stops of a starting bridge waits for the start to give up."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    release = asyncio.Event()
    aid_storage = AppleHomeManager.async_aid_storage

    async def _slow_storage(
        manager: AppleHomeManager, entry_id: str
    ) -> AccessoryAidStorage:
        await release.wait()
        return await aid_storage(manager, entry_id)

    with patch.object(AppleHomeManager, "async_aid_storage", _slow_storage):
        hass.async_create_task(hass.config_entries.async_reload(main))
        entry = hass.config_entries.async_get_entry(main)
        assert entry is not None
        for _ in range(10):
            await asyncio.sleep(0)
        homekit = entry.runtime_data.homekit
        assert homekit.status == STATUS_WAIT

        stops = [hass.async_create_task(homekit.async_stop()) for _ in range(2)]
        await asyncio.sleep(0)
        assert not any(stop.done() for stop in stops)
        release.set()
        await asyncio.gather(*stops)
        await hass.async_block_till_done()


async def test_options_flow_with_a_restart_saves_all_entity_options(
    hass: HomeAssistant,
) -> None:
    """Test options flow changes that restart the bridge replace the entity options."""
    _set_states(hass)
    bridge = legacy_bridge(
        "First",
        21063,
        {CONF_INCLUDE_DOMAINS: ["light"]},
        {
            "light.kitchen": {CONF_NAME: "Kitchen"},
            "light.porch": {CONF_NAME: "Porch"},
        },
    )
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)

    hass.config_entries.async_update_entry(
        bridge,
        options={
            **bridge.options,
            "devices": [],
            "entity_config": {"light.kitchen": {CONF_NAME: "Kitchen light"}},
        },
    )
    await hass.async_block_till_done()

    assert _entity_config(hass) == {"light.kitchen": {CONF_NAME: "Kitchen light"}}
    assert "entity_config" not in bridge.options


async def test_rename_before_the_bridge_starts_keeps_its_accessory_id(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a rename before a bridge starts reaches the accessory IDs it stores."""
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    key = f"{DOMAIN}.{bridge.entry_id}.aids"
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {"allocations": {"light.porch": 2}},
    }
    hass.set_state(CoreState.not_running)
    await async_setup_homekit(hass)
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )

    entity_registry.async_update_entity(
        "light.porch", new_entity_id="light.front_porch"
    )
    await _async_save_ids(hass, freezer)

    assert hass_storage[key]["data"]["allocations"] == {"light.front_porch": 2}


async def test_conversion_saves_before_marking_the_bridge_converted(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a bridge's places are saved before the rules that mark it converted."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    saved: list[list[str] | None] = []
    write = AppleHomeManager._async_write_bridge_rules

    def _write(manager: AppleHomeManager, entry_id: str, rules: Rules) -> None:
        saved.append(hass_storage[STORAGE_KEY]["data"]["bridges"].get(entry_id))
        write(manager, entry_id, rules)

    with patch.object(AppleHomeManager, "_async_write_bridge_rules", _write):
        await async_setup_homekit(hass)

    assert saved == [["light.kitchen", "light.porch"]]


async def test_stop_after_a_start_that_made_it_run(hass: HomeAssistant) -> None:
    """Test a bridge stopped while its start ends stops its driver once it runs."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    loading = asyncio.Event()
    loaded = asyncio.Event()
    reloading = asyncio.Event()
    reloaded = asyncio.Event()
    aid_storage = AppleHomeManager.async_aid_storage
    reload_accessories = HomeKit.async_reload_accessories

    async def _slow_storage(
        manager: AppleHomeManager, entry_id: str
    ) -> AccessoryAidStorage:
        loading.set()
        await loaded.wait()
        return await aid_storage(manager, entry_id)

    async def _slow_reload(homekit: HomeKit, entity_ids: Any) -> None:
        reloading.set()
        await reloaded.wait()
        await reload_accessories(homekit, entity_ids)

    with (
        patch.object(AppleHomeManager, "async_aid_storage", _slow_storage),
        patch.object(HomeKit, "async_reload_accessories", _slow_reload),
        patch.object(AccessoryDriver, "async_stop") as driver_stop,
    ):
        hass.async_create_task(hass.config_entries.async_reload(main))
        entry = hass.config_entries.async_get_entry(main)
        assert entry is not None
        async with asyncio.timeout(5):
            await loading.wait()
        homekit = entry.runtime_data.homekit
        # Changed while it starts, so it reloads them once it runs
        await hass.data[DATA_MANAGER].async_set_entity_config(
            "light.porch", {CONF_NAME: "Porch lamp"}
        )
        loaded.set()
        async with asyncio.timeout(5):
            await reloading.wait()
        assert homekit.status == STATUS_RUNNING
        # The reload stopped the bridge it replaced already
        stops_before = driver_stop.call_count

        stop = hass.async_create_task(homekit.async_stop())
        await asyncio.sleep(0)
        reloaded.set()
        await stop
        await hass.async_block_till_done()

    assert driver_stop.call_count == stops_before + 1
    assert homekit.status == STATUS_STOPPED


async def test_entry_update_of_a_yaml_bridge_not_set_up_since(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test changing a bridge from YAML that has no name and port stored yet.

    It got them from YAML at each start, so it uses the defaults until set up.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        data={},
        disabled_by=ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    await async_setup_homekit(hass)
    [bridge] = (await ws_client.overview())["bridges"]
    assert bridge["name"] == "Home Assistant Bridge"
    assert bridge["port"] == 21063

    await ws_client.command(
        type="homekit/entry/update", entry_id=entry.entry_id, name="Garden bridge"
    )

    assert entry.data[CONF_NAME] == "Garden bridge"
    assert entry.data[CONF_PORT] == 21063


async def test_names_keep_what_mdns_allows(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test bridge names are changed as when they are created, and refused if empty."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "empty")

    await ws_client.command(
        type="homekit/entry/update", entry_id=main, name="Garage-Bridge"
    )
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    assert entry.data[CONF_NAME] == "Garage Bridge"

    assert (
        await ws_client.error(type="homekit/entry/update", entry_id=main, name="車庫用")
        == "invalid_format"
    )
    assert (
        await ws_client.error(type="homekit/bridge/create", empty=True, name="車庫用")
        == "invalid_format"
    )


async def test_entity_on_a_bridge_and_on_its_own(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test an entity paired on its own still lists the older bridge sharing it."""
    _set_states(hass)
    bridge = legacy_bridge("Main", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    accessory = MockConfigEntry(
        domain=DOMAIN,
        title="TV:21080",
        data={CONF_NAME: "TV", CONF_PORT: 21080},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: ["media_player.tv"],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
        },
    )
    accessory.add_to_hass(hass)
    await async_setup_homekit(hass)

    result = await ws_client.command(
        type="homekit/entities", entity_ids=["media_player.tv"]
    )

    assert result["media_player.tv"]["entry_id"] == accessory.entry_id
    assert result["media_player.tv"]["entry_ids"] == [
        accessory.entry_id,
        bridge.entry_id,
    ]


async def test_share_an_entity_homekit_has_no_accessory_for(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test sharing an entity Apple Home cannot show is refused, not saved."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")

    assert (
        await ws_client.error(
            type="homekit/entity/share", entity_id="sensor.unsupported", share=True
        )
        == "not_supported"
    )
    assert (await ws_client.overview())["rules"]["always"] == []


async def test_entity_options_update_the_page(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an open page shows how an entity is shown once its options change."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "recommended")
    await async_reconcile(hass, freezer)
    subscription = await ws_client.subscribe()
    await ws_client.event(subscription)

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="switch.fountain",
        changes={"type": "outlet"},
    )
    await async_notify(hass, freezer)

    event = await ws_client.event(subscription)
    assert event["entities"]["switch.fountain"]["show_as"] == "outlet"


async def test_rules_without_a_bridge_are_the_main_bridges_in_manual_mode(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test rules for Apple Home change only the main bridge's while the user manages.

    The other bridge keeps what it shares.
    """
    _set_states(hass)
    main = legacy_bridge("Main", 21063, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    other = legacy_bridge("Other", 21070, {CONF_INCLUDE_ENTITIES: ["light.porch"]})
    main.add_to_hass(hass)
    other.add_to_hass(hass)
    await async_setup_homekit(hass)
    rules = Rules(domains=frozenset({"switch"}))

    preview = await ws_client.command(
        type="homekit/rules/preview", rules=rules.as_dict()
    )
    assert preview["no_longer_matching"] == ["light.kitchen"]

    await ws_client.command(
        type="homekit/rules/update", rules=rules.as_dict(), unmatched="remove"
    )
    assert bridged_entities(hass, main.entry_id) == {"switch.fountain"}
    assert bridged_entities(hass, other.entry_id) == {"light.porch"}


def _legacy_accessory(entity_id: str, port: int) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"{entity_id}:{port}",
        data={CONF_NAME: entity_id, CONF_PORT: port},
        options={
            CONF_HOMEKIT_MODE: HOMEKIT_MODE_ACCESSORY,
            CONF_FILTER: {
                CONF_INCLUDE_DOMAINS: [],
                CONF_INCLUDE_ENTITIES: [entity_id],
                CONF_EXCLUDE_DOMAINS: [],
                CONF_EXCLUDE_ENTITIES: [],
            },
        },
    )


async def test_stop_sharing_an_entity_paired_twice(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test switching sharing off removes every accessory a legacy setup has of it."""
    _set_states(hass)
    for port in (21080, 21081):
        _legacy_accessory("media_player.tv", port).add_to_hass(hass)
    await async_setup_homekit(hass)

    await ws_client.command(
        type="homekit/entity/share", entity_id="media_player.tv", share=False
    )

    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_share_a_disabled_camera(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test sharing a camera without a state is refused, not added to a bridge."""
    _set_states(hass)
    entity_registry.async_get_or_create(
        "camera",
        "demo",
        "garden",
        suggested_object_id="garden",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await async_set_up_apple_home(hass, "empty")

    assert (
        await ws_client.error(
            type="homekit/entity/share", entity_id="camera.garden", share=True
        )
        == "not_found"
    )
    assert (await ws_client.overview())["rules"]["always"] == []


async def test_new_accessory_repairs_with_only_accessories(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a setup with only accessories asks about new locks.

    Once the last one goes, the next setup looks at what is there afresh.
    """
    _set_states(hass)
    hass.states.async_set("lock.front_door", "locked")
    accessory = _legacy_accessory("media_player.tv", 21080)
    accessory.add_to_hass(hass)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)
    assert not issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.front_door")

    hass.states.async_set("lock.back_door", "locked")
    await async_reconcile(hass, freezer)
    assert issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.back_door")

    await hass.config_entries.async_remove(accessory.entry_id)
    await async_reconcile(hass, freezer)
    assert not issue_registry.async_get_issue(DOMAIN, "new_accessory_lock.back_door")
    assert hass.data[DATA_MANAGER].data.known_suggestions is None


async def test_accessory_for_an_entity_without_state(hass: HomeAssistant) -> None:
    """Test an entity without a state is not paired on its own."""
    await async_set_up_apple_home(hass, "empty")

    with pytest.raises(EntryNotCreated) as err:
        await hass.data[DATA_MANAGER].async_create_accessory_entry("lock.gone")

    assert err.value.reason == "not_found"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_sharing_on_and_off_at_once(hass: HomeAssistant) -> None:
    """Test sharing a TV turned off while it is paired on its own ends up off."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "empty")
    manager = hass.data[DATA_MANAGER]
    init = hass.config_entries.flow.async_init
    tasks: list[asyncio.Task[None]] = []

    async def _init_while_sharing_off(*args: Any, **kwargs: Any) -> ConfigFlowResult:
        tasks.append(
            hass.async_create_task(manager.async_share_entity("media_player.tv", False))
        )
        # Let it start before the entry exists
        await asyncio.sleep(0)
        return await init(*args, **kwargs)

    with patch.object(hass.config_entries.flow, "async_init", _init_while_sharing_off):
        await manager.async_share_entity("media_player.tv", True)
    await asyncio.gather(*tasks)

    assert manager.accessory_entries() == {}


async def test_bridged_tv_sharing_off_while_it_is_paired_on_its_own(
    hass: HomeAssistant,
) -> None:
    """Test sharing off a bridged TV while it is paired on its own ends up off."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    init = hass.config_entries.flow.async_init
    tasks: list[asyncio.Task[None]] = []

    async def _init_while_sharing_off(*args: Any, **kwargs: Any) -> ConfigFlowResult:
        tasks.append(
            hass.async_create_task(manager.async_share_entity("media_player.tv", False))
        )
        # Let it start before the entry exists
        await asyncio.sleep(0)
        return await init(*args, **kwargs)

    with (
        patch.object(hass.config_entries.flow, "async_init", _init_while_sharing_off),
        patch.object(AppleHomeManager, "async_wait_running", return_value=True),
    ):
        await manager.async_create_accessory_entry("media_player.tv")
        await asyncio.gather(*tasks)
    await hass.async_block_till_done()

    assert manager.accessory_entries() == {}
    assert bridged_entities(hass, bridge.entry_id) == set()


async def test_sharing_off_an_accessory_keeps_it_off_the_bridge(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a light paired on its own is not bridged while it is removed."""
    _set_states(hass)
    _legacy_accessory("light.kitchen", 21070).add_to_hass(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    manager = hass.data[DATA_MANAGER]
    assert "light.kitchen" not in bridged_entities(hass, main)
    remove = hass.config_entries.async_remove

    async def _remove_while_reconciling(entry_id: str) -> Any:
        result = await remove(entry_id)
        await manager.async_reconcile()
        return result

    with patch.object(hass.config_entries, "async_remove", _remove_while_reconciling):
        await ws_client.command(
            type="homekit/entity/share", entity_id="light.kitchen", share=False
        )
    await hass.async_block_till_done()

    assert manager.accessory_entries() == {}
    assert "light.kitchen" not in bridged_entities(hass, main)


async def test_camera_not_added_keeps_no_defaults(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a camera that was not paired on its own gets its defaults the next time."""
    hass.states.async_set("camera.porch", "idle")
    await async_set_up_apple_home(hass, "empty")
    await ws_client.command(type="homekit/set_enabled", enabled=False)

    assert (
        await ws_client.error(type="homekit/accessory/create", entity_id="camera.porch")
        == "paused"
    )
    assert "camera.porch" not in _entity_config(hass)


@pytest.mark.parametrize(
    ("version", "unique_only"),
    [
        pytest.param(1, False, id="older_bridge"),
        pytest.param(2, True, id="newer_bridge"),
    ],
)
async def test_accessory_from_a_bridge_links_sensors_as_it_did(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    version: int,
    unique_only: bool,
) -> None:
    """Test a TV paired on its own links the sensors its bridge linked."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        bridge,
        data={**bridge.data, CONF_UNIQUE_LINKED_SENSORS: unique_only},
        version=version,
    )
    await async_setup_homekit(hass)

    result = await ws_client.command(
        type="homekit/accessory/create", entity_id="media_player.tv"
    )

    accessory = hass.config_entries.async_get_entry(result["entry_id"])
    assert accessory is not None
    assert accessory.data[CONF_UNIQUE_LINKED_SENSORS] is unique_only


async def test_bridge_stopped_while_its_driver_starts(hass: HomeAssistant) -> None:
    """Test a bridge stopped while its driver starts ends up stopped."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    release = asyncio.Event()
    started = asyncio.Event()

    async def _slow_start(_driver: AccessoryDriver) -> None:
        started.set()
        await release.wait()

    with (
        patch.object(AccessoryDriver, "async_start", _slow_start),
        patch.object(AccessoryDriver, "async_stop") as driver_stop,
    ):
        hass.async_create_task(hass.config_entries.async_reload(main))
        await started.wait()
        homekit = entry.runtime_data.homekit
        stop = hass.async_create_task(homekit.async_stop())
        await asyncio.sleep(0)
        release.set()
        await stop
        await hass.async_block_till_done()

    assert homekit.status == STATUS_STOPPED
    driver_stop.assert_called()


@pytest.mark.usefixtures("bridge_size")
async def test_merging_keeps_bridges_not_converted_yet(
    hass: HomeAssistant, ws_client: AppleHomeClient, freezer: FrozenDateTimeFactory
) -> None:
    """Test letting Home Assistant manage keeps a bridge that could not convert.

    What it shares is not known, so it is not removed as an empty one.
    """
    _set_states(hass)
    main = legacy_bridge("Main", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    other = legacy_bridge("Other", 21064, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]})
    main.add_to_hass(hass)
    other.add_to_hass(hass)
    convert = AppleHomeManager._async_convert

    async def _convert_all_but_other(
        manager: AppleHomeManager, entry: MockConfigEntry
    ) -> None:
        if entry.entry_id == other.entry_id:
            manager._not_converted.add(entry.entry_id)
            return
        await convert(manager, entry)

    with patch.object(AppleHomeManager, "_async_convert", _convert_all_but_other):
        await async_setup_homekit(hass)

        preview = await ws_client.command(
            type="homekit/management/preview", management="auto"
        )
        await ws_client.command(type="homekit/management/set", management="auto")

        assert preview["removed_bridges"] == []
        assert hass.config_entries.async_get_entry(other.entry_id) is not None
        # It cannot start, so a new entity does not go there once the main
        # bridge is full
        hass.states.async_set("light.garage", "on")
        await async_reconcile(hass, freezer)

    bridges = hass.data[DATA_MANAGER].data.bridges
    assert len(bridges[main.entry_id]) == 2
    assert "light.garage" not in bridges[other.entry_id]


async def test_merging_moves_options_a_bridge_had_of_its_own(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test an entity moved by merging keeps the options its bridge had of its own."""
    for index in range(4):
        hass.states.async_set(f"light.lamp_{index}", "on")
    main = legacy_bridge("Main", 21063, {CONF_INCLUDE_ENTITIES: ["light.none"]})
    small = legacy_bridge(
        "Small",
        21064,
        {CONF_INCLUDE_ENTITIES: ["light.lamp_0"]},
        {"light.lamp_0": {"name": "Reading lamp"}},
    )
    # Its own accessory names it differently, so the bridge keeps its own
    lamp = _legacy_accessory("light.lamp_0", 21070)
    lamp.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        lamp,
        options={
            **lamp.options,
            CONF_ENTITY_CONFIG: {"light.lamp_0": {"name": "Lamp"}},
        },
    )
    main.add_to_hass(hass)
    small.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    assert manager.entity_config_for(small.entry_id)["light.lamp_0"] == {
        "name": "Reading lamp"
    }

    await ws_client.command(type="homekit/management/set", management="auto")

    assert hass.config_entries.async_get_entry(small.entry_id) is None
    assert manager.entity_config_for(main.entry_id)["light.lamp_0"] == {
        "name": "Reading lamp"
    }
    bridge = main.runtime_data.homekit.bridge
    assert bridge is not None
    [accessory] = [
        acc
        for acc in bridge.accessories.values()
        if getattr(acc, "entity_id", None) == "light.lamp_0"
    ]
    assert accessory.display_name == "Reading lamp"


async def test_climate_type_kept_while_its_new_bridge_starts(
    hass: HomeAssistant, hass_storage: dict[str, Any], ws_client: AppleHomeClient
) -> None:
    """Test a climate entity moving to a bridge that is starting stays a Thermostat."""
    _set_states(hass)
    _set_office_climate(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge("Second", 21070, {CONF_INCLUDE_ENTITIES: ["climate.office"]})
    second.add_to_hass(hass)
    store_aids(hass_storage, second, {"climate.office": 2})
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    loading = asyncio.Event()
    release = asyncio.Event()
    iid_storage = AppleHomeManager.async_iid_storage

    async def _slow_storage(
        manager: AppleHomeManager, entry_id: str
    ) -> AccessoryIIDStorage:
        if entry_id == first.entry_id and not release.is_set():
            loading.set()
            await release.wait()
        return await iid_storage(manager, entry_id)

    async def _keep() -> None:
        # As merging the bridges does for the bridge it moves to
        storages = {
            entry.entry_id: await manager.async_aid_storage(entry.entry_id)
            for entry in (first, second)
        }
        async_keep_climate_types(
            storages, {"climate.office": (second.entry_id, first.entry_id)}
        )

    with patch.object(AppleHomeManager, "async_iid_storage", _slow_storage):
        hass.async_create_task(hass.config_entries.async_reload(first.entry_id))
        await loading.wait()
        keep = hass.async_create_task(_keep())
        for _ in range(10):
            await asyncio.sleep(0)
        release.set()
        await keep
        await hass.async_block_till_done()

    aid_storage = first.runtime_data.homekit.aid_storage
    assert aid_storage is not None
    assert aid_storage.get_accessory_type("climate.office") == "thermostat"


@pytest.mark.usefixtures("bridge_size")
async def test_switching_to_manual_waits_for_extra_bridges_being_removed(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the user takes over the bridges once the empty extra ones are gone."""
    for index in range(6):
        entity_registry.async_get_or_create(
            "light", "test", f"lamp_{index}", suggested_object_id=f"lamp_{index}"
        )
        hass.states.async_set(f"light.lamp_{index}", "on")
    main = await async_set_up_apple_home(hass, "empty")
    manager = hass.data[DATA_MANAGER]
    await ws_client.command(
        type="homekit/rules/update",
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )
    await async_reconcile(hass, freezer)
    extras = [entry_id for entry_id in manager.data.bridges if entry_id != main]
    assert len(extras) == 2
    removing = asyncio.Event()
    release = asyncio.Event()
    remove = hass.config_entries.async_remove

    async def _slow_remove(entry_id: str) -> Any:
        removing.set()
        await release.wait()
        return await remove(entry_id)

    with patch.object(hass.config_entries, "async_remove", _slow_remove):
        # Their lights are deleted, so both extra bridges are empty
        for entry_id in extras:
            for entity_id in manager.data.bridges[entry_id]:
                entity_registry.async_remove(entity_id)
                hass.states.async_remove(entity_id)
        reconcile = hass.async_create_task(manager.async_reconcile())
        async with asyncio.timeout(5):
            await removing.wait()
        switching = hass.async_create_task(
            manager.async_set_management(MANAGEMENT_MANUAL)
        )
        for _ in range(10):
            await asyncio.sleep(0)
        assert not switching.done()
        release.set()
        await reconcile
        await switching
        await hass.async_block_till_done()

    assert not any(hass.config_entries.async_get_entry(e) for e in extras)
    assert set(manager.data.bridges) == {main}
    assert manager.data.management == MANAGEMENT_MANUAL


async def test_entry_update_takes_each_device_once(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a device listed twice is shared once, taking one place on the bridge."""
    doorbell = _add_device(hass, device_registry, "doorbell")
    mock_device_triggers(hass, {doorbell.id: [{"event_type": "ring"}]})
    main = await async_set_up_apple_home(hass, "empty")

    await ws_client.command(
        type="homekit/entry/update", entry_id=main, devices=[doorbell.id, doorbell.id]
    )

    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    assert entry.options["devices"] == [doorbell.id]


async def test_move_is_saved_before_waiting_for_the_accessory(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a move is saved while it waits, so a restart meanwhile finishes it."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    pending: list[set[str]] = []

    async def _wait_running(_manager: AppleHomeManager, entry_id: str) -> bool:
        pending.append(set(manager.data.pending_moves))
        return True

    with patch.object(AppleHomeManager, "async_wait_running", _wait_running):
        result = await ws_client.command(
            type="homekit/accessory/create", entity_id="media_player.tv"
        )

    assert pending == [{result["entry_id"]}]
    assert manager.data.pending_moves == set()


async def test_move_waits_when_rules_bridged_it_while_it_was_created(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test pairing an entity on its own waits for it to start, when rules saved meanwhile bridged it."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    create_entry = manager._async_create_entry
    waited: list[set[str]] = []

    async def _create_entry(*args: Any) -> HomeKitConfigEntry:
        await manager.async_set_rules(
            bridge.entry_id,
            manager.bridge_rules(bridge.entry_id).with_always(["media_player.tv"]),
            Unmatched.KEEP,
        )
        return await create_entry(*args)

    async def _wait_running(_manager: AppleHomeManager, entry_id: str) -> bool:
        waited.append(set(bridged_entities(hass, bridge.entry_id)))
        return True

    with (
        patch.object(manager, "_async_create_entry", _create_entry),
        patch.object(AppleHomeManager, "async_wait_running", _wait_running),
    ):
        await ws_client.command(
            type="homekit/accessory/create", entity_id="media_player.tv"
        )

    # It stayed on the bridge until its accessory ran
    assert waited == [{"light.kitchen", "media_player.tv"}]
    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen"}


async def test_move_waits_when_renamed_while_it_was_created(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test pairing an entity on its own waits for it to start, when it was renamed meanwhile."""
    entity_registry.async_get_or_create(
        "media_player", "demo", "tv", suggested_object_id="tv"
    )
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    create_entry = manager._async_create_entry
    waited: list[str] = []

    async def _create_entry(*args: Any) -> HomeKitConfigEntry:
        entry = await create_entry(*args)
        state = hass.states.get("media_player.tv")
        assert state is not None
        entity_registry.async_update_entity(
            "media_player.tv", new_entity_id="media_player.living_room"
        )
        hass.states.async_set("media_player.living_room", state.state, state.attributes)
        # Lets Apple Home follow the rename
        await asyncio.sleep(0)
        return entry

    async def _wait_running(_manager: AppleHomeManager, entry_id: str) -> bool:
        waited.append(entry_id)
        return True

    with (
        patch.object(manager, "_async_create_entry", _create_entry),
        patch.object(AppleHomeManager, "async_wait_running", _wait_running),
    ):
        result = await ws_client.command(
            type="homekit/accessory/create", entity_id="media_player.tv"
        )

    assert waited == [result["entry_id"]]
    assert manager.data.pending_moves == set()


async def test_move_finishes_when_its_request_is_cancelled(
    hass: HomeAssistant,
) -> None:
    """Test pairing an entity on its own finishes when its request goes away.

    Its entry is registered before the move off its bridge is recorded.
    """
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    create_entry = manager._async_create_entry
    registered = asyncio.Event()
    release = asyncio.Event()

    async def _create_entry(*args: Any) -> HomeKitConfigEntry:
        entry = await create_entry(*args)
        registered.set()
        await release.wait()
        return entry

    with patch.object(manager, "_async_create_entry", _create_entry):
        request = hass.async_create_task(
            manager.async_create_accessory_entry("media_player.tv")
        )
        await registered.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        release.set()
        await hass.async_block_till_done()

    assert "media_player.tv" in manager.accessory_entries()
    assert "media_player.tv" not in bridged_entities(hass, bridge.entry_id)


async def test_accessory_starts_once_its_entity_returns(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test an accessory whose entity was gone while it started starts once it is back.

    Its entity then leaves the bridge it was moved from.
    """
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    initialize = AccessoryAidStorage.async_initialize
    tv = hass.states.get("media_player.tv")
    assert tv is not None

    async def _initialize_while_the_tv_goes(storage: AccessoryAidStorage) -> None:
        if storage._entry_id != bridge.entry_id:
            hass.states.async_remove("media_player.tv")
        await initialize(storage)

    with (
        patch.object(
            AccessoryAidStorage, "async_initialize", _initialize_while_the_tv_goes
        ),
        patch.object(AppleHomeManager, "async_wait_running", return_value=False),
    ):
        result = await ws_client.command(
            type="homekit/accessory/create", entity_id="media_player.tv"
        )
        await hass.async_block_till_done()
    accessory = hass.config_entries.async_get_entry(result["entry_id"])
    assert accessory is not None
    assert accessory.runtime_data.homekit.status == STATUS_WAIT

    hass.states.async_set("media_player.tv", tv.state, tv.attributes)
    await hass.async_block_till_done()

    accessory = hass.config_entries.async_get_entry(result["entry_id"])
    assert accessory is not None
    assert accessory.runtime_data.homekit.status == STATUS_RUNNING
    assert manager.data.pending_moves == set()
    assert bridged_entities(hass, bridge.entry_id) == set()


async def test_pausing_without_bridges_updates_the_page(
    hass: HomeAssistant, ws_client: AppleHomeClient, freezer: FrozenDateTimeFactory
) -> None:
    """Test pausing sends the page an update also when nothing is set up to reload."""
    await async_setup_homekit(hass)
    # What starting up sends goes out first
    await async_notify(hass, freezer)
    subscription = await ws_client.subscribe()
    assert (await ws_client.event(subscription))["overview"]["enabled"] is True

    await ws_client.command(type="homekit/set_enabled", enabled=False)
    await async_notify(hass, freezer)

    [event] = await ws_client.received_events(subscription)
    assert event["overview"]["enabled"] is False


async def test_pausing_stops_a_bridge_that_is_starting(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test pausing while a bridge starts leaves it stopped, not running."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    loading = asyncio.Event()
    release = asyncio.Event()
    aid_storage = AppleHomeManager.async_aid_storage

    async def _slow_storage(
        manager: AppleHomeManager, entry_id: str
    ) -> AccessoryAidStorage:
        if not release.is_set():
            loading.set()
            await release.wait()
        return await aid_storage(manager, entry_id)

    with (
        patch.object(AppleHomeManager, "async_aid_storage", _slow_storage),
        patch.object(AccessoryDriver, "async_start") as driver_start,
    ):
        hass.async_create_task(hass.config_entries.async_reload(main))
        await loading.wait()
        starting = entry.runtime_data.homekit
        pause = hass.async_create_task(
            ws_client.command(type="homekit/set_enabled", enabled=False)
        )
        for _ in range(10):
            await asyncio.sleep(0)
        release.set()
        await pause
        await hass.async_block_till_done()

    driver_start.assert_not_called()
    assert starting.status == STATUS_STOPPED
    assert entry.runtime_data.homekit.status != STATUS_RUNNING


@pytest.mark.usefixtures("bridge_size")
async def test_extra_bridges_stay_when_removing_one_fails(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test extra bridges are kept when removing each fails."""
    for index in range(6):
        entity_registry.async_get_or_create(
            "light", "test", f"lamp_{index}", suggested_object_id=f"lamp_{index}"
        )
        hass.states.async_set(f"light.lamp_{index}", "on")
    main = await async_set_up_apple_home(hass, "empty")
    manager = hass.data[DATA_MANAGER]
    await ws_client.command(
        type="homekit/rules/update",
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )
    await async_reconcile(hass, freezer)
    extras = [entry_id for entry_id in manager.data.bridges if entry_id != main]
    assert len(extras) == 2
    for entry_id in extras:
        for entity_id in manager.data.bridges[entry_id]:
            entity_registry.async_remove(entity_id)
            hass.states.async_remove(entity_id)

    with patch.object(
        hass.config_entries, "async_remove", side_effect=RuntimeError("Boom")
    ):
        await manager.async_reconcile()

    assert set(manager.data.bridges) == {main, *extras}


async def test_options_of_an_entity_not_loaded_are_kept(
    hass: HomeAssistant, ws_client: AppleHomeClient, freezer: FrozenDateTimeFactory
) -> None:
    """Test options bridges had of their own stay while the entity is not loaded.

    Once it is, the bridge that takes it keeps showing it as before.
    """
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
    await async_reconcile(hass, freezer)

    hass.states.async_set("light.kitchen", "on")
    await async_reconcile(hass, freezer)

    assert bridged_entities(hass, entries[1].entry_id) == {"light.kitchen"}
    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id="light.kitchen"
    )
    assert result["values"] == {}


async def test_one_bridge_failing_to_update_options_leaves_the_others(
    hass: HomeAssistant, ws_client: AppleHomeClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Test options reach every bridge, also when one fails to take them."""
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    second = legacy_bridge("Second", 21070, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    update = HomeKit.async_update_entity_config

    async def _update(homekit: HomeKit, entity_config: dict[str, Any]) -> None:
        if homekit is first.runtime_data.homekit:
            raise RuntimeError("Boom")
        await update(homekit, entity_config)

    with patch.object(HomeKit, "async_update_entity_config", _update):
        await ws_client.command(
            type="homekit/entity_config/update",
            entity_id="light.kitchen",
            changes={CONF_NAME: "Lamp"},
        )

    assert "Could not update the entity options of First" in caplog.text
    assert second.runtime_data.homekit._config["light.kitchen"] == {CONF_NAME: "Lamp"}


async def test_rename_while_a_bridge_loads_its_ids_reaches_them(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a rename that comes while a bridge loads its accessory IDs changes those."""
    hass.states.async_set("light.kitchen", "on")
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    key = f"{DOMAIN}.{bridge.entry_id}.aids"
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {"allocations": {"light.porch": 2}},
    }
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    loading = asyncio.Event()
    release = asyncio.Event()
    initialize = AccessoryAidStorage.async_initialize

    async def _initialize(aid_storage: AccessoryAidStorage) -> None:
        loading.set()
        await release.wait()
        await initialize(aid_storage)

    with patch.object(AccessoryAidStorage, "async_initialize", _initialize):
        setup = hass.async_create_task(async_setup_homekit(hass))
        await loading.wait()
        entity_registry.async_update_entity(
            "light.porch", new_entity_id="light.front_porch"
        )
        release.set()
        await setup
        await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(bridge.entry_id)
    assert entry is not None
    aid_storage = entry.runtime_data.homekit.aid_storage
    assert aid_storage is not None
    assert aid_storage.allocations["light.front_porch"] == 2
    assert "light.porch" not in aid_storage.allocations


async def test_aid_storage_of_a_bridge_still_setting_up(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test Apple Home changes the accessory IDs a bridge loaded, before it is set up."""
    hass.states.async_set("light.kitchen", "on")
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)
    aid_storage = bridge.runtime_data.homekit.aid_storage
    assert aid_storage is not None

    bridge.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    assert await hass.data[DATA_MANAGER].async_aid_storage(bridge.entry_id) is (
        aid_storage
    )
    bridge.mock_state(hass, ConfigEntryState.LOADED)


async def test_stored_bridge_without_entry_is_dropped(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a stored bridge whose entry is gone is dropped, and logged."""
    hass.states.async_set("light.kitchen", "on")
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id, {bridge.entry_id: ["light.kitchen"], "gone": []}
    )
    await async_setup_homekit(hass)

    overview = await ws_client.overview()
    assert [entry["entry_id"] for entry in overview["bridges"]] == [bridge.entry_id]
    assert "gone" not in hass.data[DATA_MANAGER].data.bridges
    assert "Dropping HomeKit bridge gone, as its entry is gone" in caplog.text


async def test_entry_update_checks_only_a_changed_name_and_port(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a name or port two entries shared before does not block other edits."""
    await async_setup_homekit(hass)
    first = legacy_bridge(BRIDGE_NAME, DEFAULT_PORT, {})
    first.add_to_hass(hass)
    # From YAML and never set up since, so it uses the same name and port
    second = MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IMPORT,
        title=BRIDGE_NAME,
        data={},
        options={CONF_HOMEKIT_MODE: HOMEKIT_MODE_BRIDGE},
    )
    second.add_to_hass(hass)

    await ws_client.command(
        type="homekit/entry/update",
        entry_id=second.entry_id,
        name=BRIDGE_NAME,
        ip_address="10.0.0.5",
    )

    assert second.data["ip_address"] == "10.0.0.5"


async def test_rules_not_saved_when_their_preview_changed(
    hass: HomeAssistant, ws_client: AppleHomeClient, freezer: FrozenDateTimeFactory
) -> None:
    """Test saving rules is refused when they would now remove what was not shown."""
    _set_states(hass)
    bridge_id = await _set_up_recommended(hass, ws_client)
    rules = Rules(domains=frozenset({"switch"}))
    preview = await ws_client.command(
        type="homekit/rules/preview", rules=rules.as_dict()
    )

    hass.states.async_set("light.garage", "off")
    await async_reconcile(hass, freezer)
    assert (
        await ws_client.error(
            type="homekit/rules/update",
            rules=rules.as_dict(),
            unmatched="remove",
            preview=preview["token"],
        )
        == "preview_outdated"
    )

    assert "light.garage" in bridged_entities(hass, bridge_id)
    assert (await ws_client.overview())["rules"] == Rules().as_dict()


async def test_rules_not_saved_when_others_were_previewed(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test saving rules is refused with the token of other rules that show the same."""
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    # Neither shares anything here, so both previews show the same
    preview = await ws_client.command(
        type="homekit/rules/preview",
        rules=Rules(domains=frozenset({"fan"})).as_dict(),
    )

    assert (
        await ws_client.error(
            type="homekit/rules/update",
            rules=Rules(domains=frozenset({"vacuum"})).as_dict(),
            unmatched="remove",
            preview=preview["token"],
        )
        == "preview_outdated"
    )
    assert (await ws_client.overview())["rules"] == Rules().as_dict()


async def test_management_not_switched_when_its_preview_changed(
    hass: HomeAssistant, ws_client: AppleHomeClient, freezer: FrozenDateTimeFactory
) -> None:
    """Test taking over is refused when it would now do what was not shown."""
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second,
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )
    preview = await ws_client.command(
        type="homekit/management/preview", management="auto"
    )

    hass.states.async_set("light.garage", "off")
    await async_reconcile(hass, freezer)
    assert (
        await ws_client.error(
            type="homekit/management/set",
            management="auto",
            preview=preview["token"],
        )
        == "preview_outdated"
    )

    assert (await ws_client.overview())["management"] == MANAGEMENT_MANUAL
    assert hass.config_entries.async_get_entry(second) is not None
    assert hass.config_entries.async_get_entry(main) is not None


async def test_rules_not_saved_when_the_main_bridge_changed(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a preview of Apple Home's rules is for the main bridge it was made for.

    Both bridges share the same, so only the bridge it covers tells them apart.
    """
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    first.add_to_hass(hass)
    second = legacy_bridge("Second", 21064, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]})
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    assert manager.data.management == MANAGEMENT_MANUAL
    assert manager.data.main_bridge == first.entry_id
    rules = Rules.empty().as_dict()
    preview = await ws_client.command(type="homekit/rules/preview", rules=rules)

    await ws_client.command(
        type="homekit/entry/update", entry_id=second.entry_id, main=True
    )
    assert (
        await ws_client.error(
            type="homekit/rules/update",
            rules=rules,
            unmatched="remove",
            preview=preview["token"],
        )
        == "preview_outdated"
    )

    assert bridged_entities(hass, second.entry_id) == {"light.kitchen"}


async def test_management_not_switched_when_the_plan_changes_while_taking_over(
    hass: HomeAssistant, hass_storage: dict[str, Any], ws_client: AppleHomeClient
) -> None:
    """Test taking over stops when what changed while it waited alters its plan.

    The bridge a climate entity would move to keeps its accessory types.
    """
    _set_states(hass)
    _set_office_climate(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = legacy_bridge("Second", 21070, {CONF_INCLUDE_ENTITIES: ["climate.office"]})
    second.add_to_hass(hass)
    store_aids(hass_storage, second, {"climate.office": 2})
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    bridges = deepcopy(manager.data.bridges)
    preview = await ws_client.command(
        type="homekit/management/preview", management="auto"
    )
    assert preview["moved"] == ["climate.office"]
    aid_storage = AppleHomeManager.async_aid_storage

    async def _storage_while_a_light_is_added(
        manager: AppleHomeManager, entry_id: str
    ) -> AccessoryAidStorage:
        storage = await aid_storage(manager, entry_id)
        hass.states.async_set("light.attic", "off")
        return storage

    with patch.object(
        AppleHomeManager, "async_aid_storage", _storage_while_a_light_is_added
    ):
        assert (
            await ws_client.error(
                type="homekit/management/set",
                management="auto",
                preview=preview["token"],
            )
            == "preview_outdated"
        )

    assert (await ws_client.overview())["management"] == MANAGEMENT_MANUAL
    assert manager.data.bridges == bridges
    target = await manager.async_aid_storage(first.entry_id)
    assert target.get_accessory_type("climate.office") is None
    assert hass.config_entries.async_get_entry(second.entry_id) is not None


async def test_management_not_switched_when_a_doorbell_joined_a_bridge_to_merge(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a doorbell added to a bridge taking over removes changes its preview.

    Taking over would move it, and its Apple Home automations could go.
    """
    _set_states(hass)
    doorbell = _add_device(hass, device_registry, "doorbell")
    mock_device_triggers(hass, {doorbell.id: [{"event_type": "ring"}]})
    await _set_up_recommended(hass, ws_client)
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    await ws_client.command(
        type="homekit/rules/update",
        entry_id=second,
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )
    hass.states.async_set("light.garage", "off")
    await async_reconcile(hass, freezer)
    preview = await ws_client.command(
        type="homekit/management/preview", management="auto"
    )
    assert preview["removed_bridges"] == [second]

    await ws_client.command(
        type="homekit/entry/update", entry_id=second, devices=[doorbell.id]
    )
    assert (
        await ws_client.error(
            type="homekit/management/set",
            management="auto",
            preview=preview["token"],
        )
        == "preview_outdated"
    )

    assert (await ws_client.overview())["management"] == MANAGEMENT_MANUAL
    preview = await ws_client.command(
        type="homekit/management/preview", management="auto"
    )
    assert preview["moved_devices"] == [doorbell.id]


async def test_entry_update_waits_for_a_bridge_merged_away(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test changing a bridge waits while the bridges change, then finds it gone."""
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    manager = hass.data[DATA_MANAGER]

    async with manager.lock:
        updating = hass.async_create_task(
            ws_client.error(type="homekit/entry/update", entry_id=second, name="Den")
        )
        for _ in range(5):
            await asyncio.sleep(0)
        await hass.config_entries.async_remove(second)

    assert await updating == "not_found"


async def test_rules_of_a_bridge_deleted_while_waiting(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test saving the rules of a bridge deleted meanwhile tells it is gone."""
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    manager = hass.data[DATA_MANAGER]

    async with manager._lock:
        saving = hass.async_create_task(
            manager.async_set_rules(second, Rules(), Unmatched.KEEP)
        )
        await asyncio.sleep(0)
        await hass.config_entries.async_remove(second)

    with pytest.raises(ChangeNotApplied, match="not_found"):
        await saving


@pytest.mark.parametrize(
    ("change", "management"),
    [
        pytest.param(
            lambda manager: manager.async_set_rules(
                None, Rules(domains=frozenset({"switch"})), Unmatched.KEEP
            ),
            MANAGEMENT_AUTO,
            id="rules",
        ),
        pytest.param(
            lambda manager: manager.async_set_management(MANAGEMENT_MANUAL),
            MANAGEMENT_MANUAL,
            id="management",
        ),
        pytest.param(
            lambda manager: manager.async_share_entity("light.kitchen", False),
            MANAGEMENT_AUTO,
            id="sharing",
        ),
    ],
)
async def test_changes_wait_for_a_bridge_the_user_adds(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    change: Callable[[AppleHomeManager], Coroutine[Any, Any, None]],
    management: str,
) -> None:
    """Test a change made while the user adds a bridge waits for it, also when it fails.

    One that fails leaves the bridges managed as before, which the change then
    applies to.
    """
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    manager = hass.data[DATA_MANAGER]
    adding = asyncio.Event()
    release = asyncio.Event()

    async def _create_bridge_entry(*args: Any) -> None:
        adding.set()
        await release.wait()
        raise EntryNotCreated("not_created")

    with patch.object(manager, "async_create_bridge_entry", _create_bridge_entry):
        add = hass.async_create_task(
            manager.async_add_bridge_for_user(None, Rules.empty())
        )
        await adding.wait()
        changing = hass.async_create_task(change(manager))
        for _ in range(10):
            await asyncio.sleep(0)
        assert not changing.done()
        release.set()
        with pytest.raises(EntryNotCreated):
            await add
        await changing

    assert manager.data.management == management


async def test_standalone_accessory_starts_again_after_options_while_unsupported(
    hass: HomeAssistant,
) -> None:
    """Test saving options while its media player is unsupported does not end it.

    It starts again once the player is supported.
    """
    hass.states.async_set(
        "media_player.speaker", "on", {EntityStateAttribute.SUPPORTED_FEATURES: 384}
    )
    accessory = _legacy_accessory("media_player.speaker", 21080)
    accessory.add_to_hass(hass)
    await async_setup_homekit(hass)
    homekit = accessory.runtime_data.homekit
    assert homekit.status == STATUS_RUNNING

    hass.states.async_set("media_player.speaker", "unavailable")
    await hass.data[DATA_MANAGER].async_set_entity_config(
        "media_player.speaker", {CONF_NAME: "Speaker"}
    )
    await hass.async_block_till_done()
    hass.states.async_set(
        "media_player.speaker", "on", {EntityStateAttribute.SUPPORTED_FEATURES: 384}
    )
    await hass.async_block_till_done()

    assert accessory.runtime_data.homekit is not homekit
    assert accessory.runtime_data.homekit.status == STATUS_RUNNING


async def test_bridge_not_added_keeps_home_assistant_managing(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test the bridges stay managed by Home Assistant when adding one fails."""
    _set_states(hass)
    await async_set_up_apple_home(hass, "recommended")

    with patch.object(
        AppleHomeManager,
        "async_create_bridge_entry",
        side_effect=EntryNotCreated("port_name_in_use"),
    ):
        assert (
            await ws_client.error(type="homekit/bridge/create", empty=True)
            == "port_name_in_use"
        )

    assert (await ws_client.overview())["management"] == MANAGEMENT_AUTO


async def test_buttons_shared_before_stay_editable(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the page lists only devices the bridge adds, and can save them back.

    One the bridge shares stays allowed once it lost its triggers.
    """
    doorbell = _add_device(hass, device_registry, "doorbell")
    main = await async_set_up_apple_home(hass, "empty")
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "devices": [doorbell.id, "deleted_device"]}
    )
    await hass.async_block_till_done()

    [bridge] = (await ws_client.overview())["bridges"]
    assert bridge["devices"] == [doorbell.id]

    await ws_client.command(
        type="homekit/entry/update", entry_id=main, devices=bridge["devices"]
    )

    assert entry.options["devices"] == [doorbell.id]


async def test_bridge_converted_on_a_retry_loses_its_repair(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a bridge that converts when reloaded drops the repair that it is off."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    with patch(
        "homeassistant.components.homekit.manager.async_rules_from_legacy_config",
        side_effect=ValueError("Unexpected filter"),
    ):
        await async_setup_homekit(hass)
    issue_id = f"not_converted_{bridge.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    await hass.config_entries.async_reload(bridge.entry_id)
    await hass.async_block_till_done()

    assert CONF_RULES in bridge.options
    assert bridge.runtime_data.homekit.status == STATUS_RUNNING
    assert not issue_registry.async_get_issue(DOMAIN, issue_id)


RULE_CHANGES = [
    pytest.param(
        {"type": "homekit/entity/share", "entity_id": "switch.fountain", "share": True},
        id="share",
    ),
    pytest.param(
        {"type": "homekit/entity/share", "entity_id": "light.kitchen", "share": False},
        id="unshare",
    ),
    pytest.param(
        {
            "type": "homekit/rules/update",
            "rules": Rules().as_dict(),
            "unmatched": "keep",
        },
        id="rules",
    ),
]


@pytest.mark.parametrize("command", RULE_CHANGES)
async def test_rule_changes_wait_for_a_legacy_bridge(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
    command: dict[str, Any],
) -> None:
    """Test rules do not change before a legacy bridge has its own.

    Its conversion is skipped once it has rules, so it would start without
    what it paired.
    """
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    store_aids(hass_storage, bridge, {"light.kitchen": 100, "light.porch": 101})
    hass.set_state(CoreState.starting)
    await async_setup_homekit(hass)

    assert await ws_client.error(**command) == "home_assistant_error"
    assert CONF_RULES not in bridge.options

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen", "light.porch"}


@pytest.mark.parametrize("command", RULE_CHANGES)
async def test_rule_changes_wait_for_a_bridge_failing_to_convert(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
    command: dict[str, Any],
) -> None:
    """Test rules do not change while a legacy bridge fails to convert."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    store_aids(hass_storage, bridge, {"light.kitchen": 100, "light.porch": 101})
    with patch(
        "homeassistant.components.homekit.manager.async_rules_from_legacy_config",
        side_effect=ValueError("Unexpected filter"),
    ):
        await async_setup_homekit(hass)

    assert await ws_client.error(**command) == "home_assistant_error"
    assert CONF_RULES not in bridge.options

    await hass.config_entries.async_reload(bridge.entry_id)
    await hass.async_block_till_done()

    assert bridged_entities(hass, bridge.entry_id) == {"light.kitchen", "light.porch"}


async def test_bridge_whose_conversion_never_ran_does_not_start(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test removing a bridge while it converts leaves the others converting.

    Removing it cancels loading its accessory IDs.
    """
    _set_states(hass)
    removed = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    removed.add_to_hass(hass)
    kept = legacy_bridge("Second", 21064, {CONF_INCLUDE_DOMAINS: ["switch"]})
    kept.add_to_hass(hass)
    store_aids(hass_storage, removed, {"light.kitchen": 100})
    store_aids(hass_storage, kept, {"switch.fountain": 101})
    hass.set_state(CoreState.starting)
    await async_setup_homekit(hass)
    initialize = AccessoryAidStorage.async_initialize
    loading = asyncio.Event()
    release = asyncio.Event()

    async def _slow(storage: AccessoryAidStorage) -> None:
        if storage._entry_id == removed.entry_id:
            loading.set()
            await release.wait()
        await initialize(storage)

    with patch.object(AccessoryAidStorage, "async_initialize", _slow):
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await loading.wait()
        await hass.config_entries.async_remove(removed.entry_id)
        release.set()
        await hass.async_block_till_done()

    assert CONF_RULES in kept.options
    assert bridged_entities(hass, kept.entry_id) == {"switch.fountain"}


@pytest.mark.parametrize(
    "stored",
    [
        pytest.param(
            {
                STORAGE_KEY: stored_apple_home(
                    "main",
                    {"main": ["light.kitchen"], "other": ["switch.fountain"]},
                    management=MANAGEMENT_MANUAL,
                )
            },
            id="stored",
        ),
        pytest.param({}, id="lost"),
    ],
)
async def test_lost_store_keeps_what_the_bridges_paired(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    stored: dict[str, Any],
) -> None:
    """Test bridges keep what they paired, managed by the user, without the store.

    Home Assistant renames a store it cannot read, and starts without it. An
    extra bridge Home Assistant added has no rules of its own, and what no
    rules pick any more is from before.
    """
    _set_states(hass)
    hass.states.async_set("switch.pump", "off")
    main = MockConfigEntry(
        domain=DOMAIN,
        entry_id="main",
        version=2,
        title="Main",
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: Rules(domains=frozenset({"light", "switch"})).as_dict()},
    )
    main.add_to_hass(hass)
    other = MockConfigEntry(
        domain=DOMAIN,
        entry_id="other",
        version=2,
        title="Other",
        data={CONF_NAME: "Other", CONF_PORT: 21064, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: Rules.empty().as_dict()},
    )
    other.add_to_hass(hass)
    store_aids(hass_storage, main, {"light.kitchen": 100, "sensor.unsupported": 102})
    store_aids(hass_storage, other, {"switch.fountain": 101})
    hass_storage.update(stored)
    await async_setup_homekit(hass)
    await async_reconcile(hass, freezer)

    manager = hass.data[DATA_MANAGER]
    assert manager.data.management == MANAGEMENT_MANUAL
    assert bridged_entities(hass, main.entry_id) == {
        "light.kitchen",
        "light.porch",
        "switch.pump",
    }
    assert bridged_entities(hass, other.entry_id) == {"switch.fountain"}


async def test_setting_up_again_starts_over(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test deleting the last bridge lets Apple Home start over, switched on."""
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")
    await ws_client.command(type="homekit/management/set", management=MANAGEMENT_MANUAL)
    await ws_client.command(type="homekit/set_enabled", enabled=False)
    await hass.config_entries.async_remove(main)
    await hass.async_block_till_done()

    new = await async_set_up_apple_home(hass, "recommended")

    overview = await ws_client.overview()
    assert overview["management"] == MANAGEMENT_AUTO
    assert overview["enabled"]
    entry = hass.config_entries.async_get_entry(new)
    assert entry is not None
    assert entry.runtime_data.homekit.status == STATUS_RUNNING


async def test_deleting_the_last_bridge_keeps_accessories_switched_off(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test Apple Home stays off while an accessory is left without bridges."""
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    await ws_client.command(type="homekit/management/set", management=MANAGEMENT_MANUAL)
    await ws_client.command(type="homekit/set_enabled", enabled=False)
    await hass.config_entries.async_remove(main)
    await hass.async_block_till_done()

    overview = await ws_client.overview()
    assert overview["management"] == MANAGEMENT_AUTO
    assert not overview["enabled"]


async def test_bridge_failing_to_convert_keeps_its_entity_options(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge that fails to convert keeps its options of a shared entity.

    The others agreeing on theirs must not settle it; once converted, the
    repair asks.
    """
    _set_states(hass)
    first = legacy_bridge(
        "First",
        21063,
        {CONF_INCLUDE_ENTITIES: ["switch.fountain"]},
        {"switch.fountain": {CONF_TYPE: TYPE_OUTLET}},
    )
    first.add_to_hass(hass)
    second = legacy_bridge(
        "Second", 21064, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]}
    )
    second.add_to_hass(hass)
    convert = async_rules_from_legacy_config

    def _convert(hass: HomeAssistant, config: Any, *args: Any) -> Any:
        if config[CONF_NAME] == "First":
            raise ValueError("Unexpected filter")
        return convert(hass, config, *args)

    with patch(
        "homeassistant.components.homekit.manager.async_rules_from_legacy_config",
        _convert,
    ):
        await async_setup_homekit(hass)

    await hass.config_entries.async_reload(first.entry_id)
    await async_reconcile(hass, freezer)

    assert issue_registry.async_get_issue(DOMAIN, "option_conflict_switch.fountain")
    assert hass.data[DATA_MANAGER].entity_config_for(first.entry_id)[
        "switch.fountain"
    ] == {CONF_TYPE: TYPE_OUTLET}


async def test_unsharing_an_accessory_that_does_not_stop(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test unsharing an accessory that does not stop tells why, translated."""
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)

    with patch.object(
        hass.config_entries, "async_unload", AsyncMock(return_value=False)
    ):
        error = await ws_client.failure(
            type="homekit/entity/share", entity_id="media_player.tv", share=False
        )

    assert error["translation_key"] == "entry_not_stopped"
    assert error["message"] == (
        "media_player.tv did not stop, so it was not removed. Try again once"
        " it has finished starting"
    )


async def test_yaml_bridge_added_later_keeps_the_shared_options(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a YAML bridge added later keeps its options of an entity to itself.

    The bridge sharing it already keeps the defaults; the repair asks which
    to use.
    """
    _set_states(hass)
    main = await async_set_up_apple_home(hass, "recommended")

    await async_import_new_bridges_from_yaml(
        hass,
        {
            DOMAIN: [
                {
                    CONF_NAME: "Garden",
                    CONF_PORT: 21070,
                    CONF_FILTER: {CONF_INCLUDE_ENTITIES: ["switch.fountain"]},
                    CONF_ENTITY_CONFIG: {"switch.fountain": {CONF_TYPE: TYPE_OUTLET}},
                }
            ]
        },
    )
    await hass.async_block_till_done()
    await async_reconcile(hass, freezer)

    manager = hass.data[DATA_MANAGER]
    assert manager.entity_config_for(main).get("switch.fountain", {}) == {}
    assert issue_registry.async_get_issue(DOMAIN, "option_conflict_switch.fountain")


async def test_deleted_trigger_device_syncs_its_bridge(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test deleting a bridge's doorbell syncs it, though no entity changes."""
    _set_states(hass)
    doorbell = _add_device(hass, device_registry, "Doorbell")
    main = await async_set_up_apple_home(hass, "recommended")
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "devices": [doorbell.id]}
    )
    await hass.async_block_till_done()
    await async_reconcile(hass, freezer)

    with patch.object(HomeKit, "async_sync_bridged_entities") as sync:
        device_registry.async_remove_device(doorbell.id)
        await async_reconcile(hass, freezer)

    sync.assert_called_once()


async def test_take_over_stays_with_a_bridge_not_converted_yet(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a known bridge without rules does not undo Home Assistant managing them.

    Only a bridge that comes back next to Apple Home, like from a backup,
    makes the user manage the bridges.
    """
    _set_states(hass)
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    main.add_to_hass(hass)
    other = legacy_bridge("Other", 21064, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]})
    other.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id,
        {main.entry_id: ["light.kitchen", "light.porch"], other.entry_id: []},
    )

    await async_setup_homekit(hass)

    assert hass.data[DATA_MANAGER].data.management == MANAGEMENT_AUTO


async def test_taking_over_adds_nothing_a_disabled_bridge_picks(
    hass: HomeAssistant, ws_client: AppleHomeClient, freezer: FrozenDateTimeFactory
) -> None:
    """Test a disabled bridge keeps what it shares, but its rules add nothing new."""
    _set_states(hass)
    main = legacy_bridge("Main", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    main.add_to_hass(hass)
    other = legacy_bridge("Other", 21064, {CONF_INCLUDE_DOMAINS: ["switch"]})
    other.add_to_hass(hass)
    await async_setup_homekit(hass)
    await hass.config_entries.async_set_disabled_by(
        other.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    hass.states.async_set("switch.garden", "off")
    await async_reconcile(hass, freezer)

    await ws_client.command(type="homekit/management/set", management="auto")
    await async_reconcile(hass, freezer)

    bridges = hass.data[DATA_MANAGER].data.bridges
    assert bridges[other.entry_id] == ["switch.fountain"]
    assert not any("switch.garden" in entities for entities in bridges.values())


@pytest.mark.usefixtures("bridge_size")
async def test_extra_bridge_paired_while_it_is_removed_stays(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty bridge paired while it stops to be removed stays, and runs."""
    entity_registry.async_get_or_create(
        "switch", "demo", "fountain", suggested_object_id="fountain"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    entry = hass.config_entries.async_get_entry(extra)
    assert entry is not None
    unload = hass.config_entries.async_unload
    # Kept as the bridge starts again, as a pairing on disk would be
    paired = False

    async def _paired_as_it_unloads(entry_id: str, **kwargs: Any) -> bool:
        nonlocal paired
        paired = paired or entry_id == extra
        return await unload(entry_id, **kwargs)

    entity_registry.async_remove("switch.fountain")
    hass.states.async_remove("switch.fountain")
    with (
        patch.object(hass.config_entries, "async_unload", _paired_as_it_unloads),
        patch(
            "pyhap.state.State.paired",
            new_callable=PropertyMock,
            side_effect=lambda: paired,
        ),
    ):
        await async_reconcile(hass, freezer)

    assert hass.config_entries.async_get_entry(extra) is entry
    assert entry.state is ConfigEntryState.LOADED
    assert extra in hass.data[DATA_MANAGER].data.bridges


async def test_rename_updates_every_accessory_of_the_entity(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test a rename reaches each entry from before that pairs the entity."""
    entity_registry.async_get_or_create(
        "media_player", "demo", "tv", suggested_object_id="tv"
    )
    _set_states(hass)
    first = _legacy_accessory("media_player.tv", 21070)
    first.add_to_hass(hass)
    second = _legacy_accessory("media_player.tv", 21071)
    second.add_to_hass(hass)
    await async_setup_homekit(hass)

    entity_registry.async_update_entity(
        "media_player.tv", new_entity_id="media_player.living_room"
    )
    await hass.async_block_till_done()

    for entry in (first, second):
        assert entry.options[CONF_FILTER][CONF_INCLUDE_ENTITIES] == [
            "media_player.living_room"
        ]


async def test_accessory_starts_once_its_entity_is_supported(
    hass: HomeAssistant,
) -> None:
    """Test an accessory whose entity was not supported yet starts once it is.

    A media player can tell its controls only after it started.
    """
    hass.states.async_set("media_player.speaker", "on")
    accessory = _legacy_accessory("media_player.speaker", 21080)
    accessory.add_to_hass(hass)
    await async_setup_homekit(hass)
    assert accessory.runtime_data.homekit.start_stalled

    hass.states.async_set(
        "media_player.speaker",
        "on",
        {EntityStateAttribute.SUPPORTED_FEATURES: 384},
    )
    await hass.async_block_till_done()

    assert accessory.runtime_data.homekit.status == STATUS_RUNNING


async def test_entities_lists_each_accessory_of_an_entity(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test every entry a legacy setup pairs an entity with is listed."""
    _set_states(hass)
    accessories = [
        _legacy_accessory("media_player.tv", port) for port in (21080, 21081)
    ]
    for accessory in accessories:
        accessory.add_to_hass(hass)
    await async_setup_homekit(hass)

    entities = await ws_client.command(type="homekit/entities")

    assert sorted(entities["media_player.tv"]["entry_ids"]) == sorted(
        accessory.entry_id for accessory in accessories
    )


async def test_failed_bridge_keeps_home_assistant_managing(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a bridge that fails to be added in an unexpected way changes nothing."""
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    manager = hass.data[DATA_MANAGER]

    with patch.object(
        manager, "async_create_bridge_entry", side_effect=RuntimeError("Boom")
    ):
        await ws_client.error(type="homekit/bridge/create")

    assert manager.data.management == MANAGEMENT_AUTO


async def test_options_flow_keeps_the_options_a_bridge_has_of_its_own(
    hass: HomeAssistant,
) -> None:
    """Test saving an unrelated change in the options flow keeps a bridge's own options."""
    _set_states(hass)
    first = legacy_bridge(
        "First",
        21063,
        {CONF_INCLUDE_DOMAINS: ["light"]},
        {"light.kitchen": {CONF_NAME: "Kitchen"}},
    )
    second = legacy_bridge(
        "Second",
        21064,
        {CONF_INCLUDE_DOMAINS: ["light"]},
        {
            "light.kitchen": {CONF_NAME: "Ceiling"},
            "light.porch": {CONF_NAME: "Porch"},
        },
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    await async_setup_homekit(hass)
    manager = hass.data[DATA_MANAGER]
    assert manager.entity_config_for(second.entry_id)["light.kitchen"] == {
        CONF_NAME: "Ceiling"
    }

    result = await hass.config_entries.options.async_init(second.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"domains": ["light"], "include_exclude_mode": "exclude"},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"entities": ["light.porch"]}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"devices": []}
    )
    await hass.async_block_till_done()

    assert manager.entity_config_for(second.entry_id)["light.kitchen"] == {
        CONF_NAME: "Ceiling"
    }
    assert manager.entity_config_for(first.entry_id)["light.kitchen"] == {
        CONF_NAME: "Kitchen"
    }


@pytest.mark.usefixtures("bridge_size")
async def test_unsupported_entity_is_rechecked_only_when_it_could_change(
    hass: HomeAssistant,
) -> None:
    """Test a stalled accessory looks up its type only when its attributes change.

    The lookup logs an error for an unsupported entity each time.
    """
    hass.states.async_set("media_player.speaker", "on")
    accessory = _legacy_accessory("media_player.speaker", 21080)
    accessory.add_to_hass(hass)
    await async_setup_homekit(hass)
    assert accessory.runtime_data.homekit.start_stalled

    with patch(
        "homeassistant.components.homekit.get_accessory_type", return_value=None
    ) as lookup:
        hass.states.async_set("media_player.speaker", "off")
        await hass.async_block_till_done()
        assert not lookup.called
        hass.states.async_set(
            "media_player.speaker", "off", {EntityStateAttribute.DEVICE_CLASS: "tv"}
        )
        await hass.async_block_till_done()
        assert lookup.called


async def test_removed_accessory_has_no_move_left(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test an accessory removed before it ran is no longer waited on to move."""
    _set_states(hass)
    bridge = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "First", CONF_PORT: 21063},
        options={CONF_RULES: Rules(domains=frozenset()).as_dict()},
    )
    bridge.add_to_hass(hass)
    # Its entity is gone, so it does not start
    accessory = _legacy_accessory("media_player.gone", 21064)
    accessory.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        bridge.entry_id,
        {bridge.entry_id: []},
        management=MANAGEMENT_MANUAL,
        pending_moves=[accessory.entry_id],
    )
    await async_setup_homekit(hass)

    await hass.config_entries.async_remove(accessory.entry_id)
    await hass.async_block_till_done()

    assert hass.data[DATA_MANAGER].data.pending_moves == set()


async def test_camera_not_added_keeps_options_saved_meanwhile(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a camera that is not added keeps the options saved while it was added."""
    hass.states.async_set("camera.porch", "idle")
    await async_set_up_apple_home(hass, "empty")
    manager = hass.data[DATA_MANAGER]

    async def _saved_meanwhile(*args: Any) -> None:
        await manager.async_set_entity_config(
            "camera.porch", {CONF_NAME: "Porch", "video_codec": "copy"}
        )
        raise EntryNotCreated("not_created")

    with patch.object(manager, "_async_create_entry", _saved_meanwhile):
        await ws_client.error(type="homekit/accessory/create", entity_id="camera.porch")

    assert _entity_config(hass)["camera.porch"] == {
        CONF_NAME: "Porch",
        "video_codec": "copy",
    }


async def test_renamed_main_bridge_keeps_its_pairing_reminder_current(
    hass: HomeAssistant, ws_client: AppleHomeClient, issue_registry: ir.IssueRegistry
) -> None:
    """Test the reminder to pair a bridge names it as it is called after taking over."""
    _set_states(hass)
    entry = legacy_bridge(
        "Living room bridge", 21063, {CONF_INCLUDE_DOMAINS: ["light"]}
    )
    entry.add_to_hass(hass)
    await async_setup_homekit(hass)
    async_create_new_bridge_issue(hass, entry)

    await ws_client.command(type="homekit/management/set", management="auto")

    issue = issue_registry.async_get_issue(
        DOMAIN, f"new_bridge_to_pair_{entry.entry_id}"
    )
    assert issue is not None
    assert issue.translation_placeholders == {"bridge": entry.title}
    assert entry.title != "Living room bridge"


async def test_take_over_waits_for_the_main_bridge_to_convert(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test Home Assistant does not manage the bridges before the main one converted.

    Its rules become Apple Home's, which would otherwise be empty.
    """
    _set_states(hass)
    main = legacy_bridge("Main", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    main.add_to_hass(hass)
    with patch(
        "homeassistant.components.homekit.manager.async_rules_from_legacy_config",
        side_effect=ValueError("Unexpected filter"),
    ):
        await async_setup_homekit(hass)

    assert (
        await ws_client.error(type="homekit/management/set", management="auto")
        == "home_assistant_error"
    )
    assert hass.data[DATA_MANAGER].data.management == MANAGEMENT_MANUAL


async def test_pausing_skips_an_entry_removed_meanwhile(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test pausing goes on past an entry removed while another reloads."""
    _set_states(hass)
    first = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    first.add_to_hass(hass)
    second = _legacy_accessory("media_player.tv", 21080)
    second.add_to_hass(hass)
    third = legacy_bridge("Third", 21064, {CONF_INCLUDE_DOMAINS: ["switch"]})
    third.add_to_hass(hass)
    await async_setup_homekit(hass)
    reload = hass.config_entries.async_reload

    async def _remove_the_next(entry_id: str) -> bool:
        if entry_id == first.entry_id:
            await hass.config_entries.async_remove(second.entry_id)
        return await reload(entry_id)

    with patch.object(hass.config_entries, "async_reload", _remove_the_next):
        await ws_client.command(type="homekit/set_enabled", enabled=False)

    assert third.runtime_data.homekit.status != STATUS_RUNNING


async def test_stopped_accessory_does_not_wait_for_its_entity(
    hass: HomeAssistant,
) -> None:
    """Test an accessory waiting for its entity stops waiting once unloaded."""
    hass.states.async_set("media_player.speaker", "on")
    accessory = _legacy_accessory("media_player.speaker", 21080)
    accessory.add_to_hass(hass)
    await async_setup_homekit(hass)
    assert accessory.runtime_data.homekit.start_stalled
    await hass.config_entries.async_unload(accessory.entry_id)

    hass.states.async_set(
        "media_player.speaker",
        "on",
        {EntityStateAttribute.SUPPORTED_FEATURES: 384},
    )
    await hass.async_block_till_done()

    assert accessory.state is ConfigEntryState.NOT_LOADED


async def test_bridge_converted_after_taking_over_keeps_what_it_shares(
    hass: HomeAssistant, hass_storage: dict[str, Any], issue_registry: ir.IssueRegistry
) -> None:
    """Test a bridge that converts once Home Assistant manages them keeps its entities.

    Apple Home's rules keep them as exceptions, as taking over does.
    """
    _set_states(hass)
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    main.add_to_hass(hass)
    other = legacy_bridge("Other", 21064, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]})
    other.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id,
        {main.entry_id: ["light.kitchen", "light.porch"], other.entry_id: []},
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )

    await async_setup_homekit(hass)

    manager = hass.data[DATA_MANAGER]
    assert manager.data.management == MANAGEMENT_AUTO
    assert manager.data.bridges[other.entry_id] == ["switch.fountain"]
    assert "switch.fountain" in manager.data.rules.always
    assert not issue_registry.async_get_issue(
        DOMAIN, f"no_longer_matches_{other.entry_id}"
    )


@pytest.mark.parametrize(
    "rules",
    [
        pytest.param(
            Rules(domains=frozenset({"light"}), never=("switch.fountain",)), id="entity"
        ),
        pytest.param(
            Rules(domains=frozenset({"light"}), never_globs=("switch.*",)), id="glob"
        ),
    ],
)
async def test_bridge_converted_after_taking_over_keeps_never_shared(
    hass: HomeAssistant, hass_storage: dict[str, Any], rules: Rules
) -> None:
    """Test a bridge converting late does not share what the user turned off since."""
    _set_states(hass)
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    main.add_to_hass(hass)
    other = legacy_bridge("Other", 21064, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]})
    other.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id,
        {main.entry_id: ["light.kitchen", "light.porch"], other.entry_id: []},
        rules=rules.as_dict(),
    )

    await async_setup_homekit(hass)

    manager = hass.data[DATA_MANAGER]
    assert all(
        "switch.fountain" not in entities for entities in manager.data.bridges.values()
    )
    assert manager.data.rules == rules


async def test_move_of_an_entry_switched_to_a_bridge_moves_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a pending move of an entry that is a bridge now leaves the bridges alone."""
    _set_states(hass)
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={
            CONF_RULES: Rules(domains=frozenset(), always=("light.kitchen",)).as_dict()
        },
    )
    main.add_to_hass(hass)
    switched = legacy_bridge(
        "Switched", 21064, {CONF_INCLUDE_ENTITIES: ["light.kitchen"]}
    )
    switched.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id,
        {main.entry_id: ["light.kitchen"]},
        management=MANAGEMENT_MANUAL,
        pending_moves=[switched.entry_id],
    )

    await async_setup_homekit(hass)

    assert bridged_entities(hass, main.entry_id) == {"light.kitchen"}


@pytest.mark.usefixtures("bridge_size")
async def test_bridge_converted_after_taking_over_leaves_moved_entities(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a bridge converting late does not take back what went elsewhere.

    What its rules pick beyond what fits stays in Apple Home's rules.
    """
    for entity_id in ("switch.fountain", "switch.pump", "switch.sprinkler"):
        hass.states.async_set(entity_id, "off")
    hass.states.async_set("light.kitchen", "on")
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    main.add_to_hass(hass)
    other = legacy_bridge("Other", 21064, {CONF_INCLUDE_DOMAINS: ["switch"]})
    other.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id,
        # Taken by Home Assistant while the other bridge was not converted
        {main.entry_id: ["light.kitchen", "switch.fountain"], other.entry_id: []},
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )

    await async_setup_homekit(hass)

    manager = hass.data[DATA_MANAGER]
    assert "switch.fountain" not in manager.data.bridges[other.entry_id]
    assert {"switch.pump", "switch.sprinkler"} <= set(manager.data.rules.always)


@pytest.mark.usefixtures("bridge_size")
async def test_rules_saved_while_a_bridge_fails_to_convert_are_kept(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a bridge failing to convert does not undo rules saved meanwhile."""
    hass.states.async_set("switch.fountain", "off")
    hass.states.async_set("light.kitchen", "on")
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    main.add_to_hass(hass)
    other = legacy_bridge("Other", 21064, {CONF_INCLUDE_DOMAINS: ["switch"]})
    other.add_to_hass(hass)
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id,
        {main.entry_id: ["light.kitchen"], other.entry_id: []},
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )
    paired = AppleHomeManager._async_paired
    saved = frozenset({"light", "fan"})
    saves: list[asyncio.Task[None]] = []

    async def _rules_saved_meanwhile(
        manager: AppleHomeManager, entry: MockConfigEntry
    ) -> Any:
        if not saves:
            saves.append(
                hass.async_create_task(
                    manager.async_set_rules(None, Rules(domains=saved), Unmatched.KEEP)
                )
            )
            # Done here, unless it waits for the conversion
            await asyncio.wait(saves, timeout=0.1)
        return await paired(manager, entry)

    def _fail_to_write(*args: Any) -> None:
        raise ValueError("Not JSON serializable")

    with (
        patch.object(AppleHomeManager, "_async_paired", _rules_saved_meanwhile),
        patch.object(AppleHomeManager, "_async_write_bridge_rules", _fail_to_write),
    ):
        await async_setup_homekit(hass)
        await hass.async_block_till_done()

    assert hass.data[DATA_MANAGER].data.rules.domains == saved


@pytest.mark.usefixtures("bridge_size")
async def test_extra_bridge_given_a_button_while_it_is_removed_stays(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty bridge given a doorbell while it stops to be removed stays."""
    entity_registry.async_get_or_create(
        "switch", "demo", "fountain", suggested_object_id="fountain"
    )
    _set_states(hass)
    doorbell = _add_device(hass, device_registry, "Doorbell")
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    entry = hass.config_entries.async_get_entry(extra)
    assert entry is not None
    unload = hass.config_entries.async_unload

    async def _button_added_as_it_unloads(entry_id: str, **kwargs: Any) -> bool:
        unloaded = await unload(entry_id, **kwargs)
        if entry_id == extra:
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, "devices": [doorbell.id]}
            )
        return unloaded

    entity_registry.async_remove("switch.fountain")
    hass.states.async_remove("switch.fountain")
    with patch.object(hass.config_entries, "async_unload", _button_added_as_it_unloads):
        await async_reconcile(hass, freezer)

    assert hass.config_entries.async_get_entry(extra) is entry


async def test_waiting_accessory_starts_with_its_fixed_options(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a waiting accessory checks support with the options as they are now."""
    hass.states.async_set(
        "media_player.speaker", "on", {EntityStateAttribute.SUPPORTED_FEATURES: 384}
    )
    accessory = _legacy_accessory("media_player.speaker", 21080)
    accessory.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        accessory,
        options={
            **accessory.options,
            CONF_ENTITY_CONFIG: {
                "media_player.speaker": {"feature_list": [{"feature": "play_pause"}]}
            },
        },
    )
    await async_setup_homekit(hass)
    assert accessory.runtime_data.homekit.start_stalled

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="media_player.speaker",
        changes={"feature_list": ["on_off"]},
    )
    hass.states.async_set(
        "media_player.speaker", "on", {EntityStateAttribute.SUPPORTED_FEATURES: 392}
    )
    await hass.async_block_till_done()

    assert accessory.runtime_data.homekit.status == STATUS_RUNNING


async def test_bridge_converted_after_taking_over_keeps_what_it_paired(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test a bridge converting late keeps its accessories another bridge shares too."""
    _set_states(hass)
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    main.add_to_hass(hass)
    other = legacy_bridge("Other", 21064, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]})
    other.add_to_hass(hass)
    key = f"{DOMAIN}.{other.entry_id}.aids"
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {"allocations": {"switch.fountain": 2}},
    }
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id,
        {main.entry_id: ["light.kitchen", "switch.fountain"], other.entry_id: []},
        rules=Rules(domains=frozenset({"light"})).as_dict(),
    )

    await async_setup_homekit(hass)

    assert hass.data[DATA_MANAGER].data.bridges[other.entry_id] == ["switch.fountain"]


@pytest.mark.parametrize(
    ("rules", "allocations"),
    [
        pytest.param(
            Rules(domains=frozenset({"light"}), never=("switch.fountain",)),
            {"switch.fountain": 2},
            id="paired_never_shared",
        ),
        pytest.param(
            Rules(domains=frozenset({"light"}), never_globs=("switch.*",)),
            {"switch.fountain": 2},
            id="paired_never_shared_pattern",
        ),
        pytest.param(
            Rules(
                domains=frozenset({"light"}),
                always=("switch.fountain",),
                never_globs=("switch.*",),
            ),
            {},
            id="always_shared_beats_pattern",
        ),
    ],
)
async def test_bridge_converted_after_taking_over_keeps_paired_and_always_shared(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    rules: Rules,
    allocations: dict[str, int],
) -> None:
    """Test a bridge converting late keeps what it paired, and what is always shared.

    What it paired stays, so the Apple Home app keeps it; an entity named to
    always share wins over a pattern, as the rules do.
    """
    _set_states(hass)
    main = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_NAME: "Main", CONF_PORT: 21063, CONF_UNIQUE_LINKED_SENSORS: False},
        options={CONF_RULES: Rules(domains=frozenset({"light"})).as_dict()},
    )
    main.add_to_hass(hass)
    other = legacy_bridge("Other", 21064, {CONF_INCLUDE_ENTITIES: ["switch.fountain"]})
    other.add_to_hass(hass)
    key = f"{DOMAIN}.{other.entry_id}.aids"
    hass_storage[key] = {
        "version": 1,
        "minor_version": 1,
        "key": key,
        "data": {"allocations": allocations},
    }
    hass_storage[STORAGE_KEY] = stored_apple_home(
        main.entry_id,
        {main.entry_id: ["light.kitchen", "light.porch"], other.entry_id: []},
        rules=rules.as_dict(),
    )

    await async_setup_homekit(hass)

    assert bridged_entities(hass, other.entry_id) == {"switch.fountain"}


async def test_waiting_accessory_starts_once_its_options_are_fixed(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test fixing the options of a waiting accessory starts it, with no state change."""
    hass.states.async_set(
        "media_player.speaker", "on", {EntityStateAttribute.SUPPORTED_FEATURES: 384}
    )
    accessory = _legacy_accessory("media_player.speaker", 21080)
    accessory.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        accessory,
        options={
            **accessory.options,
            CONF_ENTITY_CONFIG: {
                "media_player.speaker": {"feature_list": [{"feature": "play_pause"}]}
            },
        },
    )
    await async_setup_homekit(hass)
    assert accessory.runtime_data.homekit.start_stalled

    homekit = accessory.runtime_data.homekit
    # Another entity's options leave it alone
    hass.states.async_set("light.kitchen", "on")
    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="light.kitchen",
        changes={CONF_NAME: "Kitchen"},
    )
    await hass.async_block_till_done()
    assert accessory.runtime_data.homekit is homekit

    await ws_client.command(
        type="homekit/entity_config/update",
        entity_id="media_player.speaker",
        changes={"feature_list": ["on_off"]},
    )
    await hass.async_block_till_done()

    assert accessory.runtime_data.homekit.status == STATUS_RUNNING


async def test_hidden_tv_on_a_bridge_is_suggested_on_its_own(
    hass: HomeAssistant, ws_client: AppleHomeClient, entity_registry: er.EntityRegistry
) -> None:
    """Test a hidden TV a bridge shares, as named, is still suggested on its own."""
    entity_registry.async_get_or_create(
        "media_player",
        "test",
        "tv",
        suggested_object_id="tv",
        hidden_by=er.RegistryEntryHider.USER,
    )
    _set_states(hass)
    legacy_bridge(
        "First", 21063, {CONF_INCLUDE_ENTITIES: ["media_player.tv"]}
    ).add_to_hass(hass)
    await async_setup_homekit(hass)

    overview = await ws_client.overview()

    assert {
        suggestion["entity_id"]: suggestion["reason"]
        for suggestion in overview["suggestions"]
    } == {"media_player.tv": "on_bridge"}


async def test_cancelled_action_on_a_bridge_is_logged(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test an action cut short on one bridge is logged like a failed one."""
    _set_states(hass)
    bridge = legacy_bridge("First", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    bridge.add_to_hass(hass)
    await async_setup_homekit(hass)

    async def _cancelled(entry_id: str, homekit: Any) -> None:
        raise asyncio.CancelledError

    await hass.data[DATA_MANAGER]._async_on_each_running(
        [bridge.entry_id], _cancelled, "Could not update %s"
    )

    assert "Could not update First" in caplog.text


async def test_yaml_import_that_fails_is_reported(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a YAML import failing as a whole asks to keep the YAML."""
    with patch(
        "homeassistant.components.homekit.async_import_new_bridges_from_yaml",
        side_effect=ValueError,
    ):
        assert await async_setup_component(
            hass, DOMAIN, {DOMAIN: [{CONF_NAME: "Lounge", CONF_PORT: 21064}]}
        )
        await hass.async_block_till_done()

    assert issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_unknown"
    )
    assert not issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )


@pytest.mark.parametrize(
    "result",
    [
        pytest.param({"type": FlowResultType.FORM, "step_id": "user"}, id="form"),
        pytest.param(
            {"type": FlowResultType.ABORT, "reason": "already_in_progress"},
            id="abort_without_an_issue",
        ),
    ],
)
async def test_yaml_bridge_not_created_is_reported(
    hass: HomeAssistant, result: dict[str, Any]
) -> None:
    """Test a YAML bridge whose import created no entry is reported, until it does."""
    await async_setup_homekit(hass)
    config = {DOMAIN: [{CONF_NAME: "Lounge", CONF_PORT: 21064}]}

    with patch.object(
        hass.config_entries.flow, "async_init", AsyncMock(return_value=result)
    ):
        assert await async_import_new_bridges_from_yaml(hass, config) == {"unknown"}
        assert await async_import_new_bridges_from_yaml(hass, config) == {"unknown"}


@pytest.mark.usefixtures("bridge_size")
async def test_extra_bridge_failing_to_be_removed_runs_again(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty bridge whose removal fails runs again, and stays."""
    entity_registry.async_get_or_create(
        "switch", "demo", "fountain", suggested_object_id="fountain"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    entry = hass.config_entries.async_get_entry(extra)
    assert entry is not None

    entity_registry.async_remove("switch.fountain")
    hass.states.async_remove("switch.fountain")
    manager = hass.data[DATA_MANAGER]
    with patch.object(
        AppleHomeManager, "async_remove_entry", side_effect=OSError("Disk full")
    ):
        # The rules are saved all the same
        await ws_client.command(
            type="homekit/rules/update", rules=manager.data.rules.as_dict()
        )

    assert "Could not remove unused HomeKit bridge" in caplog.text
    assert entry.state is ConfigEntryState.LOADED
    assert extra in manager.data.bridges


async def test_bridge_takes_what_was_shared_while_it_started(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge takes the entities shared while it started, once it runs."""
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    homekit = entry.runtime_data.homekit
    homekit.status = STATUS_WAIT
    hass.states.async_set("light.garage", "off")
    await async_reconcile(hass, freezer)
    assert "light.garage" not in bridged_entities(hass, main)

    homekit._async_set_status(STATUS_RUNNING)
    await async_reconcile(hass, freezer)

    assert "light.garage" in bridged_entities(hass, main)


@pytest.mark.usefixtures("bridge_size")
async def test_take_over_merges_only_running_bridges(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test taking over merges no bridge into one that does not run."""
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    await ws_client.command(type="homekit/management/set", management="manual")
    entity_registry.async_remove("light.porch")
    hass.states.async_remove("light.porch")
    await async_reconcile(hass, freezer)
    main_entry = hass.config_entries.async_get_entry(main)
    assert main_entry is not None
    main_entry.runtime_data.homekit.status = STATUS_WAIT

    await ws_client.command(type="homekit/management/set", management="auto")

    assert hass.config_entries.async_get_entry(extra) is not None
    assert "switch.fountain" in hass.data[DATA_MANAGER].data.bridges[extra]


@pytest.mark.usefixtures("bridge_size")
async def test_take_over_keeps_a_merged_bridge_that_does_not_stop(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge merged away that does not stop keeps its entry."""
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    await ws_client.command(type="homekit/management/set", management="manual")
    entity_registry.async_remove("light.porch")
    hass.states.async_remove("light.porch")
    await async_reconcile(hass, freezer)

    with patch(
        "homeassistant.components.homekit.async_unload_entry", return_value=False
    ):
        await ws_client.command(type="homekit/management/set", management="auto")

    assert "Could not remove merged HomeKit bridge" in caplog.text
    assert hass.config_entries.async_get_entry(extra) is not None


@pytest.mark.usefixtures("bridge_size")
async def test_take_over_starts_a_merged_bridge_again_that_was_not_removed(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge merged away that stopped, but was not removed, runs again."""
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    await ws_client.command(type="homekit/management/set", management="manual")
    entity_registry.async_remove("light.porch")
    hass.states.async_remove("light.porch")
    await async_reconcile(hass, freezer)

    with patch.object(
        hass.config_entries, "async_remove", side_effect=OSError("Disk full")
    ):
        await ws_client.command(type="homekit/management/set", management="auto")

    entry = hass.config_entries.async_get_entry(extra)
    assert entry is not None
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "main_devices",
    [
        pytest.param([], id="moved"),
        # Not moved, as the bridge it stays on has it already
        pytest.param(["doorbell"], id="on_both"),
    ],
)
async def test_merged_bridge_not_removed_lets_its_doorbell_go(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
    main_devices: list[str],
) -> None:
    """Test a bridge merged away that was not removed no longer shares its doorbell.

    The bridge it moved to does, so it is not shared twice.
    """
    _set_states(hass)
    doorbell = _add_device(hass, device_registry, "doorbell")
    mock_device_triggers(hass, {doorbell.id: [{"event_type": "ring"}]})
    main = await _set_up_recommended(hass, ws_client)
    second = (await ws_client.command(type="homekit/bridge/create", empty=True))[
        "entry_id"
    ]
    await ws_client.command(
        type="homekit/entry/update", entry_id=second, devices=[doorbell.id]
    )
    await ws_client.command(
        type="homekit/entry/update",
        entry_id=main,
        devices=[{"doorbell": doorbell.id}[name] for name in main_devices],
    )
    await async_reconcile(hass, freezer)

    with patch.object(
        hass.config_entries, "async_remove", side_effect=OSError("Disk full")
    ):
        await ws_client.command(type="homekit/management/set", management="auto")

    entry = hass.config_entries.async_get_entry(second)
    assert entry is not None
    assert entry.options[CONF_DEVICES] == []
    main_entry = hass.config_entries.async_get_entry(main)
    assert main_entry is not None
    assert main_entry.options[CONF_DEVICES] == [doorbell.id]


async def test_removed_bridge_does_not_save_its_ids_again(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    ws_client: AppleHomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the IDs of a removed bridge are not written back by a save still waiting."""
    _set_states(hass)
    main = await _set_up_recommended(hass, ws_client)
    entry = hass.config_entries.async_get_entry(main)
    assert entry is not None
    aid_storage = entry.runtime_data.homekit.aid_storage
    assert aid_storage is not None
    aid_storage.get_or_allocate_aid_for_entity_id("light.new")
    aid_storage.async_schedule_save()

    await hass.config_entries.async_remove(main)
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert f"{DOMAIN}.{main}.aids" not in hass_storage


async def test_sharing_an_entity_not_there_is_refused(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test no exception is saved to share an entity that is not there."""
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)

    assert (
        await ws_client.error(
            type="homekit/entity/share", entity_id="light.gone", share=True
        )
        == "not_found"
    )
    assert "light.gone" not in hass.data[DATA_MANAGER].data.rules.always


async def test_bridges_are_not_given_to_home_assistant_while_paused(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test Home Assistant does not take over while Apple Home is switched off.

    No bridge runs then, so none would be merged.
    """
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await ws_client.command(type="homekit/management/set", management="manual")
    await ws_client.command(type="homekit/set_enabled", enabled=False)

    assert (
        await ws_client.error(type="homekit/management/set", management="auto")
        == "paused"
    )
    assert hass.data[DATA_MANAGER].data.management == MANAGEMENT_MANUAL


@pytest.mark.usefixtures("bridge_size")
async def test_take_over_keeps_a_merged_bridge_it_could_not_remove(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge merged away whose removal fails is removed again later."""
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    await ws_client.command(type="homekit/management/set", management="manual")
    entity_registry.async_remove("light.porch")
    hass.states.async_remove("light.porch")
    await async_reconcile(hass, freezer)

    remove_entry = AppleHomeManager.async_remove_entry
    failed = False

    async def _fail_once(manager: AppleHomeManager, entry_id: str) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("Disk full")
        await remove_entry(manager, entry_id)

    with patch.object(AppleHomeManager, "async_remove_entry", _fail_once):
        await ws_client.command(type="homekit/management/set", management="auto")

    assert "Could not remove merged HomeKit bridge" in caplog.text
    # Kept as a bridge that shares nothing, which goes once it can
    assert hass.config_entries.async_get_entry(extra) is None


@pytest.mark.usefixtures("bridge_size")
async def test_take_over_keeps_the_reminder_of_a_merged_bridge_it_could_not_remove(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a bridge merged away that stays, as it cannot be removed, is still to pair."""
    entity_registry.async_get_or_create(
        "light", "demo", "porch", suggested_object_id="porch"
    )
    _set_states(hass)
    await _set_up_recommended(hass, ws_client)
    await async_reconcile(hass, freezer)
    extra = (await ws_client.overview())["bridges"][1]["entry_id"]
    assert issue_registry.async_get_issue(DOMAIN, f"new_bridge_to_pair_{extra}")
    await ws_client.command(type="homekit/management/set", management="manual")
    entity_registry.async_remove("light.porch")
    hass.states.async_remove("light.porch")
    await async_reconcile(hass, freezer)

    with patch.object(
        AppleHomeManager, "async_remove_entry", side_effect=OSError("Disk full")
    ):
        await ws_client.command(type="homekit/management/set", management="auto")

    assert hass.config_entries.async_get_entry(extra) is not None
    assert issue_registry.async_get_issue(DOMAIN, f"new_bridge_to_pair_{extra}")


async def test_take_over_renames_a_merged_bridge_it_could_not_remove(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a bridge merged away that stays gives its name to the main bridge.

    Otherwise both would be named after Home Assistant.
    """
    _set_states(hass)
    main = legacy_bridge("Living room", 21063, {CONF_INCLUDE_DOMAINS: ["light"]})
    main.add_to_hass(hass)
    named = legacy_bridge("Home Assistant", 21064, {CONF_INCLUDE_DOMAINS: ["switch"]})
    named.add_to_hass(hass)
    await async_setup_homekit(hass)

    with patch.object(
        AppleHomeManager, "async_remove_entry", side_effect=OSError("Disk full")
    ):
        await ws_client.command(type="homekit/management/set", management="auto")

    assert "Could not remove merged HomeKit bridge" in caplog.text
    assert main.data[CONF_NAME] == "Home Assistant"
    assert named.data[CONF_NAME] == "Living room"


async def test_bridge_added_when_sharing_with_it_fails(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a bridge the user adds is reported as added, also when sharing fails.

    Otherwise the page would offer to add it again.
    """
    _set_states(hass)
    await async_set_up_apple_home(hass, "recommended")

    with patch.object(
        AppleHomeManager, "async_reconcile", side_effect=OSError("Disk full")
    ):
        result = await ws_client.command(type="homekit/bridge/create", empty=True)

    assert hass.config_entries.async_get_entry(result["entry_id"])
    assert "Could not share with the new HomeKit bridge yet" in caplog.text
