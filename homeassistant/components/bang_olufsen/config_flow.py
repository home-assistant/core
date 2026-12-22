"""Config flow for the Bang & Olufsen integration."""

from ipaddress import AddressValueError, IPv4Address
from typing import Any, TypedDict, override

from aiohttp.client_exceptions import ClientConnectorError
from mozart_api.const import (
    MDNS_FRIENDLY_NAME,
    MDNS_ITEM_NUMBER,
    MDNS_SERIAL_NUMBER,
    MDNS_TYPE_NUMBER,
)
from mozart_api.exceptions import ApiException
from mozart_api.mozart_client import MozartClient
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_MODEL
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util.ssl import get_default_context

from .const import DEFAULT_MODEL, DOMAIN, SELECTABLE_MODELS
from .util import get_serial_number_from_jid


class EntryData(TypedDict, total=False):
    """TypedDict for config_entry data."""

    host: str
    jid: str
    model: str
    name: str


# Map exception types to strings
_exception_map = {
    ApiException: "api_exception",
    ClientConnectorError: "client_connector_error",
    TimeoutError: "timeout_error",
    AddressValueError: "invalid_ip",
}


class BeoConfigFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    _beolink_jid = ""
    _client: MozartClient
    _friendly_name = ""
    _host = ""
    _model = ""
    _name = ""
    _serial_number = ""

    def __init__(self) -> None:
        """Init the config flow."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        data_schema = probatio.Schema(
            {
                probatio.Required(CONF_HOST): str,
                probatio.Required(CONF_MODEL, default=DEFAULT_MODEL): SelectSelector(
                    SelectSelectorConfig(options=SELECTABLE_MODELS)
                ),
            }
        )

        if user_input is not None:
            self._host = user_input[CONF_HOST]
            self._model = user_input[CONF_MODEL]

            # Check if the IP address is a valid IPv4 address.
            try:
                IPv4Address(self._host)
            except AddressValueError as error:
                return self.async_show_form(
                    step_id="user",
                    data_schema=data_schema,
                    errors={"base": _exception_map[type(error)]},
                )

            self._client = MozartClient(
                host=self._host, ssl_context=get_default_context()
            )

            # Try to get information from Beolink self method.
            async with self._client:
                try:
                    beolink_self = await self._client.get_beolink_self(
                        _request_timeout=3
                    )
                except (
                    ApiException,
                    ClientConnectorError,
                    TimeoutError,
                ) as error:
                    return self.async_show_form(
                        step_id="user",
                        data_schema=data_schema,
                        errors={"base": _exception_map[type(error)]},
                    )

            self._beolink_jid = beolink_self.jid
            self._friendly_name = beolink_self.friendly_name
            self._serial_number = get_serial_number_from_jid(beolink_self.jid)

            await self.async_set_unique_id(self._serial_number)
            self._abort_if_unique_id_configured()

            return await self._create_entry()

        return self.async_show_form(
            step_id="user",
            data_schema=data_schema,
        )

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle discovery using Zeroconf."""

        # Check if the discovered device is a Mozart device
        if MDNS_FRIENDLY_NAME.decode() not in discovery_info.properties:
            return self.async_abort(reason="not_mozart_device")

        # Ensure that an IPv4 address is received
        self._host = discovery_info.host
        try:
            IPv4Address(self._host)
        except AddressValueError:
            return self.async_abort(reason="ipv6_address")

        # Check connection to ensure valid address is received
        self._client = MozartClient(self._host, ssl_context=get_default_context())

        async with self._client:
            try:
                await self._client.get_beolink_self(_request_timeout=3)
            except ClientConnectorError, TimeoutError:
                return self.async_abort(reason="invalid_address")

        self._model = discovery_info.hostname[:-16].replace("-", " ")
        self._friendly_name = discovery_info.properties[MDNS_FRIENDLY_NAME.decode()]
        self._serial_number = discovery_info.properties[MDNS_SERIAL_NUMBER.decode()]
        type_number = discovery_info.properties[MDNS_TYPE_NUMBER.decode()]
        item_number = discovery_info.properties[MDNS_ITEM_NUMBER.decode()]
        self._beolink_jid = (
            f"{type_number}.{item_number}"
            f".{self._serial_number}@products.bang-olufsen.com"
        )

        await self.async_set_unique_id(self._serial_number)
        self._abort_if_unique_id_configured(updates={CONF_HOST: self._host})

        # Set the discovered device title
        self.context["title_placeholders"] = {
            "name": discovery_info.properties[MDNS_FRIENDLY_NAME.decode()]
        }

        return await self.async_step_zeroconf_confirm()

    async def _create_entry(self) -> ConfigFlowResult:
        """Create the config entry for a Bang & Olufsen device."""
        return self.async_create_entry(
            title=self._friendly_name,
            data=EntryData(
                host=self._host,
                jid=self._beolink_jid,
                model=self._model,
                name=self._friendly_name,
            ),
        )

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the configuration of the device."""
        if user_input is not None:
            return await self._create_entry()

        return self.async_show_form(
            step_id="zeroconf_confirm",
            description_placeholders={
                "host": self._host,
                "model": self._model,
                "serial_number": self._serial_number,
            },
            last_step=True,
        )
