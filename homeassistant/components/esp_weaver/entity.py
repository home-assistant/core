"""ESP-Weaver base entity classes, and the platform setup that builds them."""

from collections.abc import Callable, Container, Mapping
import logging
from typing import TYPE_CHECKING, Any, Final, override

from aioespweaver import DeviceConnectionError, WriteOutcome, entity_unique_id
from aioespweaver.profiles import EntityBinding

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .signals import (
    signal_binding_discovered,
    signal_binding_removed,
    signal_params_update,
)

_LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .coordinator import ESPConfigEntry, ESPDataUpdateCoordinator

# Profile attribute names that more than one platform reads. Names only one
# platform knows about stay in that platform.
ATTR_STATE: Final = "state"


class ESPWeaverBaseEntity(CoordinatorEntity["ESPDataUpdateCoordinator"]):
    """Base entity for ESP-Weaver devices.

    Derives the unique_id from the node and entity key, describes the device
    the same way the config entry registered it, and follows the coordinator
    for availability.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ESPDataUpdateCoordinator,
        node_id: str,
        entity_key: str,
        device_name: str | None = None,
    ) -> None:
        """Initialize the base entity."""
        super().__init__(coordinator)
        self._node_id = node_id
        self._device_name = (
            device_name if device_name is not None else coordinator.device_name
        )
        self._attr_unique_id = entity_unique_id(node_id, entity_key)

        # No model id or firmware version: those are the node's own, and the
        # coordinator writes them from its config; a value here would undo it.
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, node_id)},
            name=self._device_name,
            serial_number=coordinator.identity.serial_number,
            manufacturer=coordinator.identity.manufacturer,
            model=coordinator.identity.model,
        )

    @property
    @override
    def available(self) -> bool:
        """Return True if the device answered its last poll."""
        return self.coordinator.is_available


class ESPWeaverBindingEntity(ESPWeaverBaseEntity):
    """Base for entities whose parameter mapping comes from a device profile.

    Subclasses say how a report becomes their state and, if writable, what a
    command looks like; a platform adds what it needs in :meth:`_configure`.
    """

    def __init__(
        self,
        coordinator: ESPDataUpdateCoordinator,
        binding: EntityBinding,
        device_name: str | None,
        report: Mapping[str, Any] | None = None,
    ) -> None:
        """Initialize the entity from its resolved binding and seed its state."""
        super().__init__(
            coordinator,
            binding.node_id,
            entity_key=binding.key,
            device_name=device_name,
        )
        self._binding = binding
        # The translation keys are the profile keys.
        self._attr_translation_key = binding.key
        # Parameters the profile keeps as read-only detail, shown as attributes.
        self._extra: dict[str, Any] = {}

        self._configure()
        self._seed(report)

    def _configure(self) -> None:
        """Set up what the platform needs before the first report is applied."""

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the parameters the profile keeps as read-only detail."""
        return dict(self._extra)

    @override
    async def async_added_to_hass(self) -> None:
        """Start listening for this device's parameter reports."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_params_update(self._node_id),
                self._handle_params_update,
            )
        )

    @callback
    def _handle_params_update(self, params: Mapping[str, Any]) -> None:
        """Pass this device instance's share of a report to the subclass."""
        reported = params.get(self._binding.device_name)
        if isinstance(reported, dict) and self._adopt_report(reported):
            self.async_write_ha_state()

    def _adopt_report(self, reported: dict[str, Any]) -> bool:
        """Adopt a device report: the read-only detail here, the state by the platform.

        Every platform shows the parameters its profile keeps as
        ``extra_attributes``, whether or not it reads anything else.

        Returns:
            True when an attribute or the state changed.
        """
        changed = self._binding.adopt(
            self._binding.extra_attributes, reported, self._extra
        )
        return self._apply_report(reported) or changed

    def _apply_report(self, reported: dict[str, Any]) -> bool:
        """Adopt the state a device report carries, returning True when it changed."""
        raise NotImplementedError

    def _seed(self, report: Mapping[str, Any] | None) -> None:
        """Take the initial state from the report the node already published.

        A fresh entity and a long-running one read a report alike.
        """
        if report:
            self._adopt_report(dict(report))

    async def _send(self, payload: dict[str, Any]) -> None:
        """Send a built payload to the device.

        Raises:
            HomeAssistantError: The device refused the write, or the transport
                failed.
        """
        placeholders = {"entity": self._binding.name}
        try:
            outcome = await self.coordinator.api.set_params(self._node_id, payload)
        except DeviceConnectionError as err:
            # The device layer answers rather than raises; this is the net
            # under anything that still gets out.
            await self._resync()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders=placeholders,
            ) from err

        if outcome is WriteOutcome.ACCEPTED:
            return

        await self._resync()
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=(
                "write_failed"
                if outcome is WriteOutcome.UNREACHABLE
                else "write_refused"
            ),
            translation_placeholders=placeholders,
        )

    async def _resync(self) -> None:
        """Ask the device for its real state after a write went wrong.

        Now, not at the next debounced refresh: the device may have changed
        state or gone out of reach.
        """
        await self.coordinator.async_refresh()


class ESPWeaverCompositeEntity(ESPWeaverBindingEntity):
    """Base for entities assembled from several parameters at once.

    Subclasses read the latest value of each declared attribute out of
    ``_values``.
    """

    def __init__(
        self,
        coordinator: ESPDataUpdateCoordinator,
        binding: EntityBinding,
        device_name: str | None,
        report: Mapping[str, Any] | None = None,
    ) -> None:
        """Have the value store ready before the first report is seeded."""
        self._values: dict[str, Any] = {}
        super().__init__(coordinator, binding, device_name, report)

    @override
    def _apply_report(self, reported: dict[str, Any]) -> bool:
        """Adopt every attribute of this entity that the report mentions."""
        return self._binding.adopt(self._binding.attributes, reported, self._values)

    def _apply_checked(
        self, reported: dict[str, Any], attribute: str, known: Container[Any], what: str
    ) -> bool:
        """Adopt a report, warning once if it put an unknown value in ``attribute``."""
        before = self._values.get(attribute)
        changed = ESPWeaverCompositeEntity._apply_report(self, reported)
        value = self._values.get(attribute)
        if value is not None and value != before and value not in known:
            _LOGGER.warning(
                "Device %s reported an unknown %s %r", self._node_id, what, value
            )
        return changed

    def _value[_T](self, attribute: str, cast: Callable[[Any], _T]) -> _T | None:
        """Return an attribute's last reported value as ``cast`` sees it, or None."""
        value = self._values.get(attribute)
        return None if value is None else cast(value)

    def _write_payload(self, values: dict[str, Any]) -> dict[str, Any]:
        """Build the one write that carries ``values``, as the profile converts them."""
        return self._binding.commands(values)

    async def _apply(self, values: dict[str, Any]) -> None:
        """Send one combined write and adopt it once the device accepts it.

        One write, so a light told to turn on at a brightness never briefly
        shows the old one. Only attributes the device has a parameter for are
        adopted; a report would never correct the others.

        Raises:
            HomeAssistantError: If the device can take none of it.
        """
        payload = self._write_payload(values)
        await self._send(payload)
        self._values.update(self._binding.accepted(values))
        self.async_write_ha_state()


class ESPWeaverPoweredEntity(ESPWeaverCompositeEntity):
    """A composite entity whose profile ``state`` attribute is on/off."""

    @property
    def is_on(self) -> bool | None:
        """Return True if the device is on, None before it has reported."""
        return self._value(ATTR_STATE, bool)


def setup_binding_platform(
    hass: HomeAssistant,
    config_entry: ESPConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    platform_name: str,
    entity_cls: type,
) -> None:
    """Create this platform's entities from the bindings a node resolved.

    Entities are cached on the coordinator by binding key (the unique_id
    suffix), so a binding announced twice cannot produce two entities. Each
    gets the current report, so it starts with the values already published.
    """
    coordinator = config_entry.runtime_data
    node_id = coordinator.node_id
    discovered = coordinator.discovered_entities.setdefault(platform_name, {})

    @callback
    def handle_binding_discovered(
        binding: EntityBinding, report: Mapping[str, Any]
    ) -> None:
        """Create an entity for one resolved binding."""
        if binding.platform != platform_name or binding.key in discovered:
            return

        entity = entity_cls(
            coordinator=coordinator,
            binding=binding,
            device_name=config_entry.title,
            report=report,
        )
        discovered[binding.key] = entity
        async_add_entities([entity])

    @callback
    def handle_binding_removed(platform: str, key: str) -> None:
        """Drop the platform's record of an entity Home Assistant has removed.

        Otherwise the key would look taken to a later discovery.
        """
        if platform == platform_name and discovered.pop(key, None) is not None:
            _LOGGER.debug("Dropped %s %r from %s", platform_name, key, node_id)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass, signal_binding_discovered(node_id), handle_binding_discovered
        )
    )
    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass, signal_binding_removed(node_id), handle_binding_removed
        )
    )
