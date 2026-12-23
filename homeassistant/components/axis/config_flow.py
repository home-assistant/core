"""Config flow to configure Axis devices."""

from collections.abc import Mapping
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any, override
from urllib.parse import urlsplit

import probatio

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_MODEL,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_USERNAME,
)
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_FRIENDLY_NAME,
    ATTR_UPNP_PRESENTATION_URL,
    ATTR_UPNP_SERIAL,
    SsdpServiceInfo,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.helpers.typing import VolDictType
from homeassistant.util.network import is_link_local

from . import AxisConfigEntry
from .const import (
    CONF_COMPANION,
    CONF_STREAM_PROFILE,
    CONF_VIDEO_SOURCE,
    DEFAULT_STREAM_PROFILE,
    DEFAULT_VIDEO_SOURCE,
    DOMAIN,
)
from .errors import AuthenticationRequired, CannotConnect
from .hub import AxisHub, get_axis_api, is_companion_device

if TYPE_CHECKING:
    import axis

AXIS_OUI = {"00:40:8c", "ac:cc:8e", "b8:a4:4f", "e8:27:25"}
DEFAULT_PROTOCOL = "https"
PROTOCOL_DEFAULT_PORTS = {"https": 443, "http": 80}
PROTOCOL_CHOICES = list(PROTOCOL_DEFAULT_PORTS)


class AxisFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a Axis config flow."""

    VERSION = 3

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: AxisConfigEntry,
    ) -> AxisOptionsFlowHandler:
        """Get the options flow for this handler."""
        return AxisOptionsFlowHandler()

    def __init__(self) -> None:
        """Initialize the Axis config flow."""
        self.config: dict[str, Any] = {}
        self.discovery_schema: VolDictType | None = None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a Axis config flow start.

        Manage device specific parameters.
        """
        errors = {}

        if user_input is not None:
            connection = user_input | {
                CONF_PORT: user_input.get(CONF_PORT)
                or PROTOCOL_DEFAULT_PORTS[user_input[CONF_PROTOCOL]]
            }
            try:
                api = await get_axis_api(self.hass, connection)

            except AuthenticationRequired:
                errors["base"] = "invalid_auth"

            except CannotConnect:
                errors["base"] = "cannot_connect"

            else:
                if not self.unique_id:
                    if (serial := self._get_formatted_serial(api)) is None:
                        return self.async_abort(reason="no_serial_number")
                    await self.async_set_unique_id(serial)

                config = {
                    CONF_PROTOCOL: user_input[CONF_PROTOCOL],
                    CONF_HOST: user_input[CONF_HOST],
                    CONF_PORT: connection[CONF_PORT],
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_COMPANION: is_companion_device(api),
                }

                if self.source == SOURCE_REAUTH:
                    self._abort_if_unique_id_mismatch()
                    return self.async_update_and_abort(
                        self._get_reauth_entry(), data_updates=config
                    )
                if self.source == SOURCE_RECONFIGURE:
                    self._abort_if_unique_id_mismatch()
                    return self.async_update_and_abort(
                        self._get_reconfigure_entry(), data_updates=config
                    )
                self._abort_if_unique_id_configured()

                self.config = config | {CONF_MODEL: api.vapix.product_number}

                return await self._create_entry()

        data = self.discovery_schema or {
            probatio.Required(CONF_PROTOCOL, default=DEFAULT_PROTOCOL): probatio.In(
                PROTOCOL_CHOICES
            ),
            probatio.Required(CONF_HOST): str,
            probatio.Required(CONF_USERNAME): str,
            probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
            probatio.Optional(CONF_PORT): int,
        }

        return self.async_show_form(
            step_id="user",
            description_placeholders=self.config,
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(data),
                # An omitted port must not bring back an earlier suggestion
                user_input and {CONF_PORT: None} | user_input,
            ),
            errors=errors,
        )

    async def _create_entry(self) -> ConfigFlowResult:
        """Create entry for device.

        Use the discovered device name when available.
        """
        if (title_placeholders := self.context.get("title_placeholders")) is not None:
            name = title_placeholders[CONF_NAME]
        else:
            name = f"{self.config[CONF_MODEL]} - {self.unique_id}"
        self.config[CONF_NAME] = name

        return self.async_create_entry(title=name, data=self.config)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Trigger a reconfiguration flow."""
        return await self._redo_configuration(
            self._get_reconfigure_entry().data, keep_password=True
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Trigger a reauthentication flow."""
        self.context["title_placeholders"] = {
            "name": entry_data[CONF_NAME],
            "host": entry_data[CONF_HOST],
        }
        return await self._redo_configuration(entry_data, keep_password=False)

    async def _redo_configuration(
        self, entry_data: Mapping[str, Any], keep_password: bool
    ) -> ConfigFlowResult:
        """Re-run configuration step."""
        protocol = entry_data.get(CONF_PROTOCOL, "http")
        password = entry_data[CONF_PASSWORD] if keep_password else ""
        port = entry_data[CONF_PORT]
        self.discovery_schema = {
            probatio.Required(CONF_PROTOCOL, default=protocol): probatio.In(
                PROTOCOL_CHOICES
            ),
            probatio.Required(CONF_HOST, default=entry_data[CONF_HOST]): str,
            probatio.Required(CONF_USERNAME, default=entry_data[CONF_USERNAME]): str,
            probatio.Required(probatio.Secret(CONF_PASSWORD), default=password): str,
            # Leave a protocol default port empty so it follows protocol changes
            probatio.Optional(
                CONF_PORT,
                description=(
                    None
                    if port == PROTOCOL_DEFAULT_PORTS.get(protocol)
                    else {"suggested_value": port}
                ),
            ): int,
        }

        return await self.async_step_user()

    @override
    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Prepare configuration for a DHCP discovered Axis device."""
        return await self._process_discovered_device(
            {
                CONF_HOST: discovery_info.ip,
                CONF_MAC: discovery_info.macaddress,
                CONF_NAME: discovery_info.hostname,
                CONF_PORT: 80,
            }
        )

    @override
    async def async_step_ssdp(
        self, discovery_info: SsdpServiceInfo
    ) -> ConfigFlowResult:
        """Prepare configuration for a SSDP discovered Axis device."""
        url = urlsplit(discovery_info.upnp[ATTR_UPNP_PRESENTATION_URL])
        return await self._process_discovered_device(
            {
                CONF_HOST: url.hostname,
                CONF_MAC: discovery_info.upnp[ATTR_UPNP_SERIAL],
                CONF_NAME: f"{discovery_info.upnp[ATTR_UPNP_FRIENDLY_NAME]}",
                CONF_PORT: url.port,
            }
        )

    @override
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Prepare configuration for a Zeroconf discovered Axis device."""
        return await self._process_discovered_device(
            {
                CONF_HOST: discovery_info.host,
                CONF_MAC: discovery_info.properties["macaddress"],
                CONF_NAME: discovery_info.name.split(".", 1)[0],
                CONF_PORT: discovery_info.port,
            }
        )

    async def _process_discovered_device(
        self, discovery_info: dict[str, Any]
    ) -> ConfigFlowResult:
        """Prepare configuration for a discovered Axis device."""
        serial = format_mac(discovery_info[CONF_MAC])
        if serial[:8] not in AXIS_OUI:
            return self.async_abort(reason="not_axis_device")

        if is_link_local(ip_address(discovery_info[CONF_HOST])):
            return self.async_abort(reason="link_local_address")

        if await self.async_set_unique_id(serial):
            self._abort_if_unique_id_configured(
                updates={CONF_HOST: discovery_info[CONF_HOST]}, reload_on_update=False
            )

        self.context.update(
            {
                "title_placeholders": {
                    "name": discovery_info[CONF_NAME],
                    "host": discovery_info[CONF_HOST],
                },
                "configuration_url": f"http://{discovery_info[CONF_HOST]}:{discovery_info[CONF_PORT]}",
            }
        )

        self.discovery_schema = {
            probatio.Required(CONF_PROTOCOL, default=DEFAULT_PROTOCOL): probatio.In(
                PROTOCOL_CHOICES
            ),
            probatio.Required(
                CONF_HOST, default=discovery_info[CONF_HOST]
            ): TextSelector(TextSelectorConfig(read_only=True)),
            probatio.Required(CONF_USERNAME): str,
            probatio.Required(probatio.Secret(CONF_PASSWORD)): str,
            probatio.Optional(CONF_PORT): int,
        }

        return await self.async_step_user()

    @staticmethod
    def _get_formatted_serial(api: axis.AxisDevice) -> str | None:
        """Retrieve the device serial number from the Axis API.

        Tries basic_device_info first, then property_handler. Returns None if not found.
        """
        vapix = api.vapix
        if vapix.basic_device_info.initialized:
            return format_mac(vapix.basic_device_info["0"].serial_number)
        if vapix.params.property_handler.initialized:
            return format_mac(vapix.params.property_handler["0"].system_serial_number)
        return None


class AxisOptionsFlowHandler(OptionsFlow):
    """Handle Axis device options."""

    config_entry: AxisConfigEntry
    hub: AxisHub

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the Axis device options."""
        self.hub = self.config_entry.runtime_data
        return await self.async_step_configure_stream()

    async def async_step_configure_stream(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the Axis device stream options."""
        if user_input is not None:
            return self.async_create_entry(data=self.config_entry.options | user_input)

        schema = {}

        vapix = self.hub.api.vapix

        # Stream profiles

        if vapix.stream_profiles or (
            (profiles := vapix.params.stream_profile_handler.get("0"))
            and profiles.max_groups > 0
        ):
            stream_profiles = [DEFAULT_STREAM_PROFILE]
            stream_profiles.extend(profile.name for profile in vapix.streaming_profiles)

            schema[
                probatio.Optional(
                    CONF_STREAM_PROFILE, default=self.hub.config.stream_profile
                )
            ] = probatio.In(stream_profiles)

        # Video sources

        if (
            properties := vapix.params.property_handler.get("0")
        ) and properties.image_number_of_views > 0:
            await vapix.params.image_handler.update()
            video_sources: dict[int | str, str] = {
                DEFAULT_VIDEO_SOURCE: DEFAULT_VIDEO_SOURCE
            }
            for idx, video_source in vapix.params.image_handler.items():
                if not video_source.enabled:
                    continue
                video_sources[int(idx) + 1] = video_source.name

            schema[
                probatio.Optional(
                    CONF_VIDEO_SOURCE, default=self.hub.config.video_source
                )
            ] = probatio.In(video_sources)

        return self.async_show_form(
            step_id="configure_stream", data_schema=probatio.Schema(schema)
        )
