"""The HTTP api to control the cloud integration."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from contextlib import suppress
import dataclasses
from datetime import timedelta
from functools import wraps
from http import HTTPStatus
import json
import logging
import time
from typing import Any, Concatenate, cast

import aiohttp
from aiohttp import web
import attr
from hass_nabucasa import AlreadyConnectedError, AutoLoginController, Cloud, auth
from hass_nabucasa.const import STATE_DISCONNECTED
from hass_nabucasa.voice_data import TTS_VOICES
import probatio

from homeassistant.components import websocket_api
from homeassistant.components.alexa import (
    entities as alexa_entities,
    errors as alexa_errors,
)
from homeassistant.components.frontend import async_get_theme_names
from homeassistant.components.google_assistant import helpers as google_helpers
from homeassistant.components.homeassistant import exposed_entities
from homeassistant.components.http import KEY_HASS, HomeAssistantView, require_admin
from homeassistant.components.http.data_validator import RequestDataValidator
from homeassistant.components.system_health import get_info as get_system_health_info
from homeassistant.components.websocket_api import ERR_NOT_FOUND
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.loader import (
    async_get_custom_components,
    async_get_loaded_integration,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.location import async_detect_location_info
from homeassistant.util.package import async_get_installed_packages

from .alexa_config import entity_supported as entity_supported_by_alexa
from .client import CloudClient
from .const import (
    DATA_CLOUD,
    DATA_CLOUD_LOG_HANDLER,
    DATA_PENDING_AUTO_LOGIN,
    DOMAIN,
    EVENT_CLOUD_EVENT,
    LOGIN_MFA_TIMEOUT,
    ONBOARDING_ITEMS,
    PREF_ALEXA_REPORT_STATE,
    PREF_DISABLE_2FA,
    PREF_ENABLE_ALEXA,
    PREF_ENABLE_CLOUD_ICE_SERVERS,
    PREF_ENABLE_GOOGLE,
    PREF_GOOGLE_REPORT_STATE,
    PREF_GOOGLE_SECURE_DEVICES_PIN,
    PREF_REMOTE_ALLOW_REMOTE_ENABLE,
    PREF_TTS_DEFAULT_VOICE,
    REQUEST_WITHOUT_AUTH_TIMEOUT,
    USER_REQUEST_TIMEOUT,
    VOICE_STYLE_SEPERATOR,
)
from .google_config import CLOUD_GOOGLE
from .models import auto_login_failure_key
from .repairs import async_manage_legacy_subscription_issue
from .subscription import async_subscription_info

_LOGGER = logging.getLogger(__name__)

_NO_PENDING_AUTO_LOGIN = "no_pending_auto_login"

_ALEXA_PREFS = {PREF_ENABLE_ALEXA, PREF_ALEXA_REPORT_STATE}
_GOOGLE_PREFS = {PREF_ENABLE_GOOGLE, PREF_GOOGLE_REPORT_STATE}


_CLOUD_ERRORS: dict[
    type[Exception], tuple[HTTPStatus, Callable[[Exception], str] | str]
] = {
    TimeoutError: (
        HTTPStatus.BAD_GATEWAY,
        "Unable to reach Home Assistant Link.",
    ),
    auth.AuthTimeoutError: (
        HTTPStatus.GATEWAY_TIMEOUT,
        "Authentication timed out.",
    ),
    aiohttp.ClientError: (
        HTTPStatus.INTERNAL_SERVER_ERROR,
        "Error making internal request",
    ),
}


class MFAExpiredOrNotStarted(auth.CloudError):
    """Multi-factor authentication expired, or not started."""


@callback
def async_setup(hass: HomeAssistant) -> None:
    """Initialize the HTTP API."""
    websocket_api.async_register_command(hass, websocket_cloud_remove_data)
    websocket_api.async_register_command(hass, websocket_cloud_status)
    websocket_api.async_register_command(hass, websocket_subscription)
    websocket_api.async_register_command(hass, websocket_update_prefs)
    websocket_api.async_register_command(hass, websocket_hook_create)
    websocket_api.async_register_command(hass, websocket_hook_delete)
    websocket_api.async_register_command(hass, websocket_remote_connect)
    websocket_api.async_register_command(hass, websocket_remote_disconnect)
    websocket_api.async_register_command(hass, websocket_webrtc_ice_servers)
    websocket_api.async_register_command(hass, websocket_cloud_onboarding_postpone)
    websocket_api.async_register_command(hass, websocket_cloud_onboarding_complete)
    websocket_api.async_register_command(hass, websocket_subscribe_cloud_events)
    websocket_api.async_register_command(hass, websocket_attempt_auto_login_now)
    websocket_api.async_register_command(hass, websocket_resend_auto_login_confirm)
    websocket_api.async_register_command(hass, websocket_cancel_auto_login)

    websocket_api.async_register_command(hass, google_assistant_get)
    websocket_api.async_register_command(hass, google_assistant_list)
    websocket_api.async_register_command(hass, google_assistant_update)

    websocket_api.async_register_command(hass, alexa_get)
    websocket_api.async_register_command(hass, alexa_list)
    websocket_api.async_register_command(hass, alexa_sync)

    websocket_api.async_register_command(hass, tts_info)

    hass.http.register_view(GoogleActionsSyncView)
    hass.http.register_view(CloudLoginView)
    hass.http.register_view(CloudLogoutView)
    hass.http.register_view(CloudRegisterView)
    hass.http.register_view(CloudRegisterAutoLoginView)
    hass.http.register_view(CloudResendConfirmView)
    hass.http.register_view(CloudForgotPasswordView)
    hass.http.register_view(DownloadSupportPackageView)

    _CLOUD_ERRORS.update(
        {
            auth.InvalidTotpCode: (HTTPStatus.BAD_REQUEST, "Invalid TOTP code."),
            auth.MFARequired: (
                HTTPStatus.UNAUTHORIZED,
                "Multi-factor authentication required.",
            ),
            auth.UserNotFound: (HTTPStatus.BAD_REQUEST, "User does not exist."),
            auth.UserNotConfirmed: (HTTPStatus.BAD_REQUEST, "Email not confirmed."),
            auth.UserExists: (
                HTTPStatus.BAD_REQUEST,
                "An account with the given email already exists.",
            ),
            auth.AlreadyLoggedIn: (HTTPStatus.BAD_REQUEST, "Already logged in."),
            auth.Unauthenticated: (HTTPStatus.UNAUTHORIZED, "Authentication failed."),
            auth.PasswordChangeRequired: (
                HTTPStatus.BAD_REQUEST,
                "Password change required.",
            ),
            MFAExpiredOrNotStarted: (
                HTTPStatus.BAD_REQUEST,
                "Multi-factor authentication expired,"
                " or not started. Please try again.",
            ),
            AlreadyConnectedError: (
                HTTPStatus.CONFLICT,
                lambda x: json.dumps(cast(AlreadyConnectedError, x).details),
            ),
        }
    )


def _handle_cloud_errors[_HassViewT: HomeAssistantView, **_P](
    handler: Callable[
        Concatenate[_HassViewT, web.Request, _P], Awaitable[web.Response]
    ],
) -> Callable[
    Concatenate[_HassViewT, web.Request, _P], Coroutine[Any, Any, web.Response]
]:
    """Webview decorator to handle auth errors."""

    @wraps(handler)
    async def error_handler(
        view: _HassViewT, request: web.Request, *args: _P.args, **kwargs: _P.kwargs
    ) -> web.Response:
        """Handle exceptions that raise from the wrapped request handler."""
        try:
            result = await handler(view, request, *args, **kwargs)
        except Exception as err:  # noqa: BLE001
            status, msg = _process_cloud_exception(err, request.path)
            return view.json_message(
                msg, status_code=status, message_code=err.__class__.__name__.lower()
            )
        return result

    return error_handler


def _ws_handle_cloud_errors(
    handler: Callable[
        [HomeAssistant, websocket_api.ActiveConnection, dict[str, Any]],
        Coroutine[None, None, None],
    ],
) -> Callable[
    [HomeAssistant, websocket_api.ActiveConnection, dict[str, Any]],
    Coroutine[None, None, None],
]:
    """Websocket decorator to handle auth errors."""

    @wraps(handler)
    async def error_handler(
        hass: HomeAssistant,
        connection: websocket_api.ActiveConnection,
        msg: dict[str, Any],
    ) -> None:
        """Handle exceptions that raise from the wrapped handler."""
        try:
            return await handler(hass, connection, msg)

        except Exception as err:  # noqa: BLE001
            err_status, err_msg = _process_cloud_exception(err, msg["type"])
            connection.send_error(msg["id"], str(err_status), err_msg)

    return error_handler


def _process_cloud_exception(exc: Exception, where: str) -> tuple[HTTPStatus, str]:
    """Process a cloud exception."""
    err_info: tuple[HTTPStatus, str] | None = None

    for err, value_info in _CLOUD_ERRORS.items():
        if isinstance(exc, err):
            status, content = value_info
            err_info = (
                status,
                content if isinstance(content, str) else content(exc),
            )
            break

    if err_info is None:
        _LOGGER.exception("Unexpected error processing request for %s", where)
        err_info = (HTTPStatus.BAD_GATEWAY, f"Unexpected error: {exc}")

    return err_info


class GoogleActionsSyncView(HomeAssistantView):
    """Trigger a Google Actions Smart Home Sync."""

    url = "/api/cloud/google_actions/sync"
    name = "api:cloud:google_actions/sync"

    @require_admin
    @_handle_cloud_errors
    async def post(self, request: web.Request) -> web.Response:
        """Trigger a Google Actions sync."""
        hass = request.app[KEY_HASS]
        cloud = hass.data[DATA_CLOUD]
        gconf = await cloud.client.get_google_config()
        status = await gconf.async_sync_entities(gconf.agent_user_id)
        return self.json({}, status_code=status)


class CloudLoginView(HomeAssistantView):
    """Login to Home Assistant cloud."""

    _mfa_tokens: dict[str, str] = {}
    _mfa_tokens_set_time: float = 0

    url = "/api/cloud/login"
    name = "api:cloud:login"

    @require_admin
    async def post(self, request: web.Request) -> web.Response:
        """Handle login request."""
        return await self._post(request)

    @_handle_cloud_errors
    @RequestDataValidator(
        probatio.Schema(
            probatio.All(
                {
                    probatio.Required("email"): str,
                    probatio.Optional("check_connection", default=False): bool,
                    probatio.Exclusive("password", "login"): str,
                    probatio.Exclusive("code", "login"): str,
                },
                probatio.AtLeastOne("password", "code"),
            )
        )
    )
    async def _post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Handle login request."""
        hass = request.app[KEY_HASS]
        cloud = hass.data[DATA_CLOUD]

        try:
            email = data["email"]
            password = data.get("password")
            code = data.get("code")

            if email and password:
                await cloud.login(
                    email,
                    password,
                    check_connection=data["check_connection"],
                )

            else:
                if (
                    not self._mfa_tokens
                    or time.time() - self._mfa_tokens_set_time > LOGIN_MFA_TIMEOUT
                ):
                    raise MFAExpiredOrNotStarted

                # Probatio should ensure that code is not None because password is
                assert code is not None

                await cloud.login_verify_totp(
                    email,
                    code,
                    self._mfa_tokens,
                    check_connection=data["check_connection"],
                )
                self._mfa_tokens = {}
                self._mfa_tokens_set_time = 0

        except auth.MFARequired as mfa_err:
            self._mfa_tokens = mfa_err.mfa_tokens
            self._mfa_tokens_set_time = time.time()
            raise

        return self.json({"success": True})


class CloudLogoutView(HomeAssistantView):
    """Log out of the Home Assistant cloud."""

    url = "/api/cloud/logout"
    name = "api:cloud:logout"

    @require_admin
    async def post(self, request: web.Request) -> web.Response:
        """Handle logout request."""
        return await self._post(request)

    @_handle_cloud_errors
    async def _post(self, request: web.Request) -> web.Response:
        """Handle logout request."""
        hass = request.app[KEY_HASS]
        cloud = hass.data[DATA_CLOUD]

        async with asyncio.timeout(REQUEST_WITHOUT_AUTH_TIMEOUT):
            await cloud.logout()

        return self.json_message("ok")


async def _async_location_client_metadata(
    hass: HomeAssistant,
) -> dict[str, str] | None:
    """Detect location info to attach as registration client metadata."""
    client_metadata = None

    if (
        location_info := await async_detect_location_info(async_get_clientsession(hass))
    ) and location_info.country_code is not None:
        client_metadata = {"NC_COUNTRY_CODE": location_info.country_code}
        if location_info.region_code is not None:
            client_metadata["NC_REGION_CODE"] = location_info.region_code
        if location_info.zip_code is not None:
            client_metadata["NC_ZIP_CODE"] = location_info.zip_code

    return client_metadata


_REGISTER_SCHEMA = probatio.Schema(
    {
        probatio.Required("email"): str,
        probatio.Required("password"): probatio.All(str, probatio.Length(min=6)),
    }
)


class CloudRegisterView(HomeAssistantView):
    """Register on the Home Assistant cloud."""

    url = "/api/cloud/register"
    name = "api:cloud:register"

    @require_admin
    @_handle_cloud_errors
    @RequestDataValidator(_REGISTER_SCHEMA)
    async def post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Handle registration request."""
        hass = request.app[KEY_HASS]
        cloud = hass.data[DATA_CLOUD]

        client_metadata = await _async_location_client_metadata(hass)

        async with asyncio.timeout(USER_REQUEST_TIMEOUT):
            await cloud.auth.async_register(
                data["email"],
                data["password"],
                client_metadata=client_metadata,
            )

        return self.json_message("ok")


class CloudRegisterAutoLoginView(HomeAssistantView):
    """Register on the Home Assistant cloud and log in once confirmed."""

    url = "/api/cloud/register_auto_login"
    name = "api:cloud:register_auto_login"

    @require_admin
    @_handle_cloud_errors
    @RequestDataValidator(_REGISTER_SCHEMA)
    async def post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Handle registration with auto-login request."""
        hass = request.app[KEY_HASS]
        cloud = hass.data[DATA_CLOUD]

        client_metadata = await _async_location_client_metadata(hass)

        async with asyncio.timeout(USER_REQUEST_TIMEOUT):
            hass.data[DATA_PENDING_AUTO_LOGIN] = await cloud.register_and_auto_login(
                data["email"],
                data["password"],
                client_metadata=client_metadata,
            )

        return self.json_message("ok")


class CloudResendConfirmView(HomeAssistantView):
    """Resend email confirmation code."""

    url = "/api/cloud/resend_confirm"
    name = "api:cloud:resend_confirm"

    @require_admin
    @_handle_cloud_errors
    @RequestDataValidator(probatio.Schema({probatio.Required("email"): str}))
    async def post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Handle resending confirm email code request."""
        hass = request.app[KEY_HASS]
        cloud = hass.data[DATA_CLOUD]

        async with asyncio.timeout(USER_REQUEST_TIMEOUT):
            await cloud.auth.async_resend_email_confirm(data["email"])

        return self.json_message("ok")


class CloudForgotPasswordView(HomeAssistantView):
    """View to start Forgot Password flow.."""

    url = "/api/cloud/forgot_password"
    name = "api:cloud:forgot_password"

    @require_admin
    async def post(self, request: web.Request) -> web.Response:
        """Handle forgot password request."""
        return await self._post(request)

    @_handle_cloud_errors
    @RequestDataValidator(probatio.Schema({probatio.Required("email"): str}))
    async def _post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Handle forgot password request."""
        hass = request.app[KEY_HASS]
        cloud = hass.data[DATA_CLOUD]

        async with asyncio.timeout(USER_REQUEST_TIMEOUT):
            await cloud.auth.async_forgot_password(data["email"])

        return self.json_message("ok")


class DownloadSupportPackageView(HomeAssistantView):
    """Download support package view."""

    url = "/api/cloud/support_package"
    name = "api:cloud:support_package"

    async def _get_integration_info(self, hass: HomeAssistant) -> dict[str, Any]:
        """Collect information about active and custom integrations."""
        # Get loaded components from hass.config.components
        loaded_components = hass.config.components.copy()

        # Get custom integrations
        custom_domains = set()
        with suppress(Exception):
            custom_domains = set(await async_get_custom_components(hass))

        # Separate built-in and custom integrations
        builtin_integrations = []
        custom_integrations = []

        for domain in sorted(loaded_components):
            try:
                integration = async_get_loaded_integration(hass, domain)
            except Exception:  # noqa: BLE001
                # Broad exception catch for robustness in support package
                # generation. If we can't get integration info,
                # just add the domain
                if domain in custom_domains:
                    custom_integrations.append(
                        {
                            "domain": domain,
                            "name": "Unknown",
                            "version": "Unknown",
                            "documentation": "Unknown",
                        }
                    )
                else:
                    builtin_integrations.append(
                        {
                            "domain": domain,
                            "name": "Unknown",
                        }
                    )
            else:
                if domain in custom_domains:
                    # This is a custom integration
                    # include version and documentation link
                    version = (
                        str(integration.version) if integration.version else "Unknown"
                    )
                    if not (documentation := integration.documentation):
                        documentation = "Unknown"

                    custom_integrations.append(
                        {
                            "domain": domain,
                            "name": integration.name,
                            "version": version,
                            "documentation": documentation,
                        }
                    )
                else:
                    # This is a built-in integration.
                    # No version needed, as it is always the same as the
                    # Home Assistant version
                    builtin_integrations.append(
                        {
                            "domain": domain,
                            "name": integration.name,
                        }
                    )

        return {
            "builtin_count": len(builtin_integrations),
            "builtin_integrations": builtin_integrations,
            "custom_count": len(custom_integrations),
            "custom_integrations": custom_integrations,
        }

    @callback
    def _get_themes_info(self, hass: HomeAssistant) -> dict[str, Any]:
        """Collect information about user-installed custom themes."""
        themes = async_get_theme_names(hass)
        return {
            "count": len(themes),
            "themes": themes,
        }

    async def _generate_markdown(
        self,
        hass: HomeAssistant,
        hass_info: dict[str, Any],
        domains_info: dict[str, dict[str, str]],
    ) -> str:
        cloud = hass.data[DATA_CLOUD]

        def get_domain_table_markdown(domain_info: dict[str, Any]) -> str:
            if len(domain_info) == 0:
                return "No information available\n"

            markdown = ""
            first = True
            for key, value in domain_info.items():
                markdown += f"{key} | {value}\n"
                if first:
                    markdown += "--- | ---\n"
                    first = False
            return markdown + "\n"

        markdown = "## System Information\n\n"
        markdown += get_domain_table_markdown(hass_info)

        # Add integration information
        try:
            integration_info = await self._get_integration_info(hass)
        except Exception:  # noqa: BLE001
            # Broad exception catch for robustness in support package generation
            # If there's any error getting integration info, just note it
            markdown += "## Active integrations\n\n"
            markdown += "Unable to collect integration information\n\n"
        else:
            markdown += "## Active Integrations\n\n"
            markdown += f"Built-in integrations: {integration_info['builtin_count']}\n"
            markdown += f"Custom integrations: {integration_info['custom_count']}\n\n"

            # Built-in integrations
            if integration_info["builtin_integrations"]:
                markdown += "<details><summary>Built-in integrations</summary>\n\n"
                markdown += "Domain | Name\n"
                markdown += "--- | ---\n"
                for integration in integration_info["builtin_integrations"]:
                    markdown += f"{integration['domain']} | {integration['name']}\n"
                markdown += "\n</details>\n\n"

            # Custom integrations
            if integration_info["custom_integrations"]:
                markdown += "<details><summary>Custom integrations</summary>\n\n"
                markdown += "Domain | Name | Version | Documentation\n"
                markdown += "--- | --- | --- | ---\n"
                for integration in integration_info["custom_integrations"]:
                    doc_url = integration.get("documentation") or "N/A"
                    markdown += (
                        f"{integration['domain']} | "
                        f"{integration['name']} | "
                        f"{integration['version']} | "
                        f"{doc_url}\n"
                    )
                markdown += "\n</details>\n\n"

        # Add custom themes information
        try:
            themes_info = self._get_themes_info(hass)
        except Exception:  # noqa: BLE001
            # Broad exception catch for robustness in support package generation
            markdown += "## Custom Themes\n\n"
            markdown += "Unable to collect themes information\n\n"
        else:
            markdown += "## Custom Themes\n\n"
            markdown += f"Custom themes: {themes_info['count']}\n\n"

            if themes_info["themes"]:
                markdown += "<details><summary>Custom themes</summary>\n\n"
                markdown += "Name\n"
                markdown += "---\n"
                for theme in themes_info["themes"]:
                    markdown += f"{theme}\n"
                markdown += "\n</details>\n\n"

        for domain, domain_info in domains_info.items():
            domain_info_md = get_domain_table_markdown(domain_info)
            markdown += (
                f"<details><summary>{domain}</summary>\n\n"
                f"{domain_info_md}"
                "</details>\n\n"
            )

        # Add stored latency response if available
        if locations := cloud.remote.latency_by_location:
            markdown += "## Latency by location\n\n"
            markdown += "Location | Latency (ms)\n"
            markdown += "--- | ---\n"
            for location in sorted(locations):
                markdown += f"{location} | {locations[location]['avg'] or 'N/A'}\n"
            markdown += "\n"

        # Add installed packages section
        try:
            installed_packages = await async_get_installed_packages()
        except Exception:  # noqa: BLE001
            # Broad exception catch for robustness in support package generation
            markdown += "## Installed packages\n\n"
            markdown += "Unable to collect installed packages information\n\n"
        else:
            if installed_packages:
                markdown += "## Installed packages\n\n"
                markdown += (
                    "<details><summary>Installed packages</summary>\n\n"
                    "Package | Version\n"
                    "--- | ---\n"
                )
                for pkg in sorted(installed_packages, key=lambda p: p["name"].lower()):
                    markdown += f"{pkg['name']} | {pkg['version']}\n"
                markdown += "\n</details>\n\n"

        log_handler = hass.data[DATA_CLOUD_LOG_HANDLER]
        logs = "\n".join(await log_handler.get_logs(hass))
        markdown += (
            "## Full logs\n\n"
            "<details><summary>Logs</summary>\n\n"
            "```logs\n"
            f"{logs}\n"
            "```\n\n"
            "</details>\n"
        )

        return markdown

    @require_admin
    async def get(self, request: web.Request) -> web.Response:
        """Download support package file."""

        hass = request.app[KEY_HASS]
        domain_health = await get_system_health_info(hass)

        hass_info = domain_health.pop("homeassistant", {})
        markdown = await self._generate_markdown(hass, hass_info, domain_health)

        return web.Response(
            body=markdown,
            content_type="text/markdown",
            headers={
                "Content-Disposition": 'attachment; filename="support_package.md"'
            },
        )


@callback
def _async_auto_login_controller(hass: HomeAssistant) -> AutoLoginController | None:
    """Return the controls of a retry loop that is still running."""
    controller = hass.data[DATA_PENDING_AUTO_LOGIN]
    return controller if controller is not None and controller.active else None


@callback
def _async_clear_pending_auto_login(hass: HomeAssistant) -> None:
    """Cancel and forget a pending auto-login, telling subscribers it is gone."""
    if (controller := hass.data[DATA_PENDING_AUTO_LOGIN]) is None:
        return

    hass.data[DATA_PENDING_AUTO_LOGIN] = None
    controller.cancel()
    async_dispatcher_send(hass, EVENT_CLOUD_EVENT, {"type": "auto_login_cancelled"})


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "cloud/remove_data"})
@websocket_api.async_response
async def websocket_cloud_remove_data(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request for account info.

    Async friendly.
    """
    cloud = hass.data[DATA_CLOUD]
    if cloud.is_logged_in:
        connection.send_message(
            websocket_api.error_message(
                msg["id"], "logged_in", "Can't remove data when logged in."
            )
        )
        return

    # Cancel first, so an auto-login cannot land while the data is being wiped.
    _async_clear_pending_auto_login(hass)

    await cloud.remove_data()
    await cloud.client.prefs.async_erase_config()

    connection.send_message(websocket_api.result_message(msg["id"]))


@websocket_api.websocket_command({probatio.Required("type"): "cloud/status"})
@websocket_api.async_response
async def websocket_cloud_status(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request for account info.

    Async friendly.
    """
    cloud = hass.data[DATA_CLOUD]
    data = await _account_data(hass, cloud)

    # Only admins are shown the email of a pending registration.
    if (
        not cloud.is_logged_in
        and connection.user.is_admin
        and (controller := hass.data[DATA_PENDING_AUTO_LOGIN])
    ):
        data["auto_login"] = {
            "email": controller.email,
            "failed": auto_login_failure_key(controller.failed_reason),
        }

    connection.send_message(websocket_api.result_message(msg["id"], data))


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "cloud/subscribe_events"})
@callback
def websocket_subscribe_cloud_events(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Subscribe to cloud events."""

    @callback
    def on_event(event: Mapping[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], event))

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(
        hass, EVENT_CLOUD_EVENT, on_event
    )
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {probatio.Required("type"): "cloud/attempt_auto_login_now"}
)
@callback
def websocket_attempt_auto_login_now(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Attempt a pending auto-login now instead of waiting for the backoff."""
    if (controller := _async_auto_login_controller(hass)) is None:
        connection.send_error(
            msg["id"],
            ERR_NOT_FOUND,
            "There is no pending auto-login.",
            translation_domain=DOMAIN,
            translation_key=_NO_PENDING_AUTO_LOGIN,
        )
        return

    controller.attempt_now()
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {probatio.Required("type"): "cloud/resend_auto_login_confirm"}
)
@websocket_api.async_response
@_ws_handle_cloud_errors
async def websocket_resend_auto_login_confirm(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Resend the confirmation email for a pending auto-login."""
    if (controller := _async_auto_login_controller(hass)) is None:
        connection.send_error(
            msg["id"],
            ERR_NOT_FOUND,
            "There is no pending auto-login.",
            translation_domain=DOMAIN,
            translation_key=_NO_PENDING_AUTO_LOGIN,
        )
        return

    async with asyncio.timeout(USER_REQUEST_TIMEOUT):
        await controller.resend()

    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "cloud/cancel_auto_login"})
@callback
def websocket_cancel_auto_login(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Cancel a pending auto-login after registration."""
    if hass.data[DATA_PENDING_AUTO_LOGIN] is None:
        connection.send_error(
            msg["id"],
            ERR_NOT_FOUND,
            "There is no pending auto-login.",
            translation_domain=DOMAIN,
            translation_key=_NO_PENDING_AUTO_LOGIN,
        )
        return

    _async_clear_pending_auto_login(hass)
    connection.send_result(msg["id"])


def _require_cloud_login(
    handler: Callable[
        [HomeAssistant, websocket_api.ActiveConnection, dict[str, Any]],
        None,
    ],
) -> Callable[
    [HomeAssistant, websocket_api.ActiveConnection, dict[str, Any]],
    None,
]:
    """Websocket decorator that requires cloud to be logged in."""

    @wraps(handler)
    def with_cloud_auth(
        hass: HomeAssistant,
        connection: websocket_api.ActiveConnection,
        msg: dict[str, Any],
    ) -> None:
        """Require to be logged into the cloud."""
        cloud = hass.data[DATA_CLOUD]
        if not cloud.is_logged_in:
            connection.send_message(
                websocket_api.error_message(
                    msg["id"], "not_logged_in", "You need to be logged in to the cloud."
                )
            )
            return

        handler(hass, connection, msg)

    return with_cloud_auth


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command({probatio.Required("type"): "cloud/subscription"})
@websocket_api.async_response
async def websocket_subscription(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request for account info."""
    cloud = hass.data[DATA_CLOUD]
    if (data := await async_subscription_info(cloud)) is None:
        connection.send_error(
            msg["id"], "request_failed", "Failed to request subscription"
        )
        return

    connection.send_result(msg["id"], data)
    async_manage_legacy_subscription_issue(hass, data)


def validate_language_voice(value: tuple[str, str]) -> tuple[str, str]:
    """Validate language and voice."""
    language, voice = value
    style: str | None
    voice, _, style = voice.partition(VOICE_STYLE_SEPERATOR)
    if not style:
        style = None
    if language not in TTS_VOICES:
        raise probatio.Invalid(f"Invalid language {language}")
    if voice not in (language_info := TTS_VOICES[language]):
        raise probatio.Invalid(f"Invalid voice {voice} for language {language}")
    voice_info = language_info[voice]
    if style and (
        isinstance(voice_info, str) or style not in voice_info.get("variants", [])
    ):
        raise probatio.Invalid(
            f"Invalid style {style} for voice {voice} in language {language}"
        )
    return value


async def async_update_prefs(
    cloud: Cloud[CloudClient], changes: dict[str, Any]
) -> None:
    """Save preferences and let the voice assistants apply them."""
    # An assistant config only applies a change after it is loaded
    if _ALEXA_PREFS & changes.keys():
        await cloud.client.get_alexa_config()
    if _GOOGLE_PREFS & changes.keys():
        await cloud.client.get_google_config()
    await cloud.client.prefs.async_update(**changes)


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "cloud/update_prefs",
        probatio.Optional(PREF_ALEXA_REPORT_STATE): bool,
        probatio.Optional(PREF_ENABLE_ALEXA): bool,
        probatio.Optional(PREF_ENABLE_CLOUD_ICE_SERVERS): bool,
        probatio.Optional(PREF_ENABLE_GOOGLE): bool,
        probatio.Optional(PREF_GOOGLE_REPORT_STATE): bool,
        probatio.Optional(PREF_GOOGLE_SECURE_DEVICES_PIN): probatio.Any(None, str),
        probatio.Optional(PREF_REMOTE_ALLOW_REMOTE_ENABLE): bool,
        probatio.Optional(PREF_TTS_DEFAULT_VOICE): probatio.All(
            probatio.Coerce(tuple), validate_language_voice
        ),
    }
)
@websocket_api.async_response
async def websocket_update_prefs(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request for account info."""
    cloud = hass.data[DATA_CLOUD]

    changes = dict(msg)
    changes.pop("id")
    changes.pop("type")

    # If we turn alexa linking on, validate that we can fetch access token
    if changes.get(PREF_ALEXA_REPORT_STATE):
        alexa_config = await cloud.client.get_alexa_config()
        try:
            async with asyncio.timeout(10):
                await alexa_config.async_get_access_token()
        except TimeoutError:
            connection.send_error(
                msg["id"], "alexa_timeout", "Timeout validating Alexa access token."
            )
            return
        except alexa_errors.NoTokenAvailable, alexa_errors.RequireRelink:
            connection.send_error(
                msg["id"],
                "alexa_relink",
                (
                    "Please go to the Alexa app and re-link the Home Assistant "
                    "skill and then try to enable state reporting."
                ),
            )
            await alexa_config.set_authorized(False)
            return

        await alexa_config.set_authorized(True)

    await async_update_prefs(cloud, changes)

    connection.send_message(websocket_api.result_message(msg["id"]))


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command(
    {probatio.Required("type"): "cloud/onboarding/postpone"}
)
@websocket_api.async_response
@_ws_handle_cloud_errors
async def websocket_cloud_onboarding_postpone(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request to postpone onboarding."""
    cloud = hass.data[DATA_CLOUD]
    postponed_until = (dt_util.utcnow() + timedelta(hours=24)).isoformat()
    await cloud.client.prefs.async_update(onboarding_postponed_until=postponed_until)
    connection.send_result(msg["id"], await _account_data(hass, cloud))


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "cloud/onboarding/complete",
        probatio.Required("items"): [probatio.In(ONBOARDING_ITEMS)],
    }
)
@websocket_api.async_response
@_ws_handle_cloud_errors
async def websocket_cloud_onboarding_complete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request to complete onboarding items."""
    cloud = hass.data[DATA_CLOUD]
    onboarded_items = list(cloud.client.prefs.onboarded_items)
    new_items = [item for item in msg["items"] if item not in onboarded_items]
    if new_items:
        onboarded_items.extend(dict.fromkeys(new_items))
        await cloud.client.prefs.async_update(onboarded_items=onboarded_items)
    connection.send_result(msg["id"], await _account_data(hass, cloud))


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "cloud/cloudhook/create",
        probatio.Required("webhook_id"): str,
    }
)
@websocket_api.async_response
@_ws_handle_cloud_errors
async def websocket_hook_create(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request for account info."""
    cloud = hass.data[DATA_CLOUD]
    hook = await cloud.cloudhooks.async_create(msg["webhook_id"], False)
    connection.send_message(websocket_api.result_message(msg["id"], hook))


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "cloud/cloudhook/delete",
        probatio.Required("webhook_id"): str,
    }
)
@websocket_api.async_response
@_ws_handle_cloud_errors
async def websocket_hook_delete(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request for account info."""
    cloud = hass.data[DATA_CLOUD]
    await cloud.cloudhooks.async_delete(msg["webhook_id"])
    connection.send_message(websocket_api.result_message(msg["id"]))


async def _account_data(
    hass: HomeAssistant, cloud: Cloud[CloudClient]
) -> dict[str, Any]:
    """Generate the auth data JSON response."""

    assert hass.config.api
    if not cloud.is_logged_in:
        return {
            "auto_login": None,
            "logged_in": False,
            "cloud": STATE_DISCONNECTED,
            "http_use_ssl": hass.config.api.use_ssl,
        }

    claims = cloud.claims
    client = cloud.client
    remote = cloud.remote

    alexa_config = await client.get_alexa_config()
    google_config = await client.get_google_config()

    # Load remote certificate
    if remote.certificate:
        certificate = attr.asdict(remote.certificate)
    else:
        certificate = None

    if cloud.iot.last_disconnect_reason:
        cloud_last_disconnect_reason = dataclasses.asdict(
            cloud.iot.last_disconnect_reason
        )
    else:
        cloud_last_disconnect_reason = None

    return {
        "alexa_entities": client.alexa_user_config["filter"].config,
        "alexa_registered": alexa_config.authorized,
        "auto_login": None,
        "cloud": cloud.iot.state,
        "cloud_last_disconnect_reason": cloud_last_disconnect_reason,
        "email": claims["email"],
        "google_entities": client.google_user_config["filter"].config,
        "google_registered": google_config.has_registered_user_agent,
        "google_local_connected": google_config.is_local_connected,
        "logged_in": True,
        "prefs": client.prefs.as_dict(),
        "onboarding_completed": client.prefs.onboarding_completed,
        "onboarding_postponed": client.prefs.onboarding_postponed,
        "remote_certificate": certificate,
        "remote_certificate_status": remote.certificate_status,
        "remote_connected": remote.is_connected,
        # The saved domain is used while the remote backend is not loaded
        "remote_domain": remote.instance_domain or client.prefs.remote_domain,
        "http_use_ssl": hass.config.api.use_ssl,
        "active_subscription": not cloud.subscription_expired,
    }


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command({"type": "cloud/remote/connect"})
@websocket_api.async_response
@_ws_handle_cloud_errors
async def websocket_remote_connect(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request for connect remote."""
    cloud = hass.data[DATA_CLOUD]
    await cloud.client.prefs.async_update(remote_enabled=True)
    connection.send_result(msg["id"], await _account_data(hass, cloud))


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command({"type": "cloud/remote/disconnect"})
@websocket_api.async_response
@_ws_handle_cloud_errors
async def websocket_remote_disconnect(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle request for disconnect remote."""
    cloud = hass.data[DATA_CLOUD]
    await cloud.client.prefs.async_update(remote_enabled=False)
    connection.send_result(msg["id"], await _account_data(hass, cloud))


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command(
    {
        "type": "cloud/google_assistant/entities/get",
        "entity_id": str,
    }
)
@websocket_api.async_response
@_ws_handle_cloud_errors
async def google_assistant_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Get data for a single google assistant entity."""
    cloud = hass.data[DATA_CLOUD]
    gconf = await cloud.client.get_google_config()
    entity_id: str = msg["entity_id"]
    state = hass.states.get(entity_id)

    if not state:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            f"{entity_id} unknown",
        )
        return

    entity = google_helpers.GoogleEntity(hass, gconf, state)
    if not entity.is_supported():
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_SUPPORTED,
            f"{entity_id} not supported by Google Home",
        )
        return

    assistant_options: Mapping[str, Any] = {}
    with suppress(HomeAssistantError, KeyError):
        settings = exposed_entities.async_get_entity_settings(hass, entity_id)
        assistant_options = settings[CLOUD_GOOGLE]

    result = {
        "entity_id": entity.entity_id,
        "traits": [trait.name for trait in entity.traits()],
        "might_2fa": entity.might_2fa_traits(),
        PREF_DISABLE_2FA: assistant_options.get(PREF_DISABLE_2FA),
    }

    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command({"type": "cloud/google_assistant/entities"})
@websocket_api.async_response
@_ws_handle_cloud_errors
async def google_assistant_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List all google assistant entities."""
    cloud = hass.data[DATA_CLOUD]
    gconf = await cloud.client.get_google_config()
    entities = google_helpers.async_get_entities(hass, gconf)

    result = [
        {
            "entity_id": entity.entity_id,
            "traits": [trait.name for trait in entity.traits()],
            "might_2fa": entity.might_2fa_traits(),
        }
        for entity in entities
    ]

    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command(
    {
        "type": "cloud/google_assistant/entities/update",
        "entity_id": str,
        probatio.Optional(PREF_DISABLE_2FA): bool,
    }
)
@websocket_api.async_response
@_ws_handle_cloud_errors
async def google_assistant_update(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update google assistant entity config."""
    entity_id: str = msg["entity_id"]

    assistant_options: Mapping[str, Any] = {}
    with suppress(HomeAssistantError, KeyError):
        settings = exposed_entities.async_get_entity_settings(hass, entity_id)
        assistant_options = settings[CLOUD_GOOGLE]

    disable_2fa = msg[PREF_DISABLE_2FA]
    if assistant_options.get(PREF_DISABLE_2FA) == disable_2fa:
        return

    exposed_entities.async_set_assistant_option(
        hass, CLOUD_GOOGLE, entity_id, PREF_DISABLE_2FA, disable_2fa
    )
    connection.send_result(msg["id"])


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command(
    {
        "type": "cloud/alexa/entities/get",
        "entity_id": str,
    }
)
@websocket_api.async_response
@_ws_handle_cloud_errors
async def alexa_get(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Get data for a single alexa entity."""
    entity_id: str = msg["entity_id"]

    if not entity_supported_by_alexa(hass, entity_id):
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_SUPPORTED,
            f"{entity_id} not supported by Alexa",
        )
        return

    connection.send_result(msg["id"])


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command({"type": "cloud/alexa/entities"})
@websocket_api.async_response
@_ws_handle_cloud_errors
async def alexa_list(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List all alexa entities."""
    cloud = hass.data[DATA_CLOUD]
    alexa_config = await cloud.client.get_alexa_config()
    entities = alexa_entities.async_get_entities(hass, alexa_config)

    result = [
        {
            "entity_id": entity.entity_id,
            "display_categories": entity.default_display_categories(),
            "interfaces": [ifc.name() for ifc in entity.interfaces()],
        }
        for entity in entities
    ]

    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@_require_cloud_login
@websocket_api.websocket_command({"type": "cloud/alexa/sync"})
@websocket_api.async_response
async def alexa_sync(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Sync with Alexa."""
    cloud = hass.data[DATA_CLOUD]
    alexa_config = await cloud.client.get_alexa_config()

    async with asyncio.timeout(10):
        try:
            success = await alexa_config.async_sync_entities()
        except alexa_errors.NoTokenAvailable:
            connection.send_error(
                msg["id"],
                "alexa_relink",
                "Please go to the Alexa app and re-link the Home Assistant skill.",
            )
            return

    if success:
        connection.send_result(msg["id"])
    else:
        connection.send_error(
            msg["id"], websocket_api.ERR_UNKNOWN_ERROR, "Unknown error"
        )


@websocket_api.websocket_command({"type": "cloud/tts/info"})
@callback
def tts_info(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Fetch available tts info."""
    result = []
    for language, voices in TTS_VOICES.items():
        for voice_id, voice_info in voices.items():
            if isinstance(voice_info, str):
                result.append((language, voice_id, voice_info))
                continue

            name = voice_info["name"]
            result.append((language, voice_id, name))
            result.extend(
                [
                    (
                        language,
                        f"{voice_id}{VOICE_STYLE_SEPERATOR}{variant}",
                        f"{name} ({variant})",
                    )
                    for variant in voice_info.get("variants", [])
                ]
            )

    connection.send_result(msg["id"], {"languages": result})


@websocket_api.websocket_command(
    {
        probatio.Required("type"): "cloud/webrtc/ice_servers",
    }
)
@_require_cloud_login
@callback
def websocket_webrtc_ice_servers(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Handle get WebRTC ICE servers websocket command."""
    connection.send_result(
        msg["id"],
        [server.to_dict() for server in hass.data[DATA_CLOUD].client.ice_servers],
    )
