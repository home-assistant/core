"""The Concord232 integration."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
import logging
from typing import Any

from concord232 import client as concord232_client
import requests
from yarl import URL

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import (
    CONF_ENTITY_NAMESPACE,
    CONF_HOST,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import CONF_PLATFORMS, CONNECT_TIMEOUT, DOMAIN

_LOGGER = logging.getLogger(__name__)

# Seconds without a new YAML block of a server before its blocks are imported
IMPORT_DEBOUNCE = 1.5

# Options every YAML platform accepts that do not apply to a config entry
IGNORED_YAML_KEYS = (CONF_ENTITY_NAMESPACE, CONF_SCAN_INTERVAL)


@dataclass
class YamlImport:
    """The YAML blocks of one server that wait to be imported."""

    blocks: list[ConfigType] = field(default_factory=list)
    # Serializes the import flows of the server, see _async_import_pending
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cancel_timer: CALLBACK_TYPE | None = None
    # The IGNORED_YAML_KEYS the blocks of this server have set since startup
    ignored_keys: set[str] = field(default_factory=set)


DATA_YAML_IMPORTS: HassKey[dict[tuple[str, int], YamlImport]] = HassKey(
    f"{DOMAIN}_yaml_imports"
)

# The executor job that currently connects to a server, per server
DATA_CONNECT_JOBS: HassKey[dict[tuple[str, int], asyncio.Future[Any]]] = HassKey(
    f"{DOMAIN}_connect_jobs"
)

PLATFORMS = [Platform.ALARM_CONTROL_PANEL, Platform.BINARY_SENSOR]


@dataclass
class Concord232Data:
    """Runtime data of a Concord232 config entry."""

    client: concord232_client.Client
    # The platforms this setup forwarded, which are the ones to unload
    platforms: list[Platform]


type Concord232ConfigEntry = ConfigEntry[Concord232Data]


def entry_platforms(entry: Concord232ConfigEntry) -> list[Platform]:
    """Return the platforms a config entry sets up.

    An entry imported from YAML only gets the platforms the YAML configured.
    A setup that only had the zone sensors in YAML must not gain an alarm
    control panel, which could arm and disarm without a code. Entries
    created in the UI do not store the platforms and get all of them.
    """
    configured = entry.data.get(CONF_PLATFORMS, PLATFORMS)
    return [platform for platform in PLATFORMS if platform in configured]


def normalize_host(host: str) -> str:
    """Return the host in the form config entries store and match on."""
    host = host.strip().lower().removeprefix("http://").rstrip("/.")
    # yarl adds the brackets of an IPv6 literal itself
    return host.removeprefix("[").removesuffix("]")


def build_url(host: str, port: int) -> str:
    """Return the server url for the stored connection settings."""
    # URL.build brackets IPv6 hosts correctly
    return str(URL.build(scheme="http", host=host, port=port))


async def async_run_connect_job[*_Ts, _T](
    hass: HomeAssistant,
    server: tuple[str, int],
    target: Callable[[*_Ts], _T],
    *args: *_Ts,
) -> _T:
    """Run a job that connects to a server in the executor, one at a time.

    The client library sets no timeout on its requests, so the job of a
    server that accepts a request and never answers keeps its executor
    thread after the wait for it timed out. At most one job per server runs
    at a time: the setup retries, the import and the forms that follow wait
    for the job that is still running instead of each blocking one more
    thread. The wait for the earlier job and for the own job together are
    limited to CONNECT_TIMEOUT seconds, after which TimeoutError is raised.
    """
    jobs = hass.data.setdefault(DATA_CONNECT_JOBS, {})
    async with asyncio.timeout(CONNECT_TIMEOUT):
        while (running := jobs.get(server)) is not None:
            # asyncio.wait does not cancel the job when this wait times out
            await asyncio.wait([running])
        job = jobs[server] = hass.async_add_executor_job(target, *args)
        # Runs before the waiters above resume, so they see the server free
        job.add_done_callback(lambda _job: jobs.pop(server))
        # The thread cannot be interrupted: the job stays in flight on timeout
        return await asyncio.shield(job)


@callback
def async_import_yaml(hass: HomeAssistant, config: ConfigType) -> None:
    """Queue a platform's YAML configuration for import through the config flow.

    The alarm and binary sensor platforms each set up one or more YAML
    blocks of the same server, at moments that depend on how long the setup
    of each platform takes. The blocks are collected per server and imported
    together once no new block arrived for IMPORT_DEBOUNCE seconds. The
    entry is then created or updated once with the combined configuration,
    so it does not reload once per block on every start.

    The platform setup does not wait for the import, so the debounce does
    not delay the startup of Home Assistant.
    """
    server = (normalize_host(config[CONF_HOST]), config[CONF_PORT])
    imports = hass.data.get(DATA_YAML_IMPORTS)
    if imports is None:
        imports = hass.data[DATA_YAML_IMPORTS] = {}

        @callback
        def _async_cancel_timers(_event: Event) -> None:
            for pending in imports.values():
                if pending.cancel_timer is not None:
                    pending.cancel_timer()
                    pending.cancel_timer = None

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_cancel_timers)

    pending = imports.setdefault(server, YamlImport())
    pending.blocks.append(config)
    pending.ignored_keys.update(key for key in IGNORED_YAML_KEYS if key in config)

    async def _async_import(_now: datetime) -> None:
        pending.cancel_timer = None
        await _async_import_pending(hass, server, pending)

    # Every new block restarts the wait
    if pending.cancel_timer is not None:
        pending.cancel_timer()
    pending.cancel_timer = async_call_later(hass, IMPORT_DEBOUNCE, _async_import)


async def _async_import_pending(
    hass: HomeAssistant, server: tuple[str, int], pending: YamlImport
) -> None:
    """Import the collected YAML blocks of a server with one import flow.

    The lock spans the entire flow, including entry registration. Blocks
    that arrive while a flow is still waiting for a slow server are
    imported by a second flow, which then sees the entry of the first and
    merges into it instead of creating a duplicate. The lock is scoped to
    the server, so a slow server does not hold up the import of another.
    """
    if pending.ignored_keys:
        _async_report_ignored_keys(hass, server, sorted(pending.ignored_keys))
    async with pending.lock:
        if not pending.blocks:
            # The flow of an earlier timer already imported these blocks
            return
        # The flow imports the blocks that remain queued with this one
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=pending.blocks.pop(0)
        )


@callback
def _async_report_ignored_keys(
    hass: HomeAssistant, server: tuple[str, int], keys: list[str]
) -> None:
    """Report YAML platform options that no longer apply to the entities.

    The entities of a config entry are not created in an entity namespace
    and are polled at the interval of the platform. Without unique IDs the
    entities cannot be migrated to their old entity IDs.
    """
    host, port = server
    _LOGGER.warning(
        "The YAML configuration of the Concord232 server at %s:%s sets %s, "
        "which no longer applies: entity IDs do not start with the entity "
        "namespace and the entities are polled at the default interval",
        host,
        port,
        " and ".join(keys),
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"yaml_options_not_applied_{host}_{port}",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="yaml_options_not_applied",
        translation_placeholders={
            "host": host,
            "port": str(port),
            "keys": ", ".join(f"`{key}`" for key in keys),
        },
    )


def _connect(url: str, load_zones: bool) -> concord232_client.Client:
    """Connect to the server and load the zones the sensors are built from.

    Both platforms poll this client from their own executor threads. The
    server sets no cookies and the client never mutates session headers, so
    sharing one requests.Session is safe.
    """
    client = concord232_client.Client(url)
    if not load_zones:
        # Only the alarm panel is set up: check the endpoint it polls
        client.list_partitions()
        return client
    # The server returns zones in varying order; unnamed zones would otherwise
    # map to different entities on every start
    client.zones = sorted(client.list_zones(), key=lambda zone: zone["number"])
    client.last_zone_update = dt_util.utcnow()
    return client


async def async_setup_entry(hass: HomeAssistant, entry: Concord232ConfigEntry) -> None:
    """Set up Concord232 from a config entry."""
    url = build_url(entry.data[CONF_HOST], entry.data[CONF_PORT])
    platforms = entry_platforms(entry)
    try:
        client = await async_run_connect_job(
            hass,
            (entry.data[CONF_HOST], entry.data[CONF_PORT]),
            _connect,
            url,
            Platform.BINARY_SENSOR in platforms,
        )
    # KeyError, TypeError: the host answered with JSON that is not concord232's
    except (
        TimeoutError,
        requests.exceptions.RequestException,
        KeyError,
        TypeError,
    ) as ex:
        raise ConfigEntryNotReady(f"Unable to connect to Concord232 at {url}") from ex

    entry.runtime_data = Concord232Data(client, platforms)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, platforms)


async def _async_update_listener(
    hass: HomeAssistant, entry: Concord232ConfigEntry
) -> None:
    """Reload the entry when its options or platforms change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: Concord232ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, entry.runtime_data.platforms
    )
