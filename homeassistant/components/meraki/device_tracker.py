"""Device trackers for the clients of Meraki networks."""

from http import HTTPStatus
import json
import logging
from typing import override

import probatio

from homeassistant.components.device_tracker import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    PLATFORM_SCHEMA as DEVICE_TRACKER_PLATFORM_SCHEMA,
    AsyncSeeCallback,
    ScannerEntity,
    SourceType,
)
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import DOMAIN
from .coordinator import MerakiConfigEntry, MerakiDataUpdateCoordinator
from .entity import MerakiEntity

PARALLEL_UPDATES = 0

CONF_VALIDATOR = "validator"
CONF_SECRET = "secret"
URL = "/api/meraki"
ACCEPTED_VERSIONS = ["2.0", "2.1"]


_LOGGER = logging.getLogger(__name__)


PLATFORM_SCHEMA = DEVICE_TRACKER_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_VALIDATOR): cv.string,
        probatio.Required(probatio.Secret(CONF_SECRET)): cv.string,
    }
)


async def async_setup_scanner(
    hass: HomeAssistant,
    config: ConfigType,
    async_see: AsyncSeeCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> bool:
    """Set up an endpoint for the Meraki tracker."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        "deprecated_cmx",
        breaks_in_ha_version="2027.5.0",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_cmx",
        learn_more_url="https://www.home-assistant.io/integrations/meraki",
    )
    hass.http.register_view(MerakiView(config, async_see))

    return True


class MerakiView(HomeAssistantView):
    """View to handle Meraki requests."""

    url = URL
    name = "api:meraki"
    requires_auth = False

    def __init__(self, config: ConfigType, async_see: AsyncSeeCallback) -> None:
        """Initialize Meraki URL endpoints."""
        self.async_see = async_see
        self.validator = config[CONF_VALIDATOR]
        self.secret = config[CONF_SECRET]

    async def get(self, request):
        """Meraki message received as GET."""
        return self.validator

    async def post(self, request):
        """Meraki CMX message received."""
        try:
            data = await request.json()
        except ValueError:
            return self.json_message("Invalid JSON", HTTPStatus.BAD_REQUEST)
        _LOGGER.debug("Meraki Data from Post: %s", json.dumps(data))
        if not data.get("secret", False):
            _LOGGER.error("The secret is invalid")
            return self.json_message("No secret", HTTPStatus.UNPROCESSABLE_ENTITY)
        if data["secret"] != self.secret:
            _LOGGER.error("Invalid Secret received from Meraki")
            return self.json_message("Invalid secret", HTTPStatus.UNPROCESSABLE_ENTITY)
        if data["version"] not in ACCEPTED_VERSIONS:
            _LOGGER.error("Invalid API version: %s", data["version"])
            return self.json_message("Invalid version", HTTPStatus.UNPROCESSABLE_ENTITY)
        _LOGGER.debug("Valid Secret")
        if data["type"] not in ("DevicesSeen", "BluetoothDevicesSeen"):
            _LOGGER.error("Unknown Device %s", data["type"])
            return self.json_message(
                "Invalid device type", HTTPStatus.UNPROCESSABLE_ENTITY
            )
        _LOGGER.debug("Processing %s", data["type"])
        if not data["data"]["observations"]:
            _LOGGER.debug("No observations found")
            return None
        self._handle(request.app[KEY_HASS], data)
        return None

    @callback
    def _handle(self, hass, data):
        for i in data["data"]["observations"]:
            data["data"]["secret"] = "hidden"

            lat = i["location"]["lat"]
            lng = i["location"]["lng"]
            try:
                accuracy = int(float(i["location"]["unc"]))
            except ValueError:
                accuracy = 0

            mac = i["clientMac"]
            _LOGGER.debug("clientMac: %s", mac)

            if lat == "NaN" or lng == "NaN":
                _LOGGER.debug("No coordinates received, skipping location for: %s", mac)
                gps_location = None
                accuracy = None
            else:
                gps_location = (lat, lng)

            attrs = {}
            if i.get("os", False):
                attrs["os"] = i["os"]
            if i.get("manufacturer", False):
                attrs["manufacturer"] = i["manufacturer"]
            if i.get("ipv4", False):
                attrs["ipv4"] = i["ipv4"]
            if i.get("ipv6", False):
                attrs["ipv6"] = i["ipv6"]
            if i.get("seenTime", False):
                attrs["seenTime"] = i["seenTime"]
            if i.get("ssid", False):
                attrs["ssid"] = i["ssid"]
            hass.async_create_task(
                self.async_see(
                    gps=gps_location,
                    mac=mac,
                    source_type=SourceType.ROUTER,
                    gps_accuracy=accuracy,
                    attributes=attrs,
                )
            )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MerakiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up trackers for the clients of the organization's networks."""
    coordinator = entry.runtime_data
    org_id = coordinator.organization_id
    entity_registry = er.async_get(hass)
    tracked = coordinator.tracked_macs

    def _tracker(mac: str, name: str | None) -> MerakiClientTracker:
        tracked.add(mac)
        return MerakiClientTracker(coordinator, mac, name)

    @callback
    def _async_remove_excluded() -> None:
        """Remove the trackers of clients outside the chosen networks and VLANs."""
        for mac, client in coordinator.data.clients.items():
            if not coordinator.is_tracked(client) and (
                entity_id := entity_registry.async_get_entity_id(
                    DEVICE_TRACKER_DOMAIN, DOMAIN, _unique_id(org_id, mac)
                )
            ):
                tracked.discard(mac)
                _async_remove_tracker(hass, entry, entity_id)

    # Trackers of clients outside the filter go before the rest are restored.
    _async_remove_excluded()
    # The API forgets clients after an hour; their trackers stay, as away.
    async_add_entities(
        _tracker(
            mac := registry_entry.unique_id.removeprefix(f"{org_id}_"),
            # A tracker without a device gets one named after the MAC, instead of
            # the organization Home Assistant would name it after.
            None if registry_entry.device_id else mac,
        )
        for registry_entry in er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        )
    )

    @callback
    def _async_update_clients() -> None:
        _async_remove_excluded()
        async_add_entities(
            _tracker(mac, client.description or mac)
            for mac, client in coordinator.data.clients.items()
            if coordinator.is_tracked(client) and mac not in tracked
        )

    _async_update_clients()
    entry.async_on_unload(coordinator.async_add_listener(_async_update_clients))


@callback
def _async_remove_tracker(
    hass: HomeAssistant, entry: MerakiConfigEntry, entity_id: str
) -> None:
    """Remove a tracker, and its device if the device is the integration's own."""
    device_registry = dr.async_get(hass)
    registry_entry = er.async_get(hass).async_get(entity_id)
    if (
        registry_entry is not None
        and registry_entry.device_id is not None
        and (device := device_registry.async_get(registry_entry.device_id))
        and device.config_entry_id == entry.entry_id
    ):
        # Removing the device removes its tracker too.
        device_registry.async_remove_device(device.id)
    else:
        er.async_get(hass).async_remove(entity_id)


def _unique_id(org_id: str, mac: str) -> str:
    # The same device can be a client in several organizations.
    return f"{org_id}_{mac}"


class MerakiClientTracker(MerakiEntity, ScannerEntity):
    """A Wi-Fi or wired client, home while it is connected to the network."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
        self, coordinator: MerakiDataUpdateCoordinator, mac: str, name: str | None
    ) -> None:
        """Initialize the tracker, naming its device if the name is known."""
        super().__init__(coordinator)
        self.mac = mac
        self._attr_mac_address = mac
        connections = {(CONNECTION_NETWORK_MAC, mac)}
        # Restored trackers keep the name their device already has.
        self._attr_device_info = (
            DeviceInfo(connections=connections)
            if name is None
            else DeviceInfo(connections=connections, name=name)
        )
        self._async_update_attrs()

    @property
    @override
    def unique_id(self) -> str:
        """Return the MAC, scoped to the organization."""
        return _unique_id(self.coordinator.organization_id, self.mac)

    @property
    @override
    def is_connected(self) -> bool:
        """Return True if Meraki reports the client as online."""
        client = self.coordinator.data.clients.get(self.mac)
        return client is not None and client.online

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        self._async_update_attrs()
        super()._handle_coordinator_update()

    @callback
    def _async_update_attrs(self) -> None:
        if client := self.coordinator.data.clients.get(self.mac):
            self._attr_hostname = client.description
            self._attr_ip_address = client.ip
