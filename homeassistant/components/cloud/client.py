"""Interface implementation for cloud client."""

import asyncio
from collections.abc import Callable
from datetime import datetime
from http import HTTPStatus
import logging
from pathlib import Path
from typing import Any, override

import aiohttp
from hass_nabucasa.client import CloudClient as Interface, RemoteActivationNotAllowed
from hass_nabucasa.const import DISPATCH_REMOTE_BACKEND_UP, RepairSeverity
from hass_nabucasa.iot import REPAIR_CLOUD_MESSAGE
from hass_nabucasa.remote import REPAIR_CLIENT_CERTIFICATE_ERROR
from webrtc_models import RTCIceServer

from homeassistant.components import google_assistant, persistent_notification, webhook
from homeassistant.components.alexa import (
    errors as alexa_errors,
    smart_home as alexa_smart_home,
)
from homeassistant.components.google_assistant import smart_home as ga
from homeassistant.components.hassio import get_supervisor_client
from homeassistant.components.hassio.update_helper import update_core  # pylint: disable=home-assistant-component-root-import
from homeassistant.components.web_rtc import async_register_ice_servers
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import Context, HassJob, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import SERVER_SOFTWARE
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.system_info import async_get_system_info
from homeassistant.util import dt as dt_util
from homeassistant.util.aiohttp import MockRequest, serialize_response

from . import alexa_config, google_config
from .const import (
    DISPATCHER_REMOTE_UPDATE,
    DOMAIN,
    EVENT_CLOUD_EVENT,
    PREF_ENABLE_CLOUD_ICE_SERVERS,
)
from .prefs import CloudPreferences

_LOGGER = logging.getLogger(__name__)

VALID_REPAIR_TRANSLATION_KEYS = {
    REPAIR_CLOUD_MESSAGE,
    "connection_error",
    "no_subscription",
    REPAIR_CLIENT_CERTIFICATE_ERROR,
    "reset_bad_custom_domain_configuration",
    "subscription_expired",
    "warn_bad_custom_domain_configuration",
}


class CloudClient(Interface):
    """Interface class for Home Assistant Cloud."""

    def __init__(
        self,
        hass: HomeAssistant,
        prefs: CloudPreferences,
        websession: aiohttp.ClientSession,
        alexa_user_config: dict[str, Any],
        google_user_config: dict[str, Any],
    ) -> None:
        """Initialize client interface to Cloud."""
        self._hass = hass
        self._prefs = prefs
        self._websession = websession
        self.google_user_config = google_user_config
        self.alexa_user_config = alexa_user_config
        self._alexa_config: alexa_config.CloudAlexaConfig | None = None
        self._google_config: google_config.CloudGoogleConfig | None = None
        self._alexa_config_init_lock = asyncio.Lock()
        self._google_config_init_lock = asyncio.Lock()
        self._relayer_region: str | None = None
        self._cloud_ice_servers_listener: Callable[[], None] | None = None
        self._ice_servers: list[RTCIceServer] = []

    @property
    @override
    def base_path(self) -> Path:
        """Return path to base dir."""
        return Path(self._hass.config.config_dir)

    @property
    def prefs(self) -> CloudPreferences:
        """Return Cloud preferences."""
        return self._prefs

    @property
    @override
    def loop(self) -> asyncio.AbstractEventLoop:
        """Return client loop."""
        return self._hass.loop

    @property
    @override
    def websession(self) -> aiohttp.ClientSession:
        """Return client session for aiohttp."""
        return self._websession

    @property
    @override
    def aiohttp_runner(self) -> aiohttp.web.AppRunner | None:
        """Return client webinterface aiohttp application."""
        return self._hass.http.runner

    @property
    @override
    def cloudhooks(self) -> dict[str, dict[str, str | bool]]:
        """Return list of cloudhooks."""
        return self._prefs.cloudhooks

    @property
    @override
    def remote_autostart(self) -> bool:
        """Return true if we want start a remote connection."""
        return self._prefs.remote_enabled

    @property
    @override
    def remote_ssl_peer_certificate(self) -> str | None:
        """Return CA file used to require client certificates on remote access."""
        return self._hass.http.remote_ssl_peer_certificate

    @property
    @override
    def client_name(self) -> str:
        """Return the client name that will be used for API calls."""
        return SERVER_SOFTWARE

    @property
    def relayer_region(self) -> str | None:
        """Return the connected relayer region."""
        return self._relayer_region

    @property
    def ice_servers(self) -> list[RTCIceServer]:
        """Return the current ICE servers."""
        return self._ice_servers

    async def get_alexa_config(self) -> alexa_config.CloudAlexaConfig:
        """Return Alexa config."""
        if self._alexa_config is None:
            async with self._alexa_config_init_lock:
                if self._alexa_config is not None:
                    # This is reachable if the config was set while we waited
                    # for the lock
                    return self._alexa_config  # type: ignore[unreachable]

                cloud_user = await self._prefs.get_cloud_user()

                alexa_conf = alexa_config.CloudAlexaConfig(
                    self._hass,
                    self.alexa_user_config,
                    cloud_user,
                    self._prefs,
                    self.cloud,
                )
                await alexa_conf.async_initialize()
                self._alexa_config = alexa_conf

        return self._alexa_config

    async def get_google_config(self) -> google_config.CloudGoogleConfig:
        """Return Google config."""
        if not self._google_config:
            async with self._google_config_init_lock:
                if self._google_config is not None:
                    return self._google_config

                cloud_user = await self._prefs.get_cloud_user()

                google_conf = google_config.CloudGoogleConfig(
                    self._hass,
                    self.google_user_config,
                    cloud_user,
                    self._prefs,
                    self.cloud,
                )
                await google_conf.async_initialize()
                self._google_config = google_conf

        return self._google_config

    @override
    async def cloud_connected(self) -> None:
        """When cloud is connected."""
        _LOGGER.debug("cloud_connected")
        is_new_user = await self.prefs.async_set_username(self.cloud.username)

        async def enable_alexa(_: Any) -> None:
            """Enable Alexa."""
            aconf = await self.get_alexa_config()
            try:
                await aconf.async_enable_proactive_mode()
            except aiohttp.ClientError as err:  # If no internet available yet
                if self._hass.is_running:
                    logging.getLogger(__package__).warning(
                        (
                            "Unable to activate Alexa Report State: %s. Retrying in 30"
                            " seconds"
                        ),
                        err,
                    )
                async_call_later(self._hass, 30, enable_alexa_job)
            except alexa_errors.NoTokenAvailable, alexa_errors.RequireRelink:
                pass

        enable_alexa_job = HassJob(enable_alexa, cancel_on_shutdown=True)

        async def enable_google(_: datetime) -> None:
            """Enable Google."""
            gconf = await self.get_google_config()

            gconf.async_enable_local_sdk()

            if gconf.should_report_state:
                gconf.async_enable_report_state()

            if is_new_user:
                await gconf.async_sync_entities(gconf.agent_user_id)

        async def setup_cloud_ice_servers(_: datetime) -> None:
            async def register_cloud_ice_server(
                ice_servers: list[RTCIceServer],
            ) -> Callable[[], None]:
                """Register cloud ice server."""
                self._ice_servers = ice_servers
                return async_register_ice_servers(self._hass, lambda: self._ice_servers)

            async def async_register_cloud_ice_servers_listener(
                prefs: CloudPreferences,
            ) -> None:
                is_cloud_ice_servers_enabled = (
                    self.cloud.is_logged_in
                    and not self.cloud.subscription_expired
                    and prefs.cloud_ice_servers_enabled
                )
                if is_cloud_ice_servers_enabled:
                    if self._cloud_ice_servers_listener is None:
                        ice_servers = self.cloud.ice_servers
                        self._cloud_ice_servers_listener = (
                            await ice_servers.async_register_ice_servers_listener(
                                register_cloud_ice_server
                            )
                        )
                elif self._cloud_ice_servers_listener:
                    self._cloud_ice_servers_listener()
                    self._cloud_ice_servers_listener = None

            async def async_prefs_updated(prefs: CloudPreferences) -> None:
                updated_prefs = prefs.last_updated

                if (
                    updated_prefs is None
                    or PREF_ENABLE_CLOUD_ICE_SERVERS not in updated_prefs
                ):
                    return

                await async_register_cloud_ice_servers_listener(prefs)

            await async_register_cloud_ice_servers_listener(self._prefs)

            self._prefs.async_listen_updates(async_prefs_updated)

        tasks = []

        if self._prefs.alexa_enabled and self._prefs.alexa_report_state:
            tasks.append(enable_alexa)

        if self._prefs.google_enabled:
            tasks.append(enable_google)

        tasks.append(setup_cloud_ice_servers)

        if tasks:
            await asyncio.gather(*(task(None) for task in tasks))

    @override
    async def cloud_disconnected(self) -> None:
        """When cloud disconnected."""
        _LOGGER.debug("cloud_disconnected")
        if self._google_config:
            self._google_config.async_disable_local_sdk()

    @override
    async def cloud_started(self) -> None:
        """When cloud is started."""

    @override
    async def cloud_stopped(self) -> None:
        """When the cloud is stopped."""

    @override
    async def logout_cleanups(self) -> None:
        """Cleanup some stuff after logout."""
        self._ice_servers = []
        await self.prefs.async_set_username(None)

        if self._alexa_config:
            self._alexa_config.async_deinitialize()
        self._alexa_config = None

        if self._google_config:
            self._google_config.async_deinitialize()
        self._google_config = None

        if self._cloud_ice_servers_listener:
            self._cloud_ice_servers_listener()
            self._cloud_ice_servers_listener = None

        # Sent from here so logouts started by hass_nabucasa are included, and
        # listeners see the user as logged out because the tokens are cleared.
        async_dispatcher_send(self._hass, EVENT_CLOUD_EVENT, {"type": "logout"})

    @callback
    @override
    def user_message(self, identifier: str, title: str, message: str) -> None:
        """Create a message for user to UI."""
        persistent_notification.async_create(self._hass, message, title, identifier)

    @callback
    @override
    def dispatcher_message(self, identifier: str, data: Any = None) -> None:
        """Match cloud notification to dispatcher."""
        if (
            identifier == DISPATCH_REMOTE_BACKEND_UP
            and (remote_domain := self.cloud.remote.instance_domain)
            != self._prefs.remote_domain
        ):
            self._hass.async_create_task(
                self._prefs.async_update(remote_domain=remote_domain)
            )
        if identifier.startswith("remote_"):
            async_dispatcher_send(self._hass, DISPATCHER_REMOTE_UPDATE, data)

    @override
    async def async_cloud_connect_update(self, connect: bool) -> None:
        """Process cloud remote message to client."""
        if not self._prefs.remote_allow_remote_enable:
            raise RemoteActivationNotAllowed
        await self._prefs.async_update(remote_enabled=connect)

    @override
    async def async_cloud_connection_info(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Process cloud connection info message to client."""
        return {
            "remote": {
                "can_enable": self._prefs.remote_allow_remote_enable,
                "connected": self.cloud.remote.is_connected,
                "enabled": self._prefs.remote_enabled,
                "instance_domain": self.cloud.remote.instance_domain,
                "alias": self.cloud.remote.alias,
            },
            "version": HA_VERSION,
            "installation_type": (await async_get_system_info(self._hass))[
                "installation_type"
            ],
            "language": self._hass.config.language,
            "instance_id": self.prefs.instance_id,
            "name": self._hass.config.location_name,
        }

    @override
    async def async_alexa_message(self, payload: dict[Any, Any]) -> dict[Any, Any]:
        """Process cloud alexa message to client."""
        cloud_user = await self._prefs.get_cloud_user()
        aconfig = await self.get_alexa_config()
        return await alexa_smart_home.async_handle_message(
            self._hass,
            aconfig,
            payload,
            context=Context(user_id=cloud_user),
            enabled=self._prefs.alexa_enabled,
        )

    @override
    async def async_google_message(self, payload: dict[Any, Any]) -> dict[Any, Any]:
        """Process cloud google message to client."""
        gconf = await self.get_google_config()

        msgid: Any = "<UNKNOWN>"
        if isinstance(payload, dict):
            msgid = payload.get("requestId")
        _LOGGER.debug("Received cloud message %s", msgid)

        if not self._prefs.google_enabled:
            return ga.api_disabled_response(  # type: ignore[no-any-return, no-untyped-call]
                payload, gconf.agent_user_id
            )

        return await ga.async_handle_message(  # type: ignore[no-any-return, no-untyped-call]
            self._hass,
            gconf,
            gconf.agent_user_id,
            gconf.cloud_user,
            payload,
            google_assistant.SOURCE_CLOUD,
        )

    @override
    async def async_webhook_message(self, payload: dict[Any, Any]) -> dict[Any, Any]:
        """Process cloud webhook message to client."""
        cloudhook_id = payload["cloudhook_id"]

        found = None
        for cloudhook in self._prefs.cloudhooks.values():
            if cloudhook["cloudhook_id"] == cloudhook_id:
                found = cloudhook
                break

        if found is None:
            return {"status": HTTPStatus.OK}

        request = MockRequest(
            content=payload["body"].encode("utf-8"),
            headers=payload["headers"],
            method=payload["method"],
            query_string=payload["query"],
            mock_source=DOMAIN,
            # Remote will be used for the local_only check, but
            # since this is from the cloud we want it to be None
            # to mark it as non-local and bypass the ip parsing
            # and remote checks
            remote=None,
        )

        response = await webhook.async_handle_webhook(
            self._hass, found["webhook_id"], request
        )

        response_dict = serialize_response(response)
        body = response_dict.get("body")

        return {
            "body": body,
            "status": response_dict["status"],
            "headers": {"Content-Type": response.content_type},
        }

    @override
    async def async_system_message(self, payload: dict[Any, Any] | None) -> None:
        """Handle system messages."""
        if payload and (region := payload.get("region")):
            self._relayer_region = region

    @override
    async def async_cloudhooks_update(
        self, data: dict[str, dict[str, str | bool]]
    ) -> None:
        """Update local list of cloudhooks."""
        await self._prefs.async_update(cloudhooks=data)

    @override
    async def async_create_repair_issue(
        self,
        identifier: str,
        translation_key: str,
        *,
        placeholders: dict[str, str] | None = None,
        severity: RepairSeverity = RepairSeverity.WARNING,
    ) -> None:
        """Create a repair issue."""
        if translation_key not in VALID_REPAIR_TRANSLATION_KEYS:
            _LOGGER.error(
                "Invalid translation key %s for repair issue %s",
                translation_key,
                identifier,
            )
            return
        async_create_issue(
            hass=self._hass,
            domain=DOMAIN,
            issue_id=identifier,
            translation_key=translation_key,
            translation_placeholders=placeholders,
            severity=IssueSeverity(severity),
            is_fixable=False,
        )

    @override
    async def async_delete_repair_issue(self, identifier: str) -> None:
        """Delete a repair issue."""
        async_delete_issue(hass=self._hass, domain=DOMAIN, issue_id=identifier)

    @override
    async def async_reboot_host(self) -> dict[str, Any]:
        """Reboot the host.

        The reboot ends the cloud connection, so the outcome is returned before
        the reboot starts.
        """
        if not is_hassio(self._hass):
            return {"result": "not_supported"}

        self._hass.async_create_background_task(
            get_supervisor_client(self._hass).host.reboot(),
            "cloud_reboot_host",
            eager_start=False,
        )
        return {"result": "requested"}

    @override
    async def async_update_core(self, *, backup: bool) -> dict[str, Any]:
        """Refresh the available updates and update Core to the latest version.

        A failed backup stops the update. So does backup or restore work that
        is in progress, because the update restarts Core.

        Core restarts during the update, so the outcome is returned before the
        update starts.
        """
        response: dict[str, Any] = {"version": HA_VERSION}
        if not is_hassio(self._hass):
            return response | {"result": "not_supported"}

        supervisor_client = get_supervisor_client(self._hass)
        await supervisor_client.reload_updates()
        info = await supervisor_client.homeassistant.info()
        if not info.update_available:
            return response | {"result": "up_to_date"}

        response["version_latest"] = info.version_latest

        # Imported here like the hassio update helper does, to keep backup out of
        # startup.
        from homeassistant.components.backup import (  # noqa: PLC0415
            IdleEvent,
            async_get_manager as async_get_backup_manager,
        )

        def backup_manager_busy() -> bool:
            try:
                backup_manager = async_get_backup_manager(self._hass)
            except HomeAssistantError:
                # Without the backup integration there is no backup to wait for
                return False
            return not isinstance(backup_manager.last_event, IdleEvent)

        if backup_manager_busy():
            return response | {"result": "busy"}

        if backup:
            # pylint: disable-next=home-assistant-component-root-import
            from homeassistant.components.hassio.backup import backup_core_before_update  # noqa: PLC0415

            backup_started = dt_util.utcnow()
            try:
                await backup_core_before_update(self._hass)
            except HomeAssistantError as err:
                return response | {"result": "backup_failed", "error": str(err)}

            # The helper does not return the backup it created, so the newest
            # backup counts only when it is from this request.
            backups, _ = await async_get_backup_manager(self._hass).async_get_backups()
            latest_backup = max(
                backups.values(),
                key=lambda backup: dt_util.parse_datetime(
                    backup.date, raise_on_error=True
                ),
                default=None,
            )
            if (
                latest_backup is None
                or dt_util.parse_datetime(latest_backup.date, raise_on_error=True)
                < backup_started
            ):
                return response | {
                    "result": "backup_failed",
                    "error": "The new backup was not found",
                }
            response["backup"] = {
                "backup_id": latest_backup.backup_id,
                "name": latest_backup.name,
                "stored_in_cloud": f"{DOMAIN}.{DOMAIN}" in latest_backup.agents,
            }

            # Another backup can have started while the backups were listed.
            if backup_manager_busy():
                return response | {"result": "busy"}

        self._hass.async_create_background_task(
            update_core(self._hass, info.version_latest, False),
            "cloud_update_core",
            eager_start=False,
        )
        return response | {"result": "updating"}
