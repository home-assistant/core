"""The Diagnostics integration."""

from collections.abc import Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
from http import HTTPStatus
import json
import logging
from typing import Any, Protocol

from aiohttp import web
import probatio

from homeassistant.components import http, websocket_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    integration_platform,
    issue_registry as ir,
)
from homeassistant.helpers.json import (
    ExtendedJSONEncoder,
    find_paths_unserializable_data,
)
from homeassistant.helpers.system_info import async_get_system_info
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import (
    Manifest,
    async_get_custom_components,
    async_get_integration,
)
from homeassistant.setup import async_get_domain_setup_times
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.json import format_unserializable_data

from .const import DOMAIN, REDACTED, DiagnosticsSubType, DiagnosticsType
from .util import async_redact_data, device_entry_as_dict, entity_entry_as_dict

__all__ = [
    "DOMAIN",
    "REDACTED",
    "async_redact_data",
    "device_entry_as_dict",
    "entity_entry_as_dict",
]

_LOGGER = logging.getLogger(__name__)


CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)
_DIAGNOSTICS_DATA: HassKey[DiagnosticsData] = HassKey(DOMAIN)


@dataclass(slots=True)
class DiagnosticsPlatformData:
    """Diagnostic platform data."""

    config_entry_diagnostics: (
        Callable[[HomeAssistant, ConfigEntry], Coroutine[Any, Any, Mapping[str, Any]]]
        | None
    )
    device_diagnostics: (
        Callable[
            [HomeAssistant, ConfigEntry, dr.AnyDeviceEntry],
            Coroutine[Any, Any, Mapping[str, Any]],
        ]
        | None
    )
    issue_keys_to_redact: Iterable[str] | None


@dataclass(slots=True)
class DiagnosticsData:
    """Diagnostic data."""

    platforms: dict[str, DiagnosticsPlatformData] = field(default_factory=dict)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Diagnostics integration."""
    hass.data[_DIAGNOSTICS_DATA] = DiagnosticsData()

    await integration_platform.async_process_integration_platforms(
        hass, DOMAIN, _register_diagnostics_platform
    )

    websocket_api.async_register_command(hass, handle_info)
    websocket_api.async_register_command(hass, handle_get)
    hass.http.register_view(DownloadDiagnosticsView)

    return True


class DiagnosticsProtocol(Protocol):
    """Define the format that diagnostics platforms can have."""

    # Keys to redact in the data and translation placeholders of exported issues
    ISSUE_KEYS_TO_REDACT: Iterable[str]

    async def async_get_config_entry_diagnostics(
        self, hass: HomeAssistant, config_entry: ConfigEntry
    ) -> Mapping[str, Any]:
        """Return diagnostics for a config entry."""

    async def async_get_device_diagnostics(
        self, hass: HomeAssistant, config_entry: ConfigEntry, device: dr.AnyDeviceEntry
    ) -> Mapping[str, Any]:
        """Return diagnostics for a device.

        Only integrations that register child devices can receive a child device.
        """


@callback
def _register_diagnostics_platform(
    hass: HomeAssistant, integration_domain: str, platform: DiagnosticsProtocol
) -> None:
    """Register a diagnostics platform."""
    diagnostics_data = hass.data[_DIAGNOSTICS_DATA]
    diagnostics_data.platforms[integration_domain] = DiagnosticsPlatformData(
        getattr(platform, "async_get_config_entry_diagnostics", None),
        getattr(platform, "async_get_device_diagnostics", None),
        getattr(platform, "ISSUE_KEYS_TO_REDACT", None),
    )


@callback
def _async_get_platforms(hass: HomeAssistant) -> dict[str, DiagnosticsPlatformData]:
    """Return the platforms, with remote ones instead of their local code."""
    platforms = hass.data[_DIAGNOSTICS_DATA].platforms
    if (router := hass.config_entries.router) is None:
        return platforms
    return platforms | {
        domain: DiagnosticsPlatformData(
            router.async_get_diagnostics if supports_entry else None,
            router.async_get_diagnostics if supports_device else None,
            issue_keys_to_redact,
        )
        for domain, (
            supports_entry,
            supports_device,
            issue_keys_to_redact,
        ) in router.async_get_diagnostics_support().items()
    }


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "diagnostics/list"})
@callback
def handle_info(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """List all possible diagnostic handlers."""
    result = [
        {
            "domain": domain,
            "handlers": {
                DiagnosticsType.CONFIG_ENTRY: info.config_entry_diagnostics is not None,
                DiagnosticsSubType.DEVICE: info.device_diagnostics is not None,
            },
        }
        for domain, info in _async_get_platforms(hass).items()
    ]
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "diagnostics/get",
        probatio.Required("domain"): str,
    }
)
@callback
def handle_get(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """List all diagnostic handlers for a domain."""
    domain = msg["domain"]

    if (info := _async_get_platforms(hass).get(domain)) is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Domain not supported"
        )
        return

    connection.send_result(
        msg["id"],
        {
            "domain": domain,
            "handlers": {
                DiagnosticsType.CONFIG_ENTRY: info.config_entry_diagnostics is not None,
                DiagnosticsSubType.DEVICE: info.device_diagnostics is not None,
            },
        },
    )


@callback
def async_format_manifest(manifest: Manifest) -> Manifest:
    """Format manifest for diagnostics.

    Remove the @ from codeowners so that
    when users download the diagnostics and paste
    the codeowners into the repository, it will
    not notify the users in the codeowners file.
    """
    manifest_copy = manifest.copy()
    if "codeowners" in manifest_copy:
        manifest_copy["codeowners"] = [
            codeowner.lstrip("@") for codeowner in manifest_copy["codeowners"]
        ]
    return manifest_copy


@callback
def _async_get_issues(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    issue_keys_to_redact: Iterable[str] | None,
) -> list[dict[str, Any]]:
    """Return the issues of a config entry, redacted by its diagnostics platform."""
    data_issues: list[dict[str, Any]] = []
    for (issue_domain, _), issue in ir.async_get(hass).issues.items():
        if issue_domain != config_entry.domain:
            continue
        if issue.config_entry_id not in (None, config_entry.entry_id):
            continue
        issue_data = issue.to_json()
        if issue_keys_to_redact is not None:
            for key in ("data", "translation_placeholders"):
                if key in issue_data:
                    issue_data[key] = async_redact_data(
                        issue_data[key], issue_keys_to_redact
                    )
        data_issues.append(issue_data)
    return data_issues


async def _async_get_payload(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    data_issues: list[dict[str, Any]] | None,
    domain: str,
) -> dict[str, Any]:
    """Return the diagnostics with info about the system and the integration."""
    hass_sys_info = await async_get_system_info(hass)
    hass_sys_info["run_as_root"] = hass_sys_info["user"] == "root"
    del hass_sys_info["user"]

    integration = await async_get_integration(hass, domain)
    custom_components = {}
    all_custom_components = await async_get_custom_components(hass)
    for cc_domain, cc_obj in all_custom_components.items():
        custom_components[cc_domain] = {
            "documentation": cc_obj.documentation,
            "version": cc_obj.version,
            "requirements": cc_obj.requirements,
        }
    payload = {
        "home_assistant": hass_sys_info,
        "custom_components": custom_components,
        "integration_manifest": async_format_manifest(integration.manifest),
        "setup_times": async_get_domain_setup_times(hass, domain),
        "data": data,
    }
    if data_issues is not None:
        payload["issues"] = data_issues
    return payload


async def _async_get_json_file_response(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    data_issues: list[dict[str, Any]] | None,
    filename: str,
    domain: str,
    d_id: str,
    sub_id: str | None = None,
) -> web.Response:
    """Return JSON file from dictionary."""
    payload = await _async_get_payload(hass, data, data_issues, domain)
    try:
        json_data = json.dumps(payload, indent=2, cls=ExtendedJSONEncoder)
    except TypeError:
        _LOGGER.error(
            "Failed to serialize to JSON: %s/%s%s. Bad data at %s",
            DiagnosticsType.CONFIG_ENTRY.value,
            d_id,
            f"/{DiagnosticsSubType.DEVICE.value}/{sub_id}"
            if sub_id is not None
            else "",
            format_unserializable_data(find_paths_unserializable_data(payload)),
        )
        return web.Response(status=HTTPStatus.INTERNAL_SERVER_ERROR)

    return web.Response(
        body=json_data,
        content_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}.json"'},
    )


class DownloadDiagnosticsView(http.HomeAssistantView):
    """Download diagnostics view."""

    url = "/api/diagnostics/{d_type}/{d_id}"
    extra_urls = ["/api/diagnostics/{d_type}/{d_id}/{sub_type}/{sub_id}"]
    name = "api:diagnostics"

    @http.require_admin
    async def get(
        self,
        request: web.Request,
        d_type: str,
        d_id: str,
        sub_type: str | None = None,
        sub_id: str | None = None,
    ) -> web.Response:
        """Download diagnostics."""
        # Validate d_type and sub_type
        try:
            DiagnosticsType(d_type)
        except ValueError:
            return web.Response(status=HTTPStatus.BAD_REQUEST)

        if sub_type is not None:
            try:
                DiagnosticsSubType(sub_type)
            except ValueError:
                return web.Response(status=HTTPStatus.BAD_REQUEST)

        device_diagnostics = sub_type is not None

        hass = request.app[http.KEY_HASS]

        if (config_entry := hass.config_entries.async_get_entry(d_id)) is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)

        if (info := _async_get_platforms(hass).get(config_entry.domain)) is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)

        filename = f"{config_entry.domain}-{config_entry.entry_id}"

        data_issues = _async_get_issues(hass, config_entry, info.issue_keys_to_redact)

        if not device_diagnostics:
            # Config entry diagnostics
            if info.config_entry_diagnostics is None:
                return web.Response(status=HTTPStatus.NOT_FOUND)
            data = await info.config_entry_diagnostics(hass, config_entry)
            filename = f"{DiagnosticsType.CONFIG_ENTRY}-{filename}"
            return await _async_get_json_file_response(
                hass, data, data_issues, filename, config_entry.domain, d_id
            )

        # Device diagnostics
        dev_reg = dr.async_get(hass)
        if sub_id is None:
            return web.Response(status=HTTPStatus.BAD_REQUEST)

        # Reject unknown and composite device which spans multiple config entries and
        # has no single owner; not supported.
        if (
            device := dev_reg.async_get(sub_id, include_composite_devices=False)
        ) is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)

        # Reject a device not owned by this config entry; without this a foreign
        # (possibly child) device would be handed to the integration's handler.
        if device.config_entry_id != config_entry.entry_id:
            return web.Response(status=HTTPStatus.NOT_FOUND)

        filename += f"-{device.name}-{device.id}"

        if info.device_diagnostics is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)

        data = await info.device_diagnostics(hass, config_entry, device)
        return await _async_get_json_file_response(
            hass, data, data_issues, filename, config_entry.domain, d_id, sub_id
        )
