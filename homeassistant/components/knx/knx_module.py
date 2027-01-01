"""Base module for the KNX integration."""

import logging
from typing import cast

from xknx import XKNX
from xknx.core import XknxConnectionState
from xknx.core.state_updater import StateTrackerType, TrackerOptions
from xknx.core.telegram_queue import TelegramQueue
from xknx.dpt import DPTBase
from xknx.exceptions import ConversionError, CouldNotParseTelegram
from xknx.io import ConnectionConfig, ConnectionType, SecureConfig
from xknx.telegram import AddressFilter, Telegram
from xknx.telegram.address import DeviceGroupAddress, GroupAddress, InternalGroupAddress
from xknx.telegram.apci import GroupValueResponse, GroupValueWrite

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_EVENT,
    CONF_HOST,
    CONF_PORT,
    CONF_TYPE,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_KNX_CONNECTION_TYPE,
    CONF_KNX_INDIVIDUAL_ADDRESS,
    CONF_KNX_KNXKEY_FILENAME,
    CONF_KNX_KNXKEY_PASSWORD,
    CONF_KNX_LOCAL_IP,
    CONF_KNX_MCAST_GRP,
    CONF_KNX_MCAST_PORT,
    CONF_KNX_RATE_LIMIT,
    CONF_KNX_ROUTE_BACK,
    CONF_KNX_ROUTING,
    CONF_KNX_ROUTING_BACKBONE_KEY,
    CONF_KNX_ROUTING_SECURE,
    CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE,
    CONF_KNX_SECURE_DEVICE_AUTHENTICATION,
    CONF_KNX_SECURE_USER_ID,
    CONF_KNX_SECURE_USER_PASSWORD,
    CONF_KNX_STATE_UPDATER,
    CONF_KNX_TUNNEL_ENDPOINT_IA,
    CONF_KNX_TUNNELING,
    CONF_KNX_TUNNELING_TCP,
    CONF_KNX_TUNNELING_TCP_SECURE,
    DOMAIN,
    KNX_ADDRESS,
    SIGNAL_KNX_CONNECTION_STATE_CHANGED,
    ExposeGroupAddress,
    GroupAddressEntity,
    KNXConfigEntryOptions,
    KnxEntityIdentifier,
)
from .device import KNXInterfaceDevice
from .expose import KnxExposeEntity, KnxExposeTime
from .project import KNXProject
from .repairs import data_secure_group_key_issue_dispatcher
from .storage.config_store import KNXConfigStore
from .storage.expose_controller import ExposeController
from .storage.time_server import TimeServerController
from .telegrams import Telegrams

_LOGGER = logging.getLogger(__name__)


class KNXModule:
    """Representation of KNX Object."""

    def __init__(
        self, hass: HomeAssistant, config: ConfigType, entry: ConfigEntry
    ) -> None:
        """Initialize KNX module."""
        self.hass = hass
        self.config_yaml = config
        self.connected = False
        self.yaml_exposures: list[KnxExposeEntity | KnxExposeTime] = []
        self.service_exposures: dict[str, KnxExposeEntity | KnxExposeTime] = {}
        self.ui_expose_controller = ExposeController()
        self.ui_time_server_controller = TimeServerController()
        self.entry = entry

        self.config_store = KNXConfigStore(hass=hass, config_entry=entry)

        default_state_updater = (
            TrackerOptions(tracker_type=StateTrackerType.EXPIRE, update_interval_min=60)
            if self.entry.options[CONF_KNX_STATE_UPDATER]
            else TrackerOptions(
                tracker_type=StateTrackerType.INIT, update_interval_min=60
            )
        )
        # loading the project data sets the address format
        self.xknx = XKNX(
            connection_config=self.connection_config(),
            rate_limit=self.entry.options[CONF_KNX_RATE_LIMIT],
            state_updater=default_state_updater,
        )
        self.xknx.connection_manager.register_connection_state_changed_cb(
            self.connection_state_changed_cb
        )
        self.project = KNXProject(hass=hass, entry=entry, xknx=self.xknx)
        self.telegrams = Telegrams(
            hass=hass,
            config_entry_id=entry.entry_id,
            xknx=self.xknx,
            project=self.project,
            config=cast(KNXConfigEntryOptions, entry.options),
        )
        self.interface_device = KNXInterfaceDevice(
            hass=hass, entry=entry, xknx=self.xknx
        )

        self._address_filter_transcoder: dict[AddressFilter, type[DPTBase]] = {}
        self.group_address_transcoder: dict[DeviceGroupAddress, type[DPTBase]] = {}
        # entities added to Home Assistant
        self.group_address_entities: dict[
            DeviceGroupAddress, set[KnxEntityIdentifier]
        ] = {}
        # configured entities disabled in the entity registry
        self.disabled_group_address_entities: dict[
            KnxEntityIdentifier, set[DeviceGroupAddress]
        ] = {}
        self.knx_event_callback: TelegramQueue.Callback = self.register_event_callback()

        self.entry.async_on_unload(data_secure_group_key_issue_dispatcher(self))
        self.entry.async_on_unload(
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self.stop)
        )
        # A setup that fails after the store started initializing in the
        # background is not unloaded, so the entry tears the store down itself.
        self.entry.async_on_unload(self.telegrams.stop)

    async def start(self) -> None:
        """Start XKNX object. Connect to tunneling or Routing device."""
        await self.project.load_project()
        await self.config_store.load_data()
        self.telegrams.async_start()
        await self.xknx.start()

    async def stop(self, event: Event | None = None) -> None:
        """Stop XKNX object. Disconnect from tunneling or Routing device."""
        await self.xknx.stop()
        await self.telegrams.stop()

    def connection_config(self) -> ConnectionConfig:
        """Return the connection_config."""
        _conn_type: str = self.entry.data[CONF_KNX_CONNECTION_TYPE]
        _knxkeys_file: str | None = (
            self.hass.config.path(
                STORAGE_DIR,
                self.entry.data[CONF_KNX_KNXKEY_FILENAME],
            )
            if self.entry.data.get(CONF_KNX_KNXKEY_FILENAME) is not None
            else None
        )
        if _conn_type == CONF_KNX_ROUTING:
            return ConnectionConfig(
                connection_type=ConnectionType.ROUTING,
                individual_address=self.entry.data[CONF_KNX_INDIVIDUAL_ADDRESS],
                multicast_group=self.entry.data[CONF_KNX_MCAST_GRP],
                multicast_port=self.entry.data[CONF_KNX_MCAST_PORT],
                local_ip=self.entry.data.get(CONF_KNX_LOCAL_IP),
                auto_reconnect=True,
                secure_config=SecureConfig(
                    knxkeys_password=self.entry.data.get(CONF_KNX_KNXKEY_PASSWORD),
                    knxkeys_file_path=_knxkeys_file,
                ),
                threaded=True,
            )
        if _conn_type == CONF_KNX_TUNNELING:
            return ConnectionConfig(
                connection_type=ConnectionType.TUNNELING,
                gateway_ip=self.entry.data[CONF_HOST],
                gateway_port=self.entry.data[CONF_PORT],
                local_ip=self.entry.data.get(CONF_KNX_LOCAL_IP),
                route_back=self.entry.data.get(CONF_KNX_ROUTE_BACK, False),
                auto_reconnect=True,
                secure_config=SecureConfig(
                    knxkeys_password=self.entry.data.get(CONF_KNX_KNXKEY_PASSWORD),
                    knxkeys_file_path=_knxkeys_file,
                ),
                threaded=True,
            )
        if _conn_type == CONF_KNX_TUNNELING_TCP:
            return ConnectionConfig(
                connection_type=ConnectionType.TUNNELING_TCP,
                individual_address=self.entry.data.get(CONF_KNX_TUNNEL_ENDPOINT_IA),
                gateway_ip=self.entry.data[CONF_HOST],
                gateway_port=self.entry.data[CONF_PORT],
                auto_reconnect=True,
                secure_config=SecureConfig(
                    knxkeys_password=self.entry.data.get(CONF_KNX_KNXKEY_PASSWORD),
                    knxkeys_file_path=_knxkeys_file,
                ),
                threaded=True,
            )
        if _conn_type == CONF_KNX_TUNNELING_TCP_SECURE:
            return ConnectionConfig(
                connection_type=ConnectionType.TUNNELING_TCP_SECURE,
                individual_address=self.entry.data.get(CONF_KNX_TUNNEL_ENDPOINT_IA),
                gateway_ip=self.entry.data[CONF_HOST],
                gateway_port=self.entry.data[CONF_PORT],
                secure_config=SecureConfig(
                    user_id=self.entry.data.get(CONF_KNX_SECURE_USER_ID),
                    user_password=self.entry.data.get(CONF_KNX_SECURE_USER_PASSWORD),
                    device_authentication_password=self.entry.data.get(
                        CONF_KNX_SECURE_DEVICE_AUTHENTICATION
                    ),
                    knxkeys_password=self.entry.data.get(CONF_KNX_KNXKEY_PASSWORD),
                    knxkeys_file_path=_knxkeys_file,
                ),
                auto_reconnect=True,
                threaded=True,
            )
        if _conn_type == CONF_KNX_ROUTING_SECURE:
            return ConnectionConfig(
                connection_type=ConnectionType.ROUTING_SECURE,
                individual_address=self.entry.data[CONF_KNX_INDIVIDUAL_ADDRESS],
                multicast_group=self.entry.data[CONF_KNX_MCAST_GRP],
                multicast_port=self.entry.data[CONF_KNX_MCAST_PORT],
                local_ip=self.entry.data.get(CONF_KNX_LOCAL_IP),
                secure_config=SecureConfig(
                    backbone_key=self.entry.data.get(CONF_KNX_ROUTING_BACKBONE_KEY),
                    latency_ms=self.entry.data.get(
                        CONF_KNX_ROUTING_SYNC_LATENCY_TOLERANCE
                    ),
                    knxkeys_password=self.entry.data.get(CONF_KNX_KNXKEY_PASSWORD),
                    knxkeys_file_path=_knxkeys_file,
                ),
                auto_reconnect=True,
                threaded=True,
            )
        return ConnectionConfig(
            auto_reconnect=True,
            individual_address=self.entry.data.get(
                CONF_KNX_TUNNEL_ENDPOINT_IA,  # may be configured at knxkey upload
            ),
            secure_config=SecureConfig(
                knxkeys_password=self.entry.data.get(CONF_KNX_KNXKEY_PASSWORD),
                knxkeys_file_path=_knxkeys_file,
            ),
            threaded=True,
        )

    def add_to_group_address_entities(
        self,
        group_addresses: set[DeviceGroupAddress],
        identifier: KnxEntityIdentifier,
    ) -> None:
        """Register entity in group_address_entities map."""
        # the entity may have been enabled without a reload of the config entry yet
        self.disabled_group_address_entities.pop(identifier, None)
        for ga in group_addresses:
            if ga not in self.group_address_entities:
                self.group_address_entities[ga] = set()
            self.group_address_entities[ga].add(identifier)

    def remove_from_group_address_entities(
        self,
        group_addresses: set[DeviceGroupAddress],
        identifier: KnxEntityIdentifier,
    ) -> None:
        """Unregister entity from group_address_entities map."""
        for ga in group_addresses:
            if ga in self.group_address_entities:
                self.group_address_entities[ga].discard(identifier)
                if not self.group_address_entities[ga]:
                    del self.group_address_entities[ga]

    def add_disabled_entity(
        self,
        group_addresses: set[DeviceGroupAddress],
        identifier: KnxEntityIdentifier,
    ) -> None:
        """Register a disabled entity with its group addresses."""
        self.disabled_group_address_entities[identifier] = group_addresses

    def remove_disabled_entity(self, identifier: KnxEntityIdentifier) -> None:
        """Unregister a disabled entity."""
        self.disabled_group_address_entities.pop(identifier, None)

    def get_group_address_entities(self) -> dict[str, list[GroupAddressEntity]]:
        """Return the entities configured for each group address, disabled ones included."""
        result: dict[str, list[GroupAddressEntity]] = {}
        entity_registry = er.async_get(self.hass)

        def _add(
            ga: DeviceGroupAddress, identifier: KnxEntityIdentifier, disabled: bool
        ) -> None:
            result.setdefault(str(ga), []).append(
                GroupAddressEntity(
                    platform=identifier.platform,
                    unique_id=identifier.unique_id,
                    entity_id=entity_registry.async_get_entity_id(
                        identifier.platform, DOMAIN, identifier.unique_id
                    ),
                    ui=identifier.ui,
                    disabled=disabled,
                )
            )

        for ga, identifiers in self.group_address_entities.items():
            for identifier in identifiers:
                _add(ga, identifier, disabled=False)
        for identifier, group_addresses in self.disabled_group_address_entities.items():
            for ga in group_addresses:
                _add(ga, identifier, disabled=True)
        for entities in result.values():
            entities.sort(key=lambda entity: (entity["platform"], entity["unique_id"]))
        return result

    def get_expose_groups(self) -> dict[str, list[ExposeGroupAddress]]:
        """Return the group addresses of each exposed entity, UI and YAML."""
        result: dict[str, list[ExposeGroupAddress]] = {
            entity_id: [ExposeGroupAddress(ga=ga, ui=True) for ga in group_addresses]
            for entity_id, group_addresses in (
                self.config_store.get_expose_groups().items()
            )
        }
        for exposure in self.yaml_exposures:
            if not isinstance(exposure, KnxExposeEntity):
                # time, date and datetime exposes have no entity_id
                continue
            result.setdefault(exposure.entity_id, []).extend(
                ExposeGroupAddress(ga=ga, ui=False) for ga in exposure.group_addresses
            )
        return result

    def connection_state_changed_cb(self, state: XknxConnectionState) -> None:
        """Call invoked after a KNX connection state change was received."""
        self.connected = state is XknxConnectionState.CONNECTED
        async_dispatcher_send(self.hass, SIGNAL_KNX_CONNECTION_STATE_CHANGED)

    def telegram_received_cb(self, telegram: Telegram) -> None:
        """Call invoked after a KNX telegram was received."""
        # Not all telegrams have serializable data.
        data: int | tuple[int, ...] | None = None
        value = None
        if isinstance(
            telegram.payload, (GroupValueWrite, GroupValueResponse)
        ) and isinstance(
            telegram.destination_address, (GroupAddress, InternalGroupAddress)
        ):
            data = telegram.payload.value.value
            if transcoder := (
                self.group_address_transcoder.get(telegram.destination_address)
                or next(
                    (
                        _transcoder
                        for _filter, _transcoder in (
                            self._address_filter_transcoder.items()
                        )
                        if _filter.match(telegram.destination_address)
                    ),
                    None,
                )
            ):
                try:
                    value = transcoder.from_knx(telegram.payload.value)
                except (ConversionError, CouldNotParseTelegram) as err:
                    _LOGGER.warning(
                        (
                            "Error in `knx_event` at decoding type '%s' from"
                            " telegram %s\n%s"
                        ),
                        transcoder.__name__,
                        telegram,
                        err,
                    )

        self.hass.bus.async_fire(
            "knx_event",
            {
                "data": data,
                "destination": str(telegram.destination_address),
                "direction": telegram.direction.value,
                "value": value,
                "source": str(telegram.source_address),
                "telegramtype": telegram.payload.__class__.__name__,
            },
        )

    def register_event_callback(self) -> TelegramQueue.Callback:
        """Register callback for knx_event within XKNX TelegramQueue."""
        address_filters = []
        for filter_set in self.config_yaml[CONF_EVENT]:
            _filters = list(map(AddressFilter, filter_set[KNX_ADDRESS]))
            address_filters.extend(_filters)
            if (dpt := filter_set.get(CONF_TYPE)) and (
                transcoder := DPTBase.parse_transcoder(dpt)
            ):
                self._address_filter_transcoder.update(
                    dict.fromkeys(_filters, transcoder)
                )

        return self.xknx.telegram_queue.register_telegram_received_cb(
            self.telegram_received_cb,
            address_filters=address_filters,
            group_addresses=[],
            match_for_outgoing=True,
        )
