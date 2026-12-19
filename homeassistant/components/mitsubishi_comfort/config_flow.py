"""Config flow for Mitsubishi Comfort integration."""

import asyncio
import logging
from typing import Any, override

from mitsubishi_comfort import DeviceInfo, MitsubishiCloudAccount
from mitsubishi_comfort.exceptions import AuthenticationError, DeviceConnectionError
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import CONF_ADDRESSES, CONF_CREDENTIALS, DISCOVERED_DEVICES, DOMAIN
from .helpers import build_credentials, is_fully_credentialed

_LOGGER = logging.getLogger(__name__)

USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_USERNAME): str,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
    }
)


class MitsubishiComfortConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle config flow for Mitsubishi Comfort."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        # Fields recovered by earlier attempts in this flow, replayed on retry:
        # the rate-limited Socket.IO password fetch may succeed on one attempt
        # and return nothing on the next, so no single attempt has to recover
        # everything.
        self._cached_credentials: dict[str, dict[str, str]] = {}
        self._cached_username: str | None = None
        self._user_input: dict[str, Any] = {}
        self._account: MitsubishiCloudAccount | None = None
        self._discover_task: asyncio.Task[dict[str, DeviceInfo]] | None = None
        self._errors: dict[str, str] = {}
        self._placeholders: dict[str, str] = {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user setup step."""
        if user_input is None:
            # The discovery outcome is set before the frontend reloads this
            # step, so it is kept until the next submission.
            return self._async_show_user_form(self._errors, self._placeholders)

        self._errors = {}
        self._placeholders = {}
        # The recovered fields belong to the account entered.
        if user_input[CONF_USERNAME] != self._cached_username:
            self._cached_username = user_input[CONF_USERNAME]
            self._cached_credentials = {}
        self._user_input = user_input
        return await self.async_step_discover()

    async def async_step_discover(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Log in and discover devices in the background.

        Fetching missing local passwords over Socket.IO can take a minute,
        longer than a proxy may keep the setup request open. Running it as a
        progress task keeps the request short, so the outcome reaches the user
        instead of a generic error from a dropped connection.
        """
        if self._discover_task is None:
            self._account = MitsubishiCloudAccount(
                self._user_input[CONF_USERNAME],
                self._user_input[CONF_PASSWORD],
                session=async_get_clientsession(self.hass),
            )
            self._discover_task = self.hass.async_create_task(
                self._async_discover(self._account), eager_start=False
            )
        if not self._discover_task.done():
            return self.async_show_progress(
                step_id="discover",
                progress_action="discover",
                progress_task=self._discover_task,
            )
        return self.async_show_progress_done(next_step_id="finish")

    async def _async_discover(
        self, account: MitsubishiCloudAccount
    ) -> dict[str, DeviceInfo]:
        """Log in to the cloud account and discover its devices."""
        await account.login()
        return await account.discover_devices(
            cached_credentials=self._cached_credentials
        )

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the entry from the discovery result, or report why not."""
        assert self._discover_task is not None
        assert self._account is not None
        task, self._discover_task = self._discover_task, None
        account, self._account = self._account, None

        try:
            devices = task.result()
        except AuthenticationError:
            return self._async_show_user_form({"base": "invalid_auth"})
        except DeviceConnectionError:
            return self._async_show_user_form({"base": "cannot_connect"})
        except Exception:
            _LOGGER.exception("Unexpected error discovering Mitsubishi Comfort devices")
            return self._async_show_user_form({"base": "unknown"})
        _LOGGER.debug("Discovered %d device(s)", len(devices))

        await self.async_set_unique_id(account.user_id)
        self._abort_if_unique_id_configured()

        # Persist the fields discovered here for async_setup_entry to replay
        # via discover_devices(cached_credentials=...): the slow, rate-limited
        # Socket.IO call then runs only for passwords still missing.
        credentials = build_credentials(devices)
        if credentials:
            self._cached_credentials = credentials
        if not devices:
            return self._async_show_user_form({"base": "no_devices"})

        # Devices the cloud returned no local password or cryptoSerial for
        # cannot be controlled locally, and retrying rarely recovers them.
        missing = sorted(
            info.label
            for info in devices.values()
            if not (info.password and info.crypto_serial)
        )
        if not any(is_fully_credentialed(info) for info in devices.values()):
            # The cache may hold partial (MAC-less) records setup cannot use;
            # creating the entry with nothing settable-up would load zero
            # devices without raising any repair.
            if len(missing) == len(devices):
                _LOGGER.warning(
                    "The Mitsubishi cloud returned no local-control credentials "
                    "for any device on this account: %s",
                    ", ".join(missing),
                )
                return self._async_show_user_form(
                    {"base": "missing_credentials"}, {"devices": ", ".join(missing)}
                )
            return self._async_show_user_form({"base": "no_usable_devices"})

        # The request finishing this flow waits for the entry's first setup;
        # hand it this discovery so it does not fetch missing passwords again.
        self.hass.data.setdefault(DISCOVERED_DEVICES, {})[account.user_id] = devices

        title = f"Mitsubishi Comfort ({self._user_input[CONF_USERNAME]})"
        data = {
            CONF_USERNAME: self._user_input[CONF_USERNAME],
            CONF_PASSWORD: self._user_input[CONF_PASSWORD],
            CONF_CREDENTIALS: credentials,
        }
        if missing:
            _LOGGER.warning(
                "The Mitsubishi cloud returned no local-control credentials for: %s",
                ", ".join(missing),
            )
            return self.async_create_entry(
                title=title,
                data=data,
                description="missing_credentials",
                description_placeholders={"devices": ", ".join(missing)},
            )
        return self.async_create_entry(title=title, data=data)

    @callback
    def _async_show_user_form(
        self,
        errors: dict[str, str],
        description_placeholders: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        """Show the user form, keeping the values already entered."""
        self._errors = errors
        self._placeholders = description_placeholders or {}
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, {CONF_USERNAME: self._user_input.get(CONF_USERNAME)}
            ),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    @override
    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle a registered device discovered on the local network via DHCP.

        The cloud API never returns a device's LAN IP, so DHCP discovery is the
        source of addresses. Each device is registered with its MAC during setup,
        so "registered_devices" discovery only fires for our own devices: record
        the IP on the owning entry and reload to set the device up or recover a
        changed IP.
        """
        mac = dr.format_mac(discovery_info.macaddress)
        devices = dr.async_get(self.hass).async_get_devices(
            connections={(dr.CONNECTION_NETWORK_MAC, mac)}
        )
        device_entry_ids = {device.config_entry_id for device in devices}
        entry = next(
            (
                entry
                for entry in self._async_current_entries(include_ignore=False)
                if entry.entry_id in device_entry_ids
            ),
            None,
        )
        if entry is None:
            return self.async_abort(reason="already_configured")

        addresses = entry.data.get(CONF_ADDRESSES, {})
        if addresses.get(mac) != discovery_info.ip:
            _LOGGER.debug("DHCP discovery resolved %s to %s", mac, discovery_info.ip)
            self.hass.config_entries.async_update_entry(
                entry,
                data={
                    **entry.data,
                    CONF_ADDRESSES: {**addresses, mac: discovery_info.ip},
                },
            )
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason="already_configured")
