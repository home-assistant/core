"""Repair flows for the OpenWrt (ubus) integration.

Two migration repairs are fixable (§11): the zone-decision repair
(`migration_zone_*`) and the duplicate-conflict repair (`migration_conflict_*`).
Both act on a legacy entry (CEV 1 or CEV 2) stuck in `MIGRATION_ERROR`;
resolving one either
completes the migration through `async_retry_migration` or removes the entry —
Core deletes the repair with the entry, and a clean load deletes it too.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, override

import probatio

from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from . import (
    async_entry_for_router_address,
    async_entry_for_zone,
    transfer_registry_records,
)
from .const import (
    CEV_3,
    CONF_ZONE,
    DEFAULT_ZONE,
    ISSUE_MIGRATION_CONFLICT,
    ISSUE_MIGRATION_ZONE,
    SUBENTRY_TYPE_ROUTER,
)
from .coordinator import (
    UbusConfigEntry,
    UbusZoneCoordinator,
    normalize_router_address,
    router_config_of,
)

CONF_RESOLUTION = "resolution"


class _MigrationRepairFlow(RepairsFlow):
    """Base for the two legacy → CEV 3 migration repair flows."""

    def __init__(self, entry_id: str) -> None:
        """Initialize the flow for the entry the repair belongs to."""
        super().__init__()
        self.entry_id = entry_id

    def _entry(self) -> UbusConfigEntry | None:
        """Return the entry this repair belongs to, if it still exists."""
        return self.hass.config_entries.async_get_entry(self.entry_id)

    def _async_dismiss(self) -> RepairsFlowResult:
        """Finish the flow, deleting the repair (stale or resolved)."""
        return self.async_create_entry(data={})

    def _async_init_schema(self) -> probatio.Schema:
        """Return the resolution-choice schema for this flow's init step."""
        raise NotImplementedError

    def _placeholders(self) -> Mapping[str, str] | None:
        """Return the issue's translation placeholders for form rendering."""
        issue = ir.async_get(self.hass).async_get_issue(self.handler, self.issue_id)
        if issue is None:
            return None
        return issue.translation_placeholders

    async def _async_show_init_error(self) -> RepairsFlowResult:
        """Re-show the resolution menu with an error, so the repair survives."""
        return self.async_show_form(
            step_id="init",
            data_schema=self._async_init_schema(),
            errors={"base": "invalid_state"},
            description_placeholders=self._placeholders(),
        )


class MigrationZoneRepairFlow(_MigrationRepairFlow):
    """Resolve a refused migration by deciding the entry's zone (§11).

    The user either consolidates this entry into the entry that owns
    `zone.home` — its router becomes a subentry of that entry and this entry
    is removed — or assigns this entry a zone that no other entry holds.
    """

    @override
    def _async_init_schema(self) -> probatio.Schema:
        """Return the consolidate/assign-zone choice schema."""
        return probatio.Schema(
            {
                probatio.Required(CONF_RESOLUTION): SelectSelector(
                    SelectSelectorConfig(
                        options=["consolidate", "assign_zone"],
                        translation_key="migration_zone_choice",
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step: choose a resolution."""
        entry = self._entry()
        if entry is None or entry.state is not ConfigEntryState.MIGRATION_ERROR:
            return self._async_dismiss()
        # The repairs manager seeds the first step's input with the issue id
        # (a compatibility fallback); only a real submission carries a
        # resolution.
        if user_input is not None and CONF_RESOLUTION in user_input:
            if user_input[CONF_RESOLUTION] == "consolidate":
                return await self.async_step_consolidate()
            return await self.async_step_assign_zone()
        return self.async_show_form(
            step_id="init",
            data_schema=self._async_init_schema(),
            description_placeholders=self._placeholders(),
        )

    async def async_step_consolidate(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Move this entry's router into the zone.home entry and remove this one."""
        entry = self._entry()
        if entry is None or entry.state is not ConfigEntryState.MIGRATION_ERROR:
            return self._async_dismiss()
        host: str = normalize_router_address(entry.data[CONF_HOST])
        holder = async_entry_for_zone(
            self.hass, DEFAULT_ZONE, exclude_entry_id=self.entry_id
        )
        if holder is not None and holder.version < CEV_3:
            # An unmigrated holder contributes nothing (§11): consolidating
            # into it strands the source under a dead entry, and taking its
            # zone decision writes a second conflicting one.
            return await self._async_show_init_error()
        if holder is None:
            # zone.home is free now: this entry becomes its holder. Record
            # the decision before retrying — the trackers' options caused the
            # refusal, and a retry on unchanged data would infer the same
            # mixed or dead zone and refuse again (§11).
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_ZONE: DEFAULT_ZONE}
            )
            await self.hass.config_entries.async_retry_migration(self.entry_id)
            entry = self._entry()
            if entry is None or entry.state is not ConfigEntryState.LOADED:
                return await self._async_show_init_error()
            return self._async_dismiss()
        router_data = {
            key: value for key, value in entry.data.items() if key != CONF_ZONE
        }
        router_data = {**router_data, CONF_HOST: host}
        if not any(
            (uid := subentry.unique_id) is not None
            and normalize_router_address(uid) == host
            for subentry in holder.subentries.values()
        ):
            self.hass.config_entries.async_add_subentry(
                holder,
                ConfigSubentry(
                    data=MappingProxyType(router_data),
                    subentry_type=SUBENTRY_TYPE_ROUTER,
                    title=host,
                    unique_id=host,
                ),
            )
        # The added router has not answered: republish the holder's zone as
        # not complete before the transfer, or the adoption attests a false
        # absence from the previous table (§11).
        coordinator: UbusZoneCoordinator | None = getattr(holder, "runtime_data", None)
        if coordinator is not None:
            coordinator.async_publish_reconciled()
        transfer_registry_records(self.hass, self.entry_id, holder.entry_id)
        await self.hass.config_entries.async_remove(self.entry_id)
        return self._async_dismiss()

    async def async_step_assign_zone(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Write the chosen zone into the entry and retry the migration."""
        entry = self._entry()
        if entry is None or entry.state is not ConfigEntryState.MIGRATION_ERROR:
            return self._async_dismiss()
        errors: dict[str, str] = {}
        if user_input is not None:
            zone_id: str = user_input[CONF_ZONE]
            if (
                async_entry_for_zone(self.hass, zone_id, exclude_entry_id=self.entry_id)
                is not None
            ):
                errors["base"] = "zone_already_bound"
            else:
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_ZONE: zone_id}
                )
                await self.hass.config_entries.async_retry_migration(self.entry_id)
                entry = self._entry()
                if entry is None or entry.state is not ConfigEntryState.LOADED:
                    errors["base"] = "invalid_state"
                else:
                    return self._async_dismiss()
        return self.async_show_form(
            step_id="assign_zone",
            data_schema=self._async_zone_schema(),
            errors=errors,
            description_placeholders=self._placeholders(),
        )

    def _async_zone_schema(self) -> probatio.Schema:
        """Return the zone picker schema (all zone entities, unfiltered)."""
        return probatio.Schema(
            {
                probatio.Required(CONF_ZONE): SelectSelector(
                    SelectSelectorConfig(
                        options=sorted(self.hass.states.async_entity_ids("zone")),
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )


class DuplicateConflictRepairFlow(_MigrationRepairFlow):
    """Resolve two entries configuring the same router address (§11).

    The survivor rule makes the lowest-ID entry for an address the survivor;
    this flow acts on the entry that refused. Merging makes the refused entry
    identical to the survivor's configuration — the survivor's config wins —
    and then removes the refused entry; removing simply deletes it.
    """

    @override
    def _async_init_schema(self) -> probatio.Schema:
        """Return the merge/remove choice schema."""
        return probatio.Schema(
            {
                probatio.Required(CONF_RESOLUTION): SelectSelector(
                    SelectSelectorConfig(
                        options=["merge", "remove"],
                        translation_key="migration_conflict_choice",
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Handle the first step: choose a resolution."""
        entry = self._entry()
        if entry is None or entry.state is not ConfigEntryState.MIGRATION_ERROR:
            return self._async_dismiss()
        # The repairs manager seeds the first step's input with the issue id
        # (a compatibility fallback); only a real submission carries a
        # resolution.
        if user_input is not None and CONF_RESOLUTION in user_input:
            if user_input[CONF_RESOLUTION] == "merge":
                return await self.async_step_merge()
            return await self.async_step_remove()
        return self.async_show_form(
            step_id="init",
            data_schema=self._async_init_schema(),
            description_placeholders=self._placeholders(),
        )

    async def async_step_merge(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Make this entry identical to the survivor's config, then remove it."""
        entry = self._entry()
        if entry is None or entry.state is not ConfigEntryState.MIGRATION_ERROR:
            return self._async_dismiss()
        host: str = entry.data[CONF_HOST]
        survivor = async_entry_for_router_address(
            self.hass, host, exclude_entry_id=self.entry_id
        )
        if survivor is None:
            # The survivor is gone: this entry may migrate on its own now.
            await self.hass.config_entries.async_retry_migration(self.entry_id)
            entry = self._entry()
            if entry is None or entry.state is not ConfigEntryState.LOADED:
                return await self._async_show_init_error()
            return self._async_dismiss()
        survivor_config = router_config_of(survivor, host)
        if survivor_config is None:
            return await self._async_show_init_error()
        self.hass.config_entries.async_update_entry(entry, data=dict(survivor_config))
        entry = self._entry()
        if entry is None or dict(entry.data) != dict(survivor_config):
            return await self._async_show_init_error()
        transfer_registry_records(self.hass, self.entry_id, survivor.entry_id)
        await self.hass.config_entries.async_remove(self.entry_id)
        return self._async_dismiss()

    async def async_step_remove(
        self, user_input: dict[str, Any] | None = None
    ) -> RepairsFlowResult:
        """Remove the duplicate entry outright."""
        entry = self._entry()
        if entry is None or entry.state is not ConfigEntryState.MIGRATION_ERROR:
            return self._async_dismiss()
        survivor = async_entry_for_router_address(
            self.hass, entry.data[CONF_HOST], exclude_entry_id=self.entry_id
        )
        if survivor is not None:
            transfer_registry_records(self.hass, self.entry_id, survivor.entry_id)
        await self.hass.config_entries.async_remove(self.entry_id)
        return self._async_dismiss()


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None],
) -> RepairsFlow:
    """Create the fix flow for a migration repair issue."""
    entry_id = str(data["entry_id"])
    if issue_id.startswith(f"{ISSUE_MIGRATION_ZONE}_"):
        return MigrationZoneRepairFlow(entry_id)
    if issue_id.startswith(f"{ISSUE_MIGRATION_CONFLICT}_"):
        return DuplicateConflictRepairFlow(entry_id)
    raise ValueError(f"Unknown ubus repair issue: {issue_id}")
