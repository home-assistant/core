"""Manager for esphome devices."""

import asyncio
import base64
from functools import partial
import json
import logging
import secrets
import struct
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from aioesphomeapi import (
    ZERO_NOISE_PSK,
    APIClient,
    APIConnectionError,
    APIVersion,
    DeviceCapabilities,
    DeviceInfo as EsphomeDeviceInfo,
    DeviceRelation,
    EncryptionPlaintextAPIError,
    ExecuteServiceResponse,
    HomeassistantServiceCall,
    InvalidAuthAPIError,
    InvalidEncryptionKeyAPIError,
    InvalidWizardError,
    LogLevel,
    ReconnectLogic,
    RequiresEncryptionAPIError,
    SerialProxyIdentity,
    SupportsResponseType,
    UserService,
    UserServiceArgType,
    VoiceAssistantFeature,
    ZWaveProxyRequest,
    ZWaveProxyRequestType,
    parse_log_message,
)
import aiohttp
from awesomeversion import AwesomeVersion
import probatio

from homeassistant.components import bluetooth, tag, zeroconf
from homeassistant.const import (
    ATTR_DEVICE_ID,
    CONF_HOST,
    CONF_MODE,
    CONF_PASSWORD,
    CONF_PORT,
    EVENT_HOMEASSISTANT_CLOSE,
    EVENT_LOGGING_CHANGED,
    Platform,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    State,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceNotFound,
    ServiceValidationError,
    TemplateError,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
    json as json_helper,
    template,
)
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.importlib import async_import_module
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)
from homeassistant.helpers.service import async_set_service_schema
from homeassistant.helpers.template import Template
from homeassistant.util.json import json_loads_object

from .bluetooth import async_connect_scanner
from .const import (
    ASSIST_SATELLITE_KEY,
    CLIENT_INFO,
    CONF_ALLOW_SERVICE_CALLS,
    CONF_BLUETOOTH_MAC_ADDRESS,
    CONF_DEVICE_NAME,
    CONF_NOISE_PSK,
    CONF_SUBSCRIBE_LOGS,
    DEFAULT_ALLOW_SERVICE_CALLS,
    DEFAULT_URL,
    DOMAIN,
    PROJECT_URLS,
    STABLE_BLE_VERSION,
    STABLE_BLE_VERSION_STR,
    TIMER_LIST_KEY,
    VOICE_ASSISTANT_SELECT_KEYS,
)
from .dashboard import async_get_dashboard
from .domain_data import DomainData
from .encryption_key_storage import async_get_encryption_key_storage

# Import config flow so that it's added to the registry
from .entry_data import (
    ESPHomeConfigEntry,
    RuntimeEntryData,
    async_notify_serial_ports_changed,
)
from .enum_mapper import EsphomeEnumMapper
from .outgoing_connection import async_register_outgoing_target
from .sendspin import async_sendspin_on_connect

DEVICE_CONFLICT_ISSUE_FORMAT = "device_conflict-{}"
UNPACK_UINT32_BE = struct.Struct(">I").unpack_from
VOICE_ASSISTANT_SPEAKER_BREAKS_IN_HA_VERSION = "2027.7.0"


@callback
def _mac_unique_id(entry: ESPHomeConfigEntry) -> str | None:
    """Dial-in routing is keyed by MAC; pre-2023 name unique ids have none."""
    if (unique_id := entry.unique_id) is not None and ":" in unique_id:
        return unique_id
    return None


@callback
def async_create_api_client(
    hass: HomeAssistant,
    entry: ESPHomeConfigEntry,
    zeroconf_instance: zeroconf.HaZeroconf,
    *,
    noise_psk: str | None,
    declare_outgoing_target: bool = False,
) -> APIClient:
    """Create an APIClient for a config entry.

    Only the entry's long-lived session declares itself a dial-back target;
    key management sessions must never be remembered by the device.
    """
    return APIClient(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_PASSWORD],
        client_info=CLIENT_INFO,
        zeroconf_instance=zeroconf_instance,
        noise_psk=noise_psk,
        timezone=hass.config.time_zone,
        # The library drops the declaration without a real key; the MAC
        # gate is ours, a route needs a MAC unique id
        outgoing_connection_target=declare_outgoing_target
        and _mac_unique_id(entry) is not None,
    )


if TYPE_CHECKING:
    from aioesphomeapi.api_pb2 import SubscribeLogsResponse  # type: ignore[attr-defined]


_LOGGER = logging.getLogger(__name__)

# Devices below this never answer the serial proxy identity subscription
MIN_VERSION_SERIAL_PROXY_IDENTITY = APIVersion(1, 18)

# Max time to wait at startup for a BLE proxy to register its scanner.
STARTUP_SCANNER_WAIT: Final = 3.0

# Dashboard responses that mean the encryption-key handoff landed.
_DASHBOARD_KEY_SYNC_OK: Final = frozenset({"stored", "updated", "unchanged"})

LOG_LEVEL_TO_LOGGER = {
    LogLevel.LOG_LEVEL_NONE: logging.DEBUG,
    LogLevel.LOG_LEVEL_ERROR: logging.ERROR,
    LogLevel.LOG_LEVEL_WARN: logging.WARNING,
    LogLevel.LOG_LEVEL_INFO: logging.INFO,
    LogLevel.LOG_LEVEL_CONFIG: logging.INFO,
    LogLevel.LOG_LEVEL_DEBUG: logging.DEBUG,
    LogLevel.LOG_LEVEL_VERBOSE: logging.DEBUG,
    LogLevel.LOG_LEVEL_VERY_VERBOSE: logging.DEBUG,
}
LOGGER_TO_LOG_LEVEL = {
    logging.NOTSET: LogLevel.LOG_LEVEL_VERY_VERBOSE,
    logging.DEBUG: LogLevel.LOG_LEVEL_VERY_VERBOSE,
    logging.INFO: LogLevel.LOG_LEVEL_CONFIG,
    logging.WARNING: LogLevel.LOG_LEVEL_WARN,
    logging.ERROR: LogLevel.LOG_LEVEL_ERROR,
    logging.CRITICAL: LogLevel.LOG_LEVEL_ERROR,
}


@callback
def _async_check_firmware_version(
    hass: HomeAssistant,
    entry: ESPHomeConfigEntry,
    device_info: EsphomeDeviceInfo,
    api_version: APIVersion,
) -> None:
    """Create or delete an the ble_firmware_outdated issue."""
    # ESPHome device_info.mac_address is the unique_id
    issue = f"ble_firmware_outdated-{device_info.mac_address}"
    if (
        not device_info.bluetooth_proxy_feature_flags_compat(api_version)
        # If the device has a project name its up to that project
        # to tell them about the firmware version update so we don't notify here
        or (device_info.project_name and device_info.project_name not in PROJECT_URLS)
        or AwesomeVersion(device_info.esphome_version) >= STABLE_BLE_VERSION
    ):
        async_delete_issue(hass, DOMAIN, issue)
        return
    async_create_issue(
        hass,
        DOMAIN,
        issue,
        is_fixable=False,
        severity=IssueSeverity.WARNING,
        learn_more_url=PROJECT_URLS.get(device_info.project_name, DEFAULT_URL),
        translation_key="ble_firmware_outdated",
        translation_placeholders={
            "name": device_info.name,
            "version": STABLE_BLE_VERSION_STR,
        },
        config_entry_id=entry.entry_id,
    )


@callback
def _async_check_using_api_password(
    hass: HomeAssistant,
    entry: ESPHomeConfigEntry,
    device_info: EsphomeDeviceInfo,
    has_password: bool,
) -> None:
    """Create or delete an the api_password_deprecated issue."""
    # ESPHome device_info.mac_address is the unique_id
    issue = f"api_password_deprecated-{device_info.mac_address}"
    if not has_password:
        async_delete_issue(hass, DOMAIN, issue)
        return
    async_create_issue(
        hass,
        DOMAIN,
        issue,
        is_fixable=False,
        severity=IssueSeverity.WARNING,
        learn_more_url="https://esphome.io/components/api.html",
        translation_key="api_password_deprecated",
        translation_placeholders={
            "name": device_info.name,
        },
        config_entry_id=entry.entry_id,
    )


@callback
def _async_check_voice_assistant_speaker(
    hass: HomeAssistant,
    entry: ESPHomeConfigEntry,
    device_info: EsphomeDeviceInfo,
    voice_assistant_flags: int,
) -> None:
    """Create or delete the voice_assistant_speaker_deprecated issue."""
    issue = f"voice_assistant_speaker_deprecated-{device_info.mac_address}"
    # A speaker without API audio uses UDP, which is deprecated with its own issue
    if not (
        voice_assistant_flags & VoiceAssistantFeature.SPEAKER
        and voice_assistant_flags & VoiceAssistantFeature.API_AUDIO
    ):
        async_delete_issue(hass, DOMAIN, issue)
        return
    name = device_info.friendly_name or device_info.name
    existing = ir.async_get(hass).async_get_issue(DOMAIN, issue)
    # Issues are restored inactive after a restart, so this warns once per run
    if existing is None or not existing.active:
        _LOGGER.warning(
            "%s plays voice assistant responses on a speaker (voice_assistant: "
            "speaker:). Streaming responses to it is deprecated and stops working "
            "in Home Assistant %s; use a speaker media player (voice_assistant: "
            "media_player:) in the firmware of the device instead",
            name,
            VOICE_ASSISTANT_SPEAKER_BREAKS_IN_HA_VERSION,
        )
    async_create_issue(
        hass,
        DOMAIN,
        issue,
        is_fixable=False,
        severity=IssueSeverity.WARNING,
        breaks_in_ha_version=VOICE_ASSISTANT_SPEAKER_BREAKS_IN_HA_VERSION,
        learn_more_url="https://esphome.io/components/media_player/speaker/",
        translation_key="voice_assistant_speaker_deprecated",
        translation_placeholders={"name": name},
        config_entry_id=entry.entry_id,
    )


@callback
def _async_remove_voice_assistant_entities(
    hass: HomeAssistant, mac_address: str
) -> None:
    """Remove the entities a device that no longer offers a voice assistant left."""
    ent_reg = er.async_get(hass)
    for platform, key in (
        (Platform.ASSIST_SATELLITE, ASSIST_SATELLITE_KEY),
        *((Platform.SELECT, key) for key in VOICE_ASSISTANT_SELECT_KEYS),
    ):
        if entity_id := ent_reg.async_get_entity_id(
            platform, DOMAIN, f"{mac_address}-{key}"
        ):
            ent_reg.async_remove(entity_id)


class ESPHomeManager:
    """Class to manage an ESPHome connection."""

    __slots__ = (
        "_cancel_subscribe_logs",
        "_dashboard_key_sync_warned",
        "_log_level",
        "cli",
        "domain_data",
        "entry",
        "entry_data",
        "hass",
        "host",
        "password",
        "reconnect_logic",
        "zeroconf_instance",
    )

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ESPHomeConfigEntry,
        host: str,
        password: str | None,
        cli: APIClient,
        zeroconf_instance: zeroconf.HaZeroconf,
        domain_data: DomainData,
    ) -> None:
        """Initialize the esphome manager."""
        self.hass = hass
        self.host = host
        self.password = password
        self.entry = entry
        self.cli = cli
        self.domain_data = domain_data
        self.reconnect_logic: ReconnectLogic | None = None
        self.zeroconf_instance = zeroconf_instance
        self.entry_data = entry.runtime_data
        self._cancel_subscribe_logs: CALLBACK_TYPE | None = None
        self._dashboard_key_sync_warned = False
        self._log_level = LogLevel.LOG_LEVEL_NONE

    async def on_stop(self, event: Event) -> None:
        """Cleanup the socket client on HA close."""
        await cleanup_instance(self.hass, self.entry)

    @property
    def services_issue(self) -> str:
        """Return the services issue name for this entry."""
        return f"service_calls_not_enabled-{self.entry.unique_id}"

    @callback
    def async_on_service_call(self, service: HomeassistantServiceCall) -> None:
        """Call service when user automation in ESPHome config is triggered."""
        hass = self.hass
        domain, service_name = service.service.split(".", 1)
        service_data = service.data

        if service.data_template:
            try:
                data_template = {
                    key: Template(value, hass)
                    for key, value in service.data_template.items()
                }
                service_data.update(
                    template.render_complex(data_template, service.variables)
                )
            except TemplateError as ex:
                _LOGGER.error(
                    "Error rendering data template %s for %s: %s",
                    service.data_template,
                    self.host,
                    ex,
                )
                return

        if service.is_event:
            device_id = self.entry_data.main_device_entry_id
            # ESPHome uses service call packet for both events and service calls
            # Ensure the user can only send events of form 'esphome.xyz'
            if domain != DOMAIN:
                _LOGGER.error(
                    "Can only generate events under esphome domain! (%s)", self.host
                )
                return

            # Call native tag scan
            if service_name == "tag_scanned" and device_id is not None:
                tag_id = service_data["tag_id"]
                hass.async_create_task(tag.async_scan_tag(hass, tag_id, device_id))
                return

            hass.bus.async_fire(
                service.service,
                {
                    ATTR_DEVICE_ID: device_id,
                    **service_data,
                },
            )
        elif self.entry.options.get(
            CONF_ALLOW_SERVICE_CALLS, DEFAULT_ALLOW_SERVICE_CALLS
        ):
            call_id = service.call_id
            if call_id and service.wants_response:
                # Service call with response expected
                self.entry.async_create_task(
                    hass,
                    self._handle_service_call_with_response(
                        domain,
                        service_name,
                        service_data,
                        call_id,
                        service.response_template,
                    ),
                )
            elif call_id:
                # Service call without response but needs success/failure notification
                self.entry.async_create_task(
                    hass,
                    self._handle_service_call_with_notification(
                        domain, service_name, service_data, call_id
                    ),
                )
            else:
                # Fire and forget service call
                self.entry.async_create_task(
                    hass, hass.services.async_call(domain, service_name, service_data)
                )
        else:
            device_info = self.entry_data.device_info
            assert device_info is not None
            async_create_issue(
                hass,
                DOMAIN,
                self.services_issue,
                is_fixable=False,
                severity=IssueSeverity.WARNING,
                translation_key="service_calls_not_allowed",
                translation_placeholders={
                    "name": device_info.friendly_name or device_info.name,
                },
                config_entry_id=self.entry.entry_id,
            )
            _LOGGER.error(
                "%s: Service call %s.%s: with data %s rejected; "
                "If you trust this device and want to allow access for it to make "
                "Home Assistant service calls, you can enable this "
                "functionality in the options flow",
                device_info.friendly_name or device_info.name,
                domain,
                service_name,
                service_data,
            )

    async def _handle_service_call_with_response(
        self,
        domain: str,
        service_name: str,
        service_data: dict,
        call_id: int,
        response_template: str | None = None,
    ) -> None:
        """Handle service call with response and send it back to ESPHome."""
        try:
            # Call the service with response capture enabled
            action_response = await self.hass.services.async_call(
                domain=domain,
                service=service_name,
                service_data=service_data,
                blocking=True,
                return_response=True,
            )

            if response_template:
                try:
                    # Render response template
                    tmpl = Template(response_template, self.hass)
                    response = tmpl.async_render(
                        variables={"response": action_response},
                        strict=True,
                    )
                    response_dict = {"response": response}

                except TemplateError as ex:
                    self._send_service_call_response(
                        call_id,
                        success=False,
                        error_message=f"Error rendering response template: {ex}",
                        response_data=b"",
                    )
                    return
            else:
                response_dict = {"response": action_response}

            # JSON encode response data for ESPHome
            response_data = json_helper.json_bytes(response_dict)

        except (
            ServiceNotFound,
            ServiceValidationError,
            probatio.Invalid,
            HomeAssistantError,
        ) as ex:
            self._send_service_call_response(
                call_id, success=False, error_message=str(ex), response_data=b""
            )

        else:
            # Send success response back to ESPHome
            self._send_service_call_response(
                call_id=call_id,
                success=True,
                error_message="",
                response_data=response_data,
            )

    async def _handle_service_call_with_notification(
        self, domain: str, service_name: str, service_data: dict, call_id: int
    ) -> None:
        """Handle service call that needs success/failure notification."""
        try:
            await self.hass.services.async_call(
                domain, service_name, service_data, blocking=True
            )
        except (ServiceNotFound, ServiceValidationError, probatio.Invalid) as ex:
            self._send_service_call_response(call_id, False, str(ex), b"")
        else:
            self._send_service_call_response(call_id, True, "", b"")

    def _send_service_call_response(
        self,
        call_id: int,
        success: bool,
        error_message: str,
        response_data: bytes,
    ) -> None:
        """Send service call response back to ESPHome device."""
        _LOGGER.debug(
            "Service call response for call_id %s: success=%s, error=%s",
            call_id,
            success,
            error_message,
        )
        self.cli.send_homeassistant_action_response(
            call_id,
            success,
            error_message,
            response_data,
        )

    @callback
    def _send_home_assistant_state(
        self, entity_id: str, attribute: str | None, state: State | None
    ) -> None:
        """Forward Home Assistant states to ESPHome."""
        if state is None or (attribute and attribute not in state.attributes):
            return

        send_state = state.state
        if attribute:
            attr_val = state.attributes[attribute]
            # ESPHome only handles "on"/"off" for boolean values
            if isinstance(attr_val, bool):
                send_state = "on" if attr_val else "off"
            else:
                send_state = attr_val

        self.cli.send_home_assistant_state(entity_id, attribute, str(send_state))

    @callback
    def _send_home_assistant_state_event(
        self,
        attribute: str | None,
        event: Event[EventStateChangedData],
    ) -> None:
        """Forward Home Assistant states updates to ESPHome."""
        event_data = event.data
        new_state = event_data["new_state"]
        old_state = event_data["old_state"]

        # ESPHome keeps the last value it received, so tell it when the entity
        # or the attribute is removed. It treats "None" as an unset value.
        if new_state is None:
            if old_state is not None and (
                not attribute or attribute in old_state.attributes
            ):
                self.cli.send_home_assistant_state(
                    event_data["entity_id"], attribute, "None"
                )
            return

        # Only communicate changes to the state or attribute tracked, an entity
        # created after the subscription has no old state and is always sent
        if old_state is not None and (
            (not attribute and old_state.state == new_state.state)
            or (
                attribute
                and old_state.attributes.get(attribute)
                == new_state.attributes.get(attribute)
            )
        ):
            return

        if attribute and attribute not in new_state.attributes:
            if old_state is not None:
                self.cli.send_home_assistant_state(
                    event_data["entity_id"], attribute, "None"
                )
            return

        self._send_home_assistant_state(event.data["entity_id"], attribute, new_state)

    @callback
    def async_on_state_subscription(
        self, entity_id: str, attribute: str | None = None
    ) -> None:
        """Subscribe and forward states for requested entities."""
        hass = self.hass
        self.entry_data.disconnect_callbacks.add(
            async_track_state_change_event(
                hass,
                [entity_id],
                partial(self._send_home_assistant_state_event, attribute),
            )
        )
        # Send initial state
        self._send_home_assistant_state(
            entity_id, attribute, hass.states.get(entity_id)
        )

    @callback
    def async_on_state_request(
        self, entity_id: str, attribute: str | None = None
    ) -> None:
        """Forward state for requested entity."""
        self._send_home_assistant_state(
            entity_id, attribute, self.hass.states.get(entity_id)
        )

    async def on_connect(self) -> None:
        """Subscribe to states and list entities on successful API login."""
        try:
            await self._on_connect()
        except InvalidAuthAPIError as err:
            _LOGGER.warning("Authentication failed for %s: %s", self.host, err)
            await self._start_reauth_and_disconnect()
        except APIConnectionError as err:
            _LOGGER.warning(
                "Error getting setting up connection for %s: %s", self.host, err
            )
            # Re-connection logic will trigger after this
            await self.cli.disconnect()

    def _async_on_log(self, msg: SubscribeLogsResponse) -> None:
        """Handle a log message from the API."""
        for line in parse_log_message(
            msg.message.decode("utf-8", "backslashreplace"), "", strip_ansi_escapes=True
        ):
            _LOGGER.log(
                LOG_LEVEL_TO_LOGGER.get(msg.level, logging.DEBUG),
                "%s: %s",
                self.entry.title,
                line,
            )

    @callback
    def _async_get_equivalent_log_level(self) -> LogLevel:
        """Get the equivalent ESPHome log level for the current logger."""
        return LOGGER_TO_LOG_LEVEL.get(
            _LOGGER.getEffectiveLevel(), LogLevel.LOG_LEVEL_VERY_VERBOSE
        )

    @callback
    def _async_subscribe_logs(self, log_level: LogLevel) -> None:
        """Subscribe to logs."""
        if self._cancel_subscribe_logs is not None:
            self._cancel_subscribe_logs()
            self._cancel_subscribe_logs = None
        self._log_level = log_level
        self._cancel_subscribe_logs = self.cli.subscribe_logs(
            self._async_on_log, self._log_level
        )

    @callback
    def _async_register_outgoing_target(self, reconnect_logic: ReconnectLogic) -> None:
        """Register this entry's MAC with the shared dial-in listener.

        Runs once at setup; a dynamically provisioned key takes effect on
        the reload that follows it: the device drops the keyless session
        and the reauth flow reloads the entry with the stored key.
        """
        entry = self.entry
        # Read the flag off the client so the route matches the hello; the
        # flag implies a MAC unique id, which is the routing key
        if (
            not self.cli.outgoing_connection_target
            or (mac := _mac_unique_id(entry)) is None
        ):
            _LOGGER.debug("%s: Not routing dial-ins; not a target", entry.title)
            return
        try:
            unregister = async_register_outgoing_target(self.hass, mac, reconnect_logic)
        except Exception:
            # Dial-in is an optional extra; it must not fail the entry
            _LOGGER.exception("%s: Could not set up dial-in routing", entry.title)
            return
        if unregister is None:
            # Shutting down; the device is on its own until the next reload
            _LOGGER.debug("%s: Dial-in routing not started", entry.title)
            return
        # async_on_unload also runs when setup fails or is cancelled
        entry.async_on_unload(unregister)

    async def _on_connect(self) -> None:
        """Subscribe to states and list entities on successful API login."""
        entry = self.entry
        unique_id = entry.unique_id
        entry_data = self.entry_data
        reconnect_logic = self.reconnect_logic
        assert reconnect_logic is not None, "Reconnect logic must be set"
        hass = self.hass
        cli = self.cli
        stored_device_name: str | None = entry.data.get(CONF_DEVICE_NAME)
        unique_id_is_mac_address = unique_id and ":" in unique_id
        if entry.options.get(CONF_SUBSCRIBE_LOGS):
            self._async_subscribe_logs(self._async_get_equivalent_log_level())
        device_info, entity_infos, services = await cli.device_info_and_list_entities()

        device_mac = format_mac(device_info.mac_address)
        mac_address_matches = unique_id == device_mac
        if (
            bluetooth_mac_address := device_info.bluetooth_mac_address
        ) and entry.data.get(CONF_BLUETOOTH_MAC_ADDRESS) != bluetooth_mac_address:
            hass.config_entries.async_update_entry(
                entry,
                data={**entry.data, CONF_BLUETOOTH_MAC_ADDRESS: bluetooth_mac_address},
            )
        #
        # Migrate config entry to new unique ID if the current
        # unique id is not a mac address.
        #
        # This was changed in 2023.1
        if not mac_address_matches and not unique_id_is_mac_address:
            hass.config_entries.async_update_entry(entry, unique_id=device_mac)

        issue = DEVICE_CONFLICT_ISSUE_FORMAT.format(entry.entry_id)
        if not mac_address_matches and unique_id_is_mac_address:
            # If the unique id is a mac address
            # and does not match we have the wrong device and we need
            # to abort the connection. This can happen if the DHCP
            # server changes the IP address of the device and we end up
            # connecting to the wrong device.
            if stored_device_name == device_info.name:
                # If the device name matches it might be a device replacement
                # or they made a mistake and flashed the same firmware on
                # multiple devices. In this case we start a repair flow
                # to ask them if its a mistake, or if they want to migrate
                # the config entry to the replacement hardware.
                shared_data = {
                    "name": device_info.name,
                    "mac": format_mac(device_mac),
                    "stored_mac": format_mac(unique_id),
                    "model": device_info.model,
                    "ip": self.host,
                }
                async_create_issue(
                    hass,
                    DOMAIN,
                    issue,
                    config_entry_id=entry.entry_id,
                    is_fixable=True,
                    severity=IssueSeverity.ERROR,
                    translation_key="device_conflict",
                    translation_placeholders=shared_data,
                    data={**shared_data, "entry_id": entry.entry_id},
                )
            _LOGGER.error(
                "Unexpected device found at %s; "
                "expected `%s` with mac address `%s`, "
                "found `%s` with mac address `%s`",
                self.host,
                stored_device_name,
                unique_id,
                device_info.name,
                device_mac,
            )
            await cli.disconnect()
            await reconnect_logic.stop()
            # We don't want to reconnect to the wrong device
            # so we stop the reconnect logic and disconnect
            # the client. When discovery finds the new IP address
            # for the device, the config entry will be updated
            # and we will connect to the correct device when
            # the config entry gets reloaded by the discovery
            # flow.
            return

        async_delete_issue(hass, DOMAIN, issue)
        # Make sure we have the correct device name stored
        # so we can map the device to ESPHome Dashboard config
        # If we got here, we know the mac address matches or we
        # did a migration to the mac address so we can update
        # the device name.
        if stored_device_name != device_info.name:
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_DEVICE_NAME: device_info.name}
            )

        api_version = cli.api_version
        assert api_version is not None, "API version must be set"
        entry_data.device_capabilities = await cli.device_capabilities_compat(
            device_info
        )
        device_wizard = None
        if entry_data.device_capabilities.wizard.configured:
            # aioesphomeapi imports the decompressor lazily when decoding the wizard.
            await async_import_module(hass, "compression.zstd")
            try:
                device_wizard = await cli.device_wizard()
            except InvalidWizardError as err:
                _LOGGER.warning("%s: Ignoring the device wizard: %s", self.host, err)
        entry_data.async_on_connect(hass, device_info, api_version)
        async_sendspin_on_connect(hass, entry_data)

        await self._handle_dynamic_encryption_key(device_info)

        if device_info.name:
            reconnect_logic.name = device_info.name

        if not device_info.friendly_name:
            _LOGGER.info(
                "No `friendly_name` set in the `esphome:` section of the "
                "YAML config for device '%s' (MAC: %s); It's recommended "
                "to add one for easier identification and better alignment "
                "with Home Assistant naming conventions",
                device_info.name,
                device_mac,
            )
        _async_setup_device_registry(hass, entry, entry_data)

        entry_data.async_update_device_state()
        await entry_data.async_update_static_infos(
            hass, entry, entity_infos, device_info.mac_address
        )
        # The wizard names entities by key, so publish it with their new infos
        entry_data.device_wizard = device_wizard
        _setup_services(hass, entry_data, services)

        bluetooth_source = device_info.bluetooth_mac_address or device_info.mac_address
        if not device_info.bluetooth_proxy_feature_flags_compat(api_version):
            bluetooth.async_remove_scanner(hass, bluetooth_source)
        # Connecting subscribes to the Bluetooth API of the device. The
        # device allows only one subscriber, so skip it when the user
        # disabled the Bluetooth entry of the scanner.
        elif bluetooth.async_remote_scanner_enabled(
            hass, bluetooth_source, entry_data.entry_id
        ):
            if TYPE_CHECKING:
                assert entry_data.main_device_entry_id is not None
            entry_data.disconnect_callbacks.add(
                async_connect_scanner(
                    hass,
                    self.entry,
                    entry_data,
                    cli,
                    device_info,
                    entry_data.main_device_entry_id,
                )
            )

        voice_assistant_flags = device_info.voice_assistant_feature_flags_compat(
            api_version
        )
        if voice_assistant_flags:
            if Platform.ASSIST_SATELLITE not in entry_data.loaded_platforms:
                # Create assist satellite entity
                await self.hass.config_entries.async_forward_entry_setups(
                    self.entry, [Platform.ASSIST_SATELLITE]
                )
                entry_data.loaded_platforms.add(Platform.ASSIST_SATELLITE)
        else:
            # Neither platform is reliably loaded here, so removal cannot live in them.
            _async_remove_voice_assistant_entities(hass, device_info.mac_address)

        # Unlike the satellite, the timer list stays loaded across disconnects so
        # that its timers keep running.
        if voice_assistant_flags & VoiceAssistantFeature.TIMERS:
            if Platform.TIMER_LIST not in entry_data.loaded_platforms:
                await self.hass.config_entries.async_forward_entry_setups(
                    self.entry, [Platform.TIMER_LIST]
                )
                entry_data.loaded_platforms.add(Platform.TIMER_LIST)
        else:
            await self._async_remove_timer_list(device_info.mac_address)

        # Setup can wait for this, so only after the platforms are forwarded
        entry_data.first_connect_done.set()

        if device_info.zwave_proxy_feature_flags:
            entry_data.disconnect_callbacks.add(
                cli.subscribe_zwave_proxy_request(self._async_zwave_proxy_request)
            )

        if (
            device_info.serial_proxies
            and api_version >= MIN_VERSION_SERIAL_PROXY_IDENTITY
        ):
            # The device answers with one message per port, then one per change
            entry_data.disconnect_callbacks.add(
                cli.subscribe_serial_proxy_identity(self._async_serial_proxy_identity)
            )

        cli.subscribe_home_assistant_states_and_services(
            on_state=entry_data.async_update_state,
            on_service_call=self.async_on_service_call,
            on_state_sub=self.async_on_state_subscription,
            on_state_request=self.async_on_state_request,
        )

        entry_data.async_save_to_store()
        _async_check_firmware_version(hass, entry, device_info, api_version)
        _async_check_using_api_password(hass, entry, device_info, bool(self.password))
        _async_check_voice_assistant_speaker(
            hass, entry, device_info, voice_assistant_flags
        )

    def _async_zwave_proxy_request(self, request: ZWaveProxyRequest) -> None:
        """Handle a request to create a zwave_js config flow."""
        if request.type != ZWaveProxyRequestType.HOME_ID_CHANGE:
            return
        # ESPHome will send a home id change on every connection
        # if the Z-Wave controller is connected to the ESPHome device
        # so we know for sure that the Z-Wave controller is connected
        # when we get the message. This makes it safe to start
        # the zwave_js config flow automatically even if the zwave_home_id
        # is 0 (not yet provisioned) as we know for sure the controller
        # is connected to the ESPHome device and do not have to guess
        # if it's a broken connection or Z-Wave controller or a not
        # yet provisioned controller.
        zwave_home_id: int = UNPACK_UINT32_BE(request.data[0:4])[0]
        entry_data = self.entry_data
        assert entry_data.device_info is not None
        assert entry_data.device_capabilities is not None
        # Capabilities are a snapshot from connect time; keep the home ID current.
        device_capabilities = entry_data.device_capabilities.to_dict()
        device_capabilities["zwave_proxy"]["home_id"] = zwave_home_id
        entry_data.device_capabilities = DeviceCapabilities.from_dict(
            device_capabilities
        )
        entry_data.async_save_to_store()
        entry_data.async_create_zwave_js_flow(
            self.hass, entry_data.device_info, zwave_home_id
        )

    @callback
    def _async_serial_proxy_identity(self, identity: SerialProxyIdentity) -> None:
        """Record what is behind a serial proxy port, from the snapshot or a hotplug."""
        identities = self.entry_data.serial_proxy_identities
        if (
            identity.instance in identities
            and identities[identity.instance] == identity
        ):
            return
        identities[identity.instance] = identity
        async_notify_serial_ports_changed(self.hass)

    async def on_disconnect(self, expected_disconnect: bool) -> None:
        """Run disconnect callbacks on API disconnect."""
        entry_data = self.entry_data
        hass = self.hass
        host = self.host
        name = entry_data.device_info.name if entry_data.device_info else host
        _LOGGER.debug(
            "%s: %s disconnected (expected=%s), running disconnected callbacks",
            name,
            host,
            expected_disconnect,
        )
        entry_data.async_on_disconnect(hass)
        entry_data.async_record_disconnect(expected_disconnect)
        if not hass.is_stopping:
            # Avoid marking every esphome entity as unavailable on shutdown
            # since it generates a lot of state changed events and database
            # writes when we already know we're shutting down and the state
            # will be cleared anyway.
            entry_data.async_update_device_state()

        if Platform.ASSIST_SATELLITE in self.entry_data.loaded_platforms:
            await self.hass.config_entries.async_unload_platforms(
                self.entry, [Platform.ASSIST_SATELLITE]
            )

            self.entry_data.loaded_platforms.remove(Platform.ASSIST_SATELLITE)

    async def _async_remove_timer_list(self, mac_address: str) -> None:
        """Remove the timer list of a device that no longer offers timers."""
        if Platform.TIMER_LIST in self.entry_data.loaded_platforms:
            await self.hass.config_entries.async_unload_platforms(
                self.entry, [Platform.TIMER_LIST]
            )
            self.entry_data.loaded_platforms.remove(Platform.TIMER_LIST)

        ent_reg = er.async_get(self.hass)
        if entity_id := ent_reg.async_get_entity_id(
            Platform.TIMER_LIST, DOMAIN, f"{mac_address}-{TIMER_LIST_KEY}"
        ):
            ent_reg.async_remove(entity_id)

    async def on_connect_error(self, err: Exception) -> None:
        """Start reauth flow if appropriate connect error type."""
        if not isinstance(
            err,
            (
                EncryptionPlaintextAPIError,
                RequiresEncryptionAPIError,
                InvalidEncryptionKeyAPIError,
                InvalidAuthAPIError,
            ),
        ):
            return

        if isinstance(err, InvalidEncryptionKeyAPIError):
            if (
                (received_name := err.received_name)
                and (received_mac := err.received_mac)
                and (unique_id := self.entry.unique_id)
                and ":" in unique_id
            ):
                formatted_received_mac = format_mac(received_mac)
                formatted_expected_mac = format_mac(unique_id)
                if formatted_received_mac != formatted_expected_mac:
                    _LOGGER.error(
                        "Unexpected device found at %s; "
                        "expected `%s` with mac address `%s`, "
                        "found `%s` with mac address `%s`",
                        self.host,
                        self.entry.data.get(CONF_DEVICE_NAME),
                        formatted_expected_mac,
                        received_name,
                        formatted_received_mac,
                    )
                    # If the device comes back online, discovery
                    # will update the config entry with the new IP address
                    # and reload which will try again to connect to the device.
                    # In the mean time we stop the reconnect logic
                    # so we don't keep trying to connect to the wrong device.
                    if self.reconnect_logic:
                        await self.reconnect_logic.stop()
                    return
        await self._start_reauth_and_disconnect()

    async def _start_reauth_and_disconnect(self) -> None:
        """Start reauth flow and stop reconnection attempts."""
        self.entry.async_start_reauth(self.hass)
        await self.cli.disconnect()
        if self.reconnect_logic:
            await self.reconnect_logic.stop()

    async def _async_provision_key_over_noise(self, new_key: bytes) -> bool:
        """Send the encryption key over a short lived zero PSK Noise connection.

        The well known all zeros PSK still runs a fresh ephemeral X25519
        exchange, so the key cannot be read by a passive listener on the
        network. This protects against sniffing only; it does not
        authenticate either side against an active man in the middle.

        Returns True if the device accepted the key. On failure the caller
        simply returns; provisioning runs again on the next connect cycle.
        """
        unique_id = self.entry.unique_id
        cli = async_create_api_client(
            self.hass,
            self.entry,
            self.zeroconf_instance,
            noise_psk=ZERO_NOISE_PSK,
        )
        device_name = self.entry.data.get(CONF_DEVICE_NAME, self.host)
        try:
            await cli.connect()
            if await cli.noise_encryption_set_key(new_key):
                return True
            _LOGGER.error(
                "Device %s (%s) rejected the encryption key",
                device_name,
                unique_id,
            )
        except InvalidEncryptionKeyAPIError:
            _LOGGER.error(
                "Device %s (%s) rejected the zero PSK handshake; it appears "
                "to already have an encryption key set",
                device_name,
                unique_id,
            )
        except APIConnectionError as ex:
            # Whatever went wrong, we never downgrade to a plaintext push;
            # provisioning simply runs again on the next connect cycle
            _LOGGER.error(
                "Error provisioning encryption key for device %s (%s): %s",
                device_name,
                unique_id,
                ex,
            )
        finally:
            await cli.disconnect(force=True)
        return False

    @callback
    def _async_schedule_dashboard_key_sync(
        self, device_info: EsphomeDeviceInfo, key: str
    ) -> None:
        """Schedule the best-effort dashboard key sync off the connect path."""
        self.entry.async_create_background_task(
            self.hass,
            self._async_sync_encryption_key_to_dashboard(device_info, key),
            "esphome-sync-encryption-key",
        )

    async def _async_sync_encryption_key_to_dashboard(
        self, device_info: EsphomeDeviceInfo, key: str
    ) -> None:
        """Best effort: tell the ESPHome dashboard about the provisioned key.

        Without this the dashboard has no way to know the key HA set on
        the device, so adopting the device generates a competing key and
        the next flash locks HA out. Never fails the connect flow: a
        dashboard without the endpoint (404/405) logs at debug, any
        other failure warns once per manager.
        """
        if (dashboard := async_get_dashboard(self.hass)) is None:
            return
        try:
            result = await dashboard.api.post_encryption_key(
                device_info.name, key, mac=self.entry.unique_id
            )
        except (aiohttp.ClientError, TimeoutError, json.JSONDecodeError) as err:
            if isinstance(err, aiohttp.ClientResponseError) and err.status in (
                404,
                405,
            ):
                # Endpoint absent — an old dashboard, not a failed store.
                _LOGGER.debug(
                    "The ESPHome dashboard does not support the encryption key "
                    "handoff for %s: %s",
                    device_info.name,
                    err,
                )
            else:
                self._async_warn_dashboard_key_sync_failed(device_info, err)
            return
        result_value = result.get("result") if isinstance(result, dict) else None
        reason = result.get("reason") if isinstance(result, dict) else None
        if isinstance(result_value, str) and result_value in _DASHBOARD_KEY_SYNC_OK:
            if reason:
                # Partial success: a duplicate-name sibling refused the
                # key and flashing it can still lock HA out.
                self._async_warn_dashboard_key_sync_failed(device_info, reason)
                return
            _LOGGER.debug(
                "Synced encryption key for %s to the ESPHome dashboard: %s",
                device_info.name,
                result,
            )
            return
        self._async_warn_dashboard_key_sync_failed(
            device_info, reason or f"unexpected response {result}"
        )

    @callback
    def _async_warn_dashboard_key_sync_failed(
        self, device_info: EsphomeDeviceInfo, cause: Exception | str
    ) -> None:
        """Warn once that the dashboard did not store the key."""
        if self._dashboard_key_sync_warned:
            return
        self._dashboard_key_sync_warned = True
        _LOGGER.warning(
            "The ESPHome dashboard could not store the encryption key for "
            "%s (%s), so installing that configuration may use a different "
            "key and lock Home Assistant out: %s",
            device_info.name,
            self.entry.unique_id,
            cause,
        )

    async def _handle_dynamic_encryption_key(
        self, device_info: EsphomeDeviceInfo
    ) -> None:
        """Handle dynamic encryption keys.

        If a device reports it supports encryption, but we connected without a key,
        we need to generate and store one.
        """
        noise_psk: str | None = self.entry.data.get(CONF_NOISE_PSK)
        if noise_psk:
            # We're already connected with this key, so it's proven valid;
            # re-offer it so a dashboard that missed the original handoff
            # (added later, upgraded, or temporarily unreachable) catches
            # up. Deliberately re-offered on every connect (no success
            # latch): the dashboard no-ops on an identical key, and a
            # dashboard whose copy was deleted out from under it gets it
            # back on the next connect.
            # Only keys in our storage are ours to push — a user-authored
            # YAML key is not (mirrors _async_clear_dynamic_encryption_key).
            # Background task: this runs on every connect and must not
            # delay entity setup.
            storage = await async_get_encryption_key_storage(self.hass)
            if self.entry.unique_id and (
                await storage.async_get_key(self.entry.unique_id) == noise_psk
            ):
                self._async_schedule_dashboard_key_sync(device_info, noise_psk)
            return

        if not device_info.api_encryption_supported:
            # device does not support encryption - nothing to do
            return

        # Connected to device without key and the device supports encryption
        storage = await async_get_encryption_key_storage(self.hass)

        # First check if we have a key in storage for this device
        from_storage: bool = False
        if self.entry.unique_id and (
            stored_key := await storage.async_get_key(self.entry.unique_id)
        ):
            _LOGGER.debug(
                "Retrieved encryption key from storage for device %s",
                self.entry.unique_id,
            )
            # Use the stored key
            new_key = stored_key.encode()
            new_key_str = stored_key
            from_storage = True
        else:
            # No stored key found, generate a new one
            _LOGGER.debug(
                "Generating new encryption key for device %s", self.entry.unique_id
            )
            new_key = base64.b64encode(secrets.token_bytes(32))
            new_key_str = new_key.decode()

        if device_info.api_encryption_provisionable:
            # New firmware: send the key over an encrypted zero PSK Noise
            # connection so it cannot be sniffed off the network
            if not await self._async_provision_key_over_noise(new_key):
                return
        else:
            # Old firmware only accepts the key over the existing plaintext
            # connection. Deprecated; will be removed after the usual window.
            try:
                result = await self.cli.noise_encryption_set_key(new_key)
            except APIConnectionError as ex:
                _LOGGER.error(
                    "Connection error while storing encryption key for device %s (%s): %s",
                    self.entry.data.get(CONF_DEVICE_NAME, self.host),
                    self.entry.unique_id,
                    ex,
                )
                return
            if not result:
                _LOGGER.error(
                    "Failed to set dynamic encryption key on device %s (%s)",
                    self.entry.data.get(CONF_DEVICE_NAME, self.host),
                    self.entry.unique_id,
                )
                return

        # Key stored successfully on device
        assert self.entry.unique_id is not None

        # Only store in storage if it was newly generated
        if not from_storage:
            await storage.async_store_key(self.entry.unique_id, new_key_str)

        # Always update config entry
        self.hass.config_entries.async_update_entry(
            self.entry,
            data={**self.entry.data, CONF_NOISE_PSK: new_key_str},
        )

        # The dashboard must learn the key or its next adoption/flash of
        # this device bakes in a competing key and locks HA out. Background
        # task: an unreachable dashboard must not stall entity setup.
        self._async_schedule_dashboard_key_sync(device_info, new_key_str)

        if from_storage:
            _LOGGER.info(
                "Set encryption key from storage on device %s (%s)",
                self.entry.data.get(CONF_DEVICE_NAME, self.host),
                self.entry.unique_id,
            )
        else:
            _LOGGER.info(
                "Generated and stored encryption key for device %s (%s)",
                self.entry.data.get(CONF_DEVICE_NAME, self.host),
                self.entry.unique_id,
            )

    @callback
    def _async_handle_logging_changed(self, _event: Event) -> None:
        """Handle when the logging level changes."""
        self.cli.set_debug(_LOGGER.isEnabledFor(logging.DEBUG))
        if self.entry.options.get(CONF_SUBSCRIBE_LOGS) and self._log_level != (
            new_log_level := self._async_get_equivalent_log_level()
        ):
            self._async_subscribe_logs(new_log_level)

    @callback
    def _async_cleanup(self) -> None:
        """Cleanup stale issues and entities."""
        assert self.entry_data.device_info is not None
        ent_reg = er.async_get(self.hass)
        # Cleanup stale assist_in_progress entity and issue,
        # Remove this after 2026.4
        if not (
            stale_entry_entity_id := ent_reg.async_get_entity_id(
                Platform.BINARY_SENSOR,
                DOMAIN,
                f"{self.entry_data.device_info.mac_address}-assist_in_progress",
            )
        ):
            return
        stale_entry = ent_reg.async_get(stale_entry_entity_id)
        assert stale_entry is not None
        ent_reg.async_remove(stale_entry_entity_id)
        issue_reg = ir.async_get(self.hass)
        if issue := issue_reg.async_get_issue(
            DOMAIN, f"assist_in_progress_deprecated_{stale_entry.id}"
        ):
            issue_reg.async_delete(DOMAIN, issue.issue_id)

    async def async_start(self) -> None:
        """Start the esphome connection manager."""
        hass = self.hass
        entry = self.entry
        entry_data = self.entry_data

        if entry.options.get(CONF_ALLOW_SERVICE_CALLS, DEFAULT_ALLOW_SERVICE_CALLS):
            async_delete_issue(hass, DOMAIN, self.services_issue)

        reconnect_logic = ReconnectLogic(
            client=self.cli,
            on_connect=self.on_connect,
            on_disconnect=self.on_disconnect,
            zeroconf_instance=self.zeroconf_instance,
            name=entry.data.get(CONF_DEVICE_NAME, self.host),
            on_connect_error=self.on_connect_error,
        )
        self.reconnect_logic = reconnect_logic

        # Use async_listen instead of async_listen_once so that we don't deregister
        # the callback twice when shutting down Home Assistant.
        # "Unable to remove unknown listener
        # <function EventBus.async_listen_once.<locals>.onetime_listener>"
        # We only close the connection at the last possible moment
        # when the CLOSE event is fired so anything using a Bluetooth
        # proxy has a chance to shut down properly.
        bus = hass.bus
        cleanups = (
            bus.async_listen(EVENT_HOMEASSISTANT_CLOSE, self.on_stop),
            bus.async_listen(EVENT_LOGGING_CHANGED, self._async_handle_logging_changed),
            reconnect_logic.stop_callback,
        )
        entry_data.cleanup_callbacks.extend(cleanups)

        infos, services = await entry_data.async_load_from_store(
            restore_states=bool(entry.unique_id)
        )
        if entry.unique_id:
            # Restored entities on child devices need the main device as parent,
            # but a never connected entry should not get a blank device
            if infos:
                entry_data.main_device_entry_id = (
                    dr.async_get(hass)
                    .async_get_or_create(
                        config_entry_id=entry.entry_id,
                        connections={(dr.CONNECTION_NETWORK_MAC, entry.unique_id)},
                    )
                    .id
                )
            await entry_data.async_update_static_infos(
                hass, entry, infos, entry.unique_id.upper()
            )
        _setup_services(hass, entry_data, services)

        if (device_info := entry_data.device_info) is not None:
            self._async_cleanup()
            if device_info.name:
                reconnect_logic.name = device_info.name
            # Seed the backoff cap from the restored device_info so the first
            # reconnect after a restart already caps for a deep-sleep device,
            # before the first live connect refreshes it.
            reconnect_logic.deep_sleep = device_info.has_deep_sleep
            if (
                bluetooth_mac_address := device_info.bluetooth_mac_address
            ) and entry.data.get(CONF_BLUETOOTH_MAC_ADDRESS) != bluetooth_mac_address:
                hass.config_entries.async_update_entry(
                    entry,
                    data={
                        **entry.data,
                        CONF_BLUETOOTH_MAC_ADDRESS: bluetooth_mac_address,
                    },
                )
            if entry.unique_id is None:
                hass.config_entries.async_update_entry(
                    entry, unique_id=format_mac(device_info.mac_address)
                )

        await reconnect_logic.start()

        # After start(), the last call that can raise, so a failed setup
        # cannot leak the route; before the BLE wait below so a dial-in can
        # satisfy the first connect during a short wake window
        self._async_register_outgoing_target(reconnect_logic)

        # Wait for a cached BLE proxy to register its scanner before finishing setup.
        if (
            device_info := entry_data.device_info
        ) is not None and device_info.bluetooth_proxy_feature_flags_compat(
            entry_data.api_version
        ):
            try:
                async with asyncio.timeout(STARTUP_SCANNER_WAIT):
                    await entry_data.first_connect_done.wait()
            except TimeoutError:
                _LOGGER.debug(
                    "%s: Timed out waiting for Bluetooth scanner to register",
                    self.host,
                )


@callback
def async_get_manufacturer_model(device_info: EsphomeDeviceInfo) -> tuple[str, str]:
    """Return the manufacturer and model to use for a device."""
    if device_info.project_name:
        project_name = device_info.project_name.split(".")
        return project_name[0], project_name[1]
    return device_info.manufacturer or "espressif", device_info.model


@callback
def _async_setup_device_registry(
    hass: HomeAssistant, entry: ESPHomeConfigEntry, entry_data: RuntimeEntryData
) -> None:
    """Set up device registry feature for a particular config entry."""
    device_info = entry_data.device_info
    if TYPE_CHECKING:
        assert device_info is not None

    device_registry = dr.async_get(hass)
    sw_version = device_info.esphome_version
    if device_info.compilation_time:
        sw_version += f" ({device_info.compilation_time})"

    configuration_url = None
    if device_info.webserver_port > 0:
        entry_host = entry.data["host"]
        host = f"[{entry_host}]" if ":" in entry_host else entry_host
        configuration_url = f"http://{host}:{device_info.webserver_port}"
    elif (
        (dashboard := async_get_dashboard(hass))
        and dashboard.data
        and dashboard.data.get(device_info.name)
    ):
        configuration_url = f"homeassistant://app/{dashboard.addon_slug}"

    manufacturer, model = async_get_manufacturer_model(device_info)
    if device_info.project_name:
        sw_version = (
            f"{device_info.project_version} (ESPHome {device_info.esphome_version})"
        )

    suggested_area: str | None = None
    if device_info.area.name:
        # Prefer device_info.area over suggested_area when area name is not empty
        suggested_area = device_info.area.name
    elif device_info.suggested_area:
        suggested_area = device_info.suggested_area

    device_entry = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        configuration_url=configuration_url,
        connections={(dr.CONNECTION_NETWORK_MAC, device_info.mac_address)},
        name=entry_data.friendly_name or entry_data.name,
        manufacturer=manufacturer,
        model=model,
        sw_version=sw_version,
        suggested_area=suggested_area,
    )
    entry_data.main_device_entry_id = device_entry.id

    areas_by_id = {area.area_id: area for area in device_info.areas}
    valid_identifiers: set[tuple[str, str]] = set()
    for sub_device in device_info.devices:
        if sub_device.device_id not in entry_data.sub_device_ids:
            # Unsupported relation to the main device, reported with the entities
            continue

        sub_device_suggested_area: str | None = None
        if (area := areas_by_id.get(sub_device.area_id)) is not None:
            sub_device_suggested_area = area.name

        identifier = (DOMAIN, f"{device_info.mac_address}_{sub_device.device_id}")
        valid_identifiers.add(identifier)

        # A sub device whose relation changed is removed and restored from the
        # deleted one as a device of the other kind, keeping its id. Its
        # entities are detached meanwhile so they are not removed with it
        entity_ids: list[str] = []
        sub_device_entry: dr.AnyDeviceEntry
        if sub_device.relation is DeviceRelation.VIA:
            if (
                child_device := device_registry.async_get_child_device_by_identifier(
                    identifier, entry.entry_id
                )
            ) is not None:
                entity_ids = _async_detach_entities(hass, child_device.id)
                device_registry.async_remove_device(child_device.id)
            sub_device_entry = device_registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={identifier},
                name=sub_device.name or device_entry.name,
                manufacturer=manufacturer,
                model=model,
                sw_version=sw_version,
                suggested_area=sub_device_suggested_area,
                via_device_id=device_entry.id,
            )
        else:
            if (
                via_device := device_registry.async_get_device_by_identifier(
                    identifier, entry.entry_id
                )
            ) is not None:
                entity_ids = _async_detach_entities(hass, via_device.id)
                device_registry.async_remove_device(via_device.id)
            sub_device_entry = device_registry.async_get_or_create_child(
                config_entry_id=entry.entry_id,
                identifiers={identifier},
                name=sub_device.name or device_entry.name,
                parent_device_id=device_entry.id,
                suggested_area=sub_device_suggested_area,
            )

        _async_attach_entities(hass, entity_ids, sub_device_entry.id)

    # Remove the sub devices that no longer exist
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if device.id != device_entry.id and not device.identifiers & valid_identifiers:
            device_registry.async_remove_device(device.id)
    for child_device_entry in dr.async_child_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        if not child_device_entry.identifiers & valid_identifiers:
            device_registry.async_remove_device(child_device_entry.id)


@callback
def _async_detach_entities(hass: HomeAssistant, device_id: str) -> list[str]:
    """Detach the entities of a device so they survive its removal."""
    ent_reg = er.async_get(hass)
    entity_ids = [
        entity_entry.entity_id
        for entity_entry in er.async_entries_for_device(
            ent_reg, device_id, include_disabled_entities=True
        )
    ]
    for entity_id in entity_ids:
        ent_reg.async_update_entity(entity_id, device_id=None)
    return entity_ids


@callback
def _async_attach_entities(
    hass: HomeAssistant, entity_ids: list[str], device_id: str
) -> None:
    """Attach entities to a device."""
    ent_reg = er.async_get(hass)
    for entity_id in entity_ids:
        ent_reg.async_update_entity(entity_id, device_id=device_id)


class ServiceMetadata(NamedTuple):
    """Metadata for services."""

    validator: Any
    example: str
    selector: dict[str, Any]
    description: str | None = None


ARG_TYPE_METADATA = {
    UserServiceArgType.BOOL: ServiceMetadata(
        validator=cv.boolean,
        example="False",
        selector={"boolean": None},
    ),
    UserServiceArgType.INT: ServiceMetadata(
        validator=probatio.Coerce(int),
        example="42",
        selector={"number": {CONF_MODE: "box"}},
    ),
    UserServiceArgType.FLOAT: ServiceMetadata(
        validator=probatio.Coerce(float),
        example="12.3",
        selector={"number": {CONF_MODE: "box", "step": 1e-3}},
    ),
    UserServiceArgType.STRING: ServiceMetadata(
        validator=cv.string,
        example="Example text",
        selector={"text": None},
    ),
    UserServiceArgType.BOOL_ARRAY: ServiceMetadata(
        validator=[cv.boolean],
        description="A list of boolean values.",
        example="[True, False]",
        selector={"object": {}},
    ),
    UserServiceArgType.INT_ARRAY: ServiceMetadata(
        validator=[probatio.Coerce(int)],
        description="A list of integer values.",
        example="[42, 34]",
        selector={"object": {}},
    ),
    UserServiceArgType.FLOAT_ARRAY: ServiceMetadata(
        validator=[probatio.Coerce(float)],
        description="A list of floating point numbers.",
        example="[ 12.3, 34.5 ]",
        selector={"object": {}},
    ),
    UserServiceArgType.STRING_ARRAY: ServiceMetadata(
        validator=[cv.string],
        description="A list of strings.",
        example="['Example text', 'Another example']",
        selector={"object": {}},
    ),
}


async def execute_service(
    entry_data: RuntimeEntryData,
    service: UserService,
    call: ServiceCall,
    *,
    supports_response: SupportsResponseType,
) -> ServiceResponse:
    """Execute a service on a node and optionally wait for response."""
    # Determine if we should wait for a response
    # NONE: fire and forget
    # OPTIONAL/ONLY/STATUS: always wait for success/error confirmation
    wait_for_response = supports_response != SupportsResponseType.NONE

    if not wait_for_response:
        # Fire and forget - no response expected
        try:
            await entry_data.client.execute_service(service, call.data)
        except APIConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_call_failed",
                translation_placeholders={
                    "call_name": service.name,
                    "device_name": entry_data.name,
                    "error": str(err),
                },
            ) from err
        else:
            return None

    # Determine if we need response_data from ESPHome
    # ONLY: always need response_data
    # OPTIONAL: only if caller requested it
    # STATUS: never need response_data (just success/error)
    need_response_data = supports_response == SupportsResponseType.ONLY or (
        supports_response == SupportsResponseType.OPTIONAL and call.return_response
    )

    try:
        response: (
            ExecuteServiceResponse | None
        ) = await entry_data.client.execute_service(
            service,
            call.data,
            return_response=need_response_data,
        )
    except APIConnectionError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="action_call_failed",
            translation_placeholders={
                "call_name": service.name,
                "device_name": entry_data.name,
                "error": str(err),
            },
        ) from err
    except TimeoutError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="action_call_timeout",
            translation_placeholders={
                "call_name": service.name,
                "device_name": entry_data.name,
            },
        ) from err

    assert response is not None

    if not response.success:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="action_call_failed",
            translation_placeholders={
                "call_name": service.name,
                "device_name": entry_data.name,
                "error": response.error_message,
            },
        )

    # Parse and return response data as JSON if we requested it
    if need_response_data and response.response_data:
        try:
            return json_loads_object(response.response_data)
        except ValueError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_call_failed",
                translation_placeholders={
                    "call_name": service.name,
                    "device_name": entry_data.name,
                    "error": f"Invalid JSON response: {err}",
                },
            ) from err
    return None


def build_service_name(device_info: EsphomeDeviceInfo, service: UserService) -> str:
    """Build a service name for a node."""
    return f"{device_info.name.replace('-', '_')}_{service.name}"


# Map ESPHome SupportsResponseType to Home Assistant SupportsResponse
# STATUS (100) is ESPHome-specific: waits for success/error internally but
# doesn't return data to HA, so it maps to NONE from HA's perspective
_RESPONSE_TYPE_MAPPER = EsphomeEnumMapper[SupportsResponseType, SupportsResponse](
    {
        SupportsResponseType.NONE: SupportsResponse.NONE,
        SupportsResponseType.OPTIONAL: SupportsResponse.OPTIONAL,
        SupportsResponseType.ONLY: SupportsResponse.ONLY,
        SupportsResponseType.STATUS: SupportsResponse.NONE,
    }
)


@callback
def _async_register_service(
    hass: HomeAssistant,
    entry_data: RuntimeEntryData,
    device_info: EsphomeDeviceInfo,
    service: UserService,
) -> None:
    """Register a service on a node."""
    service_name = build_service_name(device_info, service)
    schema = {}
    fields = {}

    for arg in service.args:
        if arg.type not in ARG_TYPE_METADATA:
            _LOGGER.error(
                "Can't register service %s because %s is of unknown type %s",
                service_name,
                arg.name,
                arg.type,
            )
            return
        metadata = ARG_TYPE_METADATA[arg.type]
        schema[probatio.Required(arg.name)] = metadata.validator
        fields[arg.name] = {
            "name": arg.name,
            "required": True,
            "description": metadata.description,
            "example": metadata.example,
            "selector": metadata.selector,
        }

    # Get the supports_response from the service, defaulting to NONE
    esphome_supports_response = service.supports_response or SupportsResponseType.NONE
    ha_supports_response = _RESPONSE_TYPE_MAPPER.from_esphome(esphome_supports_response)

    # Cannot be moved: action names come from the device
    # pylint: disable-next=home-assistant-action-registered-outside-services-module
    hass.services.async_register(
        DOMAIN,
        service_name,
        partial(
            execute_service,
            entry_data,
            service,
            supports_response=esphome_supports_response,
        ),
        probatio.Schema(schema),
        supports_response=ha_supports_response,
    )
    async_set_service_schema(
        hass,
        DOMAIN,
        service_name,
        {
            "description": (
                f"Performs the action {service.name} of the node {device_info.name}"
            ),
            "fields": fields,
        },
    )


@callback
def _setup_services(
    hass: HomeAssistant, entry_data: RuntimeEntryData, services: list[UserService]
) -> None:
    device_info = entry_data.device_info
    if device_info is None:
        # Can happen if device has never connected or .storage cleared
        return
    old_services = entry_data.services.copy()
    to_unregister: list[UserService] = []
    to_register: list[UserService] = []
    for service in services:
        if service.key in old_services:
            # Already exists
            if (matching := old_services.pop(service.key)) != service:
                # Need to re-register
                to_unregister.append(matching)
                to_register.append(service)
        else:
            # New service
            to_register.append(service)

    to_unregister.extend(old_services.values())

    entry_data.services = {serv.key: serv for serv in services}

    for service in to_unregister:
        service_name = build_service_name(device_info, service)
        hass.services.async_remove(DOMAIN, service_name)

    for service in to_register:
        _async_register_service(hass, entry_data, device_info, service)


async def cleanup_instance(
    hass: HomeAssistant, entry: ESPHomeConfigEntry
) -> RuntimeEntryData:
    """Cleanup the esphome client if it exists."""
    data = entry.runtime_data
    was_connected = data.available
    data.async_on_disconnect(hass)
    for cleanup_callback in data.cleanup_callbacks:
        cleanup_callback()
    try:
        await data.client.disconnect()
    finally:
        if was_connected:
            # on_disconnect runs in a background task that may not have
            # persisted yet; the connection was closed by us, so it is expected
            data.async_record_disconnect(expected_disconnect=True)
        await data.async_cleanup()
    return data


async def async_replace_device(
    hass: HomeAssistant,
    entry_id: str,
    old_mac: str,  # will be lower case (format_mac)
    new_mac: str,  # will be lower case (format_mac)
) -> None:
    """Migrate an ESPHome entry to replace an existing device."""
    entry = hass.config_entries.async_get_entry(entry_id)
    assert entry is not None
    hass.config_entries.async_update_entry(entry, unique_id=new_mac)

    upper_mac = new_mac.upper()
    old_upper_mac = old_mac.upper()

    def swap_mac(identifiers: set[tuple[str, str]]) -> set[tuple[str, str]] | None:
        """Return the identifiers with the mac replaced, or None if none carries it."""
        swapped = {
            (domain, upper_mac + identifier[len(old_upper_mac) :])
            if identifier.startswith(old_upper_mac)
            else (domain, identifier)
            for domain, identifier in identifiers
        }
        return swapped if swapped != identifiers else None

    dev_reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        if (dr.CONNECTION_NETWORK_MAC, old_mac) in device.connections:
            dev_reg.async_update_device(
                device.id,
                new_connections={(dr.CONNECTION_NETWORK_MAC, new_mac)},
            )
        elif (new_identifiers := swap_mac(device.identifiers)) is not None:
            # A sub device reached via the main device
            dev_reg.async_update_device(device.id, new_identifiers=new_identifiers)
    for child_device in dr.async_child_entries_for_config_entry(
        dev_reg, entry.entry_id
    ):
        if (new_identifiers := swap_mac(child_device.identifiers)) is not None:
            dev_reg.async_update_child_device(
                child_device.id, new_identifiers=new_identifiers
            )

    ent_reg = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        # The mac is the leading segment of the unique id in every format,
        # so swap the prefix without parsing the rest.
        if entity.unique_id.startswith(old_upper_mac):
            new_unique_id = upper_mac + entity.unique_id[len(old_upper_mac) :]
            if new_unique_id != entity.unique_id:
                ent_reg.async_update_entity(
                    entity.entity_id, new_unique_id=new_unique_id
                )

    domain_data = DomainData.get(hass)
    store = domain_data.get_or_create_store(hass, entry)
    if data := await store.async_load():
        data["device_info"]["mac_address"] = upper_mac
        await store.async_save(data)
