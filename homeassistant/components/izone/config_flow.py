"""Config flow for izone."""

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
import logging
from typing import TYPE_CHECKING, Any, Self, override

import pizone
from pizone.discovery import SCAN_TIMEOUT
import probatio

from homeassistant import config_entries
from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    FlowType,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.dispatcher import (
    SignalType,
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.helpers.typing import DiscoveryInfoType
from homeassistant.util.network import is_host_valid, is_ipv6_address

from . import (
    _async_legacy_entry_uids,
    async_bind_legacy_entry,
    discovery as izone_discovery,
)
from .const import (
    DOMAIN,
    SIGNAL_AUTOMATIC_HOST_UPDATE,
    SIGNAL_ENDPOINT_DISCOVERED,
    SIGNAL_EXPLICIT_HOST_SAVE,
    SIGNAL_LEGACY_ENTRY_BOUND,
    VERIFY_FAILURE_KEYS,
)
from .coordinator import IZoneConfigEntry

_LOGGER = logging.getLogger(__name__)

SELECTED_CONTROLLER_UID = "selected_controller_uid"

_SIGNAL_LEGACY_CONFLICT = SignalType[str, str]("izone_legacy_discovery_conflict")

# Wait after IASD for ASPort replies (matches pizone discover_all wait).
USER_SCAN_WAIT_SECONDS = SCAN_TIMEOUT

STEP_MANUAL_HOST_SCHEMA = probatio.Schema({probatio.Required(CONF_HOST): str})


@dataclass(frozen=True, slots=True)
class _ShelfCandidate:
    """An in-progress discovery/HomeKit flow on the Discovered shelf."""

    uid: str
    host: str
    flow_id: str


class _FoundController(StrEnum):
    """What the controller found at a typed host is to Home Assistant."""

    CONFIGURED = "configured"
    IGNORED = "ignored"
    NEW = "new"


def _flow_uid_for_matching(flow: ConfigFlow) -> str | None:
    """Return a stable controller UID for deduplicating in-progress flows."""
    ctx_uid = flow.context.get("unique_id")
    if isinstance(ctx_uid, str):
        return ctx_uid
    return None


class IZoneConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config flow: user, YAML import, HomeKit, and integration discovery."""

    VERSION = 2
    MINOR_VERSION = 2

    _discovered_controller_host: str | None = None
    _discovered_controller_uid: str | None = None
    _user_discovery_task: asyncio.Task[None] | None = None
    _user_discovery_failed: bool = False
    _user_discovery_uids: set[str] | None = None
    _update_host_entry: IZoneConfigEntry | None = None
    _update_host: str | None = None

    @override
    def is_matching(self, other_flow: Self) -> bool:
        """Match in-progress flows for the same controller UID."""
        self_uid = _flow_uid_for_matching(self)
        other_uid = _flow_uid_for_matching(other_flow)
        if self_uid is None or other_uid is None:
            return False
        return self_uid == other_uid

    # -- User-visible and internal steps (roughly: import → user → discovery UI → HK → fan-out → confirm)

    async def async_step_import(
        self, _import_data: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """YAML import: start discovery and let runtime discovery offer flows.

        The import step runs exactly once (Home Assistant calls it only when the YAML
        key is present at startup). We start the discovery service so every controller
        surfaced by the service's normal listener appears in discovered devices and
        still requires normal confirmation.

        No explicit rescan is issued: the service will broadcast its own discovery
        request as part of start-up, and the import step itself will not be repeated.
        """
        if self._async_in_progress(include_uninitialized=True):
            return self.async_abort(
                reason="already_in_progress", translation_domain=HOMEASSISTANT_DOMAIN
            )

        try:
            await izone_discovery.async_ensure_discovery(self.hass)
        except OSError:
            _LOGGER.debug("Unable to start iZone discovery from import", exc_info=True)
            return self.async_abort(reason="discovery_failed")

        # Discovery is now running; each controller will surface as an individual
        # integration_discovery flow.  Use a dedicated abort reason so the UI does
        # not misleadingly show "No devices found" when setup is actually in progress.
        return self.async_abort(reason="discovery_started")

    @override
    async def async_step_user(
        self, _user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """User-started flow: search the LAN or enter a controller host."""
        return self.async_show_menu(
            step_id="user",
            menu_options=["discover", "manual_host"],
        )

    async def _async_run_user_discovery(self) -> None:
        """Scan and wait for the progress step (no unique_id work here)."""
        self._user_discovery_failed = False
        observed_uids: set[str] = set()
        self._user_discovery_uids = observed_uids

        @callback
        def note_conflict(uid: str, _title: str) -> None:
            observed_uids.add(uid)

        @callback
        def note_endpoint(endpoint: pizone.ControllerEndpoint) -> None:
            if self.hass.config.recovery_mode:
                return
            observed_uids.add(endpoint.uid)

        unsubscribe = async_dispatcher_connect(
            self.hass, _SIGNAL_LEGACY_CONFLICT, note_conflict
        )
        unsubscribe_endpoints = async_dispatcher_connect(
            self.hass, SIGNAL_ENDPOINT_DISCOVERED, note_endpoint
        )
        try:
            try:
                await izone_discovery.async_scan(self.hass)
            except OSError:
                _LOGGER.debug("Unable to start iZone discovery service", exc_info=True)
                self._user_discovery_failed = True
                return
            # Observe only discovery conflicts during this scan's reply window.
            await asyncio.sleep(USER_SCAN_WAIT_SECONDS)
        finally:
            unsubscribe_endpoints()
            unsubscribe()

    async def async_step_discover(
        self, _user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Broadcast discovery with a progress UI, then continue to discovery_done."""
        self._async_abort_if_recovery_mode()
        if not self._user_discovery_task:
            self._user_discovery_task = self.hass.async_create_task(
                self._async_run_user_discovery()
            )
            # Always leave progress first; the task may already be done (eager).
            return self.async_show_progress(
                step_id="discover",
                progress_action="discover",
                progress_task=self._user_discovery_task,
            )

        if not self._user_discovery_task.done():
            return self.async_show_progress(
                step_id="discover",
                progress_action="discover",
                progress_task=self._user_discovery_task,
            )

        self._user_discovery_task = None
        return self.async_show_progress_done(next_step_id="discovery_done")

    async def async_step_discovery_done(
        self, _user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """After Search scan: nudge to Enter host, hand off, or choose."""
        if self._user_discovery_failed:
            return self.async_abort(reason="discovery_failed")

        candidates = self._async_search_candidates()
        if not candidates:
            if conflicts := self._async_current_discovery_conflicts():
                if len(conflicts) > 1:
                    return self.async_abort(
                        reason="legacy_discovery_conflicts",
                        description_placeholders={
                            "controllers": "\n".join(
                                f"- {uid} ({conflicts[uid]})"
                                for uid in sorted(conflicts)
                            )
                        },
                    )
                return self.async_abort(
                    reason="legacy_entry_conflict",
                    description_placeholders={
                        "entry_title": ", ".join(
                            conflicts[uid] for uid in sorted(conflicts)
                        ),
                        "controller_uid": ", ".join(sorted(conflicts)),
                    },
                )
            _LOGGER.debug("No controllers found on the Discovered shelf")
            return self._async_show_manual_host_form(
                errors={"base": "no_devices_found"}
            )
        if len(candidates) == 1:
            return self.async_abort(
                reason="continue_setup",
                next_flow=(FlowType.CONFIG_FLOW, candidates[0].flow_id),
            )

        selection_schema = probatio.Schema(
            {
                probatio.Required(
                    SELECTED_CONTROLLER_UID,
                    default=candidates[0].uid,
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(
                                value=candidate.uid,
                                label=f"{candidate.uid} ({candidate.host})",
                            )
                            for candidate in candidates
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        controllers_lines = "\n".join(
            f"- {candidate.uid} ({candidate.host})" for candidate in candidates
        )
        # pylint: disable-next=home-assistant-step_id-match-method
        return self.async_show_form(
            step_id="select_controller",
            data_schema=selection_schema,
            description_placeholders={"controllers": controllers_lines},
        )

    async def async_step_select_controller(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Hand off to the shelf confirm for the selected controller UID."""
        if user_input is None:
            return await self.async_step_discovery_done()
        selected_uid = user_input[SELECTED_CONTROLLER_UID]
        if (legacy := self._async_unresolved_legacy_entry(selected_uid)) is not None:
            return self.async_abort(
                reason="legacy_entry_conflict",
                description_placeholders={
                    "entry_title": legacy.title,
                    "controller_uid": selected_uid,
                },
            )
        by_uid = {
            candidate.uid: candidate for candidate in self._async_search_candidates()
        }
        if (selected := by_uid.get(selected_uid)) is not None:
            return self.async_abort(
                reason="continue_setup",
                next_flow=(FlowType.CONFIG_FLOW, selected.flow_id),
            )
        if selected_uid in self._async_current_ids(include_ignore=True):
            return self.async_abort(reason="already_configured")
        return self.async_abort(reason="no_devices_found")

    async def async_step_manual_host(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enter a controller IP or hostname, then hand off or confirm."""
        self._async_abort_if_recovery_mode()
        if user_input is None:
            return self._async_show_manual_host_form()

        host = user_input[CONF_HOST].strip()
        # Placeholder host is good enough to skip a probe; after probe, match UID.
        if (
            (candidate := self._async_shelf_candidate_for_host(host)) is not None
            and not self.hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN, candidate.uid
            )
            and not any(
                entry.unique_id == DOMAIN
                and candidate.uid in _async_legacy_entry_uids(self.hass, entry)
                for entry in self.hass.config_entries.async_entries(
                    DOMAIN, include_ignore=False
                )
            )
        ):
            return self._async_handoff_to_shelf(candidate)

        endpoint, errors = await self._async_probe_host(host)
        if endpoint is None:
            return self._async_show_manual_host_form(
                errors=errors, suggested_values={CONF_HOST: host}
            )

        found = await self._async_route_found(endpoint, host)
        if found is _FoundController.CONFIGURED:
            entry = self.hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN, endpoint.uid
            )
            assert entry is not None
            if (old_host := entry.data.get(CONF_HOST)) == host:
                return self.async_abort(reason="already_configured")
            if old_host is None:
                # Entries upgraded from before 2026.11 may not have a host yet.
                return await self._async_update_entry_host(entry, host)
            self._update_host_entry = entry
            self._update_host = host
            return await self.async_step_confirm_update_host()
        if found is _FoundController.IGNORED:
            self._discovered_controller_uid = endpoint.uid
            self._discovered_controller_host = host
            return await self.async_step_confirm()
        if (candidate := self._async_shelf_candidate_for_uid(endpoint.uid)) is not None:
            return self._async_handoff_to_shelf(candidate)
        return self._async_show_manual_host_form(
            errors={"base": "no_devices_found"},
            suggested_values={CONF_HOST: host},
        )

    async def async_step_confirm_update_host(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer to save a typed host for a controller that is already set up."""
        self._async_abort_if_recovery_mode()
        entry = self._update_host_entry
        host = self._update_host
        assert entry is not None
        assert host is not None
        if user_input is None:
            return self.async_show_form(
                step_id="confirm_update_host",
                description_placeholders={
                    "controller_uid": str(entry.unique_id),
                    "title": entry.title,
                    "old_host": entry.data[CONF_HOST],
                    "new_host": host,
                },
            )
        return await self._async_update_entry_host(entry, host)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the host of a configured controller."""
        self._async_abort_if_recovery_mode()
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        placeholders = {"controller_uid": str(entry.unique_id)}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            # Discovery can bind legacy entries and clear their hosts during the probe.
            saved_data = {
                saved.entry_id: saved.data
                for saved in self.hass.config_entries.async_entries(DOMAIN)
            }
            saved_hosts = {
                entry_id: data.get(CONF_HOST) for entry_id, data in saved_data.items()
            }
            automatic_data: dict[str, Mapping[str, object]] = dict(saved_data)
            explicit_saves: set[str] = set()

            @callback
            def note_automatic_update(
                entry_id: str,
                before_data: Mapping[str, object],
                after_data: Mapping[str, object],
            ) -> None:
                if automatic_data.get(entry_id) is before_data:
                    automatic_data[entry_id] = after_data
                else:
                    automatic_data.pop(entry_id, None)

            @callback
            def note_explicit_save(entry_id: str) -> None:
                explicit_saves.add(entry_id)
                automatic_data.pop(entry_id, None)

            unsubscribe = async_dispatcher_connect(
                self.hass, SIGNAL_AUTOMATIC_HOST_UPDATE, note_automatic_update
            )
            unsubscribe_binding = async_dispatcher_connect(
                self.hass, SIGNAL_LEGACY_ENTRY_BOUND, note_automatic_update
            )
            unsubscribe_explicit = async_dispatcher_connect(
                self.hass, SIGNAL_EXPLICIT_HOST_SAVE, note_explicit_save
            )
            try:
                endpoint, errors = await self._async_probe_host(host)
            finally:
                unsubscribe_explicit()
                unsubscribe_binding()
                unsubscribe()
            if endpoint is not None and endpoint.uid == entry.unique_id:
                if entry.entry_id in explicit_saves:
                    return self.async_abort(reason="already_configured")
                return await self._async_update_entry_host(
                    entry, host, reason="reconfigure_successful"
                )
            if endpoint is not None:
                uid = endpoint.uid
                protected_legacy = next(
                    (
                        saved
                        for saved in self.hass.config_entries.async_entries(
                            DOMAIN, include_ignore=False
                        )
                        if saved.entry_id in explicit_saves
                        and saved.unique_id == DOMAIN
                        and uid in _async_legacy_entry_uids(self.hass, saved)
                        and self._async_unresolved_legacy_entry(uid) is None
                    ),
                    None,
                )
                if (
                    protected_legacy is not None
                    and protected_legacy.entry_id == entry.entry_id
                ):
                    return self.async_abort(reason="already_configured")
                found = (
                    _FoundController.CONFIGURED
                    if protected_legacy is not None
                    else await self._async_route_found(endpoint, host)
                )
                if found is _FoundController.CONFIGURED:
                    other = (
                        protected_legacy
                        or self.hass.config_entries.async_entry_for_domain_unique_id(
                            DOMAIN, uid
                        )
                    )
                    assert other is not None
                    if other.entry_id == entry.entry_id:
                        if other.data.get(CONF_HOST) is not None:
                            return self.async_abort(reason="already_configured")
                        return await self._async_update_entry_host(
                            other, host, reason="reconfigure_successful"
                        )
                    captured_host = saved_hosts.get(other.entry_id)
                    old_host = other.data.get(CONF_HOST)
                    if old_host is None:
                        old_host = captured_host
                    automatic_refresh = automatic_data.get(
                        other.entry_id
                    ) is other.data and other.data is not saved_data.get(other.entry_id)
                    if (
                        other.entry_id not in explicit_saves
                        and (
                            old_host == captured_host
                            or (automatic_refresh and host != captured_host)
                        )
                        and old_host != host
                    ):
                        return await self._async_update_entry_host(other, host)
                errors = {"base": f"wrong_controller_{found}"}
                placeholders |= {"host": host, "found_uid": endpoint.uid}
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_MANUAL_HOST_SCHEMA, user_input or entry.data
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    @override
    async def async_step_homekit(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Map HomeKit ``md`` to an iZone UID, discover LAN controllers, then confirm."""
        model = discovery_info.properties.get("md", "")
        if not model.startswith("iZone "):
            return self.async_abort(reason="no_devices_found")

        device_uid = model.split(" ", 1)[1]
        self._async_abort_if_recovery_mode()

        # async_set_unique_id + _abort_if_unique_id_configured handles both existing
        # entries (including SOURCE_IGNORE) and stale in-progress flows for this UID.
        # A direct async_entry_for_domain_unique_id pre-check would miss the
        # flow-deduplication side effect of async_set_unique_id(raise_on_progress=True).
        await self.async_set_unique_id(device_uid)
        self._async_bind_legacy_entry(device_uid)
        self._abort_if_unique_id_configured()

        # A HomeKit advertisement implies a specific UID is on the LAN.  Wait for it.
        try:
            endpoints = await izone_discovery.async_discover_all_endpoints(self.hass)
            endpoint = endpoints.get(device_uid)
            if endpoint is None:
                endpoint = await izone_discovery.async_discover_endpoint(
                    self.hass, device_uid
                )
                if endpoint is not None:
                    endpoints = {**endpoints, endpoint.uid: endpoint}
        except pizone.EndpointVerifyError as err:
            _LOGGER.debug("iZone controller did not verify: %s", err)
            return self.async_abort(reason=VERIFY_FAILURE_KEYS[err.failure])
        except OSError:
            _LOGGER.debug("Unable to start iZone discovery service", exc_info=True)
            return self.async_abort(reason="discovery_failed")

        if endpoint is None:
            return self.async_abort(reason="no_devices_found")

        self._discovered_controller_host = endpoint.host

        # Re-check after awaiting discovery to catch mid-flight configuration.
        self._async_bind_legacy_entry(device_uid)
        self._abort_if_unique_id_configured()

        self._async_fan_out_discovered_endpoints(
            endpoints.values(),
            selected_uid=device_uid,
        )

        return await self.async_step_confirm()

    @override
    async def async_step_integration_discovery(
        self, discovery_info: DiscoveryInfoType
    ) -> ConfigFlowResult:
        """Handle fan-out, YAML import secondaries, and runtime discovery."""
        uid = self.context["unique_id"]
        if TYPE_CHECKING:
            assert uid is not None
        self._async_bind_legacy_entry(uid)
        host = discovery_info[CONF_HOST]
        await self.async_set_unique_id(uid)
        self._abort_if_unique_id_configured()
        # Persist through confirm into entry data as CONF_HOST.
        self._discovered_controller_host = host
        return await self.async_step_confirm()

    @override
    async def async_step_ignore(self, user_input: dict[str, Any]) -> ConfigFlowResult:
        """Ignore a stale discovery card only if it still has no configured owner."""
        self._async_abort_if_recovery_mode()
        uid = user_input["unique_id"]
        for flow in self._async_in_progress(include_uninitialized=True):
            if (
                flow["flow_id"] != self.flow_id
                and flow["context"].get("unique_id") == uid
                and flow["context"].get("source")
                in (
                    config_entries.SOURCE_HOMEKIT,
                    config_entries.SOURCE_INTEGRATION_DISCOVERY,
                )
            ):
                self.hass.config_entries.flow.async_abort(flow["flow_id"])
        await self.async_set_unique_id(uid, raise_on_progress=False)
        self._async_bind_legacy_entry(uid)
        existing = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, uid
        )
        if existing is not None and existing.source != config_entries.SOURCE_IGNORE:
            return self.async_abort(reason="already_configured")
        return self.async_create_entry(title=user_input["title"], data={})

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adding a controller found via HomeKit, discovery, or Ignore replace."""
        controller_uid = self.unique_id or self._discovered_controller_uid
        host = self._discovered_controller_host
        assert isinstance(controller_uid, str)
        assert controller_uid
        assert host is not None

        if user_input is None:
            self.context["title_placeholders"] = {
                "name": self._entry_title(controller_uid),
                "host": str(host),
            }
            return self.async_show_form(
                step_id="confirm",
                description_placeholders={
                    "controller_uid": controller_uid,
                    "host": str(host),
                },
            )

        return await self._async_create_controller_entry(
            pizone.ControllerEndpoint(uid=controller_uid, host=str(host))
        )

    # -- Private helpers

    @callback
    def _async_abort_if_recovery_mode(self) -> None:
        """Defer flows until device and entity registries are available."""
        if self.hass.config.recovery_mode:
            raise AbortFlow("recovery_mode")

    @callback
    def _async_bind_legacy_entry(self, uid: str) -> None:
        """Bind matching registry history or block an unresolved legacy match."""
        self._async_abort_if_recovery_mode()
        if (
            legacy := async_bind_legacy_entry(self.hass, uid)
        ) and legacy.unique_id != uid:
            if self.context.get("source") in (
                config_entries.SOURCE_HOMEKIT,
                config_entries.SOURCE_INTEGRATION_DISCOVERY,
            ):
                async_dispatcher_send(
                    self.hass, _SIGNAL_LEGACY_CONFLICT, uid, legacy.title
                )
            raise AbortFlow(
                "legacy_entry_conflict",
                description_placeholders={
                    "entry_title": legacy.title,
                    "controller_uid": uid,
                },
            )

    @callback
    def _async_user_candidates(self) -> list[_ShelfCandidate]:
        """Return Discovered-shelf flows (integration discovery and HomeKit)."""
        candidates: list[_ShelfCandidate] = []
        for flow in self.hass.config_entries.flow.async_progress_by_handler(
            DOMAIN, include_uninitialized=True
        ):
            if flow["flow_id"] == self.flow_id:
                continue
            context = flow["context"]
            if context.get("source") not in (
                config_entries.SOURCE_INTEGRATION_DISCOVERY,
                config_entries.SOURCE_HOMEKIT,
            ):
                continue
            uid = context.get("unique_id")
            placeholders = context.get("title_placeholders")
            host = placeholders.get("host") if placeholders is not None else None
            if not isinstance(uid, str) or not isinstance(host, str):
                continue
            candidates.append(
                _ShelfCandidate(uid=uid, host=host, flow_id=flow["flow_id"])
            )
        return sorted(candidates, key=lambda candidate: (candidate.uid, candidate.host))

    @callback
    def _async_unresolved_legacy_entry(self, uid: str) -> IZoneConfigEntry | None:
        """Read the current unresolved ownership claim for an observed UID."""
        matches = [
            (entry, uids)
            for entry in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False
            )
            if entry.unique_id == DOMAIN
            and uid in (uids := _async_legacy_entry_uids(self.hass, entry))
        ]
        if not matches:
            return None
        entry, uids = matches[0]
        if (
            len(matches) != 1
            or uids != {uid}
            or self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, uid)
        ):
            return entry
        return None

    @callback
    def _async_current_discovery_conflicts(self) -> dict[str, str]:
        """Classify observed and existing shelf UIDs against current ownership."""
        observed_uids = (self._user_discovery_uids or set()) | {
            candidate.uid for candidate in self._async_user_candidates()
        }
        return {
            uid: entry.title
            for uid in observed_uids
            if (entry := self._async_unresolved_legacy_entry(uid)) is not None
        }

    @callback
    def _async_search_candidates(self) -> list[_ShelfCandidate]:
        """Exclude stale cards that fresh conflicts or current ownership block."""
        conflicts = self._async_current_discovery_conflicts()
        legacy_uids = {
            uid
            for entry in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False
            )
            if entry.unique_id == DOMAIN
            for uid in _async_legacy_entry_uids(self.hass, entry)
        }
        return [
            candidate
            for candidate in self._async_user_candidates()
            if candidate.uid not in conflicts
            and candidate.uid not in legacy_uids
            and not self.hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN, candidate.uid
            )
        ]

    @callback
    def _async_shelf_candidate_for_host(self, host: str) -> _ShelfCandidate | None:
        """Return the shelf candidate whose host matches *host*, if any."""
        for candidate in self._async_user_candidates():
            if candidate.host == host:
                return candidate
        return None

    @callback
    def _async_shelf_candidate_for_uid(self, uid: str) -> _ShelfCandidate | None:
        """Return the shelf candidate whose UID matches *uid*, if any."""
        for candidate in self._async_user_candidates():
            if candidate.uid == uid:
                return candidate
        return None

    @callback
    def _async_handoff_to_shelf(self, candidate: _ShelfCandidate) -> ConfigFlowResult:
        """Abort the user flow into the shelf confirm for *candidate*."""
        return self.async_abort(
            reason="continue_setup",
            next_flow=(FlowType.CONFIG_FLOW, candidate.flow_id),
        )

    @callback
    def _async_show_manual_host_form(
        self,
        *,
        errors: dict[str, str] | None = None,
        suggested_values: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the Enter host form."""
        return self.async_show_form(
            step_id="manual_host",
            data_schema=self.add_suggested_values_to_schema(
                STEP_MANUAL_HOST_SCHEMA, suggested_values
            ),
            errors=errors,
        )

    async def _async_probe_host(
        self, host: str
    ) -> tuple[pizone.ControllerEndpoint | None, dict[str, str]]:
        """Probe a typed host; return its endpoint, or form errors."""
        if not host:
            return None, {CONF_HOST: "required"}
        if is_ipv6_address(host.removeprefix("[").removesuffix("]")):
            return None, {CONF_HOST: "ipv6_not_supported"}
        if not is_host_valid(host):
            return None, {CONF_HOST: "invalid_host"}
        try:
            endpoint = await izone_discovery.async_discover_by_host(self.hass, host)
        except pizone.EndpointVerifyError as err:
            _LOGGER.debug("iZone controller did not verify: %s", err)
            return None, {"base": VERIFY_FAILURE_KEYS[err.failure]}
        except pizone.UnpairedBridgeError:
            return None, {"base": "unpaired_bridge"}
        except OSError as err:
            _LOGGER.debug("Unable to start iZone discovery service", exc_info=True)
            raise AbortFlow("discovery_failed") from err
        return endpoint, {}

    async def _async_route_found(
        self, endpoint: pizone.ControllerEndpoint, host: str
    ) -> _FoundController:
        """Classify the controller found at a typed host; shelve it if new.

        The typed host is shelved, not ``endpoint.host``: pizone resolves names, and
        a name is how the user follows a bridge that discovery can't reach.
        """
        self._async_bind_legacy_entry(endpoint.uid)
        existing = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, endpoint.uid
        )
        if existing is not None and existing.source == config_entries.SOURCE_IGNORE:
            return _FoundController.IGNORED
        if existing is not None:
            return _FoundController.CONFIGURED

        if (candidate := self._async_shelf_candidate_for_uid(endpoint.uid)) is not None:
            if candidate.host == host:
                return _FoundController.NEW
            # Replace the card the probe (or an earlier discovery) put on the shelf.
            self.hass.config_entries.flow.async_abort(candidate.flow_id)
        await self._async_shelve_integration_discovery_flow(endpoint.uid, host)
        return _FoundController.NEW

    async def _async_update_entry_host(
        self, entry: IZoneConfigEntry, host: str, *, reason: str = "host_updated"
    ) -> ConfigFlowResult:
        """Save *host* for a configured controller without reloading it.

        The probe already repointed a running controller; pizone only needs the new
        name to re-resolve after failures. An enabled entry that isn't loaded is
        reloaded so the new host fixes a failing setup at once.
        """
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_HOST: host}
        )
        async_dispatcher_send(self.hass, SIGNAL_EXPLICIT_HOST_SAVE, entry.entry_id)
        if entry.state is ConfigEntryState.LOADED:
            assert entry.unique_id is not None
            service = await izone_discovery.async_ensure_discovery(self.hass)
            service.set_host_name(entry.unique_id, host)
        elif not entry.disabled_by:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(
            reason=reason, description_placeholders={"title": entry.title}
        )

    async def _async_shelve_integration_discovery_flow(
        self,
        uid: str,
        host: str,
    ) -> None:
        """Await a shelf confirm flow for manual host."""
        await self.hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_INTEGRATION_DISCOVERY,
                "unique_id": uid,
            },
            data={CONF_HOST: host},
        )

    @staticmethod
    def _entry_title(device_uid: str) -> str:
        """Standard config entry title for a controller UID."""
        return f"iZone {device_uid}"

    async def _async_create_controller_entry(
        self,
        endpoint: pizone.ControllerEndpoint,
    ) -> ConfigFlowResult:
        """Create the config entry for a chosen discovered endpoint."""
        self._async_bind_legacy_entry(endpoint.uid)
        await self.async_set_unique_id(endpoint.uid)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=self._entry_title(endpoint.uid),
            data={CONF_HOST: endpoint.host},
        )

    @callback
    def _async_fan_out_discovered_endpoints(
        self,
        endpoints: Iterable[pizone.ControllerEndpoint],
        *,
        selected_uid: str,
    ) -> None:
        """Start confirm flows for every other discovered UID (import uses its own path)."""
        current_ids = self._async_current_ids(include_ignore=True)
        in_progress_ids = {
            flow["context"].get("unique_id")
            for flow in self._async_in_progress(include_uninitialized=True)
        }
        for candidate in endpoints:
            if candidate.uid == selected_uid:
                continue
            if candidate.uid in current_ids or candidate.uid in in_progress_ids:
                continue
            izone_discovery.async_note_integration_discovery(self.hass, candidate)
