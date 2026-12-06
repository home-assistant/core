"""Test how the UniFi client options decide which client entities exist."""

from datetime import timedelta
from typing import Any

from aiounifi.models.message import MessageKey
from freezegun.api import freeze_time
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.unifi.const import (
    CLIENT_TRACKING_ALL,
    CLIENT_TRACKING_NONE,
    CLIENT_TRACKING_SELECTED,
    CONF_ALLOW_BANDWIDTH_SENSORS,
    CONF_ALLOW_UPTIME_SENSORS,
    CONF_BLOCK_CLIENT,
    CONF_CLIENT_SOURCE,
    CONF_CLIENT_TRACKING,
    CONF_DETECTION_TIME,
    CONF_IGNORE_LOCAL_MAC,
    CONF_SSID_FILTER,
    CONF_TRACK_CLIENTS,
    CONF_TRACK_DEVICES,
    CONF_TRACK_WIRED_CLIENTS,
    DEFAULT_DETECTION_TIME,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_HOME, STATE_NOT_HOME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.util import dt as dt_util

from .conftest import DEFAULT_SITE, ConfigEntryFactoryType, WebsocketMessageMock


def _wireless_client(mac: str, name: str, essid: str = "Home") -> dict[str, Any]:
    """Return a wireless client payload."""
    return {
        "ap_mac": "00:00:00:00:01:01",
        "essid": essid,
        "is_wired": False,
        "mac": mac,
        "name": name,
        "oui": "Producer",
        "rx_bytes-r": 2345000000.0,
        "tx_bytes-r": 6789000000.0,
        "uptime": 60,
    }


ACCESS_ONLY = _wireless_client("00:00:00:00:00:01", "Access only")
TRACKED_ONLY = _wireless_client("00:00:00:00:00:02", "Tracked only")
BOTH_LISTS = _wireless_client("00:00:00:00:00:03", "Both lists")
UNSELECTED = _wireless_client("00:00:00:00:00:04", "Unselected")
WIRED = {
    "hostname": "Wired",
    "is_wired": True,
    "mac": "00:00:00:00:00:05",
    "oui": "Producer",
    "wired-rx_bytes-r": 1234000000,
    "wired-tx_bytes-r": 5678000000,
    "uptime": 1600094505,
}
PRIVATE_MAC = _wireless_client("02:00:00:00:00:06", "Private MAC")
CLIENTS = [ACCESS_ONLY, TRACKED_ONLY, BOTH_LISTS, UNSELECTED, WIRED]

ACCESS_LIST = {CONF_BLOCK_CLIENT: [ACCESS_ONLY["mac"], BOTH_LISTS["mac"]]}
STATISTICS_ON = {CONF_ALLOW_BANDWIDTH_SENSORS: True, CONF_ALLOW_UPTIME_SENSORS: True}
TRACK_NONE = {CONF_CLIENT_TRACKING: CLIENT_TRACKING_NONE}
TRACK_ALL = {CONF_CLIENT_TRACKING: CLIENT_TRACKING_ALL}
TRACK_SELECTED = {
    CONF_CLIENT_TRACKING: CLIENT_TRACKING_SELECTED,
    CONF_CLIENT_SOURCE: [TRACKED_ONLY["mac"], BOTH_LISTS["mac"]],
}

PORT_DEVICE = {
    "board_rev": 2,
    "device_id": "mock-id",
    "ip": "10.0.1.1",
    "mac": "10:00:00:00:01:01",
    "last_seen": 1562600145,
    "model": "US16P150",
    "name": "mock-name",
    "port_overrides": [],
    "port_table": [
        {
            "media": "GE",
            "name": "Port 1",
            "port_idx": 1,
            "portconf_id": "1a1",
            "up": True,
            "rx_bytes-r": 1151,
            "tx_bytes-r": 5111,
        },
    ],
    "state": 1,
    "type": "usw",
    "version": "4.0.42.10433",
}

TRACKER = "tracker"
BLOCK = "block"
RX = "rx"
TX = "tx"
UPTIME = "uptime"
STATISTICS = {RX, TX, UPTIME}

KINDS = {
    TRACKER: (DEVICE_TRACKER_DOMAIN, lambda mac: f"{DEFAULT_SITE}-{mac}"),
    BLOCK: (SWITCH_DOMAIN, lambda mac: f"block-{mac}"),
    RX: (SENSOR_DOMAIN, lambda mac: f"rx-{mac}"),
    TX: (SENSOR_DOMAIN, lambda mac: f"tx-{mac}"),
    UPTIME: (SENSOR_DOMAIN, lambda mac: f"uptime-{mac}"),
}


def _client_entities(entity_registry: er.EntityRegistry, client: dict) -> set[str]:
    """Return the kinds of client entities registered for a client."""
    return {
        kind
        for kind, (domain, unique_id_fn) in KINDS.items()
        if entity_registry.async_get_entity_id(
            domain, DOMAIN, unique_id_fn(client["mac"])
        )
    }


def _client_device(
    device_registry: dr.DeviceRegistry, config_entry: MockConfigEntry, client: dict
) -> dr.DeviceEntry | None:
    """Return the device registry entry of a client."""
    return device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, client["mac"]), config_entry.entry_id
    )


def _assert_client(
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    client: dict,
    kinds: set[str],
) -> None:
    """Assert the client entities of a client, and that a device exists for them."""
    assert _client_entities(entity_registry, client) == kinds, client["mac"]
    device = _client_device(device_registry, config_entry, client)
    assert (device is not None) is bool(kinds), client["mac"]


def _register_client(
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    client: dict,
    kinds: set[str],
    disabled: set[str] = frozenset(),
) -> dr.DeviceEntry:
    """Register client entities as an earlier setup left them."""
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, client["mac"])},
    )
    for kind in kinds:
        domain, unique_id_fn = KINDS[kind]
        entity_registry.async_get_or_create(
            domain,
            DOMAIN,
            unique_id_fn(client["mac"]),
            config_entry=config_entry,
            device_id=device.id,
            disabled_by=er.RegistryEntryDisabler.INTEGRATION
            if kind in disabled
            else None,
        )
    return device


async def _update_options(
    hass: HomeAssistant, config_entry: MockConfigEntry, **changes: Any
) -> None:
    """Update the options of the config entry."""
    hass.config_entries.async_update_entry(
        config_entry, options=config_entry.options | changes
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("config_entry_options", "expected"),
    [
        (
            # A stored client list is ignored when no clients are tracked
            TRACK_NONE | {CONF_CLIENT_SOURCE: [TRACKED_ONLY["mac"]]},
            {
                ACCESS_ONLY["mac"]: {BLOCK} | STATISTICS,
                TRACKED_ONLY["mac"]: set(),
                BOTH_LISTS["mac"]: {BLOCK} | STATISTICS,
                UNSELECTED["mac"]: set(),
                WIRED["mac"]: set(),
            },
        ),
        (
            TRACK_ALL,
            {
                ACCESS_ONLY["mac"]: {TRACKER, BLOCK} | STATISTICS,
                TRACKED_ONLY["mac"]: {TRACKER} | STATISTICS,
                BOTH_LISTS["mac"]: {TRACKER, BLOCK} | STATISTICS,
                UNSELECTED["mac"]: {TRACKER} | STATISTICS,
                WIRED["mac"]: {TRACKER} | STATISTICS,
            },
        ),
        (
            TRACK_SELECTED,
            {
                ACCESS_ONLY["mac"]: {BLOCK} | STATISTICS,
                TRACKED_ONLY["mac"]: {TRACKER} | STATISTICS,
                BOTH_LISTS["mac"]: {TRACKER, BLOCK} | STATISTICS,
                UNSELECTED["mac"]: set(),
                WIRED["mac"]: set(),
            },
        ),
        (
            # An empty selection tracks no clients, never all of them
            TRACK_SELECTED | {CONF_CLIENT_SOURCE: []},
            {
                ACCESS_ONLY["mac"]: {BLOCK} | STATISTICS,
                TRACKED_ONLY["mac"]: set(),
                BOTH_LISTS["mac"]: {BLOCK} | STATISTICS,
                UNSELECTED["mac"]: set(),
                WIRED["mac"]: set(),
            },
        ),
    ],
    ids=["none", "all", "selected", "selected_empty"],
)
@pytest.mark.parametrize("client_payload", [CLIENTS])
async def test_tracking_modes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    config_entry_options: dict[str, Any],
    expected: dict[str, set[str]],
) -> None:
    """Tracking follows the mode, access control and statistics add to it.

    Clients only selected for network access control get a switch and
    statistics, without a tracker.
    """
    hass.config_entries.async_update_entry(
        config_entry, options=config_entry_options | ACCESS_LIST | STATISTICS_ON
    )
    await config_entry_factory()

    for client in CLIENTS:
        _assert_client(
            entity_registry,
            device_registry,
            config_entry,
            client,
            expected[client["mac"]],
        )


@pytest.mark.parametrize(
    ("config_entry_options", "statistics"),
    [
        (
            TRACK_SELECTED
            | ACCESS_LIST
            | {CONF_ALLOW_BANDWIDTH_SENSORS: False, CONF_ALLOW_UPTIME_SENSORS: False},
            set(),
        ),
        (
            TRACK_SELECTED
            | ACCESS_LIST
            | {CONF_ALLOW_BANDWIDTH_SENSORS: True, CONF_ALLOW_UPTIME_SENSORS: False},
            {RX, TX},
        ),
        (
            TRACK_SELECTED
            | ACCESS_LIST
            | {CONF_ALLOW_BANDWIDTH_SENSORS: False, CONF_ALLOW_UPTIME_SENSORS: True},
            {UPTIME},
        ),
        (TRACK_SELECTED | ACCESS_LIST | STATISTICS_ON, STATISTICS),
    ],
    ids=["no_statistics", "bandwidth", "uptime", "bandwidth_and_uptime"],
)
@pytest.mark.parametrize("client_payload", [CLIENTS])
async def test_bandwidth_and_uptime_are_independent(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
    statistics: set[str],
) -> None:
    """Bandwidth and uptime sensors have their own switch, but the same clients."""
    config_entry = config_entry_setup
    for client, kinds in (
        (ACCESS_ONLY, {BLOCK}),
        (TRACKED_ONLY, {TRACKER}),
        (BOTH_LISTS, {TRACKER, BLOCK}),
        (UNSELECTED, set()),
        (WIRED, set()),
    ):
        _assert_client(
            entity_registry,
            device_registry,
            config_entry,
            client,
            kinds | statistics if kinds else set(),
        )


@pytest.mark.parametrize(
    ("always_tracked", "excluded"),
    [([], set()), ([WIRED["mac"], PRIVATE_MAC["mac"]], {TRACKER} | STATISTICS)],
    ids=["filtered", "always_tracked"],
)
@pytest.mark.parametrize("client_payload", [[UNSELECTED, WIRED, PRIVATE_MAC]])
async def test_track_all_filters(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    always_tracked: list[str],
    excluded: set[str],
) -> None:
    """The wired and private MAC filters apply when all clients are tracked.

    Selected clients are tracked even when a filter leaves them out.
    """
    hass.config_entries.async_update_entry(
        config_entry,
        options=TRACK_ALL
        | STATISTICS_ON
        | {
            CONF_CLIENT_SOURCE: always_tracked,
            CONF_IGNORE_LOCAL_MAC: True,
            CONF_TRACK_WIRED_CLIENTS: False,
        },
    )
    await config_entry_factory()

    _assert_client(
        entity_registry,
        device_registry,
        config_entry,
        UNSELECTED,
        {TRACKER} | STATISTICS,
    )
    for client in (WIRED, PRIVATE_MAC):
        _assert_client(entity_registry, device_registry, config_entry, client, excluded)


@pytest.mark.parametrize(
    "config_entry_options",
    [
        STATISTICS_ON
        | {
            CONF_CLIENT_TRACKING: CLIENT_TRACKING_SELECTED,
            CONF_CLIENT_SOURCE: [WIRED["mac"], PRIVATE_MAC["mac"]],
            CONF_IGNORE_LOCAL_MAC: True,
            CONF_TRACK_WIRED_CLIENTS: False,
        }
    ],
)
@pytest.mark.parametrize("client_payload", [[WIRED, PRIVATE_MAC]])
async def test_track_selected_ignores_wired_and_private_mac_filters(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Selected clients are tracked, wired ones and private MACs included."""
    for client in (WIRED, PRIVATE_MAC):
        _assert_client(
            entity_registry,
            device_registry,
            config_entry_setup,
            client,
            {TRACKER} | STATISTICS,
        )


@pytest.mark.parametrize(
    ("tracking", "wired"),
    [(TRACK_SELECTED, set()), (TRACK_ALL, {TRACKER} | STATISTICS)],
    ids=["selected", "all"],
)
@pytest.mark.parametrize(
    "client_payload",
    [
        [
            ACCESS_ONLY | {"essid": "Guest"},
            TRACKED_ONLY | {"essid": "Guest"},
            BOTH_LISTS,
            UNSELECTED | {"essid": "Guest"},
            WIRED,
        ]
    ],
)
async def test_ssid_filter(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    tracking: dict[str, Any],
    wired: set[str],
) -> None:
    """The SSID filter limits tracking and statistics, not access control.

    It applies to selected clients too, and wired clients aren't affected.
    """
    hass.config_entries.async_update_entry(
        config_entry,
        options=tracking | ACCESS_LIST | STATISTICS_ON | {CONF_SSID_FILTER: ["Home"]},
    )
    await config_entry_factory()

    for client, kinds in (
        (ACCESS_ONLY, {BLOCK}),
        (TRACKED_ONLY, set()),
        (BOTH_LISTS, {TRACKER, BLOCK} | STATISTICS),
        (UNSELECTED, set()),
        (WIRED, wired),
    ):
        _assert_client(entity_registry, device_registry, config_entry, client, kinds)


@pytest.mark.parametrize("client_payload", [[TRACKED_ONLY | {"essid": "Guest"}]])
async def test_ssid_filter_keeps_registered_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
) -> None:
    """A selected client on another SSID for now keeps its registered entities.

    The client was selected, so the options don't leave it out. Only its
    current connection does, which can change at any moment.
    """
    hass.config_entries.async_update_entry(
        config_entry,
        options=TRACK_SELECTED | STATISTICS_ON | {CONF_SSID_FILTER: ["Home"]},
    )
    device = _register_client(
        entity_registry,
        device_registry,
        config_entry,
        TRACKED_ONLY,
        {TRACKER} | STATISTICS,
        disabled={TRACKER, UPTIME},
    )

    await config_entry_factory()
    assert _client_entities(entity_registry, TRACKED_ONLY) == {TRACKER} | STATISTICS
    assert device_registry.async_get(device.id)

    # Neither do unrelated option changes remove them
    await _update_options(hass, config_entry, **{CONF_DETECTION_TIME: 100})
    assert _client_entities(entity_registry, TRACKED_ONLY) == {TRACKER} | STATISTICS
    assert device_registry.async_get(device.id)


@pytest.mark.parametrize(
    "config_entry_options",
    [TRACK_SELECTED | STATISTICS_ON | {CONF_SSID_FILTER: ["Home"]}],
)
@pytest.mark.parametrize("client_payload", [[TRACKED_ONLY]])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_loaded_entities_survive_roaming_and_option_changes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Loaded entities of a selected client that roamed to another SSID are kept.

    The SSID filter only marks the client away once the detection time passes. Changing an unrelated option
    must not remove its entities, while deselecting the client or turning off
    statistics still does.
    """
    config_entry = config_entry_setup
    entity_ids = {
        kind: entity_registry.async_get_entity_id(
            KINDS[kind][0], DOMAIN, KINDS[kind][1](TRACKED_ONLY["mac"])
        )
        for kind in (TRACKER, RX, TX, UPTIME)
    }
    registry_ids = {
        kind: entity_registry.async_get(entity_id).id
        for kind, entity_id in entity_ids.items()
    }
    device = _client_device(device_registry, config_entry, TRACKED_ONLY)
    for entity_id in entity_ids.values():
        assert hass.states.get(entity_id) is not None
    seen = {"last_seen": dt_util.as_timestamp(dt_util.utcnow())}
    mock_websocket_message(message=MessageKey.CLIENT, data=TRACKED_ONLY | seen)
    await hass.async_block_till_done()
    assert hass.states.get(entity_ids[TRACKER]).state == STATE_HOME

    # Roams to an SSID outside the filter
    mock_websocket_message(
        message=MessageKey.CLIENT, data=TRACKED_ONLY | seen | {"essid": "Guest"}
    )
    await hass.async_block_till_done()
    await _update_options(hass, config_entry, **{CONF_DETECTION_TIME: 100})

    for kind, entity_id in entity_ids.items():
        entry = entity_registry.async_get(entity_id)
        assert entry is not None, kind
        assert entry.id == registry_ids[kind]
        assert hass.states.get(entity_id) is not None, kind

    # Outside the filter the client isn't seen, so it goes away in time
    new_time = dt_util.utcnow() + timedelta(seconds=DEFAULT_DETECTION_TIME + 1)
    with freeze_time(new_time):
        async_fire_time_changed(hass, new_time)
        await hass.async_block_till_done()
    assert hass.states.get(entity_ids[TRACKER]).state == STATE_NOT_HOME
    assert device_registry.async_get(device.id)

    # Turning statistics off removes the sensors, deselecting the tracker
    await _update_options(
        hass,
        config_entry,
        **{CONF_ALLOW_BANDWIDTH_SENSORS: False, CONF_ALLOW_UPTIME_SENSORS: False},
    )
    assert _client_entities(entity_registry, TRACKED_ONLY) == {TRACKER}
    await _update_options(hass, config_entry, **TRACK_NONE)
    _assert_client(entity_registry, device_registry, config_entry, TRACKED_ONLY, set())


@pytest.mark.parametrize(
    ("config_entry_options", "tracked"),
    [
        (
            TRACK_SELECTED | ACCESS_LIST | STATISTICS_ON,
            {TRACKED_ONLY["mac"], BOTH_LISTS["mac"]},
        ),
        (
            TRACK_ALL | ACCESS_LIST | STATISTICS_ON,
            {client["mac"] for client in CLIENTS},
        ),
    ],
    ids=["selected", "all"],
)
@pytest.mark.parametrize("client_payload", [[]])
async def test_clients_seen_after_setup(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_websocket_message: WebsocketMessageMock,
    config_entry_setup: MockConfigEntry,
    tracked: set[str],
) -> None:
    """Clients connecting after setup follow the same options."""
    for client in (ACCESS_ONLY, TRACKED_ONLY, BOTH_LISTS, UNSELECTED):
        mock_websocket_message(message=MessageKey.CLIENT, data=client)
    await hass.async_block_till_done()

    for client in (ACCESS_ONLY, TRACKED_ONLY, BOTH_LISTS, UNSELECTED):
        kinds = {TRACKER} if client["mac"] in tracked else set()
        if client["mac"] in ACCESS_LIST[CONF_BLOCK_CLIENT]:
            kinds.add(BLOCK)
        _assert_client(
            entity_registry,
            device_registry,
            config_entry_setup,
            client,
            kinds | STATISTICS if kinds else set(),
        )


@pytest.mark.parametrize(
    "config_entry_options", [TRACK_SELECTED | ACCESS_LIST | STATISTICS_ON]
)
@pytest.mark.parametrize("client_payload", [CLIENTS])
async def test_changing_selections(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Changed options add and remove entities, disabled ones included.

    Client trackers and uptime sensors are disabled by default, so they are
    never loaded and have to be removed from the registry directly. A client
    selected again gets its identifiers and customizations back.
    """
    config_entry = config_entry_setup
    area = area_registry.async_create("Office")
    tracker_id = entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, f"{DEFAULT_SITE}-{BOTH_LISTS['mac']}"
    )
    uptime_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"uptime-{BOTH_LISTS['mac']}"
    )
    assert entity_registry.async_get(tracker_id).disabled
    assert entity_registry.async_get(uptime_id).disabled
    entity_registry.async_update_entity(
        tracker_id, disabled_by=None, name="My phone", area_id=area.id
    )
    device = _client_device(device_registry, config_entry, BOTH_LISTS)
    device_registry.async_update_device(
        device.id, name_by_user="Phone", area_id=area.id
    )
    await hass.async_block_till_done()

    # Out of the access control list, still tracked
    await _update_options(hass, config_entry, **{CONF_BLOCK_CLIENT: []})
    _assert_client(entity_registry, device_registry, config_entry, ACCESS_ONLY, set())
    _assert_client(
        entity_registry,
        device_registry,
        config_entry,
        BOTH_LISTS,
        {TRACKER} | STATISTICS,
    )

    # No longer tracked either
    await _update_options(hass, config_entry, **TRACK_NONE)
    for client in CLIENTS:
        _assert_client(entity_registry, device_registry, config_entry, client, set())

    # Selected again
    await _update_options(hass, config_entry, **TRACK_SELECTED, **ACCESS_LIST)
    _assert_client(
        entity_registry,
        device_registry,
        config_entry,
        ACCESS_ONLY,
        {BLOCK} | STATISTICS,
    )
    _assert_client(
        entity_registry,
        device_registry,
        config_entry,
        BOTH_LISTS,
        {TRACKER, BLOCK} | STATISTICS,
    )
    tracker = entity_registry.async_get(tracker_id)
    assert tracker is not None
    assert (tracker.name, tracker.area_id, tracker.disabled) == (
        "My phone",
        area.id,
        False,
    )
    assert hass.states.get(tracker_id) is not None
    assert entity_registry.async_get(uptime_id).disabled
    restored_device = _client_device(device_registry, config_entry, BOTH_LISTS)
    assert (
        restored_device.id,
        restored_device.name_by_user,
        restored_device.area_id,
    ) == (device.id, "Phone", area.id)

    # Statistics switched off
    await _update_options(
        hass,
        config_entry,
        **{CONF_ALLOW_BANDWIDTH_SENSORS: False, CONF_ALLOW_UPTIME_SENSORS: False},
    )
    assert _client_entities(entity_registry, ACCESS_ONLY) == {BLOCK}
    assert _client_entities(entity_registry, TRACKED_ONLY) == {TRACKER}


@pytest.mark.parametrize("client_payload", [CLIENTS])
async def test_setup_removes_entities_the_options_leave_out(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
) -> None:
    """Entities an earlier setup left are removed when the options leave them out.

    That includes disabled trackers of clients no longer tracked. A device
    that keeps an allowed entity stays.
    """
    hass.config_entries.async_update_entry(
        config_entry, options=TRACK_NONE | ACCESS_LIST | STATISTICS_ON
    )
    unselected = _register_client(
        entity_registry,
        device_registry,
        config_entry,
        UNSELECTED,
        {TRACKER, BLOCK} | STATISTICS,
        disabled={TRACKER, UPTIME},
    )
    access_only = _register_client(
        entity_registry,
        device_registry,
        config_entry,
        ACCESS_ONLY,
        {TRACKER},
        disabled={TRACKER},
    )

    await config_entry_factory()
    assert config_entry.state is ConfigEntryState.LOADED
    assert _client_entities(entity_registry, UNSELECTED) == set()
    assert device_registry.async_get(unselected.id) is None
    assert _client_entities(entity_registry, ACCESS_ONLY) == {BLOCK} | STATISTICS
    assert device_registry.async_get(access_only.id)

    # Reloading keeps the allowed clients as they are
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    _assert_client(
        entity_registry,
        device_registry,
        config_entry,
        BOTH_LISTS,
        {BLOCK} | STATISTICS,
    )
    _assert_client(entity_registry, device_registry, config_entry, UNSELECTED, set())


@pytest.mark.parametrize(
    ("options", "minor_version"),
    [
        (TRACK_NONE, 2),
        ({CONF_TRACK_CLIENTS: False}, 1),
    ],
    ids=["current", "upgrade"],
)
@pytest.mark.parametrize("client_payload", [[TRACKED_ONLY]])
async def test_setup_removes_stale_disabled_tracker(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    options: dict[str, Any],
    minor_version: int,
) -> None:
    """A disabled tracker of a client no longer tracked doesn't keep its device.

    The upgrade case is an entry with "Track network clients" off and no
    clients selected, so no clients are tracked after the migration.
    """
    hass.config_entries.async_update_entry(
        config_entry, options=options, minor_version=minor_version
    )
    device = _register_client(
        entity_registry,
        device_registry,
        config_entry,
        TRACKED_ONLY,
        {TRACKER},
        disabled={TRACKER},
    )

    await config_entry_factory()
    assert config_entry.state is ConfigEntryState.LOADED
    assert _client_entities(entity_registry, TRACKED_ONLY) == set()
    assert device_registry.async_get(device.id) is None


@pytest.mark.parametrize(
    ("options", "minor_version"),
    [
        (TRACK_NONE, 2),
        ({CONF_TRACK_CLIENTS: False}, 1),
    ],
    ids=["current", "upgrade"],
)
@pytest.mark.parametrize("client_payload", [[]])
@pytest.mark.parametrize(
    "clients_all_payload", [[UNSELECTED], []], ids=["stored", "fetch_failed"]
)
async def test_setup_removes_statistics_of_disconnected_clients(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    options: dict[str, Any],
    minor_version: int,
) -> None:
    """Statistics of a disconnected client the options leave out are removed.

    Statistics used to be created for every client. The client isn't
    connected, so the controller only lists it among all known clients, or
    not at all. The options leave it out either way.
    """
    hass.config_entries.async_update_entry(
        config_entry, options=options | STATISTICS_ON, minor_version=minor_version
    )
    device = _register_client(
        entity_registry,
        device_registry,
        config_entry,
        UNSELECTED,
        STATISTICS,
        disabled={UPTIME},
    )

    await config_entry_factory()
    assert config_entry.state is ConfigEntryState.LOADED
    assert _client_entities(entity_registry, UNSELECTED) == set()
    assert device_registry.async_get(device.id) is None


@pytest.mark.parametrize("client_payload", [[]])
@pytest.mark.parametrize(
    "clients_all_payload",
    [[TRACKED_ONLY, ACCESS_ONLY], []],
    ids=["stored", "fetch_failed"],
)
async def test_setup_keeps_disconnected_selected_clients(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
) -> None:
    """Disconnected clients the options select keep their entities and device.

    Also when the list of all known clients couldn't be fetched.
    """
    hass.config_entries.async_update_entry(
        config_entry,
        options=TRACK_SELECTED
        | {CONF_BLOCK_CLIENT: [ACCESS_ONLY["mac"]]}
        | STATISTICS_ON,
    )
    devices = [
        _register_client(
            entity_registry,
            device_registry,
            config_entry,
            client,
            kinds,
            disabled={TRACKER, UPTIME},
        )
        for client, kinds in (
            (TRACKED_ONLY, {TRACKER} | STATISTICS),
            (ACCESS_ONLY, {BLOCK} | STATISTICS),
        )
    ]

    await config_entry_factory()
    assert config_entry.state is ConfigEntryState.LOADED
    assert _client_entities(entity_registry, TRACKED_ONLY) == {TRACKER} | STATISTICS
    assert _client_entities(entity_registry, ACCESS_ONLY) == {BLOCK} | STATISTICS
    for device in devices:
        assert device_registry.async_get(device.id)


@pytest.mark.parametrize("client_payload", [[]])
@pytest.mark.parametrize("clients_all_payload", [[]])
@pytest.mark.parametrize(
    ("known_wireless_clients", "kept"),
    [([], {TRACKER} | STATISTICS), ([PRIVATE_MAC["mac"]], set())],
    ids=["unknown", "known_wireless"],
)
async def test_track_all_keeps_clients_it_cannot_classify(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    kept: set[str],
) -> None:
    """Without client data the wired and private MAC filters don't remove entities.

    A disconnected client the controller doesn't list could be wired or
    wireless. A client known to have used Wi-Fi with a private MAC address is
    left out for certain.
    """
    hass.config_entries.async_update_entry(
        config_entry,
        options=TRACK_ALL
        | STATISTICS_ON
        | {CONF_IGNORE_LOCAL_MAC: True, CONF_TRACK_WIRED_CLIENTS: False},
    )
    _register_client(
        entity_registry,
        device_registry,
        config_entry,
        PRIVATE_MAC,
        {TRACKER} | STATISTICS,
        disabled={TRACKER},
    )

    await config_entry_factory()
    assert config_entry.state is ConfigEntryState.LOADED
    _assert_client(entity_registry, device_registry, config_entry, PRIVATE_MAC, kept)


@pytest.mark.parametrize(
    "config_entry_options", [TRACK_NONE | STATISTICS_ON | {CONF_TRACK_DEVICES: True}]
)
@pytest.mark.parametrize("client_payload", [CLIENTS])
@pytest.mark.parametrize("device_payload", [[PORT_DEVICE]])
async def test_network_devices_not_affected(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Statistics alone don't import clients, network devices are kept."""
    for client in CLIENTS:
        _assert_client(
            entity_registry, device_registry, config_entry_setup, client, set()
        )

    assert entity_registry.async_get_entity_id(
        DEVICE_TRACKER_DOMAIN, DOMAIN, PORT_DEVICE["mac"]
    )
    assert entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"port_rx-{PORT_DEVICE['mac']}_1"
    )
    assert entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"port_tx-{PORT_DEVICE['mac']}_1"
    )
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, PORT_DEVICE["mac"]), config_entry_setup.entry_id
    )


@pytest.mark.parametrize(
    ("old_options", "new_options"),
    [
        ({}, TRACK_ALL),
        (
            {
                CONF_TRACK_CLIENTS: True,
                CONF_CLIENT_SOURCE: [WIRED["mac"]],
                CONF_TRACK_WIRED_CLIENTS: False,
                CONF_IGNORE_LOCAL_MAC: True,
                CONF_SSID_FILTER: ["Home"],
            },
            {
                CONF_CLIENT_TRACKING: CLIENT_TRACKING_ALL,
                CONF_CLIENT_SOURCE: [WIRED["mac"]],
                CONF_TRACK_WIRED_CLIENTS: False,
                CONF_IGNORE_LOCAL_MAC: True,
                CONF_SSID_FILTER: ["Home"],
            },
        ),
        (
            {CONF_TRACK_CLIENTS: False, CONF_CLIENT_SOURCE: [TRACKED_ONLY["mac"]]},
            {
                CONF_CLIENT_TRACKING: CLIENT_TRACKING_SELECTED,
                CONF_CLIENT_SOURCE: [TRACKED_ONLY["mac"]],
            },
        ),
        (
            {CONF_TRACK_CLIENTS: False, CONF_CLIENT_SOURCE: []},
            {CONF_CLIENT_TRACKING: CLIENT_TRACKING_NONE, CONF_CLIENT_SOURCE: []},
        ),
        (
            {CONF_TRACK_CLIENTS: False, **STATISTICS_ON},
            {CONF_CLIENT_TRACKING: CLIENT_TRACKING_NONE, **STATISTICS_ON},
        ),
    ],
    ids=["default", "all_with_exceptions", "selected", "none", "statistics_only"],
)
@pytest.mark.parametrize("client_payload", [CLIENTS])
async def test_migrate_client_tracking(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
    old_options: dict[str, Any],
    new_options: dict[str, Any],
) -> None:
    """The tracking option is derived from the options it replaces."""
    hass.config_entries.async_update_entry(
        config_entry, options=old_options, minor_version=1
    )

    await config_entry_factory()

    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.minor_version == 2
    assert config_entry.options == new_options


@pytest.mark.parametrize("client_payload", [CLIENTS])
async def test_migrate_keeps_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    config_entry_factory: ConfigEntryFactoryType,
) -> None:
    """Existing switches and trackers of selected clients are kept.

    Clients selected to create entities from used to get a network access
    switch, so they are selected for network access control. A leftover
    switch of a client that is no longer selected isn't migrated.
    """
    hass.config_entries.async_update_entry(
        config_entry,
        options={
            CONF_TRACK_CLIENTS: False,
            CONF_CLIENT_SOURCE: [TRACKED_ONLY["mac"]],
            CONF_BLOCK_CLIENT: [ACCESS_ONLY["mac"]],
        },
        minor_version=1,
    )
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, TRACKED_ONLY["mac"])},
    )
    switch = entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"block-{TRACKED_ONLY['mac']}",
        config_entry=config_entry,
        device_id=device.id,
        suggested_object_id="tracked_only_blocked",
    )
    tracker = entity_registry.async_get_or_create(
        DEVICE_TRACKER_DOMAIN,
        DOMAIN,
        f"{DEFAULT_SITE}-{TRACKED_ONLY['mac']}",
        config_entry=config_entry,
        device_id=device.id,
        suggested_object_id="my_phone",
    )
    entity_registry.async_update_entity(tracker.entity_id, name="My phone")
    _register_client(
        entity_registry,
        device_registry,
        config_entry,
        UNSELECTED,
        {BLOCK},
        disabled={BLOCK},
    )

    await config_entry_factory()

    assert config_entry.options == {
        CONF_CLIENT_TRACKING: CLIENT_TRACKING_SELECTED,
        CONF_CLIENT_SOURCE: [TRACKED_ONLY["mac"]],
        CONF_BLOCK_CLIENT: [ACCESS_ONLY["mac"], TRACKED_ONLY["mac"]],
    }
    assert hass.states.get(switch.entity_id) is not None
    assert hass.states.get(tracker.entity_id) is not None
    assert entity_registry.async_get(tracker.entity_id).name == "My phone"
    assert _client_device(device_registry, config_entry, TRACKED_ONLY).id == device.id
    _assert_client(entity_registry, device_registry, config_entry, UNSELECTED, set())
