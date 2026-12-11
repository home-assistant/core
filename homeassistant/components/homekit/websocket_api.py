"""Websocket API for the Apple Home page."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import asdict
import ipaddress
from typing import Any

import probatio

from homeassistant.components import websocket_api
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_CODE,
    CONF_DEVICES,
    CONF_ENTITY_ID,
    CONF_IP_ADDRESS,
    CONF_NAME,
    CONF_PORT,
    CONF_TYPE,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.json import json_bytes, json_fragment
from homeassistant.util.hass_dict import HassKey

from .const import (
    BRIDGE_NAME,
    CAMERA_MODE_SECURE_VIDEO,
    CONF_ADVERTISE_IP,
    CONF_CAMERA_MODE,
    CONF_FEATURE_LIST,
    CONF_LINKED_MOTION_SENSOR,
    CONF_STREAM_SOURCE,
    CONF_UNIQUE_LINKED_SENSORS,
    CONF_VIDEO_CODEC,
    DATA_MANAGER,
    DEFAULT_PORT,
    DEFAULT_SHARED_DOMAINS,
    DEFAULT_VIDEO_CODEC,
    DOMAIN,
    ERR_OPTION_CONFLICT,
    ERR_PAUSED,
    MANAGEMENT_AUTO,
    MANAGEMENT_MANUAL,
    SHARED_DOMAINS,
    SIGNAL_APPLE_HOME_UPDATED,
    STATUS_READY,
    STATUS_RUNNING,
    STATUS_WAIT,
    VIDEO_CODEC_COPY,
    Unmatched,
)
from .entity_options import (
    entity_option_defaults,
    entity_option_fields,
    from_form,
    to_form,
    uses_feature_list,
)
from .linked_sensors import async_detect_linked_sensors
from .manager import AppleHomeManager, accessory_entity_id
from .models import (
    ChangeNotApplied,
    EntryNotCreated,
    HomeKitConfigEntry,
    entry_config,
    entry_is_accessory,
    running_entry_data,
)
from .rules import (
    LocationLookup,
    Preview,
    Rules,
    async_state_is_bridgeable,
    entry_is_hidden,
)
from .util import (
    async_get_trigger_devices,
    async_port_is_available,
    get_media_player_features,
    mdns_name,
    state_needs_accessory_mode,
    with_yaml_identity,
)

ERR_NAME_IN_USE = "name_in_use"
ERR_PORT_IN_USE = "port_in_use"
ERR_BRIDGE_FULL = "bridge_full"

RULES_FIELD = probatio.All(dict, Rules.from_dict)
UNMATCHED_FIELD = probatio.All(str, probatio.Coerce(Unmatched))
NAME_FIELD = probatio.All(cv.string, mdns_name, probatio.Length(min=3, max=25))
MANAGEMENT_FIELD = probatio.In((MANAGEMENT_AUTO, MANAGEMENT_MANUAL))
# Entity options the page does not get back, as diagnostics leave them out too
SECRETS = (ATTR_CODE, CONF_STREAM_SOURCE)


# Encoded once per change, for every open page
_OVERVIEW_CACHE: HassKey[tuple[int, dict[str, json_fragment]]] = HassKey(
    f"{DOMAIN}_overview_cache"
)
_CATALOG_CACHE: HassKey[tuple[int, json_fragment]] = HassKey(f"{DOMAIN}_catalog_cache")


@callback
def async_setup_websocket_api(hass: HomeAssistant) -> None:
    """Register the websocket commands of the Apple Home page."""
    for command in (
        ws_subscribe,
        ws_entities,
        ws_rules_preview,
        ws_rules_update,
        ws_management_preview,
        ws_management_set,
        ws_bridge_create,
        ws_entry_update,
        ws_entry_unpair,
        ws_accessory_create,
        ws_entity_share,
        ws_entity_config_get,
        ws_entity_config_update,
        ws_trigger_devices,
        ws_set_enabled,
    ):
        websocket_api.async_register_command(hass, command)


def _get_entry(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> HomeKitConfigEntry | None:
    """Return the entry of the message, or send an error."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Entry not found")
        return None
    return entry


def _bridge_found(
    manager: AppleHomeManager,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> bool:
    """Return if the message names no bridge or a known one, or send an error."""
    if (entry_id := msg.get("entry_id")) is None or entry_id in manager.data.bridges:
        return True
    connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Bridge not found")
    return False


def _preview_result(preview: Preview, token: str) -> dict[str, Any]:
    """Return a preview with the token that confirms it."""
    return {**asdict(preview), "token": token}


def _entry_status(entry: HomeKitConfigEntry, paused: bool) -> dict[str, Any]:
    """Return the settings and pairing state of a bridge or accessory.

    Its pairing is only known while it runs, so the status tells a stopped
    one from one that is not paired.
    """
    config = _with_name_and_port(entry_config(entry))
    status: dict[str, Any] = {
        "entry_id": entry.entry_id,
        "title": entry.title,
        CONF_NAME: config[CONF_NAME],
        CONF_PORT: config[CONF_PORT],
        CONF_IP_ADDRESS: config.get(CONF_IP_ADDRESS),
        CONF_ADVERTISE_IP: config.get(CONF_ADVERTISE_IP, []),
        "disabled": entry.disabled_by is not None,
        "status": "stopped",
        "paired": False,
        "setup_code": None,
        "pairing_qr_url": None,
    }
    if entry.state is not ConfigEntryState.LOADED:
        return status
    entry_data = entry.runtime_data
    homekit = entry_data.homekit
    if homekit.status in (STATUS_READY, STATUS_WAIT):
        # Set up, but it does not start while Apple Home is paused
        status["status"] = "paused" if paused else "starting"
    if homekit.status != STATUS_RUNNING or (driver := homekit.driver) is None:
        return status
    status["status"] = "running"
    status["paired"] = bool(driver.state.paired)
    if not status["paired"]:
        status["setup_code"] = entry_data.setup_code()
        status["pairing_qr_url"] = entry_data.pairing_qr_url(entry.entry_id)
    return status


def _with_name_and_port(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return the data of an entry with the name and port it uses.

    An entry from YAML that was never set up since has neither stored yet.
    """
    return {CONF_NAME: BRIDGE_NAME, CONF_PORT: DEFAULT_PORT, **data}


@callback
def _overview(hass: HomeAssistant, manager: AppleHomeManager) -> dict[str, Any]:
    """Return everything the Apple Home page shows."""
    data = manager.data
    bridges: list[dict[str, Any]] = []
    for entry_id, entities in data.bridges.items():
        if (entry := hass.config_entries.async_get_entry(entry_id)) is None:
            continue
        bridges.append(
            {
                **_entry_status(entry, manager.paused),
                "main": entry_id == data.main_bridge,
                CONF_DEVICES: manager.trigger_devices(entry_id),
                "rules": manager.bridge_rules(entry_id).as_dict()
                if data.management == MANAGEMENT_MANUAL
                else None,
                "entity_count": len(entities),
                "capacity": manager.capacity(entry_id),
                "no_longer_matching": sorted(
                    manager.no_longer_matching.get(entry_id, set())
                ),
                "waiting": sorted(manager.waiting.get(entry_id, set())),
                "not_added": sorted(_not_added(entry).intersection(entities)),
            }
        )
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    return {
        "enabled": not manager.paused,
        "management": data.management,
        "rules": manager.rules_for(None).as_dict(),
        "bridges": bridges,
        "accessories": [
            {
                **_entry_status(entry, manager.paused),
                CONF_ENTITY_ID: accessory_entity_id(entry),
            }
            for entry in entries
            if entry_is_accessory(entry)
        ],
        "suggestions": manager.async_suggestions(),
        "waiting": sorted(manager.waiting.get(None, set())),
    }


def _not_added(entry: HomeKitConfigEntry) -> set[str]:
    """Return the entities a running bridge could not add."""
    if entry.state is not ConfigEntryState.LOADED:
        return set()
    return entry.runtime_data.homekit.not_added


def _unique_linked_sensors(entry: HomeKitConfigEntry | None) -> bool:
    """Return if the entry links only sensors of a kind its device has one of.

    One from before the setting was added links the last of each kind.
    """
    return entry.data.get(CONF_UNIQUE_LINKED_SENSORS, False) if entry else True


def _sharing_entry(
    hass: HomeAssistant, manager: AppleHomeManager, entity_id: str
) -> HomeKitConfigEntry | None:
    """Return the accessory or bridge that shares an entity, or would."""
    if entry := manager.accessory_entries().get(entity_id):
        return entry
    if bridged_on := manager.bridges_sharing(entity_id):
        return hass.config_entries.async_get_entry(bridged_on[0])
    # Sharing one of these pairs it on its own
    if (state := hass.states.get(entity_id)) and state_needs_accessory_mode(state):
        return None
    if entry_id := manager.data.main_bridge:
        return hass.config_entries.async_get_entry(entry_id)
    return None


@callback
def _entity_info(
    hass: HomeAssistant,
    manager: AppleHomeManager,
    entity_ids: Iterable[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return where Apple Home shares entities."""
    wanted = set(entity_ids) if entity_ids is not None else None
    entity_config = manager.data.entity_config
    info: dict[str, dict[str, Any]] = {}
    for entry_id, entities in manager.data.bridges.items():
        entry = hass.config_entries.async_get_entry(entry_id)
        not_added = _not_added(entry) if entry else set()
        for entity_id in entities:
            if wanted is not None and entity_id not in wanted:
                continue
            # Bridges from before Apple Home can share an entity more than once
            if entity_id in info:
                info[entity_id]["entry_ids"].append(entry_id)
                # Shared as soon as any of them added it
                if (
                    info[entity_id]["kind"] == "not_added"
                    and entity_id not in not_added
                ):
                    info[entity_id].update(
                        entry_id=entry_id,
                        kind="bridge",
                        show_as=entity_config.get(entity_id, {}).get(CONF_TYPE),
                    )
                continue
            info[entity_id] = {
                "entry_id": entry_id,
                "entry_ids": [entry_id],
                # The bridge failed to add it, so Apple Home does not have it
                "kind": "not_added" if entity_id in not_added else "bridge",
                "show_as": entity_config.get(entity_id, {}).get(CONF_TYPE),
            }
    for key, entity_ids_waiting in manager.waiting.items():
        for entity_id in entity_ids_waiting:
            if (wanted is None or entity_id in wanted) and entity_id not in info:
                info[entity_id] = {
                    "entry_id": key,
                    "entry_ids": [key] if key else [],
                    "kind": "waiting",
                    "show_as": None,
                }
    # Setups from before Apple Home can pair an entity more than once
    paired: dict[str, list[str]] = {}
    for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False):
        if entry_is_accessory(entry) and (
            paired_entity_id := accessory_entity_id(entry)
        ):
            paired.setdefault(paired_entity_id, []).append(entry.entry_id)
    for entity_id, entry in manager.accessory_entries().items():
        if wanted is None or entity_id in wanted:
            # Bridges from before Apple Home can share it as well
            bridged_on = info.get(entity_id, {}).get("entry_ids", [])
            paired_again = [
                entry_id for entry_id in paired[entity_id] if entry_id != entry.entry_id
            ]
            info[entity_id] = {
                "entry_id": entry.entry_id,
                "entry_ids": [entry.entry_id, *paired_again, *bridged_on],
                "kind": "accessory",
                "show_as": entity_config.get(entity_id, {}).get(CONF_TYPE),
            }
    return info


@callback
def _catalog(hass: HomeAssistant) -> dict[str, Any]:
    """Return how many entities each domain and place has.

    Place counts leave out entities HomeKit has no accessory for, and TVs,
    cameras and locks, which are paired on their own.
    """
    lookup = LocationLookup(hass)
    domains: dict[str, dict[str, int]] = {
        domain: {"count": 0, "unsupported": 0} for domain in SHARED_DOMAINS
    }
    unsupported: dict[str, list[str]] = {domain: [] for domain in SHARED_DOMAINS}
    areas: Counter[str] = Counter()
    floors: Counter[str] = Counter()
    labels: Counter[str] = Counter()
    for state in hass.states.async_all():
        if (counts := domains.get(state.domain)) is None:
            continue
        if entry_is_hidden(entry := lookup.entry(state.entity_id)):
            continue
        counts["count"] += 1
        if not async_state_is_bridgeable(state):
            counts["unsupported"] += 1
            unsupported[state.domain].append(state.entity_id)
            continue
        if state_needs_accessory_mode(state):
            continue
        area_id, floor_id = lookup.area_and_floor(entry)
        if area_id:
            areas[area_id] += 1
        if floor_id:
            floors[floor_id] += 1
        labels.update(lookup.labels(entry))
    return {
        "domains": [
            {
                "id": domain,
                "default": domain in DEFAULT_SHARED_DOMAINS,
                **domains[domain],
                "unsupported_entities": unsupported[domain],
            }
            for domain in SHARED_DOMAINS
        ],
        "areas": areas,
        "floors": floors,
        "labels": labels,
    }


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "homekit/subscribe"})
@callback
def ws_subscribe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send the Apple Home overview now and whenever it changes.

    Each message has the overview and where each entity is shared. The
    catalog comes with the first message, and again only when it changes.
    """
    manager = hass.data[DATA_MANAGER]
    sent_catalog: int | None = None

    @callback
    def _send(fresh: bool = False) -> None:
        nonlocal sent_catalog
        cached = hass.data.get(_OVERVIEW_CACHE)
        if fresh or cached is None or cached[0] != manager.revision:
            cached = hass.data[_OVERVIEW_CACHE] = (
                manager.revision,
                {
                    "overview": json_fragment(json_bytes(_overview(hass, manager))),
                    "entities": json_fragment(json_bytes(_entity_info(hass, manager))),
                },
            )
        message = cached[1]
        if sent_catalog != manager.catalog_revision:
            catalog = hass.data.get(_CATALOG_CACHE)
            if fresh or catalog is None or catalog[0] != manager.catalog_revision:
                catalog = hass.data[_CATALOG_CACHE] = (
                    manager.catalog_revision,
                    json_fragment(json_bytes(_catalog(hass))),
                )
            sent_catalog = manager.catalog_revision
            message = {**message, "catalog": catalog[1]}
        connection.send_message(websocket_api.event_message(msg["id"], message))

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(
        hass, SIGNAL_APPLE_HOME_UPDATED, _send
    )
    connection.send_result(msg["id"])
    _send(fresh=True)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/entities",
        probatio.Optional("entity_ids"): [cv.entity_id],
    }
)
@callback
def ws_entities(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return where Apple Home shares entities."""
    connection.send_result(
        msg["id"], _entity_info(hass, hass.data[DATA_MANAGER], msg.get("entity_ids"))
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/rules/preview",
        probatio.Optional("entry_id"): probatio.Any(None, str),
        probatio.Required("rules"): RULES_FIELD,
    }
)
@callback
def ws_rules_preview(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return what saving the rules would do to paired entities."""
    manager = hass.data[DATA_MANAGER]
    entry_id = msg.get("entry_id")
    if not _bridge_found(manager, connection, msg):
        return
    preview = manager.async_preview(entry_id, msg["rules"])
    connection.send_result(
        msg["id"],
        _preview_result(
            preview, manager.rules_preview_token(entry_id, msg["rules"], preview)
        ),
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/rules/update",
        probatio.Optional("entry_id"): probatio.Any(None, str),
        probatio.Required("rules"): RULES_FIELD,
        probatio.Optional("unmatched", default=Unmatched.KEEP): UNMATCHED_FIELD,
        # The token of the preview the user confirmed
        probatio.Optional("preview"): str,
    }
)
@websocket_api.async_response
async def ws_rules_update(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Save the rules of a bridge, or of Apple Home as a whole."""
    manager = hass.data[DATA_MANAGER]
    try:
        await manager.async_set_rules(
            msg.get("entry_id"), msg["rules"], msg["unmatched"], msg.get("preview")
        )
    except ChangeNotApplied as err:
        connection.send_error(msg["id"], err.reason, "The rules were not saved")
        return
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/management/preview",
        probatio.Required("management"): MANAGEMENT_FIELD,
    }
)
@callback
def ws_management_preview(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return what switching who manages the bridges would do."""
    manager = hass.data[DATA_MANAGER]
    preview = manager.async_preview_management(msg["management"])
    connection.send_result(
        msg["id"], _preview_result(preview, manager.management_preview_token(preview))
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/management/set",
        probatio.Required("management"): MANAGEMENT_FIELD,
        # The token of the preview the user confirmed
        probatio.Optional("preview"): str,
    }
)
@websocket_api.async_response
async def ws_management_set(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Switch between Home Assistant and the user managing the bridges."""
    manager = hass.data[DATA_MANAGER]
    # Only running bridges are merged, and none runs while switched off
    if manager.paused and msg["management"] == MANAGEMENT_AUTO:
        connection.send_error(msg["id"], ERR_PAUSED, "Apple Home is switched off")
        return
    try:
        await manager.async_set_management(msg["management"], msg.get("preview"))
    except ChangeNotApplied as err:
        connection.send_error(msg["id"], err.reason, "The bridges were not changed")
        return
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/bridge/create",
        probatio.Optional(CONF_NAME): NAME_FIELD,
        probatio.Optional("empty", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_bridge_create(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Add a bridge, which means the user manages the bridges from now on.

    Unless it is the only one: then Home Assistant keeps managing them.
    """
    manager = hass.data[DATA_MANAGER]
    # Checked first, as adding a bridge switches to managing them yourself
    if manager.paused:
        connection.send_error(msg["id"], ERR_PAUSED, "Apple Home is switched off")
        return
    rules = Rules.empty() if msg["empty"] else Rules()
    try:
        entry = await manager.async_add_bridge_for_user(msg.get(CONF_NAME), rules)
    except EntryNotCreated as err:
        connection.send_error(msg["id"], err.reason, "The bridge was not added")
        return
    connection.send_result(msg["id"], {"entry_id": entry.entry_id})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/entry/update",
        probatio.Required("entry_id"): str,
        probatio.Optional(CONF_NAME): NAME_FIELD,
        probatio.Optional(CONF_PORT): probatio.Port(),
        probatio.Optional(CONF_IP_ADDRESS): probatio.Any(
            None, probatio.All(ipaddress.ip_address, cv.string)
        ),
        probatio.Optional(CONF_ADVERTISE_IP): [
            probatio.All(ipaddress.ip_address, cv.string)
        ],
        probatio.Optional(CONF_DEVICES): [str],
        probatio.Optional("main"): True,
    }
)
@websocket_api.async_response
async def ws_entry_update(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Change the name, network or buttons and doorbells of a bridge or accessory."""
    manager = hass.data[DATA_MANAGER]
    # Looked up first, so the entry is not read before a wait
    supported = await async_get_trigger_devices(hass) if CONF_DEVICES in msg else {}
    # Not while Home Assistant takes over, which can merge the bridge away
    async with manager.lock:
        _async_update_entry(hass, connection, msg, manager, supported)


@callback
def _async_update_entry(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    manager: AppleHomeManager,
    supported: Mapping[str, str],
) -> None:
    if (entry := _get_entry(hass, connection, msg)) is None:
        return
    data = _with_name_and_port(entry.data)
    old_name, old_port = data[CONF_NAME], data[CONF_PORT]
    options = dict(entry.options)
    for key in (CONF_NAME, CONF_PORT, CONF_IP_ADDRESS, CONF_ADVERTISE_IP):
        if key in msg:
            data[key] = msg[key]
    # An empty value falls back to the addresses Home Assistant finds itself
    for key in (CONF_IP_ADDRESS, CONF_ADVERTISE_IP):
        if key in data and not data[key]:
            del data[key]
    if CONF_DEVICES in msg:
        if entry_is_accessory(entry):
            connection.send_error(
                msg["id"],
                websocket_api.ERR_NOT_SUPPORTED,
                "Only a bridge shares buttons and doorbells",
            )
            return
        devices: list[str] = list(dict.fromkeys(msg[CONF_DEVICES]))
        shared = manager.trigger_devices(entry.entry_id)
        # One it shares already stays allowed, also once it lost its triggers
        if not all(
            device_id in supported or device_id in shared for device_id in devices
        ):
            connection.send_error(
                msg["id"],
                websocket_api.ERR_INVALID_FORMAT,
                "Only a device with triggers HomeKit supports can be shared",
            )
            return
        current = len(shared)
        # The entities already on the bridge stay, so new devices need room
        room = manager.capacity(entry.entry_id) + current
        entities = len(manager.bridge_entities(entry.entry_id))
        if len(devices) > current and entities + len(devices) > room:
            connection.send_error(
                msg["id"],
                ERR_BRIDGE_FULL,
                "The bridge has no room for these buttons and doorbells",
            )
            return
        options[CONF_DEVICES] = devices

    others = [
        _with_name_and_port(entry_config(other))
        for other in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
        if other.entry_id != entry.entry_id
    ]
    # Only what changes, so a clash from before does not block other edits
    if data[CONF_NAME] != old_name and any(
        other[CONF_NAME] == data[CONF_NAME] for other in others
    ):
        connection.send_error(
            msg["id"], ERR_NAME_IN_USE, "Another bridge or accessory has this name"
        )
        return
    if data[CONF_PORT] != old_port and any(
        other[CONF_PORT] == data[CONF_PORT] for other in others
    ):
        connection.send_error(
            msg["id"], ERR_PORT_IN_USE, "Another bridge or accessory uses this port"
        )
        return
    # The bridge holds its own port, so only a new one is checked
    if data[CONF_PORT] != old_port and not async_port_is_available(data[CONF_PORT]):
        connection.send_error(
            msg["id"], ERR_PORT_IN_USE, "Another program on this host uses this port"
        )
        return
    if msg.get("main") and entry.entry_id not in manager.data.bridges:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_SUPPORTED, "Only a bridge can be main"
        )
        return

    title = data[CONF_NAME] if CONF_NAME in msg else entry.title
    hass.config_entries.async_update_entry(
        entry, title=title, data=with_yaml_identity(entry, data), options=options
    )
    # After the update, since a new main bridge can take over the rules
    if msg.get("main"):
        manager.async_set_main_bridge(entry.entry_id)
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/entry/unpair",
        probatio.Required("entry_id"): str,
    }
)
@callback
def ws_entry_unpair(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Remove all pairings of a bridge or accessory, so it can be paired again."""
    if (entry := _get_entry(hass, connection, msg)) is None:
        return
    if (entry_data := running_entry_data(hass, entry.entry_id)) is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_SUPPORTED, "Bridge is not running"
        )
        return
    # It tells the page itself
    entry_data.homekit.async_unpair()
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/accessory/create",
        probatio.Required(CONF_ENTITY_ID): cv.entity_id,
    }
)
@websocket_api.async_response
async def ws_accessory_create(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Pair an entity on its own."""
    if (state := hass.states.get(msg[CONF_ENTITY_ID])) is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Entity not found"
        )
        return
    if not async_state_is_bridgeable(state):
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_SUPPORTED, "HomeKit cannot share this"
        )
        return
    try:
        entry = await hass.data[DATA_MANAGER].async_create_accessory_entry(
            msg[CONF_ENTITY_ID]
        )
    except EntryNotCreated as err:
        connection.send_error(msg["id"], err.reason, "The accessory was not added")
        return
    connection.send_result(msg["id"], {"entry_id": entry.entry_id})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/entity/share",
        probatio.Required(CONF_ENTITY_ID): cv.entity_id,
        probatio.Required("share"): bool,
    }
)
@websocket_api.async_response
async def ws_entity_share(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Turn sharing an entity with Apple Home on or off."""
    manager = hass.data[DATA_MANAGER]
    entity_id = msg[CONF_ENTITY_ID]
    state = hass.states.get(entity_id)
    # A disabled entity has no state, but can be shared once it is enabled
    if (
        msg["share"]
        and state is None
        and er.async_get(hass).async_get(entity_id) is None
    ):
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Entity not found"
        )
        return
    if msg["share"] and state is not None and not async_state_is_bridgeable(state):
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_SUPPORTED, "HomeKit cannot share this"
        )
        return
    try:
        await manager.async_share_entity(entity_id, msg["share"])
    except EntryNotCreated as err:
        connection.send_error(msg["id"], err.reason, "Not shared with Apple Home")
        return
    connection.send_result(
        msg["id"], _entity_info(hass, manager, [entity_id]).get(entity_id)
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/entity_config/get",
        probatio.Required(CONF_ENTITY_ID): cv.entity_id,
    }
)
@callback
def ws_entity_config_get(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return the HomeKit options of an entity, with the form to edit them."""
    entity_id: str = msg[CONF_ENTITY_ID]
    if (state := hass.states.get(entity_id)) is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Entity not found"
        )
        return
    manager = hass.data[DATA_MANAGER]
    entry = _sharing_entry(hass, manager, entity_id)
    on_bridge = entry is not None and entry.entry_id in manager.data.bridges
    saved = to_form(manager.data.entity_config.get(entity_id, {}))
    # Secrets stay here: the page only learns which are set, and an update
    # without them keeps them
    values = {key: value for key, value in saved.items() if key not in SECRETS}
    # Detect as the bridge does
    detected = {
        key: value
        for key, value in async_detect_linked_sensors(
            hass, entity_id, _unique_linked_sensors(entry)
        ).items()
        if key not in values
    }
    defaults = entity_option_defaults(state)
    # What sharing a camera on its own starts with
    if manager.is_new_camera(entity_id):
        defaults[CONF_VIDEO_CODEC] = VIDEO_CODEC_COPY
    connection.send_result(
        msg["id"],
        {
            "entry_id": entry.entry_id if entry else None,
            "fields": entity_option_fields(state, on_bridge),
            "values": values,
            "set_secrets": sorted(key for key in SECRETS if key in saved),
            "defaults": defaults,
            "detected": detected,
            # Bridges with options of their own for it, chosen in a repair
            "conflict": entity_id in manager.option_conflicts,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/entity_config/update",
        probatio.Required(CONF_ENTITY_ID): cv.entity_id,
        # Only what changes, so another change saved meanwhile stays; None
        # removes an option
        probatio.Required("changes"): dict,
    }
)
@websocket_api.async_response
async def ws_entity_config_update(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Change the HomeKit options of an entity."""
    entity_id: str = msg[CONF_ENTITY_ID]
    changes: dict[str, Any] = msg["changes"]
    manager = hass.data[DATA_MANAGER]
    # As for reading them, so no options stay behind for an entity not there
    if (state := hass.states.get(entity_id)) is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Entity not found"
        )
        return
    if entity_id in manager.option_conflicts:
        connection.send_error(
            msg["id"],
            ERR_OPTION_CONFLICT,
            "Its bridges use different options; choose one set in Repairs first",
        )
        return
    entry = _sharing_entry(hass, manager, entity_id)
    if (
        changes.get(CONF_CAMERA_MODE) == CAMERA_MODE_SECURE_VIDEO
        and entry is not None
        and entry.entry_id in manager.data.bridges
    ):
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_SUPPORTED,
            "HomeKit Secure Video needs the camera paired on its own",
        )
        return
    values = to_form(manager.data.entity_config.get(entity_id, {})) | changes
    # A stale page can offer controls the player no longer has, and the
    # player can lose controls the saved ones list
    if isinstance(features := values.get(CONF_FEATURE_LIST), list) and all(
        isinstance(feature, str) for feature in features
    ):
        if state.state == STATE_UNAVAILABLE:
            if CONF_FEATURE_LIST in changes:
                connection.send_error(
                    msg["id"],
                    websocket_api.ERR_NOT_FOUND,
                    "The media player is not loaded, so its controls are not known",
                )
                return
        # A TV from YAML can list controls it does not use, which the form hides
        elif uses_feature_list(state) and (
            unsupported := set(features) - set(get_media_player_features(state))
        ):
            connection.send_error(
                msg["id"],
                websocket_api.ERR_INVALID_FORMAT,
                f"The media player does not support {', '.join(sorted(unsupported))}",
            )
            return
    # The camera records only with a motion sensor, linked or found
    if (
        values.get(CONF_CAMERA_MODE) == CAMERA_MODE_SECURE_VIDEO
        and (CONF_CAMERA_MODE in changes or CONF_LINKED_MOTION_SENSOR in changes)
        and not values.get(CONF_LINKED_MOTION_SENSOR)
        and CONF_LINKED_MOTION_SENSOR
        not in async_detect_linked_sensors(
            hass, entity_id, _unique_linked_sensors(entry)
        )
    ):
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            "HomeKit Secure Video needs a motion sensor",
        )
        return
    # What sharing a camera on its own starts with, as the options page shows
    seeded = manager.is_new_camera(entity_id)
    if seeded:
        values = {CONF_VIDEO_CODEC: VIDEO_CODEC_COPY} | values
    try:
        config = from_form(entity_id, values)
    except probatio.Invalid as err:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, str(err))
        return
    # Kept, though it is the default, as an unshared camera without options
    # starts copying
    if not config and entry is None and state.domain == CAMERA_DOMAIN:
        config[CONF_VIDEO_CODEC] = DEFAULT_VIDEO_CODEC
    await manager.async_set_entity_config(entity_id, config)
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "homekit/trigger_devices"})
@websocket_api.async_response
async def ws_trigger_devices(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return the devices with triggers a bridge can share as buttons and doorbells."""
    connection.send_result(
        msg["id"],
        [
            {"device_id": device_id, "name": name}
            for device_id, name in (await async_get_trigger_devices(hass)).items()
        ],
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "homekit/set_enabled",
        probatio.Required("enabled"): bool,
    }
)
@websocket_api.async_response
async def ws_set_enabled(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Pause or resume Apple Home as a whole."""
    await hass.data[DATA_MANAGER].async_set_enabled(msg["enabled"])
    connection.send_result(msg["id"])
