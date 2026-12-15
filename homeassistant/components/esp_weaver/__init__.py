"""The ESP-Weaver integration."""

from functools import partial
import logging
from typing import Any

from aioespweaver import DeviceConnectionError, ESPWeaverApi, NodeNotReadyError
from aioespweaver.profiles import DeviceIdentity, EntityBinding, resolve_bindings

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import (
    CONF_CUSTOM_POP,
    CONF_NODE_ID,
    CONF_SECURITY_VERSION,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import ESPConfigEntry, ESPDataUpdateCoordinator
from .data import DATA_KEY, DomainData, domain_data, drop_domain_data
from .host import (
    HomeAssistantHost,
    active_entries,
    entry_for_node,
    fire_property_events,
    waiting_entries,
)
from .profiles import (
    async_prune_store,
    async_registry_for_candidate,
    async_registry_for_entry,
    async_stored_product_for_entry,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ESPConfigEntry) -> None:
    """Set up ESP-Weaver device from a config entry.

    The node is read first, and an entry whose node does not answer is left
    for Home Assistant to try again. Then the coordinator and device record,
    then the platforms, and only then are the node's entities announced:
    nothing replays that announcement, so the platforms have to be listening.
    """
    node_id = entry.data[CONF_NODE_ID]

    data = domain_data(hass)
    api = await _get_or_create_api(hass, data)

    # Only the content the device was bound to; nothing is substituted. Without
    # it this raises ConfigEntryError and the entry fails to set up. The same
    # content is read for what the device page says the device is.
    product = await async_stored_product_for_entry(hass, entry)
    await async_registry_for_candidate(hass, product)
    identity = DeviceIdentity.of(node_id, product, hass.config.language)

    properties = await _async_read_node(hass, entry, api)

    coordinator = ESPDataUpdateCoordinator(
        hass=hass,
        api=api,
        node_id=node_id,
        device_name=entry.title,
        config_entry=entry,
        identity=identity,
    )
    entry.runtime_data = coordinator
    _register_device(hass, entry, node_id, identity)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Nothing from here on may raise: Home Assistant does not unload forwarded
    # platforms when setup fails, so a retry would forward them twice and
    # leave the entry in SETUP_ERROR until restart. Announcing the entities
    # logs what it cannot resolve, and a refresh logs its failure.
    await api.parse_and_discover_entities(node_id, properties)
    await coordinator.async_refresh()


async def _async_read_node(
    hass: HomeAssistant, entry: ESPConfigEntry, api: ESPWeaverApi
) -> list[dict[str, Any]]:
    """Open the session to the entry's node and read what it is made of.

    The library tries the address the entry holds and then the one the node
    announces on mDNS; an address that worked is kept for the next start.

    Raises:
        ConfigEntryNotReady: The node did not answer, or answered without
            saying what it is made of. The library leaves no session behind,
            and keeps its mDNS browser: Home Assistant tries the entry again
            at growing intervals, up to ten minutes apart, and the node
            announcing itself sets it up at once
            (``HomeAssistantHost.awaited_node_seen``).
    """
    host: str = entry.data[CONF_HOST]
    port: int = entry.data[CONF_PORT]
    try:
        node = await api.open_node(entry.data[CONF_NODE_ID], host, port)
    except NodeNotReadyError as err:
        if err.answered:
            _async_keep_address(hass, entry, err.host, err.port)
        _async_release_when_disabled(hass, entry)
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="node_unread" if err.answered else "node_unreachable",
            translation_placeholders={
                "device": entry.title,
                "host": err.host,
                "port": str(err.port),
            },
        ) from err
    _async_keep_address(hass, entry, node.host, node.port)
    return node.properties


@callback
def _async_keep_address(
    hass: HomeAssistant, entry: ESPConfigEntry, host: str, port: int
) -> None:
    """Write the address a node answered at into its entry, if it moved."""
    if (entry.data[CONF_HOST], entry.data[CONF_PORT]) != (host, port):
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_HOST: host, CONF_PORT: port}
        )


@callback
def _async_release_when_disabled(hass: HomeAssistant, entry: ESPConfigEntry) -> None:
    """Let go of the device API if the entry is disabled while it waits.

    Nothing of the integration is called when an entry that never loaded is
    disabled, so the browser kept for it would listen on for nothing. A
    retry and a reload set the entry up again and keep it; a removal is
    seen by ``async_remove_entry``.
    """

    watching = True

    @callback
    def _state_changed() -> None:
        nonlocal watching
        # SETUP_RETRY is the failed setup arriving at the state this waits in.
        if not watching or entry.state is ConfigEntryState.SETUP_RETRY:
            return
        watching = False
        # Not removed here: Home Assistant is going through its listeners.
        hass.loop.call_soon(stop_watching)
        if entry.state is ConfigEntryState.NOT_LOADED and entry.disabled_by:
            hass.async_create_task(
                _async_release_if_unused(hass), f"{DOMAIN} release device API"
            )

    stop_watching = entry.async_on_state_change(_state_changed)


def _in_use(hass: HomeAssistant, besides: ESPConfigEntry | None = None) -> bool:
    """Say whether any entry, other than ``besides``, needs the device API.

    One that is set up or setting up shares it, and one whose node did not
    answer is listened for on its mDNS browser. An entry that failed for
    good, or was unloaded or disabled, holds nothing.
    """
    return any(
        besides is None or other.entry_id != besides.entry_id
        for other in (*active_entries(hass), *waiting_entries(hass))
    )


async def _async_release_if_unused(hass: HomeAssistant) -> None:
    """Drop the device API and the profile caches if no entry needs them."""
    if _in_use(hass) or (data := hass.data.get(DATA_KEY)) is None:
        return
    # Forgotten before the API is closed, which takes a while: an entry set
    # up in the meantime starts from nothing rather than on what is closing.
    drop_domain_data(hass)
    if data.api is not None:
        await data.api.cleanup()


async def _get_or_create_api(
    hass: HomeAssistant,
    data: DomainData,
) -> ESPWeaverApi:
    """Get existing API or create a new one."""
    if data.api is not None:
        return data.api

    event_dispatcher = partial(fire_property_events, hass)

    def device_auth(node_id: str) -> tuple[str, int]:
        """Look up the PoP and security version stored on a config entry."""
        entry = entry_for_node(hass, node_id)
        if entry is None:
            return ("", 1)
        return (
            entry.data.get(CONF_CUSTOM_POP, ""),
            entry.data.get(CONF_SECURITY_VERSION, 1),
        )

    async def resolve(
        node_id: str,
        raw_config: dict[str, Any],
        raw_params: dict[str, Any],
    ) -> list[EntityBinding]:
        """Match the product this node is bound to against what it reported."""
        entry = entry_for_node(hass, node_id)
        assert entry is not None
        registry = await async_registry_for_entry(hass, entry)
        return resolve_bindings(node_id, raw_config, raw_params, registry)

    api = ESPWeaverApi(
        HomeAssistantHost(hass),
        event_dispatcher=event_dispatcher,
        device_auth=device_auth,
        resolve_bindings=resolve,
    )
    data.api = api
    return api


def _register_device(
    hass: HomeAssistant,
    entry: ESPConfigEntry,
    node_id: str,
    identity: DeviceIdentity,
) -> None:
    """Register the node in the Home Assistant device registry.

    Serial number, manufacturer and model: the node id and the vendor and
    label of the product picked, known before the node is reached. The
    firmware version and the model id are the node's own, and wait for the
    coordinator to read its config.
    """
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, node_id)},
        name=entry.title,
        serial_number=identity.serial_number,
        manufacturer=identity.manufacturer,
        model=identity.model,
    )


async def async_unload_entry(hass: HomeAssistant, entry: ESPConfigEntry) -> None:
    """Unload an ESP-Weaver config entry."""
    # Platforms go first, while the coordinator their entities read is still
    # there. If one does not unload, nothing else is torn down.
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    node_id = entry.data[CONF_NODE_ID]
    data = domain_data(hass)
    api = data.api

    # The coordinator stops before its device goes: a reconnection attempt
    # still running would otherwise find the registry empty under it.
    await entry.runtime_data.async_shutdown()

    if api:
        try:
            await api.unregister_device(node_id)
        except DeviceConnectionError as err:
            # Said out loud, but not allowed to stop the rest of the teardown.
            _LOGGER.error("Error unregistering device %s: %s", node_id, err)

    if not _in_use(hass, besides=entry):
        await _cleanup_integration(hass, api)


async def async_remove_entry(hass: HomeAssistant, entry: ESPConfigEntry) -> None:
    """Forget what a deleted device was bound to, if nothing else shares it.

    An entry removed while it waited for its node was never unloaded, so what
    was kept for it is let go of here.
    """
    await async_prune_store(hass)
    await _async_release_if_unused(hass)


async def _cleanup_integration(
    hass: HomeAssistant,
    api: ESPWeaverApi | None,
) -> None:
    """Drop the device API and profile caches once no entry needs them."""
    if api:
        await api.cleanup()
    drop_domain_data(hass)
