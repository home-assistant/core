"""Sandbox-side entity bridge — pushes registrations + state changes to main."""

import asyncio
import contextlib
import json
import logging
from typing import Any

from homeassistant.const import EVENT_STATE_CHANGED, EntityStateAttribute
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.device_registry import (
    EVENT_DEVICE_REGISTRY_UPDATED,
    DeviceInfo,
)
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.helpers.entity_registry import EVENT_ENTITY_REGISTRY_UPDATED

from ._json import json_safe
from ._proto import sandbox_pb2 as pb
from .approved_domains import ApprovedDomains
from .channel import Channel, ChannelRemoteError
from .entry_sync import EntrySync
from .messages import (
    MSG_REGISTER_DEVICE,
    MSG_REGISTER_ENTITY,
    MSG_STATE_CHANGED,
    MSG_UNREGISTER_ENTITY,
    device_entry_to_proto,
    encode_json,
    make_entity_description,
)

_LOGGER = logging.getLogger(__name__)

# Slot value marking a pending removal for an entity.
_REMOVED = object()

# Slot value for a new or changed device. Its key is the device ID.
_DEVICE = object()

# Slot value for a new entity that does not run, because it is disabled.
_DISABLED = object()


class EntityBridge:
    """Forwards sandbox-side entity lifecycle events up to main."""

    def __init__(
        self, hass: HomeAssistant, approved: ApprovedDomains | None = None
    ) -> None:
        """Initialise with the sandbox-private HA instance."""
        self.hass = hass
        self.entry_sync: EntrySync | None = None
        self.approved = approved if approved is not None else ApprovedDomains()
        self._channel: Channel | None = None
        self._registered: set[str] = set()
        # Entities removed since they were registered. Main may have dropped their
        # proxies, so the next state needs a new registration.
        self._removed: set[str] = set()
        # Per-entity latest-state slot, drained in insertion order by the
        # writer task. Values are a State (latest write wins — a burst for
        # one entity coalesces to a single push) or ``_REMOVED``.
        self._pending: dict[str, Any] = {}
        # Entity the writer is currently awaiting an RPC for. Its slot has
        # been popped, so ``_pending``/``_registered`` membership alone would
        # misclassify a removal arriving mid-RPC as never-seen.
        self._writing: str | None = None
        self._wake = asyncio.Event()
        self._writer_task: asyncio.Task[None] | None = None
        # Retry failed descriptions only after registry changes, not on every state update.
        self._skipped: set[str] = set()
        # Domain each registered entity contributed to ApprovedDomains, so its
        # approval refcount can be released symmetrically on unregister.
        self._approved_domain: dict[str, str] = {}
        # Hash of the last description (registry-shaped fields only, no
        # state) sent per entity, so a registry-update resend that mirrors
        # nothing we actually carry is a no-op instead of an event storm.
        self._last_hash: dict[str, str] = {}
        self._unsub_state: Any = None
        self._unsub_entity_registry: Any = None
        self._unsub_device_registry: Any = None

    def register(self, channel: Channel) -> None:
        """Subscribe to state + registry events and capture the channel."""
        self._channel = channel
        self._writer_task = asyncio.create_task(
            self._writer_loop(), name="sandbox:entity-bridge-writer"
        )
        self._unsub_state = self.hass.bus.async_listen(
            EVENT_STATE_CHANGED, self._on_state_changed
        )
        # Post-registration changes to name / icon / category / device link
        # arrive as registry-updated events; re-send the registration as an
        # upsert so main's proxy keeps current.
        self._unsub_entity_registry = self.hass.bus.async_listen(
            EVENT_ENTITY_REGISTRY_UPDATED, self._on_entity_registry_updated
        )
        self._unsub_device_registry = self.hass.bus.async_listen(
            EVENT_DEVICE_REGISTRY_UPDATED, self._on_device_registry_updated
        )

    async def async_drain(self, *, timeout: float = 2.0) -> None:
        """Wait until every queued slot has been written to the channel."""
        deadline = asyncio.get_running_loop().time() + timeout
        while (
            self._pending or self._writing is not None
        ) and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0)

    async def async_stop(self) -> None:
        """Detach the listeners and stop the writer task."""
        for attr in (
            "_unsub_state",
            "_unsub_entity_registry",
            "_unsub_device_registry",
        ):
            unsub = getattr(self, attr)
            if unsub is not None:
                unsub()
                setattr(self, attr, None)
        if self._writer_task is not None:
            self._writer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._writer_task
            self._writer_task = None

    @callback
    def _on_state_changed(self, event: Event[EventStateChangedData]) -> None:
        """Classify the event into the entity's slot and wake the writer.

        Pure sync bookkeeping — all RPC work happens in the writer task.
        """
        if self._channel is None or self._channel.closed:
            return
        entity_id: str = event.data["entity_id"]
        if entity_id in self._skipped:
            return
        new_state = event.data.get("new_state")

        # Core leaves a restored state behind for a removed entity that has a
        # registry entry, such as during a reload.
        if new_state is None or new_state.attributes.get(EntityStateAttribute.RESTORED):
            # Only meaningful for entities we track or are about to: a
            # removal for a never-seen entity has nothing to unregister.
            if (
                entity_id not in self._registered
                and entity_id not in self._pending
                and entity_id != self._writing
            ):
                return
            self._removed.add(entity_id)
            self._pending[entity_id] = _REMOVED
        else:
            # Latest write wins. This may also overwrite a pending _REMOVED:
            # main's register is an upsert, so registering again without the
            # removal is safe.
            self._pending[entity_id] = new_state
        self._wake.set()

    async def _writer_loop(self) -> None:
        """Drain ``_pending`` slots in insertion order, one RPC at a time."""
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self._pending:
                entity_id = next(iter(self._pending))
                slot = self._pending.pop(entity_id)
                self._writing = entity_id
                try:
                    await self._process_slot(entity_id, slot)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    _LOGGER.exception("EntityBridge: writer failed for %s", entity_id)
                finally:
                    self._writing = None

    async def _process_slot(self, entity_id: str, slot: Any) -> None:
        """Ship one drained slot to main."""
        if slot is _DEVICE:
            await self._register_device(entity_id)
            return
        if slot is _DISABLED:
            await self._register_disabled(entity_id)
            return
        removed = entity_id in self._removed
        self._removed.discard(entity_id)
        if slot is _REMOVED:
            if entity_id in self._registered:
                self._registered.discard(entity_id)
                self._last_hash.pop(entity_id, None)
                self._release_approval(entity_id)
                await self._push_unregister(entity_id)
            return
        if entity_id in self._registered:
            if not removed:
                await self._push_state(entity_id, slot)
                return
            self._registered.discard(entity_id)
            self._release_approval(entity_id)
        await self._register(entity_id, slot)
        # No post-register flush needed: any state change during the register
        # RPC landed in a fresh _pending slot and gets its own round.

    @callback
    def _on_entity_registry_updated(self, event: Event[Any]) -> None:
        if self._channel is None or self._channel.closed:
            return
        entity_id: str = event.data["entity_id"]
        # A registry entry appearing/changing may make a previously
        # undescribable entity describable — let its next state write retry.
        self._skipped.discard(entity_id)
        if event.data.get("action") == "create":
            entry = er.async_get(self.hass).async_get(entity_id)
            if entry is not None and entry.disabled and entry.config_entry_id:
                self._pending[entity_id] = _DISABLED
                self._wake.set()
        if event.data.get("action") != "update":
            return
        if entity_id not in self._registered:
            return
        asyncio.create_task(  # noqa: RUF006
            self._resend(entity_id),
            name=f"sandbox:resend:{entity_id}",
        )

    @callback
    def _on_device_registry_updated(self, event: Event[Any]) -> None:
        if self._channel is None or self._channel.closed:
            return
        if event.data["action"] == "remove":
            return
        device_id: str = event.data["device_id"]
        # The writer keeps the order, so a hub arrives before the devices behind it.
        self._pending[device_id] = _DEVICE
        self._wake.set()
        if event.data["action"] != "update":
            return
        ent_reg = er.async_get(self.hass)
        # Re-send every tracked entity linked to the changed device so the
        # refreshed device_info reaches main.
        for entity_id in list(self._registered):
            registry_entry = ent_reg.async_get(entity_id)
            if registry_entry is None or registry_entry.device_id != device_id:
                continue
            asyncio.create_task(  # noqa: RUF006
                self._resend(entity_id),
                name=f"sandbox:resend:{entity_id}",
            )

    async def _register_device(self, device_id: str) -> None:
        """Send a device, which may have no entities that bring it along."""
        assert self._channel is not None
        registry = dr.async_get(self.hass)
        device = registry.async_get(device_id, include_child_devices=False)
        if device is None:
            return
        if self.entry_sync is not None:
            await self.entry_sync.flush(device.config_entry_id)
        msg = pb.RegisterDevice(
            entry_id=device.config_entry_id,
            config_subentry_id=device.config_subentry_id,
            device=device_entry_to_proto(device),
        )
        if device.area_id is not None and (
            area := ar.async_get(self.hass).async_get_area(device.area_id)
        ):
            msg.device.suggested_area = area.name
        if device.via_device_id is not None and (
            via := registry.async_get(device.via_device_id, include_child_devices=False)
        ):
            msg.via.CopyFrom(device_entry_to_proto(via))
        try:
            await self._channel.call(MSG_REGISTER_DEVICE, msg)
        except ChannelRemoteError as err:
            _LOGGER.warning("Main did not register device %s: %s", device.name, err)

    async def _register_disabled(self, entity_id: str) -> None:
        """Send an entity without state, so that the user can enable it on main."""
        assert self._channel is not None
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None or not entry.disabled or entry.config_entry_id is None:
            return
        if self.entry_sync is not None:
            await self.entry_sync.flush(entry.config_entry_id)
        msg = make_entity_description(
            entry_id=entry.config_entry_id,
            domain=entry.domain,
            sandbox_entity_id=entity_id,
            config_subentry_id=entry.config_subentry_id,
            unique_id=entry.unique_id,
            name=entry.original_name,
            icon=entry.original_icon,
            has_entity_name=entry.has_entity_name,
            entity_category=entry.entity_category,
            device_class=entry.original_device_class,
            supported_features=entry.supported_features,
            capabilities=json_safe(dict(entry.capabilities or {})),
            disabled_by=entry.disabled_by,
        )
        if entry.device_id is not None and (
            device := dr.async_get(self.hass).async_get(
                entry.device_id, include_child_devices=False
            )
        ):
            msg.info.device_info.CopyFrom(device_entry_to_proto(device))
        try:
            await self._channel.call(MSG_REGISTER_ENTITY, msg)
        except ChannelRemoteError as err:
            _LOGGER.warning("Main did not register entity %s: %s", entity_id, err)

    def _describe(self, entity_id: str) -> dict[str, Any] | None:
        """Build the registry-shaped description for a live entity, or None."""
        domain = entity_id.split(".", 1)[0]
        components = self.hass.data.get(DATA_INSTANCES, {})
        component = components.get(domain)
        entity = component.get_entity(entity_id) if component is not None else None
        if entity is None:
            _LOGGER.debug(
                "EntityBridge: %s appeared in state machine but has no live"
                " entity object; skipping",
                entity_id,
            )
            return None
        entry_id = _entry_id_for(entity)
        if entry_id is None:
            # An integration's own-domain entity (sun.sun, …) is added via a
            # bare EntityComponent with no config-entry linkage. When exactly
            # one loaded entry owns the entity's domain, it is that entry's.
            entries = self.hass.config_entries.async_entries(domain)
            if len(entries) == 1:
                entry_id = entries[0].entry_id
        if entry_id is None:
            _LOGGER.debug(
                "EntityBridge: %s has no owning config entry; not bridging",
                entity_id,
            )
            return None
        return _describe_entity(entity, entry_id)

    async def _register(self, entity_id: str, new_state: Any) -> None:
        if self._channel is None:
            return
        payload = self._describe(entity_id)
        if payload is None:
            # Sticky skip: without it every subsequent state write for this
            # entity re-attempts the full describe + register. An
            # entity-registry update for the entity clears the skip.
            self._skipped.add(entity_id)
            return
        if self.entry_sync is not None:
            await self.entry_sync.flush(payload["entry_id"])
        new_hash = _payload_hash(payload)
        initial_state = None
        initial_attributes = None
        if hasattr(new_state, "state"):
            initial_state = new_state.state
            initial_attributes = dict(new_state.attributes)
        try:
            await self._channel.call(
                MSG_REGISTER_ENTITY,
                _to_entity_description(payload, initial_state, initial_attributes),
            )
        except Exception:
            _LOGGER.exception("EntityBridge: register failed for %s", entity_id)
            return
        self._registered.add(entity_id)
        self._last_hash[entity_id] = new_hash
        # Approve the entity's domain so the service + event mirrors
        # let through registrations / events that originate from it.
        # Record the domain so the approval is released on unregister.
        self._approved_domain[entity_id] = payload["domain"]
        self.approved.add(payload["domain"])

    def _release_approval(self, entity_id: str) -> None:
        """Release the approval refcount ``entity_id`` contributed, if any."""
        domain = self._approved_domain.pop(entity_id, None)
        if domain is not None:
            self.approved.remove(domain)

    async def _resend(self, entity_id: str) -> None:
        """Re-send a registration as an upsert after a registry change."""
        if self._channel is None or self._channel.closed:
            return
        if entity_id not in self._registered:
            return
        payload = self._describe(entity_id)
        if payload is None:
            return
        if self.entry_sync is not None:
            await self.entry_sync.flush(payload["entry_id"])
        new_hash = _payload_hash(payload)
        if self._last_hash.get(entity_id) == new_hash:
            return
        initial_state = None
        initial_attributes = None
        state = self.hass.states.get(entity_id)
        if state is not None:
            initial_state = state.state
            initial_attributes = dict(state.attributes)
        try:
            await self._channel.call(
                MSG_REGISTER_ENTITY,
                _to_entity_description(payload, initial_state, initial_attributes),
            )
        except Exception:
            _LOGGER.exception("EntityBridge: resend failed for %s", entity_id)
            return
        self._last_hash[entity_id] = new_hash

    async def _push_state(self, entity_id: str, new_state: Any) -> None:
        if self._channel is None:
            return
        msg = pb.StateChanged(sandbox_entity_id=entity_id)
        if new_state.state is not None:
            msg.state = new_state.state
        # encode_json coerces attribute values that may hold
        # datetimes/enums/sets, so an odd attribute can't raise outside the
        # try below (a fire-and-forget task) and leave main's proxy stale.
        msg.attributes = encode_json(dict(new_state.attributes))
        # Forward only the context id — never parent_id / user_id. Main
        # resolves it to a Context attributed to the sandbox system user.
        context = getattr(new_state, "context", None)
        if context is not None and context.id:
            msg.context_id = context.id
        try:
            await self._channel.push(MSG_STATE_CHANGED, msg)
        except Exception:
            _LOGGER.exception("EntityBridge: state push failed for %s", entity_id)

    async def _push_unregister(self, entity_id: str) -> None:
        if self._channel is None:
            return
        try:
            await self._channel.call(
                MSG_UNREGISTER_ENTITY, pb.UnregisterEntity(sandbox_entity_id=entity_id)
            )
        except Exception:
            _LOGGER.exception("EntityBridge: unregister failed for %s", entity_id)


def _to_entity_description(
    payload: dict[str, Any],
    initial_state: str | None,
    initial_attributes: dict[str, Any] | None,
) -> pb.EntityDescription:
    """Build the typed ``EntityDescription`` message from a describe dict."""
    return make_entity_description(
        entry_id=payload["entry_id"],
        domain=payload["domain"],
        sandbox_entity_id=payload["sandbox_entity_id"],
        config_subentry_id=payload.get("config_subentry_id"),
        unique_id=payload.get("unique_id"),
        name=payload.get("name"),
        icon=payload.get("icon"),
        has_entity_name=bool(payload.get("has_entity_name", False)),
        entity_category=payload.get("entity_category"),
        device_class=payload.get("device_class"),
        supported_features=int(payload.get("supported_features") or 0),
        capabilities=payload.get("capabilities"),
        initial_state=initial_state,
        initial_attributes=initial_attributes,
        device_info=payload.get("device_info"),
    )


def _payload_hash(payload: dict[str, Any]) -> str:
    """Stable hash of a description payload's mirrored fields."""
    mirrored = {
        key: value
        for key, value in payload.items()
        if key not in ("initial_state", "initial_attributes")
    }
    return json.dumps(mirrored, sort_keys=True, default=str)


def _entry_id_for(entity: Entity) -> str | None:
    """Return the entity's owning config-entry id, or None."""
    registry_entry = entity.registry_entry
    if registry_entry is not None and registry_entry.config_entry_id is not None:
        return registry_entry.config_entry_id
    platform = entity.platform
    if platform is not None and platform.config_entry is not None:
        return platform.config_entry.entry_id
    return None


def _describe_entity(entity: Entity, entry_id: str) -> dict[str, Any]:
    """Build a wire payload describing ``entity`` for ``register_entity``."""
    platform = entity.platform
    domain = platform.domain if platform is not None else entity.entity_id.split(".")[0]
    capabilities = json_safe(entity.capability_attributes or {})
    entity_category = entity.entity_category
    payload: dict[str, Any] = {
        "entry_id": entry_id,
        "domain": domain,
        "sandbox_entity_id": entity.entity_id,
        "config_subentry_id": entity.registry_entry.config_subentry_id
        if entity.registry_entry
        else None,
        "unique_id": entity.unique_id,
        "name": _stringify(entity.name),
        "icon": _stringify(entity.icon),
        "has_entity_name": bool(entity.has_entity_name),
        "entity_category": (
            entity_category.value if entity_category is not None else None
        ),
        "device_class": entity.device_class,
        "supported_features": int(entity.supported_features or 0),
        "capabilities": capabilities,
    }
    device_info = _serialise_device_info(entity.device_info)
    if device_info is not None:
        payload["device_info"] = device_info
    return payload


def _serialise_device_info(device_info: Any) -> dict[str, Any] | None:
    """Return a JSON-safe rendering of an entity's ``device_info``."""
    if isinstance(device_info, DeviceInfo):
        device_info = device_info.as_dict()
    if not device_info:
        return None
    if not isinstance(device_info, dict):
        return None
    out: dict[str, Any] = {}
    for key, value in device_info.items():
        if value is None:
            out[key] = None
            continue
        if key in ("identifiers", "connections"):
            # set[tuple[str, str]] → list[list[str, str]]
            out[key] = [list(item) for item in value]
        elif key == "via_device":
            # tuple[str, str] → list[str]
            out[key] = list(value)
        elif key == "entry_type":
            out[key] = getattr(value, "value", str(value))
        elif key == "configuration_url":
            out[key] = str(value) if value is not None else None
        else:
            out[key] = json_safe(value)
    return out


def _stringify(value: Any) -> str | None:
    """Coerce a name/icon-style value into a plain string."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return str(value)


__all__ = ["EntityBridge"]
