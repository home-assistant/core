"""Base classes for KNX entities."""

from collections.abc import Callable
from contextlib import AbstractContextManager
import logging
import time
from typing import TYPE_CHECKING, Any, override

from xknx.devices import Device as XknxDevice
from xknx.telegram import telegram_context
from xknx.telegram.address import DeviceGroupAddress, GroupAddress
from xknx.telegram.apci import GroupValueWrite

from homeassistant.const import (
    CONF_DEVICE,
    CONF_ENTITY_CATEGORY,
    CONF_ID,
    CONF_NAME,
    CONF_UNIQUE_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import CONTEXT_RECENT_TIME_SECONDS, Entity
from homeassistant.helpers.entity_platform import (
    EntityPlatform,
    async_get_current_platform,
)
from homeassistant.helpers.entity_registry import RegistryEntry

from .const import (
    CONF_DEFAULT_ENTITY_ID,
    DOMAIN,
    SIGNAL_KNX_CONNECTION_STATE_CHANGED,
    KnxEntityIdentifier,
)
from .storage.config_store import PlatformControllerBase
from .storage.entity_store_schema import BaseEntityConfig, KnxEntityData
from .telegrams import KnxTelegramContext

if TYPE_CHECKING:
    from .knx_module import KNXModule

_LOGGER = logging.getLogger(__name__)


def _stable_group_address_repr(part: DeviceGroupAddress | int | str | None) -> str:
    """Render a unique_id part independent of `GroupAddress.address_format`."""
    if isinstance(part, GroupAddress):
        # Always LONG (main/middle/sub) derived from raw, so the representation
        # does not change when the global address format changes (e.g. on ETS
        # project import). This is bijective with raw, keeping ids unique.
        return (
            f"{(part.raw >> 11) & 0b11111}/{(part.raw >> 8) & 0b111}/{part.raw & 0xFF}"
        )
    # InternalGroupAddress is already format-independent; None renders as "None"
    return str(part)


def build_yaml_unique_id(
    *parts: DeviceGroupAddress | int | str | None,
) -> tuple[str, str]:
    """Return `(new_stable_id, legacy_id)` for a YAML entity.

    `new_stable_id` is independent of the global group address format. `legacy_id`
    matches the id produced before this fix (using the current global format) and is
    used to migrate registry entries of installations not using the 3-level style.
    Pass the result as `unique_id` to `KnxYamlEntity`, which runs the migration.
    """
    new_id = "_".join(_stable_group_address_repr(part) for part in parts)
    legacy_id = "_".join(str(part) for part in parts)
    return new_id, legacy_id


@callback
def async_migrate_yaml_unique_id(
    hass: HomeAssistant, platform: str, legacy_id: str, new_id: str
) -> None:
    """Migrate a YAML entity unique_id from the legacy format to the stable one."""
    # migration from unstable group address string parts added in 2026.8
    if legacy_id == new_id:
        return
    ent_reg = er.async_get(hass)
    if (entity_id := ent_reg.async_get_entity_id(platform, DOMAIN, legacy_id)) is None:
        return
    try:
        ent_reg.async_update_entity(entity_id, new_unique_id=new_id)
    except ValueError:
        # A stable-id entity already exists next to the legacy one - e.g. the
        # original entity was orphaned under the stable id when the pre-fix bug
        # registered the legacy entry. Keep the stable entry, drop the legacy one.
        ent_reg.async_remove(entity_id)


class KnxUiEntityPlatformController(PlatformControllerBase):
    """Class to manage dynamic adding and reloading of UI entities."""

    def __init__(
        self,
        knx_module: KNXModule,
        entity_platform: EntityPlatform,
        entity_class: Callable[[KNXModule, str, KnxEntityData[Any]], KnxUiEntity],
    ) -> None:
        """Initialize the UI platform."""
        self._knx_module = knx_module
        self._entity_platform = entity_platform
        self._entity_class = entity_class

    @override
    async def create_entity(self, unique_id: str, config: KnxEntityData[Any]) -> None:
        """Add a new UI entity."""
        await self._entity_platform.async_add_entities(
            [self._entity_class(self._knx_module, unique_id, config)]
        )

    @override
    async def update_entity(
        self, entity_entry: RegistryEntry, config: KnxEntityData[Any]
    ) -> None:
        """Update an existing UI entities configuration.

        A disabled entity was never added to the platform, so there is nothing
        to remove - the new configuration applies once it is enabled.
        """
        if entity_entry.entity_id in self._entity_platform.entities:
            await self._entity_platform.async_remove_entity(entity_entry.entity_id)
        await self.create_entity(unique_id=entity_entry.unique_id, config=config)


class _KnxEntityBase(Entity):
    """Representation of a KNX entity."""

    # `assumed_state` toggles when a restored state is confirmed by the bus,
    # which would otherwise write a new attributes row for every entity on startup
    _unrecorded_attributes = frozenset({EntityStateAttribute.ASSUMED_STATE})
    _attr_has_entity_name = True
    _attr_should_poll = False

    _attr_unique_id: str
    _knx_module: KNXModule
    _device: XknxDevice

    _knx_entity_identifier: KnxEntityIdentifier | None = None

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return self._knx_module.connected

    async def async_update(self) -> None:
        """Request a state update from KNX bus."""
        await self._device.sync()

    @callback
    def _async_connection_state_changed(self) -> None:
        """Update availability without replacing a device action's feedback cause."""
        super().async_set_context(Context())
        self.async_write_ha_state()

    def after_update_callback(self, device: XknxDevice) -> None:
        """Write the updated device state."""
        self.async_write_ha_state()

    @override
    async def async_prepare_to_add_to_hass(self) -> None:
        """Build the identifier and arrange for the group address map to be updated.

        Runs for every add attempt, including the ones the platform aborts
        because the entity is disabled.
        """
        await super().async_prepare_to_add_to_hass()
        if not (uid := self.unique_id):
            return
        self._knx_entity_identifier = KnxEntityIdentifier(
            platform=self.platform.domain,
            unique_id=uid,
            ui=isinstance(self, KnxUiEntity),
        )
        self.async_on_remove(self._untrack_group_addresses)

    @callback
    def _untrack_group_addresses(self) -> None:
        """Update the group address map when the entity is aborted or removed.

        A disabled entity - aborted at setup or removing itself when disabled
        at runtime - stays configured and is tracked as disabled.
        """
        if (identifier := self._knx_entity_identifier) is None:
            return
        group_addresses = self._device.group_addresses()
        self._knx_module.remove_from_group_address_entities(group_addresses, identifier)
        if self.registry_entry is not None and self.registry_entry.disabled:
            self._knx_module.add_disabled_entity(group_addresses, identifier)

    @override
    async def async_added_to_hass(self) -> None:
        """Store register state change callback and start device object."""
        # xknx log messages and exceptions name the device
        self._device.name = self.entity_id
        self._device.register_device_updated_cb(self.after_update_callback)
        self._device.xknx.devices.async_add(self._device)
        if (identifier := self._knx_entity_identifier) is not None:
            self._knx_module.add_to_group_address_entities(
                group_addresses=self._device.group_addresses(),
                identifier=identifier,
            )

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_KNX_CONNECTION_STATE_CHANGED,
                self._async_connection_state_changed,
            )
        )

        # super call needed to have methods of multi-inherited classes called
        # eg. for restoring state (like _KNXSwitch)
        await super().async_added_to_hass()

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Rename the xknx device after the new entity_id."""
        super().async_entity_id_changed(old_entity_id)
        self._device.name = self.entity_id

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Disconnect device object when removed."""
        self._device.unregister_device_updated_cb(self.after_update_callback)
        self._device.xknx.devices.async_remove(self._device)


class _KnxActorEntity(_KnxEntityBase):
    """Attribute actor state changes to KNX telegrams or HA actions."""

    _device_state_initialized = False
    _service_context: Context | None = None
    _service_context_until: float = 0

    @callback
    @override
    def async_set_context(self, context: Context) -> None:
        """Remember the context supplied by HA for a new action."""
        self._service_context = context
        self._service_context_until = time.time() + CONTEXT_RECENT_TIME_SECONDS
        super().async_set_context(context)

    @property
    def _recent_service_context(self) -> Context | None:
        """Return the service cause without extending its window on feedback."""
        if time.time() <= self._service_context_until:
            return self._service_context
        return None

    def _telegram_context(self) -> AbstractContextManager[None]:
        """Pass only a recent HA action cause to newly created telegrams."""
        return telegram_context(self._recent_service_context)

    def _context_for_update(self, context: Context) -> Context:
        """Resolve feedback against the recent HA service cause."""
        update = self._device.last_update
        if update.telegram is not None and not update.from_state_address:
            # Commands received through passive addresses also replace HA causes.
            if isinstance(context, KnxTelegramContext) or not isinstance(
                update.context, Context
            ):
                self._service_context = None
            else:
                # Commands from the same automation run can share a context.
                self._service_context = context
                self._service_context_until = time.time() + CONTEXT_RECENT_TIME_SECONDS
        if (
            isinstance(context, KnxTelegramContext)
            and update.from_state_address
            and (service_context := self._recent_service_context) is not None
        ):
            return service_context
        return context

    def _remember_update_context(self, context: Context) -> None:
        """Allow platforms to retain the cause for subsequent feedback."""

    def _can_attribute(self, previous_state: str) -> bool:
        """A write can be the first command. A response needs a known prior state."""
        telegram = self._device.last_update.telegram
        if telegram is not None and isinstance(telegram.payload, GroupValueWrite):
            return True
        return self._device_state_initialized and previous_state not in (
            STATE_UNKNOWN,
            STATE_UNAVAILABLE,
        )

    @override
    def after_update_callback(self, device: XknxDevice) -> None:
        """Apply the explicit cause and record relevant actor state transitions."""
        update = device.last_update
        context = update.context if isinstance(update.context, Context) else Context()
        context = self._context_for_update(context)
        feedback_context = context
        if not self.available:
            # HA publishes unavailable while the device's travel timer can still run.
            context = Context()
        elif isinstance(context, KnxTelegramContext):
            old_state = self.hass.states.get(self.entity_id)
            state = self.state
            if (
                old_state is None
                or state is None
                or not self._can_attribute(old_state.state)
            ):
                context = feedback_context = Context()
            elif old_state.state != state:
                # Log the origin before the state event for live Activity.
                context.async_log(self.hass)
            elif old_state.context is not context:
                # Another entity logging this telegram does not attribute ours.
                context = Context()
        self._remember_update_context(feedback_context)
        super().async_set_context(context)
        self._device_state_initialized = self._knx_state_initialized()
        self.async_write_ha_state()

    def _knx_state_initialized(self) -> bool:
        """Return whether incoming responses can represent a new state change."""
        return self.state is not None and not self.assumed_state


class KnxYamlEntity(_KnxEntityBase):
    """Representation of a KNX entity configured from YAML."""

    def __init__(
        self,
        knx_module: KNXModule,
        unique_id: tuple[str, str],  # new_stable_id, legacy_id for migration
        entity_config: dict[str, Any],
    ) -> None:
        """Initialize the YAML entity.

        `unique_id` is the `(new_stable_id, legacy_id)` tuple from
        `build_yaml_unique_id`; the legacy id is migrated to the stable one. A
        user-defined `unique_id` in the config takes precedence, and an existing
        auto-generated entity is migrated to it so history is preserved. Removing
        a user-defined `unique_id` again cannot be migrated back. If the id is
        already used by another entity, the generated id is kept instead.
        """
        new_unique_id, legacy_unique_id = unique_id
        platform = async_get_current_platform().domain
        async_migrate_yaml_unique_id(
            knx_module.hass, platform, legacy_unique_id, new_unique_id
        )
        if (user_unique_id := entity_config.get(CONF_UNIQUE_ID)) and (
            user_unique_id != new_unique_id
        ):
            ent_reg = er.async_get(knx_module.hass)
            generated_entity_id = ent_reg.async_get_entity_id(
                platform, DOMAIN, new_unique_id
            )
            if generated_entity_id is None:
                # new entity, or already migrated on an earlier run
                new_unique_id = user_unique_id
            else:
                try:
                    # rename the existing entry, preserving history and settings
                    ent_reg.async_update_entity(
                        generated_entity_id, new_unique_id=user_unique_id
                    )
                except ValueError:
                    # id already belongs to another entity - keep the generated one
                    _LOGGER.warning(
                        "Configured `unique_id: %s` for %s entity '%s' is already"
                        " in use; keeping the generated unique id instead",
                        user_unique_id,
                        platform,
                        entity_config[CONF_NAME],
                    )
                else:
                    new_unique_id = user_unique_id
        self._knx_module = knx_module
        self._attr_name = entity_config[CONF_NAME] or None
        self._attr_unique_id = new_unique_id
        self._attr_entity_category = entity_config.get(CONF_ENTITY_CATEGORY)

        if device := entity_config.get(CONF_DEVICE):
            # Entities sharing the same `device` `id` are grouped into one
            # device. `id` is normalized in the schema (`_device_id`), which
            # also lets YAML entities join a UI-created device by referencing
            # its identifier verbatim.
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, device[CONF_ID])},
                manufacturer="KNX",
            )
            if device_name := device.get(CONF_NAME):
                self._attr_device_info.name = device_name

        default_entity_id: str | None
        if (default_entity_id := entity_config.get(CONF_DEFAULT_ENTITY_ID)) is not None:
            self.entity_id = default_entity_id  # pylint: disable=home-assistant-entity-sets-entity-id


class KnxUiEntity(_KnxEntityBase):
    """Representation of a KNX UI entity."""

    def __init__(
        self, knx_module: KNXModule, unique_id: str, entity_config: BaseEntityConfig
    ) -> None:
        """Initialize the UI entity."""
        self._knx_module = knx_module

        self._attr_name = entity_config.name
        self._attr_unique_id = unique_id
        self._attr_entity_category = entity_config.entity_category
        if entity_config.device_info:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, entity_config.device_info)}
            )
