"""Config flow for JustNimbus integration."""

import asyncio
from collections.abc import Mapping
import ipaddress
import itertools
import logging
import socket
from typing import Any, Final, override

import justnimbus
import probatio

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_HOST,
    CONF_PORT,
    MAX_LENGTH_STATE_STATE,
)
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.typing import Undefined
from homeassistant.util.hass_dict import HassKey

from .const import CONF_ZIP_CODE, DOMAIN
from .coordinator import JustNimbusConfigEntry

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORT: Final = 1883
DNS_LOOKUP_TIMEOUT: Final = 2.0
MAX_HOSTNAME_LENGTH: Final = 253
_DHCP_LATEST_DISCOVERIES: Final[HassKey[dict[str, tuple[int, str]]]] = HassKey(
    f"{DOMAIN}_dhcp_latest_discoveries"
)
_DHCP_SEQUENCE: Final = itertools.count(1)

STEP_CLOUD_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_CLIENT_ID): cv.string,
        probatio.Required(CONF_ZIP_CODE): cv.string,
    },
)

STEP_RECONFIGURE_CLOUD_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_ZIP_CODE): cv.string,
    },
)

STEP_LOCAL_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): probatio.All(
            cv.string, probatio.Length(min=1, max=MAX_HOSTNAME_LENGTH)
        ),
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
    },
)


def _cloud_unique_id(client_id: str, zip_code: str) -> str:
    """Build the config entry unique ID for a cloud entry."""
    return f"{client_id}{zip_code}"


def _normalize_host(host: str) -> str:
    """Normalize a local hostname or IP address for comparison and storage."""
    return host.strip().rstrip(".").lower()


def _local_entry_title(host: str) -> str:
    """Build the default config entry title for a local entry."""
    return f"JustNimbus ({host})"


def _is_ip_address(host: str) -> bool:
    """Return True if host is a literal IP address."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


class JustNimbusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for JustNimbus."""

    VERSION = 1

    _discovered_host: str

    async def _async_validate_local(self, host: str, port: int) -> dict[str, str]:
        """Validate connectivity to a local JustNimbus MQTT broker."""
        try:
            client = justnimbus.JustNimbusLocalClient(
                host=host,
                port=port,
                max_payload_bytes=MAX_LENGTH_STATE_STATE,
            )
        except ValueError:
            return {"base": "cannot_connect"}

        try:
            await client.validate_connection()
        except justnimbus.JustNimbusConnectionError:
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return {"base": "unknown"}
        return {}

    async def _async_validate_cloud(
        self, client_id: str, zip_code: str
    ) -> dict[str, str]:
        """Validate credentials against the JustNimbus cloud API."""
        client = justnimbus.JustNimbusClient(client_id=client_id, zip_code=zip_code)
        try:
            await self.hass.async_add_executor_job(client.get_data)
        except justnimbus.InvalidClientID:
            return {"base": "invalid_auth"}
        except justnimbus.JustNimbusError:
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected exception")
            return {"base": "unknown"}
        return {}

    async def _async_handle_local_step(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
        reconfigure_entry: JustNimbusConfigEntry | None = None,
    ) -> ConfigFlowResult:
        """Handle local MQTT setup and reconfiguration."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = _normalize_host(user_input[CONF_HOST])
            port = user_input[CONF_PORT]
            data = {CONF_HOST: host, CONF_PORT: port}
            self._async_abort_entries_match(data)

            errors = await self._async_validate_local(host, port)
            if not errors:
                self._async_abort_entries_match(data)
                if reconfigure_entry is None:
                    return self.async_create_entry(
                        title=_local_entry_title(host),
                        data=data,
                    )
                title = (
                    _local_entry_title(host)
                    if reconfigure_entry.title
                    == _local_entry_title(reconfigure_entry.data[CONF_HOST])
                    else reconfigure_entry.title
                )
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    title=title,
                    data_updates=data,
                    unique_id=(
                        None if host != reconfigure_entry.data[CONF_HOST] else Undefined
                    ),
                )

        suggested_values = (
            user_input
            if user_input is not None or reconfigure_entry is None
            else reconfigure_entry.data
        )
        # pylint: disable-next=home-assistant-step_id-match-method  # shared helper for local and reconfigure_local
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                STEP_LOCAL_DATA_SCHEMA, suggested_values
            ),
            errors=errors,
        )

    async def _async_host_resolves_to_ip(self, hostname: str, ip_address: str) -> bool:
        """Return True if hostname resolves to ip_address."""
        try:
            async with asyncio.timeout(DNS_LOOKUP_TIMEOUT):
                infos = await self.hass.loop.getaddrinfo(
                    hostname, None, type=socket.SOCK_STREAM
                )
        except OSError, TimeoutError:
            return False

        return any(_normalize_host(str(info[4][0])) == ip_address for info in infos)

    async def _async_abort_if_local_host_configured(self, host: str) -> None:
        """Abort if a local entry is already configured for this IP or hostname."""
        checked_hosts: set[tuple[str, str]] = set()
        while True:
            self._async_abort_entries_match({CONF_HOST: host, CONF_PORT: DEFAULT_PORT})
            pending = [
                (entry.entry_id, entry_host)
                for entry in self._async_current_entries(include_ignore=False)
                if entry.data.get(CONF_PORT) == DEFAULT_PORT
                and not _is_ip_address(entry_host := entry.data[CONF_HOST])
                and (entry.entry_id, entry_host) not in checked_hosts
            ]
            if not pending:
                return
            for entry_id, entry_host in pending:
                checked_hosts.add((entry_id, entry_host))
                if await self._async_host_resolves_to_ip(entry_host, host):
                    raise AbortFlow("already_configured")

    @override
    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle DHCP discovery."""
        unique_id = format_mac(discovery_info.macaddress)
        await self.async_set_unique_id(unique_id, raise_on_progress=False)
        host = _normalize_host(discovery_info.ip)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})

        latest_discoveries = self.hass.data.setdefault(_DHCP_LATEST_DISCOVERIES, {})
        if (
            self._async_in_progress(
                include_uninitialized=True,
                match_context={"unique_id": unique_id},
            )
            and (latest := latest_discoveries.get(unique_id)) is not None
            and latest[1] == host
        ):
            return self.async_abort(reason="already_in_progress")

        sequence = next(_DHCP_SEQUENCE)
        latest_discoveries[unique_id] = (sequence, host)
        self.context["title_placeholders"] = {"host": host}
        await self._async_abort_if_local_host_configured(host)

        errors = await self._async_validate_local(host, DEFAULT_PORT)
        if errors:
            return self.async_abort(reason=errors["base"])

        await self._async_abort_if_local_host_configured(host)
        if latest_discoveries.get(unique_id) != (sequence, host):
            return self.async_abort(reason="already_in_progress")

        self._abort_if_unique_id_configured(updates={CONF_HOST: host})

        for flow in self._async_in_progress(
            include_uninitialized=True,
            match_context={"unique_id": unique_id},
        ):
            self.hass.config_entries.flow.async_abort(flow["flow_id"])

        self._discovered_host = host

        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm DHCP discovery."""
        if user_input is not None:
            await self._async_abort_if_local_host_configured(self._discovered_host)
            self._abort_if_unique_id_configured(
                updates={CONF_HOST: self._discovered_host}
            )
            return self.async_create_entry(
                title=_local_entry_title(self._discovered_host),
                data={CONF_HOST: self._discovered_host, CONF_PORT: DEFAULT_PORT},
            )

        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={"host": self._discovered_host},
        )

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        return self.async_show_menu(
            step_id="user",
            menu_options=["local", "cloud"],
        )

    async def async_step_local(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle local MQTT setup."""
        return await self._async_handle_local_step("local", user_input)

    async def async_step_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle cloud API setup and reauthentication."""
        errors: dict[str, str] = {}

        if user_input is not None:
            unique_id = _cloud_unique_id(
                user_input[CONF_CLIENT_ID], user_input[CONF_ZIP_CODE]
            )
            await self.async_set_unique_id(unique_id=unique_id)
            if self.source != SOURCE_REAUTH:
                self._abort_if_unique_id_configured()

            errors = await self._async_validate_cloud(
                user_input[CONF_CLIENT_ID], user_input[CONF_ZIP_CODE]
            )
            if not errors:
                if self.source != SOURCE_REAUTH:
                    return self.async_create_entry(title="JustNimbus", data=user_input)
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(), data=user_input, unique_id=unique_id
                )

        return self.async_show_form(
            step_id="cloud",
            data_schema=self.add_suggested_values_to_schema(
                STEP_CLOUD_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Perform reauth upon an API authentication error."""
        return await self.async_step_cloud()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration."""
        if CONF_HOST in self._get_reconfigure_entry().data:
            return await self.async_step_reconfigure_local(user_input)
        return await self.async_step_reconfigure_cloud(user_input)

    async def async_step_reconfigure_local(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of a local MQTT entry."""
        return await self._async_handle_local_step(
            "reconfigure_local", user_input, self._get_reconfigure_entry()
        )

    async def async_step_reconfigure_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of a cloud API entry."""
        reconfigure_entry = self._get_reconfigure_entry()
        client_id = reconfigure_entry.data[CONF_CLIENT_ID]
        errors: dict[str, str] = {}

        if user_input is not None:
            zip_code = user_input[CONF_ZIP_CODE]
            errors = await self._async_validate_cloud(client_id, zip_code)
            if not errors:
                unique_id = _cloud_unique_id(client_id, zip_code)
                if unique_id != reconfigure_entry.unique_id:
                    await self.async_set_unique_id(unique_id=unique_id)
                    self._abort_if_unique_id_configured()
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    data_updates={CONF_ZIP_CODE: zip_code},
                    unique_id=unique_id,
                )

        return self.async_show_form(
            step_id="reconfigure_cloud",
            data_schema=self.add_suggested_values_to_schema(
                STEP_RECONFIGURE_CLOUD_DATA_SCHEMA,
                user_input or reconfigure_entry.data,
            ),
            description_placeholders={"client_id": client_id},
            errors=errors,
        )
