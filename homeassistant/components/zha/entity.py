"""Entity for Zigbee Home Automation."""

import asyncio
from collections.abc import Callable
import dataclasses
from enum import IntFlag
from functools import partial
import logging
import time
from typing import Any, override

from propcache.api import cached_property
from zha.application.platforms import (
    DEFAULT_UPDATE_GROUP_FROM_CHILD_DELAY,
    EntityStateChangedEvent,
)
from zha.mixins import LogMixin

from homeassistant.const import EntityCategory
from homeassistant.core import Context, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import (
    CONNECTION_ZIGBEE,
    ChildDeviceInfo,
    DeviceInfo,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import CONTEXT_RECENT_TIME_SECONDS, Entity
from homeassistant.helpers.group import IntegrationSpecificGroup
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import Undefined

from .const import DOMAIN
from .helpers import (
    SIGNAL_REMOVE_ENTITIES,
    SIGNAL_REMOVE_ENTITY,
    EntityData,
    async_get_child_device_name,
    convert_zha_error_to_ha_error,
    get_child_device_identifier,
)

_LOGGER = logging.getLogger(__name__)

# The library tells every listener about a member change before emit() returns.
# The group listener does not refresh immediately. It schedules that work
# DEFAULT_UPDATE_GROUP_FROM_CHILD_DELAY later, on the event loop. The member's
# Home Assistant callback therefore forwards its context before the refresh is
# queued. The extra second covers that scheduling. A handoff older than this
# missed the refresh it belonged to, because the group state did not change,
# and a later group update must not reuse it.
_MEMBER_CONTEXT_HANDOFF_SECONDS = DEFAULT_UPDATE_GROUP_FROM_CHILD_DELAY + 1


class ZHAEntity(LogMixin, RestoreEntity, Entity):
    """ZHA eitity."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    remove_future: asyncio.Future[Any]

    def __init__(self, entity_data: EntityData, *args, **kwargs) -> None:
        """Init ZHA entity."""
        super().__init__(*args, **kwargs)
        # A command aimed at this entity sets these. A member handoff must not
        # replace that command while Home Assistant still treats it as current.
        self._context_from_member = False
        self._service_context_set: float | None = None
        self._pending_member_context: Context | None = None
        self._pending_member_context_set: float | None = None
        # The library replays current state when the subscription starts.
        # That replay is not a member commanding the group.
        self._forward_member_context = False
        self.entity_data: EntityData = entity_data
        self._unsubs: list[Callable[[], None]] = []
        self._zha_state = self.entity_data.entity.state

        if self.entity_data.entity.icon is not None:
            # Only custom quirks will realistically set an icon
            self._attr_icon = self.entity_data.entity.icon

        meta = self._zha_state
        self._attr_unique_id = meta.unique_id

        if self.entity_data.is_group_entity:
            group_proxy = self.entity_data.group_proxy
            assert group_proxy is not None
            platform = self.entity_data.entity.PLATFORM
            unique_ids = [
                entity.identifiers.unique_id
                for member in group_proxy.group.members
                for entity in member.associated_entities
                if platform == entity.PLATFORM
            ]
            self.group = IntegrationSpecificGroup(self, unique_ids)

        if meta.entity_category is not None:
            self._attr_entity_category = EntityCategory(meta.entity_category)

        self._attr_entity_registry_enabled_default = (
            meta.entity_registry_enabled_default
        )

        if meta.translation_key is not None:
            self._attr_translation_key = meta.translation_key

        if meta.translation_placeholders is not None:
            self._attr_translation_placeholders = meta.translation_placeholders

        self._update_capability_attrs()

    @cached_property
    @override
    def name(self) -> str | Undefined | None:
        """Return the name of the entity.

        Built-in quirks have translations in HA, so those are used.
        Custom quirks with new translation keys won't have translations.
        For them, the fallback name should be used instead.
        If a device class is set but no translation key,
        the device class name is used.
        """
        # Group entities take the name of their group device
        if self.entity_data.is_group_entity:
            return None

        meta = self._zha_state
        if meta.primary:
            self._attr_name = None
            return super().name

        # If we do not have a fallback_name, use default behavior
        if meta.fallback_name is None:
            return super().name

        # If we do not have a translation key, only use fallback_name
        # if device class is also missing
        if meta.translation_key is None:
            if super().name in (Undefined, None):
                self._attr_name = meta.fallback_name
            return super().name

        # If we do have a translation key, only use fallback_name
        # if translation is missing (custom quirks)
        if not (
            (translation_key := self._name_translation_key) is not None
            and translation_key in self.platform_data.platform_translations
        ):
            self._attr_name = meta.fallback_name
        return super().name

    @property
    @override
    def available(self) -> bool:
        """Return entity availability."""
        return self._zha_state.available

    @property
    @override
    def device_info(self) -> DeviceInfo | ChildDeviceInfo:
        """Return a device description for device registry."""
        # Group entities have their own device linked via the coordinator
        if self.entity_data.is_group_entity:
            group_proxy = self.entity_data.group_proxy
            assert group_proxy is not None
            return group_proxy.device_info

        zha_device_info = self.entity_data.device_proxy.device_info
        ieee = zha_device_info["ieee"]

        if (child_device := self.entity_data.entity.child_device) is not None:
            return ChildDeviceInfo(
                identifiers={get_child_device_identifier(ieee, child_device.id)},
                parent_device_id=self.entity_data.device_proxy.device_id,
                **async_get_child_device_name(self.hass, child_device),
            )

        return DeviceInfo(
            connections={(CONNECTION_ZIGBEE, ieee)},
            identifiers={(DOMAIN, ieee)},
            manufacturer=zha_device_info["manufacturer"],
            model=zha_device_info["model"],
            name=zha_device_info["name"],
        )

    def _update_capability_attrs(self) -> None:
        """Re-derive capability `_attr_*` attributes from the cached state."""

    @callback
    @override
    def async_set_context(self, context: Context) -> None:
        """Remember a command aimed at this entity.

        The ZHA library reports a group change with no context. A member
        handoff must not wipe a command that was just sent to the group.
        """
        self._context_from_member = False
        self._service_context_set = time.time()
        super().async_set_context(context)

    @callback
    def async_accept_member_context(self, context: Context) -> None:
        """Hold a member context until this group's refresh is written."""
        self._pending_member_context = context
        self._pending_member_context_set = time.time()

    @callback
    def _async_apply_member_context(self) -> None:
        """Use the member context that caused this group refresh.

        The library recomputes the group on its own and emits a new event.
        The member entity recorded the originating context before that, and
        handed the same object here. Sharing it is what lets the activity
        log say who turned the member on.
        """
        context = self._pending_member_context
        noted_at = self._pending_member_context_set
        self._pending_member_context = None
        self._pending_member_context_set = None
        if context is None or noted_at is None:
            return
        if time.time() - noted_at > _MEMBER_CONTEXT_HANDOFF_SECONDS:
            return

        # A report caused by a command to the group has no user of its own.
        # Keep the command while Home Assistant still treats it as current.
        if (
            context.user_id is None
            and not self._context_from_member
            and self._context is not None
            and self._service_context_set is not None
            and time.time() - self._service_context_set <= CONTEXT_RECENT_TIME_SECONDS
        ):
            return

        # Bypass async_set_context so this stays marked as a member handoff.
        super().async_set_context(context)
        self._context_from_member = True

    @callback
    def _async_forward_context_to_groups(self) -> None:
        """Give this member's recorded context to the groups it belongs to."""
        if (
            not self._forward_member_context
            or self.entity_data.is_group_entity
            or self.hass is None
            or self.entity_id is None
            or (state := self.hass.states.get(self.entity_id)) is None
            or (component := self.hass.data.get(self.entity_data.entity.PLATFORM))
            is None
        ):
            return

        platform = self.entity_data.entity.PLATFORM
        member_unique_id = self.entity_data.entity.unique_id
        registry = er.async_get(self.hass)
        for (
            group_proxy
        ) in self.entity_data.device_proxy.gateway_proxy.group_proxies.values():
            if not any(
                entity.unique_id == member_unique_id
                for entity in group_proxy.group.get_platform_entities(platform)
            ):
                continue
            group_library = next(
                (
                    entity
                    for entity in group_proxy.group.group_entities.values()
                    if platform == entity.PLATFORM
                ),
                None,
            )
            if (
                group_library is None
                or (
                    group_entity_id := registry.async_get_entity_id(
                        platform, DOMAIN, group_library.unique_id
                    )
                )
                is None
            ):
                continue
            group_entity = component.get_entity(group_entity_id)
            if isinstance(group_entity, ZHAEntity):
                group_entity.async_accept_member_context(state.context)

    @callback
    def _handle_zha_entity_state_changed(self, event: EntityStateChangedEvent) -> None:
        """Handle a state change reported by the ZHA library entity."""
        self.debug("Handling event from entity: %s", event)
        self._zha_state = dataclasses.replace(self._zha_state, **event.state_diff)
        self._update_capability_attrs()
        if self.entity_data.is_group_entity:
            self._async_apply_member_context()
            self.async_write_ha_state()
            return
        previous = (
            self.hass.states.get(self.entity_id)
            if self.hass is not None and self.entity_id is not None
            else None
        )
        self.async_write_ha_state()
        # An unchanged state keeps its previous context object. Forwarding
        # that would replace a real member cause with a stale one.
        if self.hass is None or self.entity_id is None:
            return
        current = self.hass.states.get(self.entity_id)
        if current is None or (
            previous is not None and previous.last_updated == current.last_updated
        ):
            return
        self._async_forward_context_to_groups()

    @override
    async def async_added_to_hass(self) -> None:
        """Run when about to be added to hass."""
        self.remove_future = self.hass.loop.create_future()
        remove_signal = (
            f"{SIGNAL_REMOVE_ENTITIES}_group_{self.entity_data.group_proxy.group.group_id}"
            if self.entity_data.is_group_entity
            and self.entity_data.group_proxy is not None
            else f"{SIGNAL_REMOVE_ENTITIES}_{self.entity_data.device_proxy.device.ieee}"
        )
        self._unsubs.append(
            async_dispatcher_connect(
                self.hass,
                remove_signal,
                partial(self.async_remove, force_remove=True),
            )
        )
        self._unsubs.append(
            async_dispatcher_connect(
                self.hass,
                (
                    f"{SIGNAL_REMOVE_ENTITY}_"
                    f"{self.entity_data.entity.PLATFORM}_{self.unique_id}"
                ),
                self.async_remove,
            )
        )
        self.entity_data.device_proxy.gateway_proxy.register_entity_reference(
            self.entity_id,
            self.entity_data,
            self.remove_future,
        )

        if (state := await self.async_get_last_state()) is not None:
            self.restore_external_state_attributes(state)

        # The subscription synchronously delivers the full current state as its
        # first event, establishing a baseline coherent with subsequent diffs.
        self._unsubs.append(
            self.entity_data.entity.subscribe_state(
                self._handle_zha_entity_state_changed
            )
        )
        self._forward_member_context = True

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Update the gateway entity reference to the new entity_id."""
        super().async_entity_id_changed(old_entity_id)
        self.entity_data.device_proxy.gateway_proxy.update_entity_reference(
            self, old_entity_id
        )

    @callback
    def restore_external_state_attributes(self, state: State) -> None:
        """Restore ephemeral external state from Home Assistant back into ZHA."""

        # Some operations rely on extra state that is not maintained in the ZCL
        # attribute cache. Until ZHA is able to maintain its own persistent state (or
        # provides a more generic hook to utilize HA to do this), we directly restore
        # them.

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Disconnect entity object when removed."""
        for unsub in self._unsubs[:]:
            unsub()
            self._unsubs.remove(unsub)
        self.entity_data.device_proxy.gateway_proxy.remove_entity_reference(self)
        await super().async_will_remove_from_hass()
        self.remove_future.set_result(True)

    @convert_zha_error_to_ha_error()
    async def async_update(self) -> None:
        """Update the entity."""
        await self.entity_data.entity.async_update()
        self.async_write_ha_state()

    def log(self, level: int, msg: str, *args, **kwargs):
        """Log a message."""
        if not _LOGGER.isEnabledFor(level):
            # Avoid building the prefixed message and args tuple for disabled
            # levels; this runs for every entity event via
            # _handle_zha_entity_state_changed.
            return
        msg = f"%s: {msg}"
        args = (self.entity_id, *args)
        _LOGGER.log(level, msg, *args, **kwargs)


class ZHASupportedFeaturesEntity(ZHAEntity):
    """ZHA entity whose state carries a `supported_features` flag to translate."""

    @override
    def _update_capability_attrs(self) -> None:
        """Re-derive capability `_attr_*` attributes from the cached state."""
        self._attr_supported_features = self._convert_supported_features(
            self._zha_state.supported_features
        )

    @staticmethod
    def _convert_supported_features(zha_features: IntFlag) -> IntFlag:
        """Translate ZHA feature flags into their HA equivalents."""
        raise NotImplementedError
