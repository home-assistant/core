"""LLM tools for the backup integration."""

from datetime import datetime
from typing import override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from .config import BaseRetentionConfig
from .const import DATA_MANAGER, DOMAIN
from .manager import ManagerBackup

_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100


def _isoformat(value: datetime | None) -> str | None:
    """Return a datetime as ISO 8601, or None."""
    return value.isoformat() if value else None


def _retention(retention: BaseRetentionConfig) -> JsonObjectType:
    """Return a retention setting."""
    return {"copies": retention.copies, "days": retention.days}


def _agent_errors(agent_errors: dict[str, Exception]) -> JsonObjectType:
    """Return the error message of each backup location that failed."""
    return {agent_id: str(err) for agent_id, err in agent_errors.items()}


def _format_backup(backup: ManagerBackup) -> JsonObjectType:
    """Return what the result shows of a backup."""
    result: JsonObjectType = {
        "backup_id": backup.backup_id,
        "name": backup.name,
        "date": backup.date,
        "automatic": backup.with_automatic_settings,
        "homeassistant_version": backup.homeassistant_version,
        "homeassistant_included": backup.homeassistant_included,
        "database_included": backup.database_included,
        "folders": list[JsonValueType](backup.folders),
        "apps": list[JsonValueType](
            {"slug": addon.slug, "name": addon.name, "version": addon.version}
            for addon in backup.addons
        ),
        "locations": {
            agent_id: {"size": status.size, "protected": status.protected}
            for agent_id, status in backup.agents.items()
        },
    }
    if backup.failed_agent_ids:
        result["failed_locations"] = list[JsonValueType](backup.failed_agent_ids)
    if backup.failed_addons:
        result["failed_apps"] = list[JsonValueType](
            addon.slug for addon in backup.failed_addons
        )
    if backup.failed_folders:
        result["failed_folders"] = list[JsonValueType](backup.failed_folders)
    return result


class GetBackupsTool(Tool):
    """LLM Tool to list the backups."""

    name = "backup__get_backups"
    title = "Get backups"
    description = (
        "List the backups of Home Assistant, the newest first, with what each one "
        "holds and the locations it is stored in, with its size in bytes in each "
        "location. 'automatic' is true for automatic backups, false for manual "
        "backups and null for backups of another system or with unknown settings. "
        "A backup can only hold the default SQLite database: a database on a "
        "server, like MariaDB, is never in a backup. recorder__get_database_usage "
        "gives the size of the database and which entities fill it. "
        "'failed_locations', 'failed_apps' and 'failed_folders' list what the "
        "backup could not store or hold. 'location_errors' gives the locations that "
        "could not be read, so their backups can be missing."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "limit",
                description="The newest backups to list.",
                default=_DEFAULT_LIMIT,
            ): probatio.All(int, probatio.Range(min=1, max=_MAX_LIMIT)),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the backups."""
        args = self.parameters(tool_input.tool_args)
        backups, agent_errors = await hass.data[DATA_MANAGER].async_get_backups()
        newest_first = sorted(
            backups.values(), key=lambda backup: backup.date, reverse=True
        )
        result: JsonObjectType = {
            "count": len(newest_first),
            "backups": list[JsonValueType](
                _format_backup(backup) for backup in newest_first[: args["limit"]]
            ),
        }
        if len(newest_first) > args["limit"]:
            result["truncated"] = True
        if agent_errors:
            result["location_errors"] = _agent_errors(agent_errors)
        return ToolResult(data=result)


class GetConfigTool(Tool):
    """LLM Tool to get the backup settings and the state of automatic backups."""

    name = "backup__get_config"
    title = "Get backup settings"
    description = (
        "Get the backup settings and the state of automatic backups: the schedule, "
        "what automatic backups hold, the locations they are stored in, how many "
        "are kept, and when the last automatic backup was attempted and completed. "
        "When the last attempt is later than the last completion, the last "
        "automatic backup failed. 'locations' lists every available location by "
        "its ID, with its name and its own settings. A retention with null copies "
        "and days keeps all backups, and the retention of a location replaces the "
        "global one. 'state' is what the backup manager does now."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the backup settings."""
        manager = hass.data[DATA_MANAGER]
        config = manager.config.data
        create_backup = config.create_backup
        locations: JsonObjectType = {}
        for agent_id, agent in manager.backup_agents.items():
            agent_config = config.agents.get(agent_id)
            locations[agent_id] = {
                "name": agent.name,
                # Without its own setting, a location is protected when there is a
                # password
                "protected": agent_config.protected
                if agent_config
                else create_backup.password is not None,
                "retention": _retention(agent_config.retention)
                if agent_config and agent_config.retention
                else None,
            }
        return ToolResult(
            data={
                "state": manager.state,
                "automatic_backups_configured": config.automatic_backups_configured,
                "schedule": {
                    "recurrence": config.schedule.recurrence,
                    "days": list[JsonValueType](config.schedule.days),
                    "time": config.schedule.time.isoformat()
                    if config.schedule.time
                    else None,
                },
                "next_automatic_backup": _isoformat(
                    config.schedule.next_automatic_backup
                ),
                "last_attempted_automatic_backup": _isoformat(
                    config.last_attempted_automatic_backup
                ),
                "last_completed_automatic_backup": _isoformat(
                    config.last_completed_automatic_backup
                ),
                "last_completed_automatic_backup_size": (
                    config.last_completed_automatic_backup_size
                ),
                "automatic_backup": {
                    "locations": list[JsonValueType](create_backup.agent_ids),
                    "name": create_backup.name,
                    "include_database": create_backup.include_database,
                    "include_all_apps": create_backup.include_all_addons,
                    "include_apps": list[JsonValueType](
                        create_backup.include_addons or []
                    ),
                    "include_folders": list[JsonValueType](
                        create_backup.include_folders or []
                    ),
                    # The password itself is never shown
                    "password_set": create_backup.password is not None,
                },
                "retention": _retention(config.retention),
                "locations": locations,
            }
        )


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the backup LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetBackupsTool(), GetConfigTool()])
