"""Config flow to configure Xiaomi Miio."""

import asyncio
from collections import Counter
from collections.abc import Mapping
import logging
from re import search
from typing import Any, override

from aiohttp import ClientSession
from micloud import MiCloud
from micloud.micloudexception import MiCloudAccessDenied
import probatio
from xiaomi_cloud_qr import (
    Account,
    CannotConnect,
    QrCode,
    QrExpired,
    QrLogin,
    XiaomiCloudError,
    get_devices,
)

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_DEVICE, CONF_HOST, CONF_MAC, CONF_MODEL, CONF_TOKEN
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    CONF_CLOUD_COUNTRY,
    CONF_CLOUD_PASSWORD,
    CONF_CLOUD_SUBDEVICES,
    CONF_CLOUD_USERNAME,
    CONF_FLOW_TYPE,
    CONF_GATEWAY,
    CONF_MANUAL,
    DEFAULT_CLOUD_COUNTRY,
    DOMAIN,
    MODELS_ALL,
    MODELS_ALL_DEVICES,
    MODELS_GATEWAY,
    SERVER_COUNTRY_CODES,
    AuthException,
    SetupException,
)
from .device import ConnectXiaomiDevice
from .typing import XiaomiMiioConfigEntry

_LOGGER = logging.getLogger(__name__)

DEVICE_SETTINGS = {
    probatio.Required(probatio.Secret(CONF_TOKEN)): probatio.All(
        str, probatio.Length(min=32, max=32)
    ),
}
DEVICE_CONFIG = probatio.Schema({probatio.Required(CONF_HOST): str}).extend(
    DEVICE_SETTINGS
)
DEVICE_MODEL_CONFIG = probatio.Schema(
    {probatio.Required(CONF_MODEL): probatio.In(MODELS_ALL)}
)
DEVICE_CLOUD_CONFIG = probatio.Schema(
    {
        probatio.Optional(CONF_CLOUD_USERNAME): str,
        probatio.Optional(probatio.Secret(CONF_CLOUD_PASSWORD)): str,
        probatio.Optional(
            CONF_CLOUD_COUNTRY, default=DEFAULT_CLOUD_COUNTRY
        ): probatio.In(SERVER_COUNTRY_CODES),
        probatio.Optional(CONF_MANUAL, default=False): bool,
    }
)

CLOUD_STEP_PLACEHOLDERS = {
    "country_servers_url": "https://www.openhab.org/addons/bindings/miio/#country-servers",
}

# How long to wait for the approval after the user submits the QR code form
QR_APPROVAL_TIMEOUT = 10


class OptionsFlowHandler(OptionsFlowWithReload):
    """Options for the component."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors = {}
        if user_input is not None:
            use_cloud = user_input.get(CONF_CLOUD_SUBDEVICES, False)
            cloud_username = self.config_entry.data.get(CONF_CLOUD_USERNAME)
            cloud_password = self.config_entry.data.get(CONF_CLOUD_PASSWORD)
            cloud_country = self.config_entry.data.get(CONF_CLOUD_COUNTRY)

            if use_cloud and (
                not cloud_username or not cloud_password or not cloud_country
            ):
                errors["base"] = "cloud_credentials_incomplete"
                self.config_entry.async_start_reauth(self.hass)

            if not errors:
                return self.async_create_entry(title="", data=user_input)

        settings_schema = probatio.Schema(
            {
                probatio.Optional(
                    CONF_CLOUD_SUBDEVICES,
                    default=self.config_entry.options.get(CONF_CLOUD_SUBDEVICES, False),
                ): bool
            }
        )

        return self.async_show_form(
            step_id="init", data_schema=settings_schema, errors=errors
        )


class XiaomiMiioFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a Xiaomi Miio config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize."""
        self.host: str | None = None
        self.mac: str | None = None
        self.token = None
        self.model = None
        self.name = None
        self.cloud_username = None
        self.cloud_password = None
        self.cloud_country = None
        self.cloud_devices: dict[str, dict[str, Any]] = {}
        self._qr_session: ClientSession | None = None
        self._qr_code: QrCode | None = None
        self._qr_finished = False
        self._qr_lock = asyncio.Lock()
        self._removed = False
        self._qr_task: asyncio.Task[Account] | None = None

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: XiaomiMiioConfigEntry,
    ) -> OptionsFlowHandler:
        """Get the options flow."""
        return OptionsFlowHandler()

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Perform reauth upon an authentication error or missing cloud credentials."""
        self.host = entry_data[CONF_HOST]
        self.token = entry_data[CONF_TOKEN]
        self.mac = entry_data[CONF_MAC]
        self.model = entry_data.get(CONF_MODEL)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dialog that informs the user that reauth is required."""
        if user_input is not None:
            # The subdevices of gateways need the account credentials themselves.
            # Without a MAC address the device can't be told apart in the account.
            if (
                self.mac is None
                or self._get_reauth_entry().data[CONF_FLOW_TYPE] == CONF_GATEWAY
            ):
                return await self.async_step_cloud()
            return await self.async_step_login_method()
        return self.async_show_form(step_id="reauth_confirm")

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        return await self.async_step_login_method()

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle zeroconf discovery."""
        name = discovery_info.name
        self.host = discovery_info.host
        self.mac = discovery_info.properties.get("mac")
        if self.mac is None:
            poch = discovery_info.properties.get("poch", "")
            if (result := search(r"mac=\w+", poch)) is not None:
                self.mac = result.group(0).split("=")[1]

        if not name or not self.host or not self.mac:
            return self.async_abort(reason="not_xiaomi_miio")

        self.mac = format_mac(self.mac)

        # Check which device is discovered.
        for gateway_model in MODELS_GATEWAY:
            if name.startswith(gateway_model.replace(".", "-")):
                unique_id = self.mac
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured({CONF_HOST: self.host})

                self.context.update(
                    {"title_placeholders": {"name": f"Gateway {self.host}"}}
                )

                return await self.async_step_cloud()

        for device_model in MODELS_ALL_DEVICES:
            if name.startswith(device_model.replace(".", "-")):
                unique_id = self.mac
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured({CONF_HOST: self.host})

                self.context.update(
                    {"title_placeholders": {"name": f"{device_model} {self.host}"}}
                )

                return await self.async_step_login_method()

        # Discovered device is not yet supported
        _LOGGER.debug(
            "Not yet supported Xiaomi Miio device '%s' discovered with host %s",
            name,
            self.host,
        )
        return self.async_abort(reason="not_xiaomi_miio")

    async def async_step_login_method(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how to get the token of the device."""
        return self.async_show_menu(
            step_id="login_method", menu_options=["qr", "cloud"]
        )

    @callback
    @override
    def async_remove(self) -> None:
        """Stop waiting for the QR code login when the flow ends."""
        self._removed = True
        self._stop_qr_login()

    @callback
    def _stop_qr_login(self) -> None:
        """Forget the QR code, as it works only once."""
        if self._qr_task is not None:
            self._qr_task.cancel()
            self._qr_task = None
        if self._qr_session is not None:
            self._qr_session.detach()
            self._qr_session = None
        self._qr_code = None

    async def _async_get_qr_devices(
        self, session: ClientSession, account: Account
    ) -> list[dict[str, Any]]:
        """Return the devices of the account that can be set up with their token.

        Gateways are left out: they need the credentials for their subdevices.
        """
        return [
            {
                "name": device.name,
                "model": device.model,
                "localip": device.host,
                "mac": device.mac,
                "token": device.token,
            }
            for device in await get_devices(session, account)
            if device.host
            and device.mac
            and device.token
            and not device.parent_id
            and device.model.startswith(tuple(MODELS_ALL_DEVICES))
        ]

    async def async_step_qr(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Log in with a QR code approved in the Xiaomi Home app."""
        # A QR code works only once, so submissions are handled one by one
        async with self._qr_lock:
            if self._removed or self._qr_finished:
                # Another submission already ended the flow or moved it on
                raise UnknownFlow
            return await self._async_handle_qr(user_input)

    async def _async_handle_qr(
        self, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Handle one submission of the QR code form."""
        errors: dict[str, str] = {}
        if user_input is not None and self._qr_task and self._qr_session:
            task = self._qr_task
            await asyncio.wait({task}, timeout=QR_APPROVAL_TIMEOUT)
            if self._removed:
                return self.async_abort(reason="unknown")
            if not task.done():
                errors["base"] = "qr_not_approved"
            else:
                # Released below, also when the flow is removed meanwhile
                session, self._qr_session = self._qr_session, None
                try:
                    devices = await self._async_get_qr_devices(session, task.result())
                except QrExpired:
                    errors["base"] = "qr_expired"
                except CannotConnect:
                    errors["base"] = "cannot_connect"
                except XiaomiCloudError:
                    errors["base"] = "qr_login_error"
                except Exception:
                    _LOGGER.exception("Unexpected exception in QR code login")
                    return self.async_abort(reason="unknown")
                else:
                    if not devices:
                        errors["base"] = "cloud_no_devices"
                    elif self.mac is not None:
                        # Only the device that was discovered or is reauthenticated
                        mac = format_mac(self.mac)
                        devices = [d for d in devices if format_mac(d["mac"]) == mac]
                        if not devices:
                            errors["base"] = "qr_device_not_found"
                finally:
                    # Also when cancelled, so that the next submission gets a new code
                    session.detach()
                    self._stop_qr_login()
                if self._removed:
                    return self.async_abort(reason="unknown")
                if not errors:
                    result = await self._async_set_up_qr_device(devices)
                    # When the flow ends here instead, it can still be interrupted
                    # while the entry is added, and has to stay usable
                    self._qr_finished = result["type"] is FlowResultType.FORM
                    return result

        if self._qr_code is None:
            session = async_create_clientsession(self.hass, auto_cleanup=False)
            login = QrLogin(session)
            try:
                code = await login.get_code()
                if not self._removed:
                    self._qr_session = session
            except XiaomiCloudError:
                return await self.async_step_qr_unavailable()
            finally:
                # Also when cancelled, unless the flow took over the session
                if self._qr_session is not session:
                    session.detach()
            if self._removed:
                return self.async_abort(reason="unknown")
            self._qr_code = code
            self._qr_task = self.hass.async_create_background_task(
                login.wait(), "xiaomi_miio QR code login"
            )

        return self.async_show_form(
            step_id="qr",
            data_schema=probatio.Schema(
                {
                    probatio.Optional("qr_code"): selector.QrCodeSelector(
                        config=selector.QrCodeSelectorConfig(
                            data=self._qr_code.content,
                            scale=5,
                            error_correction_level=selector.QrErrorCorrectionLevel.QUARTILE,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={"login_url": self._qr_code.login_url},
        )

    async def async_step_qr_unavailable(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Tell that there is no QR code; submitting requests one again."""
        if user_input is not None:
            return await self.async_step_qr()
        return self.async_show_form(
            step_id="qr_unavailable", errors={"base": "cannot_connect"}
        )

    async def _async_set_up_qr_device(
        self, devices: list[dict[str, Any]]
    ) -> ConfigFlowResult:
        """Set up the only device, or let the user select one."""
        if len(devices) == 1:
            self.extract_cloud_info(devices[0])
            return await self.async_step_connect()

        names = Counter((device["name"], device["model"]) for device in devices)
        self.cloud_devices = {}
        for device in devices:
            list_name = f"{device['name']} - {device['model']}"
            if names[device["name"], device["model"]] > 1:
                list_name = f"{list_name} ({device['mac']})"
            self.cloud_devices[list_name] = device
        return await self.async_step_select()

    def extract_cloud_info(self, cloud_device_info: dict[str, Any]) -> None:
        """Extract the cloud info."""
        if self.host is None:
            self.host = cloud_device_info["localip"]
        if self.mac is None:
            self.mac = format_mac(cloud_device_info["mac"])
        if self.model is None:
            self.model = cloud_device_info["model"]
        if self.name is None:
            self.name = cloud_device_info["name"]
        self.token = cloud_device_info["token"]

    async def async_step_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a xiaomi miio device through the Miio Cloud."""
        errors = {}
        if user_input is not None:
            if user_input[CONF_MANUAL]:
                return await self.async_step_manual()

            cloud_username = user_input.get(CONF_CLOUD_USERNAME)
            cloud_password = user_input.get(CONF_CLOUD_PASSWORD)
            cloud_country = user_input.get(CONF_CLOUD_COUNTRY)

            if not cloud_username or not cloud_password or not cloud_country:
                errors["base"] = "cloud_credentials_incomplete"
                return self.async_show_form(
                    step_id="cloud",
                    data_schema=DEVICE_CLOUD_CONFIG,
                    errors=errors,
                    description_placeholders=CLOUD_STEP_PLACEHOLDERS,
                )

            miio_cloud = await self.hass.async_add_executor_job(
                MiCloud, cloud_username, cloud_password
            )
            try:
                if not await self.hass.async_add_executor_job(miio_cloud.login):
                    errors["base"] = "cloud_login_error"
            except MiCloudAccessDenied:
                errors["base"] = "cloud_login_error"
            except Exception:
                _LOGGER.exception("Unexpected exception in Miio cloud login")
                return self.async_abort(reason="unknown")

            if errors:
                return self.async_show_form(
                    step_id="cloud",
                    data_schema=DEVICE_CLOUD_CONFIG,
                    errors=errors,
                    description_placeholders=CLOUD_STEP_PLACEHOLDERS,
                )

            try:
                devices_raw = await self.hass.async_add_executor_job(
                    miio_cloud.get_devices, cloud_country
                )
            except Exception:
                _LOGGER.exception("Unexpected exception in Miio cloud get devices")
                return self.async_abort(reason="unknown")

            if not devices_raw:
                errors["base"] = "cloud_no_devices"
                return self.async_show_form(
                    step_id="cloud",
                    data_schema=DEVICE_CLOUD_CONFIG,
                    errors=errors,
                    description_placeholders=CLOUD_STEP_PLACEHOLDERS,
                )

            self.cloud_devices = {}
            for device in devices_raw:
                if not device.get("parent_id"):
                    name = device["name"]
                    model = device["model"]
                    list_name = f"{name} - {model}"
                    self.cloud_devices[list_name] = device

            self.cloud_username = cloud_username
            self.cloud_password = cloud_password
            self.cloud_country = cloud_country

            if self.host is not None:
                for device in self.cloud_devices.values():
                    cloud_host = device.get("localip")
                    if cloud_host == self.host:
                        self.extract_cloud_info(device)
                        return await self.async_step_connect()

            if len(self.cloud_devices) == 1:
                self.extract_cloud_info(list(self.cloud_devices.values())[0])
                return await self.async_step_connect()

            return await self.async_step_select()

        return self.async_show_form(
            step_id="cloud",
            data_schema=DEVICE_CLOUD_CONFIG,
            errors=errors,
            description_placeholders=CLOUD_STEP_PLACEHOLDERS,
        )

    async def async_step_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle multiple cloud devices found."""
        errors: dict[str, str] = {}
        if user_input is not None:
            cloud_device = self.cloud_devices[user_input["select_device"]]
            self.extract_cloud_info(cloud_device)
            return await self.async_step_connect()

        select_schema = probatio.Schema(
            {probatio.Required("select_device"): probatio.In(list(self.cloud_devices))}
        )

        return self.async_show_form(
            step_id="select", data_schema=select_schema, errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of the device host and token."""
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            connect_device_class = ConnectXiaomiDevice(self.hass)
            try:
                await connect_device_class.async_connect_device(
                    user_input[CONF_HOST], user_input[CONF_TOKEN]
                )
            except AuthException:
                errors["base"] = "wrong_token"
            except SetupException:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception in connect Xiaomi device")
                errors["base"] = "unknown"
            else:
                mac = format_mac(connect_device_class.device_info.mac_address)
                await self.async_set_unique_id(mac)
                # Entries set up with a manually selected model have no unique ID;
                # keep it that way, as entity and device IDs are derived from it
                if entry.unique_id is None:
                    self._abort_if_unique_id_configured()
                else:
                    self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                DEVICE_CONFIG, {CONF_HOST: (user_input or entry.data)[CONF_HOST]}
            ),
            errors=errors,
            description_placeholders={
                "retrieving_token_url": "https://www.home-assistant.io/integrations/xiaomi_miio#retrieving-the-access-token",
            },
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a xiaomi miio device Manually."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self.token = user_input[CONF_TOKEN]
            if user_input.get(CONF_HOST):
                self.host = user_input[CONF_HOST]

            return await self.async_step_connect()

        if self.host:
            schema = probatio.Schema(DEVICE_SETTINGS)
        else:
            schema = DEVICE_CONFIG

        return self.async_show_form(
            step_id="manual",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "retrieving_token_url": "https://www.home-assistant.io/integrations/xiaomi_miio#retrieving-the-access-token",
            },
        )

    async def async_step_connect(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connect to a xiaomi miio device."""
        errors: dict[str, str] = {}
        if self.host is None or self.token is None:
            return self.async_abort(reason="incomplete_info")

        if user_input is not None:
            self.model = user_input[CONF_MODEL]

        # Try to connect to a Xiaomi Device.
        connect_device_class = ConnectXiaomiDevice(self.hass)
        try:
            await connect_device_class.async_connect_device(self.host, self.token)
        except AuthException:
            if self.model is None:
                errors["base"] = "wrong_token"
        except SetupException:
            if self.model is None:
                errors["base"] = "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected exception in connect Xiaomi device")
            return self.async_abort(reason="unknown")

        device_info = connect_device_class.device_info

        if self.model is None and device_info is not None:
            self.model = device_info.model

        if self.model is None and not errors:
            errors["base"] = "cannot_connect"

        if errors:
            return self.async_show_form(
                step_id="connect", data_schema=DEVICE_MODEL_CONFIG, errors=errors
            )

        if self.mac is None and device_info is not None:
            self.mac = format_mac(device_info.mac_address)

        unique_id = self.mac
        existing_entry = await self.async_set_unique_id(
            unique_id, raise_on_progress=False
        )
        if existing_entry:
            data = existing_entry.data.copy()
            data[CONF_HOST] = self.host
            data[CONF_TOKEN] = self.token
            if (
                self.cloud_username is not None
                and self.cloud_password is not None
                and self.cloud_country is not None
            ):
                data[CONF_CLOUD_USERNAME] = self.cloud_username
                data[CONF_CLOUD_PASSWORD] = self.cloud_password
                data[CONF_CLOUD_COUNTRY] = self.cloud_country
            return self.async_update_reload_and_abort(existing_entry, data=data)

        if self.name is None:
            self.name = self.model

        flow_type = None
        for gateway_model in MODELS_GATEWAY:
            if self.model.startswith(gateway_model):
                flow_type = CONF_GATEWAY

        if flow_type is None:
            for device_model in MODELS_ALL_DEVICES:
                if self.model.startswith(device_model):
                    flow_type = CONF_DEVICE

        if flow_type is not None:
            return self.async_create_entry(
                title=self.name,
                data={
                    CONF_FLOW_TYPE: flow_type,
                    CONF_HOST: self.host,
                    CONF_TOKEN: self.token,
                    CONF_MODEL: self.model,
                    CONF_MAC: self.mac,
                    CONF_CLOUD_USERNAME: self.cloud_username,
                    CONF_CLOUD_PASSWORD: self.cloud_password,
                    CONF_CLOUD_COUNTRY: self.cloud_country,
                },
            )

        errors["base"] = "unknown_device"
        return self.async_show_form(
            step_id="connect", data_schema=DEVICE_MODEL_CONFIG, errors=errors
        )
