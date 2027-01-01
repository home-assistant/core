"""Sandbox-side entry runner — loads integrations + drives ``async_setup_entry``."""

from collections.abc import Generator
from contextlib import contextmanager
import json
import logging
from types import MappingProxyType, ModuleType
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.discovery_flow import DiscoveryKey
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.helpers.json import ExtendedJSONEncoder
from homeassistant.loader import IntegrationNotFound, async_get_integration
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import get_unit_system

from ._proto import sandbox_pb2 as pb
from .approved_domains import ApprovedDomains
from .channel import Channel
from .entry_sync import EntrySync
from .messages import (
    MSG_CALL_SERVICE,
    MSG_DEVICE_REMOVE,
    MSG_DIAGNOSTICS,
    MSG_ENTITY_QUERY,
    MSG_ENTITY_REMOVE,
    MSG_ENTRY_REMOVE,
    MSG_ENTRY_SETUP,
    MSG_ENTRY_UNLOAD,
    MSG_REGISTRY_UPDATE,
    decode_json,
    decode_json_dict,
    device_info_from_proto,
    encode_json,
    issue_from_proto,
)
from .registry_sync import async_apply_registry_state
from .sources import FetchPrimitive, SandboxSourceError, async_ensure_integration_source

_LOGGER = logging.getLogger(__name__)


class EntryRunner:
    """Load integrations on demand and run config entries inside the sandbox."""

    def __init__(
        self,
        hass: HomeAssistant,
        approved: ApprovedDomains | None = None,
        *,
        fetch: FetchPrimitive | None = None,
        entry_sync: EntrySync | None = None,
    ) -> None:
        """Initialise with the sandbox-private HA instance."""
        self.hass = hass
        self.approved = approved if approved is not None else ApprovedDomains()
        self._fetch = fetch
        self.entry_sync = entry_sync

    def register(self, channel: Channel) -> None:
        """Wire the ``sandbox/entry_*`` + ``call_service`` handlers."""
        channel.register(MSG_ENTRY_SETUP, self._handle_entry_setup)
        channel.register(MSG_ENTRY_UNLOAD, self._handle_entry_unload)
        channel.register(MSG_ENTRY_REMOVE, self._handle_entry_remove)
        channel.register(MSG_DEVICE_REMOVE, self._handle_device_remove)
        channel.register(MSG_DIAGNOSTICS, self._handle_diagnostics)
        channel.register(MSG_ENTITY_REMOVE, self._handle_entity_remove)
        channel.register(MSG_REGISTRY_UPDATE, self._handle_registry_update)
        channel.register(MSG_CALL_SERVICE, self._handle_call_service)
        channel.register(MSG_ENTITY_QUERY, self._handle_entity_query)

    async def _handle_entry_setup(self, msg: pb.EntrySetup) -> pb.EntrySetupResult:
        """Build a :class:`ConfigEntry`, register it, and call async_setup."""
        try:
            entry = _entry_from_proto(msg)
        except (KeyError, TypeError) as err:
            return pb.EntrySetupResult(ok=False, reason=f"bad payload: {err}")

        try:
            await self._async_prepare(msg)
        except SandboxSourceError as err:
            _LOGGER.error(
                "sandbox entry_setup: source fetch failed for %s (%s): %s",
                entry.title,
                entry.domain,
                err,
            )
            return pb.EntrySetupResult(ok=False, reason=f"source fetch failed: {err}")

        config_entries = self.hass.config_entries
        if (
            existing := config_entries.async_get_entry(entry.entry_id)
        ) is not None and existing.state is not ConfigEntryState.NOT_LOADED:
            return pb.EntrySetupResult(ok=False, reason="entry already loaded")

        # Install the main-owned copy without persisting worker config entries.
        config_entries._entries[entry.entry_id] = entry  # noqa: SLF001
        # Core reloads entries that can unload when an entity is enabled. This entry
        # did not set up yet, so its supports_unload is not known and nothing reloads.
        async_apply_registry_state(self.hass, entry, msg.registry, setup=True)
        if self.entry_sync is not None:
            self.entry_sync.track(entry)
        try:
            ok = await config_entries.async_setup(entry.entry_id)
            if self.entry_sync is not None:
                await self.entry_sync.flush(entry.entry_id)
        except Exception as err:
            _LOGGER.exception(
                "sandbox entry_setup raised for %s (%s)", entry.title, entry.domain
            )
            if entry.state is ConfigEntryState.LOADED:
                # A failed writeback must not orphan a live integration.
                self.approved.add(entry.domain)
                return pb.EntrySetupResult(
                    ok=False,
                    reason="Configuration writeback failed; unload and reload required",
                )
            result = await self._setup_result(
                entry, reason=str(err) or err.__class__.__name__
            )
            self._discard_failed_entry(entry)
            return result
        if not ok:
            result = await self._setup_result(
                entry, reason=entry.reason or f"async_setup returned {ok!r}"
            )
            self._discard_failed_entry(entry)
            return result
        self.approved.add(entry.domain)
        return await self._setup_result(entry)

    async def _async_prepare(self, msg: pb.EntrySetup) -> None:
        """Get the worker ready to run an integration's code."""
        # Mirror main's core config before setup so the integration computes
        # sun times / distances / unit conversions against main's location
        # and units, not the bare-hass defaults. Idempotent, cheap.
        if msg.HasField("core_config"):
            await apply_core_config(self.hass, msg.core_config)

        # Fetch the integration code before setup so a stateless sandbox can
        # load custom Marketplace integrations whose code isn't bundled. Built-in
        # sources are a no-op.
        await async_ensure_integration_source(
            self.hass.config.config_dir, msg.integration_source, fetch=self._fetch
        )
        issues = ir.async_get(self.hass).issues
        for issue in msg.issues:
            issues.setdefault(
                (issue.domain, issue.issue_id),
                ir.IssueEntry(
                    active=True,
                    created=dt_util.utcnow(),
                    dismissed_version=None,
                    domain=issue.domain,
                    issue_id=issue.issue_id,
                    **issue_from_proto(issue),
                ),
            )

    async def _setup_result(
        self, entry: ConfigEntry, *, reason: str | None = None
    ) -> pb.EntrySetupResult:
        """Describe a finished setup attempt, which failed if there is a reason."""
        result = _setup_result(entry, reason=reason)
        platform = await self._async_diagnostics_platform(entry.domain)
        result.capabilities.entry_diagnostics = hasattr(
            platform, "async_get_config_entry_diagnostics"
        )
        result.capabilities.device_diagnostics = hasattr(
            platform, "async_get_device_diagnostics"
        )
        result.capabilities.issue_keys_to_redact.extend(
            getattr(platform, "ISSUE_KEYS_TO_REDACT", ())
        )
        return result

    async def _async_diagnostics_platform(self, domain: str) -> ModuleType | None:
        try:
            integration = await async_get_integration(self.hass, domain)
            if not integration.platforms_exists(("diagnostics",)):
                return None
            return await integration.async_get_platform("diagnostics")
        except (IntegrationNotFound, ImportError) as err:
            _LOGGER.warning("Could not load diagnostics of %s: %s", domain, err)
            return None

    async def _handle_diagnostics(self, msg: pb.Diagnostics) -> pb.DiagnosticsResult:
        """Collect the diagnostics of an entry or one of its devices."""
        entry = self.hass.config_entries.async_get_known_entry(msg.entry_id)
        platform: Any = await self._async_diagnostics_platform(entry.domain)
        if msg.HasField("device"):
            with self._registry_device(entry, msg.device) as device:
                data = await platform.async_get_device_diagnostics(
                    self.hass, entry, device
                )
        else:
            data = await platform.async_get_config_entry_diagnostics(self.hass, entry)
        # Encode like the diagnostics download does, which accepts any object.
        return pb.DiagnosticsResult(
            data=json.dumps(data, cls=ExtendedJSONEncoder).encode()
        )

    def _discard_failed_entry(self, entry: ConfigEntry) -> None:
        """Free the entry ID for main, which owns the retries."""
        entry.async_cancel_retry_setup()
        if self.entry_sync is not None:
            self.entry_sync.forget(entry.entry_id)
        self.hass.config_entries._entries.pop(entry.entry_id, None)  # noqa: SLF001

    async def _handle_entry_unload(self, msg: pb.EntryUnload) -> pb.EntryUnloadResult:
        """Unload an entry by id and drop it from the sandbox's store."""
        entry_id = msg.entry_id
        config_entries = self.hass.config_entries
        entry = config_entries.async_get_entry(entry_id)
        if entry is None:
            return pb.EntryUnloadResult(ok=True)
        try:
            unloaded = await config_entries.async_unload(entry_id)
        except Exception:
            _LOGGER.exception("sandbox entry_unload raised for %s", entry_id)
            return pb.EntryUnloadResult(ok=False)
        if not unloaded:
            return pb.EntryUnloadResult(ok=False)
        if self.entry_sync is not None:
            try:
                await self.entry_sync.flush(entry_id)
            except HomeAssistantError:
                _LOGGER.error(
                    "Discarding unacknowledged configuration while unloading %s",
                    entry_id,
                )
            self.entry_sync.forget(entry_id)
        config_entries._entries.pop(entry_id, None)  # noqa: SLF001
        # Drop one approval refcount; another loaded entry of the same
        # domain keeps it approved.
        self.approved.remove(entry.domain)
        return pb.EntryUnloadResult(ok=bool(unloaded))

    async def _handle_entry_remove(self, msg: pb.EntryRemove) -> pb.EntryRemoveResult:
        """Run the integration's cleanup for an entry that main deleted."""
        await self._async_prepare(msg.entry)
        config_entries = self.hass.config_entries
        entries = config_entries._entries  # noqa: SLF001
        # An open flow can have left a copy.
        entries.pop(msg.entry.entry_id, None)
        siblings = [
            _entry_from_proto(sibling)
            for sibling in msg.siblings
            if sibling.entry_id not in entries
        ]
        for sibling in siblings:
            entries[sibling.entry_id] = sibling
        entry = _entry_from_proto(msg.entry)
        try:
            async with entry.setup_lock:
                await entry.async_remove(self.hass)
        finally:
            for sibling in siblings:
                # A setup that started meanwhile replaced our copy.
                if entries.get(sibling.entry_id) is sibling:
                    del entries[sibling.entry_id]
        config_entries._async_clean_up(entry)  # noqa: SLF001
        return pb.EntryRemoveResult()

    async def _handle_device_remove(
        self, msg: pb.DeviceRemove
    ) -> pb.DeviceRemoveResult:
        """Ask the integration whether main may remove a device."""
        entry = self.hass.config_entries.async_get_known_entry(msg.entry_id)
        integration = await async_get_integration(self.hass, entry.domain)
        component = await integration.async_get_component()
        with self._registry_device(entry, msg.device) as device:
            ok = await component.async_remove_config_entry_device(
                self.hass, entry, device
            )
            registry = dr.async_get(self.hass)
            if ok and registry.async_get(device.id):
                registry.async_remove_device(device.id)
        return pb.DeviceRemoveResult(ok=ok)

    @contextmanager
    def _registry_device(
        self, entry: ConfigEntry, info: pb.DeviceInfo
    ) -> Generator[dr.DeviceEntry]:
        """Provide the worker's own registry entry for a device on main."""
        registry = dr.async_get(self.hass)
        device_info = device_info_from_proto(info) or {}
        devices = registry.async_get_devices(
            identifiers=device_info.get("identifiers"),
            connections=device_info.get("connections"),
            config_entry_id=entry.entry_id,
        )
        if devices:
            yield devices[0]
            return
        # Main remembers devices that the integration did not provide since this
        # worker started. Those are the ones that users want to remove.
        device = registry.async_get_or_create(
            config_entry_id=entry.entry_id, **device_info
        )
        try:
            yield device
        finally:
            if registry.async_get(device.id):
                registry.async_remove_device(device.id)

    async def _handle_entity_remove(
        self, msg: pb.EntityRemove
    ) -> pb.EntityRemoveResult:
        """Remove an entity that the user deleted on main."""
        registry = er.async_get(self.hass)
        if registry.async_get(msg.sandbox_entity_id) is not None:
            registry.async_remove(msg.sandbox_entity_id)
        return pb.EntityRemoveResult()

    async def _handle_registry_update(
        self, msg: pb.RegistryUpdate
    ) -> pb.RegistryUpdateResult:
        """Stop entities that the user disabled on main."""
        entry = self.hass.config_entries.async_get_entry(msg.entry_id)
        if entry is not None:
            async_apply_registry_state(self.hass, entry, msg.registry, setup=False)
        return pb.RegistryUpdateResult()

    async def _handle_call_service(self, msg: pb.CallService) -> pb.CallServiceResult:
        """Dispatch a main→sandbox service call through HA's normal path."""
        target = decode_json_dict(msg.target)
        service_data = decode_json_dict(msg.service_data)
        if msg.return_response:
            result = await self.hass.services.async_call(
                msg.domain,
                msg.service,
                service_data,
                blocking=True,
                target=target,
                return_response=True,
            )
            if self.entry_sync is not None:
                await self.entry_sync.flush()
            response = pb.CallServiceResult()
            # encode_json's as_dict-aware encoder carries rich response values
            # (e.g. {entity_id: BrowseMedia}) in the same wire shape the
            # websocket API would serialise.
            response.response.data = encode_json(result or {})
            return response
        await self.hass.services.async_call(
            msg.domain,
            msg.service,
            service_data,
            blocking=True,
            target=target,
        )
        if self.entry_sync is not None:
            await self.entry_sync.flush()
        return pb.CallServiceResult()

    async def _handle_entity_query(self, msg: pb.EntityQuery) -> pb.EntityQueryResult:
        """Invoke a server-side entity method and return its serialised result."""
        entity = _resolve_entity(self.hass, msg.sandbox_entity_id)
        method = getattr(entity, msg.method, None)
        if not callable(method):
            raise HomeAssistantError(
                f"entity_query: {msg.sandbox_entity_id!r} has no method {msg.method!r}"
            )
        value = await method(**decode_json_dict(msg.args))
        result = pb.EntityQueryResult()
        result.result = encode_json({"value": value})
        return result


async def apply_core_config(hass: HomeAssistant, cfg: pb.CoreConfig) -> None:
    """Apply main's core-config snapshot to the sandbox's private hass."""
    config = hass.config
    if cfg.HasField("latitude"):
        config.latitude = cfg.latitude
    if cfg.HasField("longitude"):
        config.longitude = cfg.longitude
    if cfg.HasField("elevation"):
        config.elevation = int(cfg.elevation)
    if cfg.HasField("location_name"):
        config.location_name = cfg.location_name
    if cfg.HasField("country"):
        config.country = cfg.country
    if cfg.HasField("currency"):
        config.currency = cfg.currency
    if cfg.HasField("language"):
        config.language = cfg.language
    if cfg.HasField("unit_system"):
        config.units = get_unit_system(cfg.unit_system)
    if cfg.HasField("time_zone"):
        await config.async_set_time_zone(cfg.time_zone)


def _resolve_entity(hass: HomeAssistant, entity_id: str) -> Entity:
    """Return the live entity object for ``entity_id`` or raise."""
    domain = entity_id.split(".", 1)[0]
    component = hass.data.get(DATA_INSTANCES, {}).get(domain)
    entity = component.get_entity(entity_id) if component is not None else None
    if entity is None:
        raise HomeAssistantError(f"entity_query: unknown entity_id {entity_id!r}")
    return entity


def _setup_result(
    entry: ConfigEntry, *, reason: str | None = None
) -> pb.EntrySetupResult:
    """Describe a finished setup attempt, which failed if there is a reason."""
    result = pb.EntrySetupResult(
        ok=reason is None,
        capabilities=pb.EntryCapabilities(
            supports_options=entry.supports_options,
            supports_reconfigure=entry.supports_reconfigure,
            supports_unload=bool(entry.supports_unload),
            supports_remove_device=bool(entry.supports_remove_device),
            subentry_types=encode_json(entry.supported_subentry_types),
        ),
    )
    if reason is None:
        return result
    result.reason = reason
    if entry.state is ConfigEntryState.SETUP_RETRY:
        result.retry = True
        if entry._setup_retry_after is not None:  # noqa: SLF001
            result.retry_after = entry._setup_retry_after  # noqa: SLF001
    if entry.error_reason_translation_key is not None:
        result.translation_key = entry.error_reason_translation_key
        result.translation_domain = entry.error_reason_translation_domain or ""
        if entry.error_reason_translation_placeholders:
            result.translation_placeholders = encode_json(
                entry.error_reason_translation_placeholders
            )
    return result


def _entry_from_proto(msg: pb.EntrySetup) -> ConfigEntry:
    """Rebuild a :class:`ConfigEntry` from the typed ``EntrySetup`` message."""
    return ConfigEntry(
        version=msg.version,
        minor_version=msg.minor_version,
        domain=msg.domain,
        title=msg.title,
        data=MappingProxyType(decode_json_dict(msg.data)),
        options=MappingProxyType(decode_json_dict(msg.options)),
        source=msg.source,
        unique_id=msg.unique_id if msg.HasField("unique_id") else None,
        entry_id=msg.entry_id,
        discovery_keys=MappingProxyType(
            {
                key: tuple(DiscoveryKey.from_json_dict(item) for item in items)
                for key, items in decode_json_dict(msg.discovery_keys).items()
            }
        ),
        subentries_data=decode_json(msg.subentries) or (),
        pref_disable_new_entities=msg.pref_disable_new_entities,
        pref_disable_polling=msg.pref_disable_polling,
        state=ConfigEntryState.NOT_LOADED,
    )


__all__ = ["EntryRunner"]
