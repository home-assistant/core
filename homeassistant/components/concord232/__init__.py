"""The Concord232 integration."""

import asyncio
from dataclasses import dataclass

from concord232 import client as concord232_client
import requests
from yarl import URL

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import CONF_PLATFORMS, DOMAIN

DATA_IMPORT_LOCKS: HassKey[dict[tuple[str, int], asyncio.Lock]] = HassKey(
    f"{DOMAIN}_import_locks"
)

# YAML blocks of a server that wait for the import flow, see async_import_yaml
DATA_PENDING_IMPORTS: HassKey[dict[tuple[str, int], list[ConfigType]]] = HassKey(
    f"{DOMAIN}_pending_imports"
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


async def async_import_yaml(hass: HomeAssistant, config: ConfigType) -> None:
    """Import a platform's YAML configuration through the config flow.

    The alarm and binary sensor platforms set up concurrently and import
    the same server. The lock spans the entire flow, including entry
    registration, so the first import creates the entry and the second
    sees it and merges into it instead of creating a duplicate. It is
    scoped to the server, so a server that is slow to answer does not hold
    up the import of another one.

    Home Assistant starts the setup of all YAML blocks of a platform
    together. Each block queues itself and yields once, so the first import
    flow finds the other blocks of its server in the queue and imports them
    with its own. The entry is then written once with the combined options
    and does not reload once per block on every start.
    """
    server = (normalize_host(config[CONF_HOST]), config[CONF_PORT])
    pending = hass.data.setdefault(DATA_PENDING_IMPORTS, {}).setdefault(server, [])
    pending.append(config)
    await asyncio.sleep(0)
    lock = hass.data.setdefault(DATA_IMPORT_LOCKS, {}).setdefault(
        server, asyncio.Lock()
    )
    async with lock:
        for index, block in enumerate(pending):
            if block is config:
                del pending[index]
                break
        else:
            # The import flow of an earlier block already imported this one
            return
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=config
        )


def _connect(url: str) -> concord232_client.Client:
    """Connect to the server and load the zones the sensors are built from.

    Both platforms poll this client from their own executor threads. The
    server sets no cookies and the client never mutates session headers, so
    sharing one requests.Session is safe.
    """
    client = concord232_client.Client(url)
    # The server returns zones in varying order; unnamed zones would otherwise
    # map to different entities on every start
    client.zones = sorted(client.list_zones(), key=lambda zone: zone["number"])
    client.last_zone_update = dt_util.utcnow()
    return client


async def async_setup_entry(hass: HomeAssistant, entry: Concord232ConfigEntry) -> None:
    """Set up Concord232 from a config entry."""
    url = build_url(entry.data[CONF_HOST], entry.data[CONF_PORT])
    try:
        client = await hass.async_add_executor_job(_connect, url)
    # KeyError, TypeError: the host answered with JSON that is not concord232's
    except (requests.exceptions.RequestException, KeyError, TypeError) as ex:
        raise ConfigEntryNotReady(f"Unable to connect to Concord232 at {url}") from ex

    platforms = entry_platforms(entry)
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
