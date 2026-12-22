"""Config flow for Android TV Remote integration."""

from asyncio import timeout
from collections.abc import Mapping
import logging
from typing import Any, override

from androidtvremote2 import (
    AndroidTVRemote,
    CannotConnect,
    ConnectionClosed,
    InvalidAuth,
)
import probatio

from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util.network import is_ipv4_address

from .const import (
    CONF_APP_ICON,
    CONF_APP_NAME,
    CONF_APPS,
    CONF_ENABLE_IME,
    CONF_WAKE_PORT,
    DOMAIN,
)
from .helpers import AndroidTVRemoteConfigEntry, create_api, get_enable_ime

_LOGGER = logging.getLogger(__name__)

APPS_NEW_ID = "add_new"
CONF_APP_DELETE = "app_delete"
CONF_APP_ID = "app_id"
_ZEROCONF_PROP_WAKE_PORT = "wp"

_EXAMPLE_APP_ID = "com.plexapp.android"
_EXAMPLE_APP_PLAY_STORE_URL = (
    f"https://play.google.com/store/apps/details?id={_EXAMPLE_APP_ID}"
)

STEP_PAIR_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required("pin"): str,
    }
)


def _parse_wake_port(properties: Mapping[str, str | None]) -> int | None:
    """Parse TCP wake port from the Zeroconf ``wp`` TXT property."""
    raw = properties.get(_ZEROCONF_PROP_WAKE_PORT)
    if not raw:
        return None
    try:
        port = int(raw.strip())
    except ValueError:
        return None
    return port if 1 <= port <= 65535 else None


class AndroidTVRemoteConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Android TV Remote."""

    VERSION = 1
    MINOR_VERSION = 2

    api: AndroidTVRemote
    host: str
    name: str
    mac: str
    wake_port: int | None = None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial and reconfigure step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self.host = user_input[CONF_HOST]
            api = create_api(self.hass, self.host, enable_ime=False)
            await api.async_generate_cert_if_missing()
            try:
                self.name, self.mac = await api.async_get_name_and_mac()
            except CannotConnect:
                # Likely invalid IP address or device is network unreachable. Stay
                # in the user step allowing the user to enter a different host.
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(format_mac(self.mac))
                if self.source == SOURCE_RECONFIGURE:
                    self._abort_if_unique_id_mismatch()
                    reconfigure_entry = self._get_reconfigure_entry()
                    data: dict[str, Any] = {
                        CONF_HOST: self.host,
                        CONF_NAME: self.name,
                        CONF_MAC: self.mac,
                    }
                    if CONF_WAKE_PORT in reconfigure_entry.data:
                        data[CONF_WAKE_PORT] = reconfigure_entry.data[CONF_WAKE_PORT]
                    return self.async_update_reload_and_abort(
                        reconfigure_entry,
                        data=data,
                    )
                self._abort_if_unique_id_configured(updates={CONF_HOST: self.host})
                try:
                    return await self._async_start_pair()
                except CannotConnect, ConnectionClosed:
                    errors["base"] = "cannot_connect"
        else:
            user_input = {}
        default_host = user_input.get(CONF_HOST, probatio.UNDEFINED)
        if self.source == SOURCE_RECONFIGURE:
            default_host = self._get_reconfigure_entry().data[CONF_HOST]
        # pylint: disable-next=home-assistant-step_id-match-method
        return self.async_show_form(
            step_id="reconfigure" if self.source == SOURCE_RECONFIGURE else "user",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_HOST, default=default_host): str}
            ),
            errors=errors,
        )

    async def _async_start_pair(self) -> ConfigFlowResult:
        """Start pairing with the Android TV.

        Navigate to the pair flow to enter the PIN shown on screen.
        """
        self.api = create_api(self.hass, self.host, enable_ime=False)
        await self.api.async_generate_cert_if_missing()
        await self.api.async_start_pairing()
        return await self.async_step_pair()

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the pair step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            pin = user_input["pin"]
            try:
                await self.api.async_finish_pairing(pin)
            except InvalidAuth:
                # Invalid PIN. Stay in the pair step allowing the user to enter
                # a different PIN.
                errors["base"] = "invalid_auth"
            except ConnectionClosed:
                # Either user canceled pairing on the Android TV itself (most common)
                # or device doesn't respond to the specified host (device was unplugged,
                # network was unplugged, or device got a new IP address).
                # Attempt to pair again.
                try:
                    return await self._async_start_pair()
                except CannotConnect, ConnectionClosed:
                    # Device doesn't respond to the specified host. Abort.
                    # If we are in the user flow we could go back
                    # to the user step to allow them to enter a
                    # new IP address but we cannot do that for the
                    # zeroconf flow. Simpler to abort for both.
                    return self.async_abort(reason="cannot_connect")
            else:
                if self.source == SOURCE_REAUTH:
                    return self.async_update_reload_and_abort(
                        self._get_reauth_entry(), reload_even_if_entry_is_unchanged=True
                    )

                data: dict[str, Any] = {
                    CONF_HOST: self.host,
                    CONF_NAME: self.name,
                    CONF_MAC: self.mac,
                }
                if self.wake_port is not None:
                    data[CONF_WAKE_PORT] = self.wake_port
                return self.async_create_entry(
                    title=self.name,
                    data=data,
                )
        return self.async_show_form(
            step_id="pair",
            data_schema=STEP_PAIR_DATA_SCHEMA,
            description_placeholders={"name": self.name},
            errors=errors,
        )

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle zeroconf discovery."""
        _LOGGER.debug("Android TV device found via zeroconf: %s", discovery_info)
        self.host = discovery_info.host
        self.name = discovery_info.name.removesuffix("._androidtvremote2._tcp.local.")
        if not (mac := discovery_info.properties.get("bt")):
            return self.async_abort(reason="cannot_connect")
        self.mac = mac
        self.wake_port = _parse_wake_port(discovery_info.properties)
        existing_config_entry = await self.async_set_unique_id(format_mac(mac))
        if existing_config_entry and existing_config_entry.source == SOURCE_IGNORE:
            return self.async_abort(reason="already_configured")
        # Sometimes, devices send an invalid zeroconf message with multiple addresses
        # and one of them, which could end up being in discovery_info.host, is from a
        # different device. If any of the discovery_info.ip_addresses matches the
        # existing host, don't update the host, unless the device at the new host
        # is this device: when a device gets a new IP address, its old address is
        # usually still cached, so it is listed next to the new one.
        if existing_config_entry and len(discovery_info.ip_addresses) > 1:
            existing_host = existing_config_entry.data[CONF_HOST]
            if (
                existing_host != self.host
                and existing_host
                in [str(ip_address) for ip_address in discovery_info.ip_addresses]
                and not await self._async_is_same_device(self.host)
            ):
                self.host = existing_host
        # Right after a reboot, a device can announce only its IPv6 address. Don't
        # replace a configured IPv4 host with it, since IPv6 may not be reachable
        # from Home Assistant.
        if (
            existing_config_entry
            and discovery_info.ip_address.version == 6
            and is_ipv4_address(existing_config_entry.data[CONF_HOST])
        ):
            existing_host = existing_config_entry.data[CONF_HOST]
            if existing_host != self.host and existing_host in [
                str(ip_address) for ip_address in discovery_info.ip_addresses
            ]:
                self.host = existing_config_entry.data[CONF_HOST]
        updates: dict[str, Any] = {CONF_HOST: self.host, CONF_NAME: self.name}
        if self.wake_port is not None:
            updates[CONF_WAKE_PORT] = self.wake_port
        self._abort_if_unique_id_configured(updates=updates)
        _LOGGER.debug("New Android TV device found via zeroconf: %s", self.name)
        self.context.update({"title_placeholders": {"name": self.name}})
        return await self.async_step_zeroconf_confirm()

    async def _async_is_same_device(self, host: str) -> bool:
        """Return whether the Android TV at host has this flow's MAC address."""
        api = create_api(self.hass, host, enable_ime=False)
        try:
            async with timeout(5.0):
                _, mac = await api.async_get_name_and_mac()
        except CannotConnect, InvalidAuth, TimeoutError:
            return False
        return format_mac(mac) == self.unique_id

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initiated by zeroconf."""
        if user_input is not None:
            try:
                return await self._async_start_pair()
            except CannotConnect, ConnectionClosed:
                # Device became network unreachable after discovery.
                # Abort and let discovery find it again later.
                return self.async_abort(reason="cannot_connect")
        return self.async_show_form(
            step_id="zeroconf_confirm",
            description_placeholders={"name": self.name},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle configuration by re-auth."""
        self.host = entry_data[CONF_HOST]
        self.name = entry_data[CONF_NAME]
        self.mac = entry_data[CONF_MAC]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                return await self._async_start_pair()
            except CannotConnect, ConnectionClosed:
                # Device is network unreachable. Abort.
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={"name": self.name},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration."""
        return await self.async_step_user(user_input)

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: AndroidTVRemoteConfigEntry,
    ) -> AndroidTVRemoteOptionsFlowHandler:
        """Create the options flow."""
        return AndroidTVRemoteOptionsFlowHandler(config_entry)


class AndroidTVRemoteOptionsFlowHandler(OptionsFlowWithReload):
    """Android TV Remote options flow."""

    def __init__(self, config_entry: AndroidTVRemoteConfigEntry) -> None:
        """Initialize options flow."""
        self._apps: dict[str, Any] = dict(config_entry.options.get(CONF_APPS, {}))
        self._conf_app_id: str | None = None

    @callback
    def _save_config(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Save the updated options."""
        new_data = {k: v for k, v in data.items() if k != CONF_APPS}
        if self._apps:
            new_data[CONF_APPS] = self._apps

        return self.async_create_entry(title="", data=new_data)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            if sel_app := user_input.get(CONF_APPS):
                return await self.async_step_apps(None, sel_app)
            return self._save_config(user_input)

        apps_list = {
            k: f"{v[CONF_APP_NAME]} ({k})" if CONF_APP_NAME in v else k
            for k, v in self._apps.items()
        }
        apps = [SelectOptionDict(value=APPS_NEW_ID, label="Add new")] + [
            SelectOptionDict(value=k, label=v) for k, v in apps_list.items()
        ]
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Optional(CONF_APPS): SelectSelector(
                        SelectSelectorConfig(
                            options=apps,
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key="apps",
                        )
                    ),
                    probatio.Required(
                        CONF_ENABLE_IME,
                        default=get_enable_ime(self.config_entry),
                    ): bool,
                }
            ),
        )

    async def async_step_apps(
        self, user_input: dict[str, Any] | None = None, app_id: str | None = None
    ) -> ConfigFlowResult:
        """Handle options flow for apps list."""
        if app_id is not None:
            self._conf_app_id = app_id if app_id != APPS_NEW_ID else None
            return self._async_apps_form(app_id)

        if user_input is not None:
            app_id = user_input.get(CONF_APP_ID, self._conf_app_id)
            if app_id:
                if user_input.get(CONF_APP_DELETE, False):
                    self._apps.pop(app_id)
                else:
                    self._apps[app_id] = {
                        CONF_APP_NAME: user_input.get(CONF_APP_NAME, ""),
                        CONF_APP_ICON: user_input.get(CONF_APP_ICON, ""),
                    }

        return await self.async_step_init()

    @callback
    def _async_apps_form(self, app_id: str) -> ConfigFlowResult:
        """Return configuration form for apps."""

        app_schema = {
            probatio.Optional(
                CONF_APP_NAME,
                description={
                    "suggested_value": self._apps[app_id].get(CONF_APP_NAME, "")
                    if app_id in self._apps
                    else ""
                },
            ): str,
            probatio.Optional(
                CONF_APP_ICON,
                description={
                    "suggested_value": self._apps[app_id].get(CONF_APP_ICON, "")
                    if app_id in self._apps
                    else ""
                },
            ): str,
        }
        if app_id == APPS_NEW_ID:
            data_schema = probatio.Schema(
                {**app_schema, probatio.Optional(CONF_APP_ID): str}
            )
        else:
            data_schema = probatio.Schema(
                {**app_schema, probatio.Optional(CONF_APP_DELETE, default=False): bool}
            )

        return self.async_show_form(
            step_id="apps",
            data_schema=data_schema,
            description_placeholders={
                "app_id": f"`{app_id}`" if app_id != APPS_NEW_ID else "",
                "example_app_id": _EXAMPLE_APP_ID,
                "example_app_play_store_url": _EXAMPLE_APP_PLAY_STORE_URL,
            },
        )
