"""Home Assistant, as the device layer sees it: the shipped ``IotHost``.

With what it stands on: finding a node's config entry, and handing a
node's report to the entities built for it.

Invariant set by the config flow: ``entry.unique_id`` and
``entry.data[CONF_NODE_ID]`` are the same node id string. Lookups use
``unique_id`` (Home Assistant's identity for the entry). Do not add a second
lookup that keys only on ``CONF_NODE_ID``.
"""

import asyncio
from collections.abc import Coroutine
import logging
from typing import TYPE_CHECKING, Any

from aioespweaver import ResolvedBinding, entity_unique_id
from zeroconf import Zeroconf

from homeassistant.components import zeroconf
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DOMAIN
from .signals import (
    signal_binding_discovered,
    signal_binding_removed,
    signal_params_update,
)

if TYPE_CHECKING:
    from .coordinator import ESPConfigEntry

_LOGGER = logging.getLogger(__name__)


# States in which an entry is using the shared device API: set up, or in the
# middle of setting up. Not SETUP_RETRY or SETUP_ERROR, whose entries hold
# nothing, and not a disabled or unloaded entry.
_ACTIVE_STATES = frozenset(
    {ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS}
)


def entry_for_node(hass: HomeAssistant, node_id: str) -> ESPConfigEntry | None:
    """Return the config entry whose unique id is ``node_id``, if any."""
    return next(
        (
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.unique_id == node_id
        ),
        None,
    )


def waiting_entries(hass: HomeAssistant) -> list[ESPConfigEntry]:
    """Return the entries whose node did not answer, left for a retry.

    They hold no session, but the mDNS browser is kept for them: their node
    announcing itself is what sets them up before the retry comes round.
    """
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.SETUP_RETRY
    ]


def active_entries(hass: HomeAssistant) -> list[ESPConfigEntry]:
    """Return the entries that are set up or setting up.

    What the device layer may act on: an announcement from the node of an
    unloaded or disabled entry has no coordinator to reach, and opening a
    session to it would only leak one.
    """
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state in _ACTIVE_STATES
    ]


@callback
def fire_property_events(
    hass: HomeAssistant,
    node_id: str,
    params_data: dict[str, Any],
) -> None:
    """Forward a device's report, as sent, to the entities built from its profile.

    Over the dispatcher, not the event bus: a report every poll for every node
    would otherwise reach the recorder and every websocket client.
    """
    if not params_data:
        return

    async_dispatcher_send(hass, signal_params_update(node_id), params_data)


class HomeAssistantHost:
    """Implements :class:`aioespweaver.host.IotHost` over a running Home Assistant."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Wrap the instance the device layer is to run in."""
        self._hass = hass

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        """The Home Assistant event loop."""
        return self._hass.loop

    def create_task[_T](self, coro: Coroutine[Any, Any, _T]) -> asyncio.Task[_T]:
        """Run a coroutine as a task Home Assistant tracks and cancels on stop."""
        return self._hass.async_create_task(coro)

    async def zeroconf(self) -> Zeroconf:
        """Return the Zeroconf instance Home Assistant shares between integrations."""
        return await zeroconf.async_get_instance(self._hass)

    def configured_node_ids(self) -> set[str]:
        """Return the node id of every entry that is set up or setting up.

        Not an unloaded or disabled entry's: mDNS would otherwise open a
        session to a node whose coordinator is gone and hold it until the
        last entry unloads.
        """
        return {
            entry.unique_id for entry in active_entries(self._hass) if entry.unique_id
        }

    @callback
    def prune_entities(
        self, node_id: str, keep: set[tuple[str, str]]
    ) -> list[tuple[str, str]]:
        """Remove the node's registered entities that are not among ``keep``.

        Scoped to unique_ids this integration built for the node.
        """
        config_entry = entry_for_node(self._hass, node_id)
        if config_entry is None:
            return []

        prefix = entity_unique_id(node_id, "")
        wanted = {(platform, entity_unique_id(node_id, key)) for platform, key in keep}
        removed: list[tuple[str, str]] = []

        registry = er.async_get(self._hass)
        for entry in er.async_entries_for_config_entry(registry, config_entry.entry_id):
            if not entry.unique_id.startswith(prefix):
                continue
            if (entry.domain, entry.unique_id) in wanted:
                continue
            _LOGGER.info(
                "Removing %s: node %s no longer reports the parameters it needs",
                entry.entity_id,
                node_id,
            )
            registry.async_remove(entry.entity_id)
            removed.append((entry.domain, entry.unique_id.removeprefix(prefix)))

        return removed

    @callback
    def awaited_node_seen(self, node_id: str, ip: str, port: int) -> bool:
        """Set a node's entry up now, if it was waiting for the node to answer.

        Home Assistant tries such an entry again at growing intervals, ten
        minutes apart in the end. The node announcing itself says it is back,
        so its entry is set up at once, at the address it announced.
        """
        entry = entry_for_node(self._hass, node_id)
        if entry is None or entry.state is not ConfigEntryState.SETUP_RETRY:
            return False

        _LOGGER.info(
            "Node %s announced itself at %s:%s; setting %s up now",
            node_id,
            ip,
            port,
            entry.title,
        )
        self.address_seen(node_id, ip, port)
        self._hass.config_entries.async_schedule_reload(entry.entry_id)
        return True

    @callback
    def address_seen(self, node_id: str, ip: str, port: int) -> None:
        """Write the node's current address into its entry, if it moved.

        The entry is what the next start connects to first; left at the old
        address, that start would fail once and wait for mDNS.
        """
        entry = entry_for_node(self._hass, node_id)
        if entry is None or (entry.data.get(CONF_HOST), entry.data.get(CONF_PORT)) == (
            ip,
            port,
        ):
            return
        _LOGGER.info(
            "Node %s moved to %s:%s; updating its entry from %s:%s",
            node_id,
            ip,
            port,
            entry.data.get(CONF_HOST),
            entry.data.get(CONF_PORT),
        )
        self._hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_HOST: ip, CONF_PORT: port}
        )

    @callback
    def binding_discovered(
        self, binding: ResolvedBinding, initial_report: dict[str, Any]
    ) -> None:
        """Hand a resolved binding to the platform that builds entities for it."""
        async_dispatcher_send(
            self._hass,
            signal_binding_discovered(binding.node_id),
            binding,
            initial_report,
        )

    @callback
    def binding_removed(self, node_id: str, platform: str, key: str) -> None:
        """Tell the platform that built an entity that it has gone."""
        async_dispatcher_send(
            self._hass, signal_binding_removed(node_id), platform, key
        )
