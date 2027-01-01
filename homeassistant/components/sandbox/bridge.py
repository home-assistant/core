"""Main-side bridge — owns the per-sandbox entity registry + outbound dispatch."""

import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta
import logging
from typing import Any, NamedTuple, cast

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigEntryChange,
    ConfigFlowContext,
)
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    EVENT_COMPONENT_LOADED,
    EVENT_CORE_CONFIG_UPDATE,
    EVENT_HOMEASSISTANT_CLOSE,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_START,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    EVENT_SERVICE_REGISTERED,
    EVENT_SERVICE_REMOVED,
    EVENT_STATE_CHANGED,
    EVENT_STATE_REPORTED,
    EntityCategory,
)
from homeassistant.core import CALLBACK_TYPE, Context, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    discovery_flow,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_component import DATA_INSTANCES, EntityComponent
from homeassistant.helpers.entity_platform import EntityPlatform
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from ._proto import sandbox_pb2 as pb
from .channel import Channel, ChannelClosedError, ChannelRemoteError
from .const import DOMAIN
from .description import SandboxEntityDescription
from .entry_sync import EntrySync
from .messages import (
    MSG_CALL_SERVICE,
    MSG_CORE_CONFIG,
    MSG_ENTITY_QUERY,
    MSG_ENTITY_REMOVE,
    MSG_ENTRY_RELOAD,
    MSG_FIRE_EVENT,
    MSG_FLOW_UPDATE,
    MSG_ISSUE_UPDATE,
    MSG_REGISTER_DEVICE,
    MSG_REGISTER_ENTITY,
    MSG_REGISTER_SERVICE,
    MSG_REGISTRY_UPDATE,
    MSG_START_FLOW,
    MSG_STATE_CHANGED,
    MSG_STORE_LOAD,
    MSG_STORE_REMOVE,
    MSG_STORE_SAVE,
    MSG_UNREGISTER_ENTITY,
    MSG_UNREGISTER_SERVICE,
    core_config_to_proto,
    decode_json,
    decode_json_dict,
    device_entry_to_proto,
    device_info_from_proto,
    encode_json,
    issue_from_proto,
    issue_to_proto,
)
from .proxy_flow import SandboxProxyFlow
from .schema_bridge import reconstruct_schema
from .service_forwarder import (
    build_service_forwarder,
    parse_supports_response,
    translate_remote_error,
)
from .store import SandboxStoreServer

_LOGGER = logging.getLogger(__name__)

# Expire old attribution without retaining every Context for the process lifetime.
_CONTEXT_TTL = timedelta(minutes=15)
# Sanity backstop only; the TTL does the real bounding given the low volume.
_CONTEXT_CACHE_MAX = 2048

# Reject lifecycle events even if an owned domain matches their prefix.
_DENIED_EVENT_TYPES = frozenset(
    {
        EVENT_HOMEASSISTANT_START,
        EVENT_HOMEASSISTANT_STARTED,
        EVENT_HOMEASSISTANT_STOP,
        EVENT_HOMEASSISTANT_FINAL_WRITE,
        EVENT_HOMEASSISTANT_CLOSE,
        EVENT_CALL_SERVICE,
        EVENT_STATE_CHANGED,
        EVENT_STATE_REPORTED,
        EVENT_SERVICE_REGISTERED,
        EVENT_SERVICE_REMOVED,
        EVENT_COMPONENT_LOADED,
        EVENT_CORE_CONFIG_UPDATE,
    }
)


class _CachedContext(NamedTuple):
    """A remembered Context plus the instant its TTL lapses."""

    context: Context
    expires_at: datetime


@callback
def _is_registry_removal(data: er.EventEntityRegistryUpdatedData) -> bool:
    return data["action"] == "remove"


@callback
def _is_disabled_by_change(
    data: er.EventEntityRegistryUpdatedData | dr.EventDeviceRegistryUpdatedData,
) -> bool:
    return data["action"] == "update" and "disabled_by" in data["changes"]


class SandboxBridge:
    """Per-sandbox-group bridge owning entities + outbound RPC dispatch."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        group: str,
        channel: Channel,
    ) -> None:
        """Initialise the bridge for one sandbox group's live channel."""
        self.hass = hass
        self.group = group
        self.channel = channel
        self.entry_sync = EntrySync(
            hass,
            channel,
            lambda entry: entry.sandbox == group,
            assign_subentry_ids=True,
        )
        # Map sandbox-side entity_id → live proxy. Used for state-push
        # routing and unregister calls.
        self._entities: dict[str, Any] = {}
        # Map config_entry_id → EntityPlatform we own for that (domain, entry).
        # Keyed by (entry_id, domain) so different domains for the same entry
        # land in their own EntityComponent slot.
        self._platforms: dict[tuple[str, str], EntityPlatform] = {}
        # (domain, service) pairs this bridge has mirrored onto main.
        # Used to clean up on shutdown / unregister.
        self._mirrored_services: set[tuple[str, str]] = set()

        # Domains that main asked this worker to run. They stay after their last entry
        # is deleted, because its cleanup can still delete issues.
        self._issue_domains: set[str] = set()
        self._issues: set[tuple[str, str]] = set()

        self.stores = SandboxStoreServer(hass, group)

        # Invalidate ownership when entries or proxies change.
        self._owned_domains_cache: set[str] | None = None
        self._unsub_entry_changed = async_dispatcher_connect(
            hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._on_config_entry_changed
        )
        # Keep a running sandbox's core config in step with main — the
        # entry_setup snapshot goes stale when the user changes the home
        # location / units / language.
        self._unsub_core_config: CALLBACK_TYPE | None = self.hass.bus.async_listen(
            EVENT_CORE_CONFIG_UPDATE, self._on_core_config_update
        )

        self._unsub_entity_registry: CALLBACK_TYPE | None = hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            self._on_entity_removed,
            event_filter=_is_registry_removal,
        )
        self._unsub_disabled_by: list[CALLBACK_TYPE] = [
            hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED,
                self._on_entity_disabled,
                event_filter=_is_disabled_by_change,
            ),
            hass.bus.async_listen(
                dr.EVENT_DEVICE_REGISTRY_UPDATED,
                self._on_device_disabled,
                event_filter=_is_disabled_by_change,
            ),
        ]
        # Entries with a registry update on its way. Disabling a device also disables
        # each of its entities, which must not send one message each.
        self._registry_updates: set[str] = set()

        # Restore attribution only from contexts issued by main.
        self._contexts: OrderedDict[str, _CachedContext] = OrderedDict()

        channel.register(MSG_REGISTER_ENTITY, self._handle_register_entity)
        channel.register(MSG_REGISTER_DEVICE, self._handle_register_device)
        channel.register(MSG_UNREGISTER_ENTITY, self._handle_unregister_entity)
        # State pushes + event re-fires are pure sync work (dict updates +
        # a bus fire) — dispatch them inline in the read loop so per-entity
        # ordering is guaranteed and no task is spawned per frame.
        channel.register_push_inline(MSG_STATE_CHANGED, self._handle_state_changed)
        channel.register(MSG_REGISTER_SERVICE, self._handle_register_service)
        channel.register(MSG_UNREGISTER_SERVICE, self._handle_unregister_service)
        channel.register_push_inline(MSG_FIRE_EVENT, self._handle_fire_event)
        channel.register_push_inline(MSG_FLOW_UPDATE, self._handle_flow_update)
        channel.register_push_inline(MSG_ISSUE_UPDATE, self._handle_issue_update)
        # A reload waits for other calls from the worker, which need free slots.
        channel.register(MSG_ENTRY_RELOAD, self._handle_entry_reload, unthrottled=True)
        channel.register(MSG_START_FLOW, self._handle_start_flow)
        channel.register(MSG_STORE_LOAD, self._handle_store_load)
        channel.register(MSG_STORE_SAVE, self._handle_store_save)
        channel.register(MSG_STORE_REMOVE, self._handle_store_remove)

    async def async_call_service(
        self,
        *,
        domain: str,
        service: str,
        sandbox_entity_id: str,
        service_data: dict[str, Any],
        context: Context | None = None,
        return_response: bool = False,
    ) -> Any:
        """Forward one entity service call to the sandbox as a single RPC."""
        self.remember_context(context)
        return await self.async_raw_call_service(
            domain=domain,
            service=service,
            target={"entity_id": [sandbox_entity_id]},
            service_data=service_data,
            context_id=context.id if context is not None else None,
            return_response=return_response,
        )

    async def async_entity_query(
        self,
        *,
        sandbox_entity_id: str,
        method: str,
        args: dict[str, Any],
        context: Context | None = None,
    ) -> Any:
        """Forward one server-side entity query to the sandbox as a single RPC."""
        self.remember_context(context)
        request = pb.EntityQuery(
            sandbox_entity_id=sandbox_entity_id,
            method=method,
            args=encode_json(args),
        )
        if context is not None:
            request.context_id = context.id
        try:
            result = await self.channel.call(MSG_ENTITY_QUERY, request)
        except ChannelRemoteError as err:
            raise translate_remote_error(err) from err
        except ChannelClosedError as err:
            raise HomeAssistantError(
                f"Sandbox {self.group!r} channel closed mid-query"
            ) from err
        return decode_json_dict(result.result).get("value")

    async def async_raw_call_service(
        self,
        *,
        domain: str,
        service: str,
        target: dict[str, Any],
        service_data: dict[str, Any],
        context_id: str | None,
        return_response: bool,
    ) -> Any:
        """Send one ``sandbox/call_service`` RPC and translate errors."""
        request = pb.CallService(
            domain=domain,
            service=service,
            target=encode_json(target),
            service_data=encode_json(service_data),
            return_response=return_response,
        )
        if context_id is not None:
            request.context_id = context_id
        try:
            return await self.channel.call(MSG_CALL_SERVICE, request)
        except ChannelRemoteError as err:
            raise translate_remote_error(err) from err
        except ChannelClosedError as err:
            raise HomeAssistantError(
                f"Sandbox {self.group!r} channel closed mid-call"
            ) from err

    def _prune_contexts(self, now: datetime) -> None:
        """Drop expired entries from the front of the context cache."""
        contexts = self._contexts
        while contexts:
            key = next(iter(contexts))
            if contexts[key].expires_at > now:
                break
            del contexts[key]

    @callback
    def _store_context(self, key: str, context: Context, now: datetime) -> None:
        """Insert/refresh a cache entry and enforce the size backstop."""
        contexts = self._contexts
        contexts[key] = _CachedContext(context, now + _CONTEXT_TTL)
        contexts.move_to_end(key)
        # TTL + low volume keep this tiny; the cap is only a sanity backstop.
        while len(contexts) > _CONTEXT_CACHE_MAX:
            contexts.popitem(last=False)

    @callback
    def remember_context(self, context: Context | None) -> None:
        """Record a Context main is handing down to the sandbox."""
        if context is None:
            return
        now = dt_util.utcnow()
        self._prune_contexts(now)
        self._store_context(context.id, context, now)

    @callback
    def _resolve_context(self, context_id: str | None) -> Context:
        """Resolve a sandbox-supplied context_id to an authoritative Context."""
        now = dt_util.utcnow()
        self._prune_contexts(now)
        if context_id is None:
            return Context(user_id=None)
        cached = self._contexts.get(context_id)
        if cached is not None:
            return cached.context
        context = Context(user_id=None)
        self._store_context(context_id, context, now)
        return context

    async def _handle_register_entity(
        self, msg: pb.EntityDescription
    ) -> pb.RegisterEntityResult:
        description = SandboxEntityDescription.from_proto(msg)
        entry = self.hass.config_entries.async_get_entry(description.entry_id)
        if entry is None:
            raise HomeAssistantError(
                f"register_entity: unknown entry_id {description.entry_id!r}"
            )
        # Validate entry ownership before creating entities or devices on main.
        if entry.sandbox != self.group:
            raise HomeAssistantError(
                f"register_entity: entry {description.entry_id!r} not owned by "
                f"group {self.group!r}"
            )
        if description.config_subentry_id is not None:
            description.config_subentry_id = self.entry_sync.local_subentry_id(
                entry.entry_id, description.config_subentry_id
            )
            if description.config_subentry_id not in entry.subentries:
                raise HomeAssistantError("register_entity: unknown config subentry")
        if description.unique_id is not None:
            registry = er.async_get(self.hass)
            old_entity_id = registry.async_get_entity_id(
                description.domain, DOMAIN, f"{entry.domain}:{description.unique_id}"
            )
            if (
                old_entity_id is not None
                and registry.entities[old_entity_id].config_entry_id == entry.entry_id
            ):
                if (
                    registry.async_get_entity_id(
                        description.domain, entry.domain, description.unique_id
                    )
                    is not None
                ):
                    raise HomeAssistantError(
                        "register_entity: source entity already registered; "
                        "cannot migrate sandbox entity"
                    )
                registry.async_update_entity_platform(
                    old_entity_id,
                    entry.domain,
                    new_config_entry_id=entry.entry_id,
                    new_unique_id=description.unique_id,
                )
        # The proxy entity subclasses the domain's *EntityBase* (LightEntity,
        # SwitchEntity, …); for the framework to host it the domain
        # component itself has to be set up so its EntityComponent exists.
        await self._ensure_domain_loaded(
            description.domain,
            # Only the source integration may use a bare component without a local platform.
            allow_bare=description.domain == entry.domain,
        )
        # Create the device first so proxy registration can reuse its registry ID.
        device_id = None
        if description.device_info is not None:
            device_id = self._async_register_device(
                description.entry_id,
                description.config_subentry_id,
                description.device_info,
            )
        if description.disabled_by is not None:
            return self._async_register_disabled_entity(
                entry,
                description,
                device_id,
                er.RegistryEntryDisabler(description.disabled_by),
            )
        # Refresh repeated registrations in place to preserve entity identity.
        existing = self._entities.get(description.sandbox_entity_id)
        if existing is not None:
            existing.sandbox_update_description(description)
            return pb.RegisterEntityResult(entity_id=existing.entity_id or "")
        proxy = await self._async_build_proxy(description)
        platform = self._ensure_platform(entry, description.domain)
        await platform.async_add_entities(
            [proxy], config_subentry_id=description.config_subentry_id
        )
        self._entities[description.sandbox_entity_id] = proxy
        self._owned_domains_cache = None
        return pb.RegisterEntityResult(entity_id=proxy.entity_id or "")

    @callback
    def _async_register_disabled_entity(
        self,
        entry: ConfigEntry,
        description: SandboxEntityDescription,
        device_id: str | None,
        disabled_by: er.RegistryEntryDisabler,
    ) -> pb.RegisterEntityResult:
        """List an entity that the worker does not run, so the user can enable it.

        The registry only uses disabled_by for an entity that it does not know yet.
        """
        if description.unique_id is None:
            raise HomeAssistantError(
                "register_entity: disabled entity has no unique ID"
            )
        registry_entry = er.async_get(self.hass).async_get_or_create(
            description.domain,
            entry.domain,
            description.unique_id,
            capabilities=description.capabilities or None,
            config_entry=entry,
            config_subentry_id=description.config_subentry_id,
            device_id=device_id,
            disabled_by=disabled_by,
            entity_category=(
                EntityCategory(description.entity_category)
                if description.entity_category
                else None
            ),
            has_entity_name=description.has_entity_name,
            object_id_base=description.name,
            original_device_class=description.device_class,
            original_icon=description.icon,
            original_name=description.name,
            supported_features=description.supported_features,
        )
        return pb.RegisterEntityResult(entity_id=registry_entry.entity_id)

    @callback
    def _owned_entry_ids(self) -> set[str]:
        """Return the entry_ids of every config entry main routed to this group."""
        return {
            entry.entry_id
            for entry in self.hass.config_entries.async_entries()
            if entry.sandbox == self.group
        }

    @callback
    def _async_register_device(
        self,
        entry_id: str,
        config_subentry_id: str | None,
        device_info: dict[str, Any],
    ) -> str:
        """Create or update a device, but never one owned outside this group."""
        registry = dr.async_get(self.hass)
        owned_entry_ids = self._owned_entry_ids()
        if any(
            device.config_entry_id not in owned_entry_ids
            for device in registry.async_get_devices(
                identifiers=device_info.get("identifiers"),
                connections=device_info.get("connections"),
            )
        ):
            raise HomeAssistantError(
                f"device {device_info.get('name')!r} already belongs to a config "
                f"entry outside group {self.group!r}; refusing to merge"
            )
        try:
            return registry.async_get_or_create(
                config_entry_id=entry_id,
                config_subentry_id=config_subentry_id,
                **device_info,
            ).id
        except dr.DeviceInfoError as err:
            raise HomeAssistantError(
                f"invalid device_info for entry {entry_id!r}: {err}"
            ) from err

    async def _handle_register_device(
        self, msg: pb.RegisterDevice
    ) -> pb.RegisterDeviceResult:
        """Mirror a device from the worker's registry."""
        entry = self._owned_entry(msg.entry_id)
        subentry_id = None
        if msg.HasField("config_subentry_id"):
            subentry_id = self.entry_sync.local_subentry_id(
                entry.entry_id, msg.config_subentry_id
            )
            if subentry_id not in entry.subentries:
                raise HomeAssistantError("register_device: unknown config subentry")
        device_info = device_info_from_proto(msg.device) or {}
        if msg.HasField("via"):
            via = device_info_from_proto(msg.via) or {}
            owned_entry_ids = self._owned_entry_ids()
            for device in dr.async_get(self.hass).async_get_devices(
                identifiers=via.get("identifiers"), connections=via.get("connections")
            ):
                if device.config_entry_id in owned_entry_ids:
                    device_info["via_device_id"] = device.id
                    break
        self._async_register_device(entry.entry_id, subentry_id, device_info)
        return pb.RegisterDeviceResult()

    async def _ensure_domain_loaded(self, domain: str, *, allow_bare: bool) -> None:
        """Make sure the domain's :class:`EntityComponent` is loaded on main."""
        components = self.hass.data.get(DATA_INSTANCES, {})
        if domain in components:
            return
        # Empty config — we never own the domain ourselves; we just want
        # the EntityComponent so we can attach a proxy platform to it.
        await async_setup_component(self.hass, domain, {})
        if domain in self.hass.data.get(DATA_INSTANCES, {}) or not allow_bare:
            return
        # Own-domain proxies need a component without running the integration on main.
        EntityComponent(_LOGGER, domain, self.hass)

    async def _handle_unregister_entity(
        self, msg: pb.UnregisterEntity
    ) -> pb.UnregisterEntityResult:
        sandbox_entity_id = msg.sandbox_entity_id
        proxy = self._entities.pop(sandbox_entity_id, None)
        if proxy is None:
            return pb.UnregisterEntityResult(ok=True)
        self._owned_domains_cache = None
        entity_id = getattr(proxy, "entity_id", None)
        if not entity_id:
            return pb.UnregisterEntityResult(ok=True)
        domain = entity_id.split(".", 1)[0]
        component: EntityComponent[Any] | None = self.hass.data.get(
            DATA_INSTANCES, {}
        ).get(domain)
        if component is not None:
            await component.async_remove_entity(entity_id)
        return pb.UnregisterEntityResult(ok=True)

    @callback
    def _on_entity_removed(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        """Remove an entity from the worker after the user deleted it."""
        for sandbox_entity_id, proxy in self._entities.items():
            if proxy.entity_id == event.data["entity_id"]:
                self.hass.async_create_task(
                    self._async_remove_remote_entity(sandbox_entity_id)
                )

    async def _async_remove_remote_entity(self, sandbox_entity_id: str) -> None:
        try:
            await self.channel.call(
                MSG_ENTITY_REMOVE, pb.EntityRemove(sandbox_entity_id=sandbox_entity_id)
            )
        except ChannelClosedError:
            pass  # A new worker starts without the entity.
        except ChannelRemoteError as err:
            _LOGGER.warning(
                "Sandbox %r did not remove %s: %s", self.group, sandbox_entity_id, err
            )

    @callback
    def _on_entity_disabled(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        self._async_schedule_registry_update(
            er.async_get(self.hass).async_get(event.data["entity_id"])
        )

    @callback
    def _on_device_disabled(
        self, event: Event[dr.EventDeviceRegistryUpdatedData]
    ) -> None:
        self._async_schedule_registry_update(
            dr.async_get(self.hass).async_get(event.data["device_id"])
        )

    @callback
    def _async_schedule_registry_update(
        self, item: er.RegistryEntry | dr.AnyDeviceEntry | None
    ) -> None:
        """Tell the worker what the user disabled. Core reloads to enable things."""
        if (
            item is None
            or item.disabled_by is None
            or (entry_id := item.config_entry_id) is None
            or entry_id in self._registry_updates
            or entry_id not in self._owned_entry_ids()
        ):
            return
        self._registry_updates.add(entry_id)
        self.hass.async_create_task(
            self._async_send_registry_update(entry_id), eager_start=False
        )

    async def _async_send_registry_update(self, entry_id: str) -> None:
        self._registry_updates.remove(entry_id)
        if (entry := self.hass.config_entries.async_get_entry(entry_id)) is None:
            return
        try:
            await self.channel.call(
                MSG_REGISTRY_UPDATE,
                pb.RegistryUpdate(
                    entry_id=entry_id, registry=self._registry_state(entry)
                ),
            )
        except ChannelClosedError:
            pass  # A new worker gets the registry state with the entry.
        except ChannelRemoteError as err:
            _LOGGER.warning(
                "Sandbox %r did not disable entities of %s: %s",
                self.group,
                entry.title,
                err,
            )

    def _registry_state(self, entry: ConfigEntry) -> pb.RegistryState:
        """Describe the entities and disabled devices of an entry."""
        return pb.RegistryState(
            entities=[
                pb.RegistryState.Entity(
                    domain=entity.domain,
                    unique_id=entity.unique_id,
                    entity_id=entity.entity_id,
                    disabled_by=entity.disabled_by,
                )
                for entity in er.async_entries_for_config_entry(
                    er.async_get(self.hass), entry.entry_id
                )
                if entity.platform == entry.domain
            ],
            disabled_devices=[
                device_entry_to_proto(device)
                for device in dr.async_entries_for_config_entry(
                    dr.async_get(self.hass), entry.entry_id
                )
                if device.disabled_by is not None
            ],
        )

    @callback
    def _handle_state_changed(self, msg: pb.StateChanged) -> None:
        proxy = self._entities.get(msg.sandbox_entity_id)
        if proxy is None:
            return
        state_str = msg.state if msg.HasField("state") else None
        attributes = decode_json_dict(msg.attributes)
        context = (
            self._resolve_context(msg.context_id)
            if msg.HasField("context_id")
            else None
        )
        # ``attributes`` is a fresh decode built for this push; the proxy
        # takes ownership of it (no defensive copy on either side).
        proxy.sandbox_apply_state(state_str, attributes, context)

    async def _handle_register_service(
        self, msg: pb.RegisterService
    ) -> pb.RegisterServiceResult:
        """Mirror a sandbox-registered service onto main's service registry."""
        domain = msg.domain.lower()
        service = msg.service.lower()
        if domain not in self._owned_domains():
            raise HomeAssistantError(
                f"register_service: domain {domain!r} not owned by group {self.group!r}"
            )
        supports_response = parse_supports_response(msg.supports_response)
        if self.hass.services.has_service(domain, service):
            _LOGGER.debug(
                "SandboxBridge[%s]: %s.%s already on main, not replacing",
                self.group,
                domain,
                service,
            )
            return pb.RegisterServiceResult(ok=True, installed=False)

        forwarder = build_service_forwarder(self, domain, service, supports_response)
        schema = reconstruct_schema(decode_json(msg.schema))
        # Worker-owned services arrive dynamically after integration setup.
        # pylint: disable-next=home-assistant-action-registered-outside-services-module
        self.hass.services.async_register(
            domain,
            service,
            forwarder,
            schema=schema,
            supports_response=supports_response,
        )
        self._mirrored_services.add((domain, service))
        return pb.RegisterServiceResult(ok=True, installed=True)

    async def _handle_unregister_service(
        self, msg: pb.UnregisterService
    ) -> pb.UnregisterServiceResult:
        domain = msg.domain.lower()
        service = msg.service.lower()
        key = (domain, service)
        if key not in self._mirrored_services:
            return pb.UnregisterServiceResult(ok=True, removed=False)
        self._mirrored_services.discard(key)
        if self.hass.services.has_service(domain, service):
            self.hass.services.async_remove(domain, service)
        return pb.UnregisterServiceResult(ok=True, removed=True)

    def _owned_entry(self, entry_id: str) -> ConfigEntry:
        """Return an entry that belongs to this group or raise."""
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.sandbox != self.group:
            raise HomeAssistantError(
                f"entry {entry_id!r} not owned by group {self.group!r}"
            )
        return entry

    async def _handle_entry_reload(self, msg: pb.EntryReload) -> pb.EntryReloadResult:
        """Reload an entry on behalf of its integration."""
        entry = self._owned_entry(msg.entry_id)
        # The channel cancels its handlers when the worker dies, which must not
        # leave the entry half reloaded.
        reload_task = self.hass.async_create_task(
            self.hass.config_entries.async_reload(entry.entry_id)
        )
        return pb.EntryReloadResult(ok=await asyncio.shield(reload_task))

    async def _handle_start_flow(self, msg: pb.StartFlow) -> pb.StartFlowResult:
        """Start a flow that an integration asked for."""
        raw_context = decode_json_dict(msg.context)
        discovery_key = raw_context.pop("discovery_key", None)
        context = cast(ConfigFlowContext, raw_context)
        data = decode_json(msg.data) if msg.HasField("data") else None
        if context.get("source") == SOURCE_REAUTH:
            entry = self._owned_entry(context["entry_id"])
            self.hass.async_create_task(self._async_start_reauth(entry, context, data))
            return pb.StartFlowResult()
        if msg.domain not in self._owned_domains():
            raise HomeAssistantError(
                f"start_flow: domain {msg.domain!r} not owned by group {self.group!r}"
            )
        discovery_flow.async_create_flow(
            self.hass,
            msg.domain,
            context,
            data,
            discovery_key=discovery_flow.DiscoveryKey.from_json_dict(discovery_key)
            if discovery_key
            else None,
        )
        return pb.StartFlowResult()

    @callback
    def async_prepare_entry(self, entry: ConfigEntry, msg: pb.EntrySetup) -> None:
        """Complete the message that makes the worker run an integration's code."""
        self._issue_domains.add(entry.domain)
        msg.issues.extend(
            issue_to_proto(issue)
            for issue in ir.async_get(self.hass).issues.values()
            if issue.domain == entry.domain and issue.is_persistent
        )
        msg.registry.CopyFrom(self._registry_state(entry))
        self.entry_sync.async_prepare_setup(entry, msg)

    @callback
    def _handle_issue_update(self, msg: pb.IssueUpdate) -> None:
        """Show or remove a repair issue of an integration in the worker."""
        domain, issue_id = msg.issue.domain, msg.issue.issue_id
        if domain not in self._issue_domains:
            _LOGGER.debug(
                "SandboxBridge[%s]: ignoring issue %s of %s",
                self.group,
                issue_id,
                domain,
            )
            return
        registry = ir.async_get(self.hass)
        if msg.deleted:
            self._issues.discard((domain, issue_id))
            registry.async_delete(domain, issue_id)
            return
        fields = issue_from_proto(msg.issue)
        if (entry_id := fields["config_entry_id"]) is not None:
            entry = self._owned_entry(entry_id)
            if (subentry_id := fields["config_subentry_id"]) is not None:
                subentry_id = self.entry_sync.local_subentry_id(entry_id, subentry_id)
                fields["config_subentry_id"] = (
                    subentry_id if subentry_id in entry.subentries else None
                )
        registry.async_get_or_create(domain, issue_id, **fields)
        self._issues.add((domain, issue_id))

    @callback
    def _proxy_flows(self) -> list[SandboxProxyFlow]:
        """Return the open flows that run in this group."""
        config_entries = self.hass.config_entries
        return [
            flow
            for manager in (
                config_entries.flow,
                config_entries.subentries,
                config_entries.options,
            )
            for flow in manager._progress.values()  # noqa: SLF001
            if isinstance(flow, SandboxProxyFlow) and flow.sandbox_group == self.group
        ]

    @callback
    def _handle_flow_update(self, msg: pb.FlowUpdate) -> None:
        """Show how a flow moved on by itself."""
        for flow in self._proxy_flows():
            if flow.flow_id == msg.main_flow_id:
                flow.async_remote_update(msg)

    async def _async_start_reauth(
        self,
        entry: ConfigEntry,
        context: ConfigFlowContext,
        data: dict[str, Any] | None,
    ) -> None:
        """Start reauth once a running setup attempt has finished."""
        async with entry.setup_lock:
            pass
        if self.hass.config_entries.async_get_entry(entry.entry_id) is entry:
            entry.async_start_reauth(self.hass, context, data)

    async def _handle_store_load(self, msg: pb.StoreLoad) -> pb.StoreLoadResult:
        """Serve a sandbox-side ``Store.async_load``."""
        data = await self.stores.async_load(msg.key, dict(msg.owner))
        result = pb.StoreLoadResult()
        if data is not None:
            result.data = data
        return result

    async def _handle_store_save(self, msg: pb.StoreSave) -> pb.StoreSaveResult:
        """Persist a sandbox-side ``Store.async_save`` flush."""
        await self.stores.async_save(msg.key, msg.data)
        return pb.StoreSaveResult(ok=True)

    async def _handle_store_remove(self, msg: pb.StoreRemove) -> pb.StoreRemoveResult:
        """Drop the on-disk file for a sandbox-side ``Store.async_remove``."""
        await self.stores.async_remove(msg.key, dict(msg.owner))
        return pb.StoreRemoveResult(ok=True)

    async def _on_core_config_update(self, _event: Any) -> None:
        """Push main's updated core config down to the sandbox."""
        try:
            await self.channel.push(
                MSG_CORE_CONFIG, core_config_to_proto(self.hass.config)
            )
        except Exception:  # noqa: BLE001
            # A dead channel just means the respawned sandbox will get the
            # fresh snapshot on its next entry_setup.
            _LOGGER.debug(
                "SandboxBridge[%s]: core-config push failed (channel down?)",
                self.group,
            )

    @callback
    def _owned_domains(self) -> set[str]:
        """Return the set of domains this sandbox group legitimately owns."""
        if (cached := self._owned_domains_cache) is not None:
            return cached
        domains = {
            entry.domain
            for entry in self.hass.config_entries.async_entries()
            if entry.sandbox == self.group
        }
        domains.update(domain for (_entry_id, domain) in self._platforms)
        domains.update(proxy.description.domain for proxy in self._entities.values())
        self._owned_domains_cache = domains
        return domains

    @callback
    def _on_config_entry_changed(
        self, _change: ConfigEntryChange, _entry: ConfigEntry
    ) -> None:
        """Invalidate the owned-domains cache on any config-entry change."""
        self._owned_domains_cache = None

    @callback
    def _is_event_allowed(self, event_type: str) -> bool:
        """Decide whether the sandbox may fire ``event_type`` on main's bus."""
        if event_type in _DENIED_EVENT_TYPES:
            return False
        return any(
            event_type.startswith(f"{domain}_") for domain in self._owned_domains()
        )

    @callback
    def _handle_fire_event(self, msg: pb.FireEvent) -> None:
        """Re-fire a sandbox-side event on main's bus."""
        event_type = msg.event_type
        if not self._is_event_allowed(event_type):
            _LOGGER.warning(
                "SandboxBridge[%s]: dropping disallowed event %r from sandbox",
                self.group,
                event_type,
            )
            return
        event_data = decode_json_dict(msg.event_data)
        context = (
            self._resolve_context(msg.context_id)
            if msg.HasField("context_id")
            else None
        )
        self.hass.bus.async_fire(event_type, event_data, context=context)

    def _ensure_platform(self, entry: ConfigEntry, domain: str) -> EntityPlatform:
        key = (entry.entry_id, domain)
        existing = self._platforms.get(key)
        if existing is not None:
            return existing
        component: EntityComponent[Any] | None = self.hass.data.get(
            DATA_INSTANCES, {}
        ).get(domain)
        if component is None:
            raise HomeAssistantError(
                f"register_entity: no EntityComponent for {domain!r}; the"
                " host integration is not loaded"
            )
        platform = EntityPlatform(
            hass=self.hass,
            logger=_LOGGER,
            domain=domain,
            platform_name=entry.domain,
            platform=None,
            scan_interval=timedelta(seconds=0),
            entity_namespace=None,
        )
        platform.config_entry = entry
        platform.async_prepare()
        component.async_register_remote_platform(entry, platform)
        self._platforms[key] = platform
        self._owned_domains_cache = None
        return platform

    async def _async_build_proxy(self, description: SandboxEntityDescription) -> Any:
        from .entity import build_proxy, proxy_class_for  # noqa: PLC0415 — deliberate lazy import, see below

        # First use of a domain imports its proxy module (and that domain's
        # component package) — do it off the event loop.
        await self.hass.async_add_import_executor_job(
            proxy_class_for, description.domain
        )
        return build_proxy(self, description)

    @callback
    def async_mark_all_unavailable(self) -> None:
        """Flip every proxy to unavailable and drop what else needs the worker."""
        for proxy in self._entities.values():
            proxy.sandbox_set_available(False)
        for flow in self._proxy_flows():
            flow.async_worker_lost()
        registry = ir.async_get(self.hass)
        for domain, issue_id in self._issues:
            registry.async_deactivate(domain, issue_id)

    async def async_unload_entry(self, entry: ConfigEntry) -> None:
        """Drop every platform and proxy this bridge added for ``entry``."""
        await self._async_teardown_entry(entry.entry_id)
        self.entry_sync.forget(entry.entry_id)

    async def async_teardown(self) -> None:
        """Release every proxy + platform registration this bridge owns."""
        # Drop forwarders to the dead channel before the first await, so this cannot
        # remove services that the replacement worker registers.
        for domain, service in self._mirrored_services:
            if self.hass.services.has_service(domain, service):
                self.hass.services.async_remove(domain, service)
        self._mirrored_services.clear()
        entry_ids = {eid for (eid, _domain) in list(self._platforms)}
        entry_ids.update(
            proxy.description.entry_id for proxy in list(self._entities.values())
        )
        for entry_id in entry_ids:
            await self._async_teardown_entry(entry_id)
        if self._unsub_core_config is not None:
            self._unsub_core_config()
            self._unsub_core_config = None
        if self._unsub_entity_registry is not None:
            self._unsub_entity_registry()
            self._unsub_entity_registry = None
        while self._unsub_disabled_by:
            self._unsub_disabled_by.pop()()
        self._unsub_entry_changed()
        await self.entry_sync.async_stop()

    async def _async_teardown_entry(self, entry_id: str) -> None:
        """Remove every platform + proxy this bridge added for one entry."""
        domains = [d for (eid, d) in list(self._platforms) if eid == entry_id]
        for domain in domains:
            platform = self._platforms.pop((entry_id, domain), None)
            if platform is None:
                continue
            component: EntityComponent[Any] | None = self.hass.data.get(
                DATA_INSTANCES, {}
            ).get(domain)
            if component is not None and platform.config_entry is not None:
                component.async_unregister_remote_platform(platform.config_entry)
            await platform.async_destroy()
        # Forget any proxies that were owned by this entry.
        self._entities = {
            sid: proxy
            for sid, proxy in self._entities.items()
            if proxy.description.entry_id != entry_id
        }
        self._owned_domains_cache = None


@callback
def async_create_bridge(
    hass: HomeAssistant, *, group: str, channel: Channel
) -> SandboxBridge:
    """Public constructor used by ``__init__.async_setup``'s channel callback."""
    return SandboxBridge(hass, group=group, channel=channel)


__all__ = [
    "SandboxBridge",
    "async_create_bridge",
]
