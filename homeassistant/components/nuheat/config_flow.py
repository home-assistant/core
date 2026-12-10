"""OAuth config flow for NuHeat."""

from collections.abc import Mapping
import logging
from typing import Any, override

from chemelex_nuheat import (
    InvalidAccountSubjectError,
    NuHeatApiError,
    NuHeatAuthError,
    NuHeatClient,
    NuHeatDataError,
    NuHeatPermissionError,
    NuHeatRateLimitError,
    account_subject_from_access_token,
)
from probatio import Schema

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlowResult
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_TOKEN
from homeassistant.helpers import (
    config_entry_oauth2_flow,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import Undefined

from . import NuHeatConfigEntry
from .const import DOMAIN

OAUTH_SCOPES = ("openid", "openapi", "offline_access")

_LOGGER = logging.getLogger(__name__)


class NuHeatConfigFlow(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Handle NuHeat OAuth2 setup, migration, and reauthentication."""

    DOMAIN = DOMAIN
    VERSION = 2

    @property
    @override
    def logger(self) -> logging.Logger:
        return _LOGGER

    @property
    @override
    def extra_authorize_data(self) -> dict[str, str]:
        return {"scope": " ".join(OAUTH_SCOPES)}

    @override
    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        access_token = data[CONF_TOKEN].get(CONF_ACCESS_TOKEN)
        if not isinstance(access_token, str):
            return self.async_abort(reason="invalid_account_identity")

        try:
            unique_id = account_subject_from_access_token(access_token)
        except InvalidAccountSubjectError:
            return self.async_abort(reason="invalid_account_identity")

        async def async_access_token(force_refresh: bool) -> str:
            return access_token

        api = NuHeatClient(async_get_clientsession(self.hass), async_access_token)
        try:
            account = await api.get_account()
            thermostats = await api.list_thermostats()
        except NuHeatAuthError:
            return self.async_abort(reason="invalid_auth")
        except NuHeatPermissionError:
            return self.async_abort(reason="permission_denied")
        except NuHeatRateLimitError:
            return self.async_abort(reason="rate_limited")
        except NuHeatApiError, NuHeatDataError:
            return self.async_abort(reason="cannot_connect")

        account_title = account.username or "NuHeat"
        account_entry = await self.async_set_unique_id(unique_id)
        serials = {thermostat.serial_number for thermostat in thermostats}

        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if CONF_TOKEN not in entry.data:
                return await self._async_migrate_legacy_entries(
                    entry,
                    account_entry=account_entry,
                    serials=serials,
                    unique_id=unique_id,
                    title=account_title,
                    data=data,
                )

            self._abort_if_unique_id_mismatch(reason="reauth_account_mismatch")
            return self.async_update_reload_and_abort(entry, data_updates=data)

        self._abort_if_unique_id_configured()
        if any(
            CONF_TOKEN not in entry.data and entry.unique_id in serials
            for entry in self.hass.config_entries.async_entries(DOMAIN)
        ):
            return self.async_abort(reason="reconnect_legacy")
        return self.async_create_entry(title=account_title, data=data)

    async def _async_migrate_legacy_entries(
        self,
        entry: NuHeatConfigEntry,
        *,
        account_entry: NuHeatConfigEntry | None,
        serials: set[str],
        unique_id: str,
        title: str,
        data: dict[str, Any],
    ) -> ConfigFlowResult:
        """Consolidate legacy thermostats belonging to the authorized account."""
        if entry.unique_id not in serials:
            return self.async_abort(reason="migration_account_mismatch")

        config_entries = self.hass.config_entries
        target = account_entry or entry
        if target.disabled_by is not None:
            return self.async_abort(reason="reconnect_disabled")
        device_registry = dr.async_get(self.hass)
        entity_registry = er.async_get(self.hass)
        legacy_devices = [
            (
                legacy,
                dr.async_entries_for_config_entry(device_registry, legacy.entry_id),
            )
            for legacy in config_entries.async_entries(DOMAIN)
            if legacy is not target
            and CONF_TOKEN not in legacy.data
            and legacy.unique_id in serials
        ]

        target_devices = dr.async_entries_for_config_entry(
            device_registry, target.entry_id
        )
        identifiers = {
            identifier for device in target_devices for identifier in device.identifiers
        }
        connections = {
            connection for device in target_devices for connection in device.connections
        }
        for _, devices in legacy_devices:
            for device in devices:
                if (
                    identifiers & device.identifiers
                    or connections & device.connections
                    or any(
                        device_registry.async_get_child_device_by_identifier(
                            identifier, target.entry_id
                        )
                        for identifier in device.identifiers
                    )
                ):
                    _LOGGER.warning(
                        "NuHeat reconnection stopped because device records conflict"
                    )
                    return self.async_abort(reason="migration_device_conflict")
                identifiers.update(device.identifiers)
                connections.update(device.connections)

        for legacy, devices in legacy_devices:
            preserve_disabled = (
                legacy.disabled_by is not None and target.disabled_by is None
            )
            # Moving the device first can remove entities still owned by the old entry.
            for entity in er.async_entries_for_config_entry(
                entity_registry, legacy.entry_id
            ):
                entity_disabled_by = entity.disabled_by
                if (
                    preserve_disabled
                    and entity_disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY
                ):
                    entity_disabled_by = (
                        er.RegistryEntryDisabler.DEVICE
                        if entity.device_id is not None
                        else er.RegistryEntryDisabler.USER
                    )
                entity_registry.async_update_entity(
                    entity.entity_id,
                    config_entry_id=target.entry_id,
                    disabled_by=entity_disabled_by,
                )
            for device in devices:
                device_disabled_by: dr.DeviceEntryDisabler | Undefined = Undefined
                if (
                    preserve_disabled
                    and device.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY
                ):
                    device_disabled_by = dr.DeviceEntryDisabler.USER
                device_registry.async_update_device(
                    device.id,
                    new_config_entry_id=target.entry_id,
                    disabled_by=device_disabled_by,
                )

        for legacy, _ in legacy_devices:
            if legacy is not entry:
                await config_entries.async_remove(legacy.entry_id)

        config_entries.async_update_entry(
            target,
            unique_id=unique_id,
            data=data,
            title=target.title if account_entry else title,
        )
        result = self.async_update_reload_and_abort(target)
        if target is not entry:
            # Let the flow finish before Core removes its reauth entry.
            self.hass.async_create_task(
                config_entries.async_remove(entry.entry_id), eager_start=False
            )
        return result

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication."""
        if CONF_TOKEN not in entry_data:
            return await self.async_step_migration_confirm()
        return await self.async_step_reauth_confirm()

    async def async_step_migration_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask a legacy user to replace obsolete credentials with OAuth."""
        entry = self._get_reauth_entry()
        if user_input is None:
            return self.async_show_form(
                step_id="migration_confirm",
                data_schema=Schema({}),
                description_placeholders={"thermostat": entry.title},
            )
        return await self.async_step_user()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the user to relink the existing account."""
        entry = self._get_reauth_entry()
        if user_input is None:
            return self.async_show_form(
                step_id="reauth_confirm",
                data_schema=Schema({}),
                description_placeholders={"account": entry.title},
            )
        return await self.async_step_user()
