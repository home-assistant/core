"""Support for OpenWrt (ubus) routers as a device tracker."""

import asyncio
from typing import TYPE_CHECKING, Any, final, override

import probatio

from homeassistant.components.device_tracker import (
    PLATFORM_SCHEMA as DEVICE_TRACKER_PLATFORM_SCHEMA,
    AsyncSeeCallback,
    ScannerEntity,
)
from homeassistant.components.device_tracker.const import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    DeviceTrackerEntityStateAttribute,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    STATE_NOT_HOME,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    HomeAssistant,
    callback,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import (
    CONF_DHCP_SOFTWARE,
    DATA_KEY,
    DEFAULT_DHCP_SOFTWARE,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DHCP_SOFTWARES,
    DOMAIN,
)
from .coordinator import UbusConfigEntry
from .engine import PresenceEngine, PresenceVerdict

if TYPE_CHECKING:
    from collections.abc import Callable

PLATFORM_SCHEMA = DEVICE_TRACKER_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): cv.string,
        probatio.Required(CONF_USERNAME): cv.string,
        probatio.Optional(CONF_SSL, default=DEFAULT_SSL): cv.boolean,
        probatio.Optional(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): cv.boolean,
        probatio.Optional(
            CONF_DHCP_SOFTWARE, default=DEFAULT_DHCP_SOFTWARE
        ): probatio.In(DHCP_SOFTWARES),
    }
)


async def async_setup_scanner(
    hass: HomeAssistant,
    config: ConfigType,
    async_see: AsyncSeeCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> bool:
    """Import the legacy YAML device tracker into a config entry."""
    import_data = {
        CONF_HOST: config[CONF_HOST],
        CONF_USERNAME: config[CONF_USERNAME],
        CONF_PASSWORD: config[CONF_PASSWORD],
        CONF_SSL: config[CONF_SSL],
        CONF_VERIFY_SSL: config[CONF_VERIFY_SSL],
        CONF_DHCP_SOFTWARE: config[CONF_DHCP_SOFTWARE],
    }
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=import_data
    )

    if result["type"] is FlowResultType.ABORT and result["reason"] in (
        "cannot_connect",
        "invalid_auth",
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"yaml_import_{result['reason']}",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.ERROR,
            translation_key=f"yaml_import_{result['reason']}",
            translation_placeholders={"host": config[CONF_HOST]},
        )
        return False

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2027.5.0",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": "OpenWrt (ubus)",
        },
    )
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: UbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the device tracker platform for a ubus zone entry.

    The platform stands no entity up on its own: creation is routed by the
    engine (§4, Creation precedes reporting), which reaches the entry through
    the controller registered here.
    """
    engine: PresenceEngine = hass.data[DATA_KEY]
    engine.async_set_controller(
        config_entry.entry_id,
        UbusEntryController(hass, config_entry, async_add_entities, engine),
    )


class UbusEntryController:
    """The entry's create/release channel for the engine's creation directions.

    Wraps the platform's add callback and the live entities it stood up
    (§4, the engine↔entry protocol). ``create`` is idempotent behind the live
    set; ``release`` retires the live object so a create on another entry can
    seize the registry entry by the shared MAC unique ID — Core rejects a
    create that overlaps the old owner's live object, and a released tracker
    reads unavailable until the new owner's create takes its state over.

    An add Core aborts because the registry entry is disabled leaves the
    entry behind: the MAC is memoized as registry-only bookkeeping (R10)
    instead of being rebuilt on every sighting, and the registry listener
    retries the stand-up on enablement or drops the memo on deletion or a
    re-parent.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: UbusConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
        engine: PresenceEngine,
    ) -> None:
        """Initialize the controller."""
        self._hass = hass
        self._config_entry = config_entry
        self._async_add_entities = async_add_entities
        self._engine = engine
        self._live: dict[str, UbusScannerEntity] = {}
        self._pending: set[str] = set()
        # MACs whose platform add Core aborted because their registry entry
        # is disabled, mapped to the entity ID standing in for the tracker.
        self._disabled_registered: dict[str, str] = {}
        self._config_entry.async_on_unload(
            hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._async_registry_updated
            )
        )

    def is_up(self, mac: str) -> bool:
        """Return whether the entity for this MAC is live behind this entry."""
        return mac in self._live or mac in self._pending

    async def create(self, mac: str) -> None:
        """Stand the tracker for a MAC up on this entry's platform."""
        if mac in self._live or mac in self._pending:
            return
        if mac in self._disabled_registered:
            # The disabled registry entry stands in for the tracker: no
            # platform add, only the device-name refresh the add would have
            # applied (R10).
            self._refresh_device_name(mac)
            return
        self._pending.add(mac)
        try:
            entity = UbusScannerEntity(
                self._hass, self._engine, self._config_entry, mac
            )
            # The platform's add callback is synchronous: it schedules the
            # add as an entry task. Track the entity before the call, so a
            # rejected add — a colliding or disabled registry entry (R10) —
            # aborts through the on-remove callback and retires the entry
            # instead of leaving a phantom live behind.
            self._live[mac] = entity
            entity.async_on_remove(self._make_retired(mac))
            self._async_add_entities([entity])
        finally:
            self._pending.discard(mac)

    @callback
    def _refresh_device_name(self, mac: str) -> None:
        """Apply the latest sighting's hostname to the device, without an add.

        The platform add that would carry the device info is skipped while
        the registry entry is disabled, so the name goes through the same
        device-registry entry point the platform's attach uses — keeping the
        device named after the router's report even with no live tracker.
        """
        if not (hostname := self._engine.async_get_verdict(mac).hostname):
            return
        device_registry = dr.async_get(self._hass)
        connection = (dr.CONNECTION_NETWORK_MAC, mac)
        device = device_registry.async_get_device_by_connection(
            connection, self._config_entry.entry_id
        )
        if device is not None and device.name != hostname:
            device_registry.async_get_or_create_from_info(
                config_entry_id=self._config_entry.entry_id,
                device_info=dr.DeviceInfo(connections={connection}, name=hostname),
            )

    @callback
    def _async_registry_updated(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        """React to a registry change touching a memoized disabled tracker.

        Enablement stands the tracker up at once instead of at the next
        sighting; deletion drops the memo so the next sighting recreates the
        tracker (R10); a re-parent leaves the record to the entry that now
        owns it, whose engine directs its own create. A rename re-keys the
        memo, so events after it still match.
        """
        entity_id: str = event.data["entity_id"]
        old_entity_id: str | None = None
        if event.data["action"] == "update" and "old_entity_id" in event.data:
            old_entity_id = event.data["old_entity_id"]
        mac = next(
            (
                memoized
                for memoized, memoized_entity in self._disabled_registered.items()
                if memoized_entity in (entity_id, old_entity_id)
            ),
            None,
        )
        if mac is None:
            return
        entry = er.async_get(self._hass).async_get(entity_id)
        if entry is None or entry.config_entry_id != self._config_entry.entry_id:
            del self._disabled_registered[mac]
            return
        self._disabled_registered[mac] = entity_id
        if entry.disabled_by is None:
            del self._disabled_registered[mac]
            self._hass.async_create_background_task(
                self.create(mac), f"{DOMAIN}_create_{mac}"
            )

    def _make_retired(self, mac: str) -> Callable[[], None]:
        """Build the on-removal callback that retires a MAC from the live set.

        A disabled registry entry aborts the add and leaves its record
        behind: the MAC is memoized so sightings do not rebuild the entity
        every poll. Any other retirement — the record deleted, re-parented or
        enabled — drops the memo and lets the next sighting act on it.
        """
        registry = er.async_get(self._hass)

        @callback
        def _retired() -> None:
            self._live.pop(mac, None)
            entity_id = registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, mac)
            if entity_id is None:
                self._disabled_registered.pop(mac, None)
                return
            entry = registry.async_get(entity_id)
            if (
                entry is not None
                and entry.disabled_by is not None
                and entry.config_entry_id == self._config_entry.entry_id
            ):
                self._disabled_registered[mac] = entity_id
            else:
                self._disabled_registered.pop(mac, None)

        return _retired

    async def release(self, mac: str) -> None:
        """Retire this entry's live object for a MAC (a no-op if there is none)."""
        entity = self._live.pop(mac, None)
        if entity is not None:
            await entity.async_remove()


class UbusScannerEntity(ScannerEntity):
    """Representation of a device connected to an OpenWrt (ubus) router.

    One per client device, installation-wide: the registry keys entities by
    (domain, platform, unique_id) with no entry scoping and the unique ID is
    the MAC address, so the engine's creation directions seize and re-parent
    this one entity as the device roams between zones (§3.4). The state and
    the zone attributes are the engine's dynamic verdict (§3.2), not the
    base's static associated-zone option.
    """

    _attr_should_poll = False

    def __init__(
        self,
        hass: HomeAssistant,
        engine: PresenceEngine,
        config_entry: UbusConfigEntry,
        mac: str,
    ) -> None:
        """Initialize the tracked device."""
        super().__init__()
        self._engine = engine
        self._config_entry = config_entry
        self._mac = mac
        self._attr_mac_address = mac
        self._verdict = PresenceVerdict(
            state=None, available=False, in_zones=[], source=None, hostname=None
        )
        self._unsub_verdict: CALLBACK_TYPE | None = None

        # The MAC connection is the identity; the hostname names the device
        # when known, an existing device keeps its name, and a never-named
        # device falls back to its MAC.
        device_registry = dr.async_get(hass)
        connection = (dr.CONNECTION_NETWORK_MAC, mac)
        if hostname := engine.async_get_verdict(mac).hostname:
            self._attr_device_info = dr.DeviceInfo(
                connections={connection}, name=hostname
            )
        elif device_registry.async_get_device_by_connection(
            connection, config_entry.entry_id
        ):
            # Omit the name entirely: the registry's default keeps the
            # existing device's name, while an explicit None clears it.
            self._attr_device_info = dr.DeviceInfo(connections={connection})
        else:
            self._attr_device_info = dr.DeviceInfo(connections={connection}, name=mac)

    @property
    @override
    def available(self) -> bool:
        """Return whether the engine has a present verdict for this device."""
        return super().available and self._verdict.available

    @property
    @override
    def state(self) -> str:
        """Return the state: the zone of the device's latest sighting (§3.5).

        An unavailable verdict carries no state (§8, rule 3); the framework
        reports such entities unavailable regardless of this value.
        """
        return self._verdict.state or STATE_UNKNOWN

    @property
    @override
    def hostname(self) -> str | None:
        """Return the hostname of the device."""
        return self._verdict.hostname

    @property
    @override
    def is_connected(self) -> bool:
        """Return whether a fresh sighting claims the device."""
        return (
            self._verdict.available
            and self._verdict.state is not None
            and self._verdict.state != STATE_NOT_HOME
        )

    @callback
    @override
    def _async_read_entity_options(self) -> None:
        """Retire the inherited ``associated_zone`` option (§3.2).

        The engine, not a static per-entity option, names the device's zone:
        the dynamic verdict feeds ``state`` and ``in_zones``. Reading the base
        option would only track a zone ubus ignores and raise its
        missing-zone repair for a tracker that no longer reads it, so ubus
        suppresses the read — and with it the option tracking and the repair.
        """

    # BaseScannerEntity.state_attributes is @final to keep external subclasses
    # from tampering with it; ScannerEntity redeclares it in-tree, and ubus
    # redeclares it again to emit the engine's dynamic zone verdict
    # (DESIGN.md §3.2).
    @final  # type: ignore[misc]
    @property
    @override
    def state_attributes(self) -> dict[str, Any]:
        """Return the device state attributes with the dynamic zone list."""
        attr = super().state_attributes
        attr[DeviceTrackerEntityStateAttribute.IN_ZONES] = self._verdict.in_zones
        if self._verdict.source is not None:
            attr["source"] = self._verdict.source
        return attr

    @override
    async def async_added_to_hass(self) -> None:
        """Register with the engine and bootstrap the current verdict."""
        await super().async_added_to_hass()
        self._unsub_verdict = self._engine.subscribe(self._mac, self._handle_verdict)
        # An add that aborts after this point never reaches
        # async_will_remove_from_hass; the on-remove callbacks are the only
        # cleanup the abort path runs, and a leaked subscription would keep
        # delivering verdicts to a dead entity.
        self.async_on_remove(self._unsubscribe_verdict)

    @callback
    def _unsubscribe_verdict(self) -> None:
        """Unregister from the engine; idempotent."""
        if self._unsub_verdict is not None:
            self._unsub_verdict()
            self._unsub_verdict = None

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Unregister from the engine; the device is gone from here for good."""
        self._unsubscribe_verdict()
        await super().async_will_remove_from_hass()

    @callback
    def _handle_verdict(self, verdict: PresenceVerdict) -> None:
        """Rewrite this tracker's state when the engine publishes a verdict."""
        self._verdict = verdict
        if verdict.hostname:
            device_registry = dr.async_get(self.hass)
            if (
                device_entry := device_registry.async_get_device_by_connection(
                    (dr.CONNECTION_NETWORK_MAC, self._mac),
                    self._config_entry.entry_id,
                )
            ) and device_entry.name != verdict.hostname:
                device_registry.async_update_device(
                    device_entry.id, name=verdict.hostname
                )
        self.async_write_ha_state()

    async def async_update(self) -> None:
        """Request a fresh round from every zone that feeds this tracker (§7).

        The round is submit-only: the request returns at once and the answers
        are published the moment they land (§6).
        """
        if not self.enabled:
            return
        await asyncio.gather(
            *(
                coordinator.async_request_refresh()
                for coordinator in self._engine.async_zone_coordinators()
            )
        )
