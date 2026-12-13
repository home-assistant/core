"""Class to manage devices."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
import logging
from typing import TYPE_CHECKING, Any

from voip_utils import CallInfo, RegistrationInfo, VoipDatagramProtocol
from voip_utils.sip import SipEndpoint

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.typing import Undefined

from .const import DOMAIN
from .store import DeviceContact, DeviceContacts, VoipStore

if TYPE_CHECKING:
    from . import VoipConfigEntry

_LOGGER = logging.getLogger(__name__)


@dataclass
class VoIPDevice:
    """Class to store device."""

    voip_id: str
    device_id: str
    is_active: bool = False
    update_listeners: list[Callable[[VoIPDevice], None]] = field(default_factory=list)
    protocol: VoipDatagramProtocol | None = None
    contact: SipEndpoint | None = None
    incoming_only: bool = False
    call_peer_host: str | None = None

    @property
    def caller_id(self) -> str:
        """Return the SIP identity without the proxy used to identify the device."""
        if self.voip_id.startswith("via/"):
            return self.voip_id.split("/", 2)[2]
        return self.voip_id

    @callback
    def set_is_active(self, active: bool) -> None:
        """Set active state."""
        self.is_active = active
        for listener in self.update_listeners:
            listener(self)

    @callback
    def async_listen_update(
        self, listener: Callable[[VoIPDevice], None]
    ) -> Callable[[], None]:
        """Listen for updates."""
        self.update_listeners.append(listener)
        return lambda: self.update_listeners.remove(listener)

    @callback
    def async_allow_call(self, hass: HomeAssistant) -> bool:
        """Return if call is allowed."""
        ent_reg = er.async_get(hass)

        allowed_call_entity_id = ent_reg.async_get_entity_id(
            "switch", DOMAIN, f"{self.voip_id}-allow_call"
        )
        # If 2 requests come in fast, the device registry entry has been created
        # but entity might not exist yet.
        if allowed_call_entity_id is None:
            return False

        if state := hass.states.get(allowed_call_entity_id):
            return state.state == "on"

        return False

    def get_pipeline_entity_id(self, hass: HomeAssistant) -> str | None:
        """Return entity id for pipeline select."""
        ent_reg = er.async_get(hass)
        return ent_reg.async_get_entity_id("select", DOMAIN, f"{self.voip_id}-pipeline")

    def get_vad_sensitivity_entity_id(self, hass: HomeAssistant) -> str | None:
        """Return entity id for VAD sensitivity."""
        ent_reg = er.async_get(hass)
        return ent_reg.async_get_entity_id(
            "select", DOMAIN, f"{self.voip_id}-vad_sensitivity"
        )


class VoIPDevices:
    """Class to store devices."""

    def __init__(
        self, hass: HomeAssistant, config_entry: VoipConfigEntry, store: VoipStore
    ) -> None:
        """Initialize VoIP devices."""
        self.hass = hass
        self.config_entry = config_entry
        self._new_device_listeners: list[Callable[[VoIPDevice], None]] = []
        self.devices: dict[str, VoIPDevice] = {}
        self.device_store = store

    async def async_setup(self) -> None:
        """Set up devices."""
        for device in dr.async_entries_for_config_entry(
            dr.async_get(self.hass), self.config_entry.entry_id
        ):
            voip_id = next(
                (item[1] for item in device.identifiers if item[0] == DOMAIN), None
            )
            if voip_id is None:
                continue
            devices_data: DeviceContacts = await self.device_store.async_load_devices()
            device_data: DeviceContact | None = devices_data.get(voip_id)
            _LOGGER.debug("Loaded device data for %s: %s", voip_id, device_data)
            self.devices[voip_id] = VoIPDevice(
                voip_id=voip_id,
                device_id=device.id,
                contact=SipEndpoint(device_data.contact)
                if device_data and device_data.contact
                else None,
                incoming_only=device_data is not None
                and (device_data.incoming_only or device_data == DeviceContact(None)),
                call_peer_host=device_data.call_peer_host if device_data else None,
            )

        @callback
        def async_device_removed(ev: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
            """Handle device removed."""
            removed_id = ev.data["device_id"]
            self.devices = {
                voip_id: voip_device
                for voip_id, voip_device in self.devices.items()
                if voip_device.device_id != removed_id
            }

        self.config_entry.async_on_unload(
            self.hass.bus.async_listen(
                dr.EVENT_DEVICE_REGISTRY_UPDATED,
                async_device_removed,
                callback(lambda event_data: event_data["action"] == "remove"),
            )
        )

    @callback
    def async_add_new_device_listener(
        self, listener: Callable[[VoIPDevice], None]
    ) -> None:
        """Add a new device listener."""
        self._new_device_listeners.append(listener)

    def _resolve_device_id(
        self, request: CallInfo | RegistrationInfo
    ) -> tuple[str, str | None]:
        """Match incoming traffic by account and source. Answers use the dialed account."""
        endpoint = request.caller_endpoint
        if endpoint is None:
            raise RuntimeError("Could not identify VOIP caller")
        uri = endpoint.uri
        if not request.peer_address or (
            isinstance(request, CallInfo) and request.local_rtp_port is not None
        ):
            return uri, None

        peer = request.peer_address[0]
        peer_id = f"via/{peer}/{uri}"
        known = self.devices.get(uri)
        if known and known.call_peer_host == peer:
            return uri, peer

        if scoped := self.devices.get(peer_id):
            # A pending registration must not interrupt an approved phone's
            # first call after upgrading from storage without a peer address.
            if (
                isinstance(request, CallInfo)
                and known is not None
                and not known.incoming_only
                and known.call_peer_host is None
                and known.async_allow_call(self.hass)
                and not scoped.async_allow_call(self.hass)
            ):
                return uri, peer
            return peer_id, peer

        if known and known.incoming_only:
            # A host-only registration without a stored peer is bound to its URI host.
            approved_peer = known.call_peer_host
            if approved_peer is None and endpoint.username is None:
                approved_peer = endpoint.host
            return (uri if peer == approved_peer else peer_id), peer

        if isinstance(request, RegistrationInfo):
            if endpoint.username is not None:
                return (peer_id if known else uri), peer
            if endpoint.host == peer and endpoint.host in self.devices:
                return endpoint.host, peer
            if peer != (
                known.call_peer_host
                if known and known.call_peer_host
                else endpoint.host
            ):
                return peer_id, peer
        return uri, peer

    @callback
    def async_get_or_create(self, call_info: CallInfo | RegistrationInfo) -> VoIPDevice:
        """Get or create a device."""
        # REGISTER permits incoming calls. Only calls update the outbound contact.
        contact = (
            call_info.contact_endpoint if isinstance(call_info, CallInfo) else None
        )
        user_agent = call_info.headers.get("user-agent", "")
        user_agent_parts = user_agent.split()
        if len(user_agent_parts) == 3 and user_agent_parts[0] == "Grandstream":
            manuf = user_agent_parts[0]
            model: str | None = user_agent_parts[1]
            fw_version = user_agent_parts[2]
        else:
            manuf = None
            model = user_agent or None
            fw_version = None

        dev_reg = dr.async_get(self.hass)
        voip_id, peer_host = self._resolve_device_id(call_info)
        host = call_info.caller_endpoint.host
        voip_device = self.devices.get(voip_id)
        first_request_for_uri = voip_device is None
        peer_scoped = voip_id.startswith("via/")

        if isinstance(call_info, RegistrationInfo):
            # An unauthenticated registration can discover a phone, but cannot
            # change the metadata or outbound contact of an existing device.
            if voip_device is not None:
                return voip_device
            host = call_info.peer_address[0]
        elif peer_scoped and peer_host:
            host = peer_host

        if voip_device is None and isinstance(call_info, CallInfo) and not peer_scoped:
            old_id = call_info.caller_endpoint.host
            voip_device = self.devices.get(old_id)
            if voip_device is not None:
                del self.devices[old_id]
                voip_device.voip_id = voip_id
                self.devices[voip_id] = voip_device
                dev_reg.async_update_device(
                    voip_device.device_id, new_identifiers={(DOMAIN, voip_id)}
                )
                # Migrate entities
                old_prefix = f"{old_id}-"

                def entity_migrator(entry: er.RegistryEntry) -> dict[str, Any] | None:
                    """Migrate entities."""
                    if not entry.unique_id.startswith(old_prefix):
                        return None
                    key = entry.unique_id[len(old_prefix) :]
                    return {
                        "new_unique_id": f"{voip_id}-{key}",
                    }

                self.config_entry.async_create_task(
                    self.hass,
                    er.async_migrate_entries(
                        self.hass, self.config_entry.entry_id, entity_migrator
                    ),
                    f"voip migrating entities {voip_id}",
                )

        # Update device with latest info
        device = dev_reg.async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={(DOMAIN, voip_id)},
            name=host if first_request_for_uri else Undefined,
            manufacturer=manuf,
            model=model,
            sw_version=fw_version,
            configuration_url=f"http://{host}" if first_request_for_uri else Undefined,
        )

        if voip_device is not None:
            if voip_device.incoming_only:
                return voip_device
            learn_peer = (
                voip_device.call_peer_host is None
                and peer_host is not None
                and (first_request_for_uri or voip_device.async_allow_call(self.hass))
            )
            if (
                not first_request_for_uri
                and not learn_peer
                and (contact is None or voip_device.contact == contact)
            ):
                return voip_device
            if learn_peer:
                voip_device.call_peer_host = peer_host
            if contact is not None:
                voip_device.contact = contact
            self._async_save_device(voip_device)
            return voip_device

        incoming_only = isinstance(call_info, RegistrationInfo) or peer_scoped
        voip_device = self.devices[voip_id] = VoIPDevice(
            voip_id=voip_id,
            device_id=device.id,
            contact=None if incoming_only else contact,
            incoming_only=incoming_only,
            call_peer_host=peer_host,
        )
        self._async_save_device(voip_device)

        for listener in self._new_device_listeners:
            listener(voip_device)

        return voip_device

    @callback
    def _async_save_device(self, device: VoIPDevice) -> None:
        if (
            device.contact is None
            and device.call_peer_host is None
            and not device.incoming_only
        ):
            return
        self.config_entry.async_create_task(
            self.hass,
            self.device_store.async_update_device(
                device.voip_id,
                device.contact.sip_header if device.contact else None,
                device.call_peer_host,
                device.incoming_only,
            ),
            "save VoIP device contact",
        )

    def __iter__(self) -> Iterator[VoIPDevice]:
        """Iterate over devices."""
        return iter(self.devices.values())
