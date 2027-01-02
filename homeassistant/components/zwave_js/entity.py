"""Generic Z-Wave Entity Class."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any, override

from zwave_js_server.exceptions import BaseZwaveJSServerError
from zwave_js_server.model.driver import Driver
from zwave_js_server.model.endpoint import Endpoint
from zwave_js_server.model.node import EndpointGroup, Node as ZwaveNode
from zwave_js_server.model.value import (
    SetValueResult,
    Value as ZwaveValue,
    get_value_id_str,
)

from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.typing import Undefined

from .const import (
    DOMAIN,
    EVENT_METADATA_UPDATED,
    EVENT_VALUE_ADDED,
    EVENT_VALUE_REMOVED,
    EVENT_VALUE_UPDATED,
    LOGGER,
)
from .helpers import (
    get_device_id,
    get_device_info,
    get_unique_id,
    get_valueless_base_unique_id,
)
from .models import (
    BaseDiscoverySchemaDataTemplate,
    PlatformZwaveDiscoveryInfo,
    ZwaveJSConfigEntry,
)


class ZWaveNameSource(Enum):
    """Where the entity name comes from when the description has no name."""

    # No value part, the entity is named by the device.
    DESCRIPTION = auto()
    # The value label, property key name or property name.
    VALUE_LABEL = auto()
    # The property name followed by the property key name.
    PROPERTY = auto()
    # The property key name, value label or property name.
    PROPERTY_KEY = auto()


@dataclass(frozen=True, kw_only=True)
class ZWaveEntityDescription(EntityDescription):
    """Base description of a Z-Wave entity."""

    name_source: ZWaveNameSource = ZWaveNameSource.DESCRIPTION


@dataclass(kw_only=True)
class ZwaveDiscoveryInfo(PlatformZwaveDiscoveryInfo):
    """Info discovered from (primary) ZWave Value to create entity."""

    entity_class: type[ZWaveBaseEntity]
    # the entity description to use
    entity_description: EntityDescription
    # helper data to use in platform setup
    platform_data: Any = None
    # data template to use in platform logic
    platform_data_template: BaseDiscoverySchemaDataTemplate | None = None


@dataclass(kw_only=True)
class ZWaveNodeDiscoveryInfo:
    """Info discovered from a Z-Wave node to create a node entity."""

    # node for which the entity is created
    node: ZwaveNode
    # the home assistant platform for which an entity should be created
    platform: Platform
    entity_class: type[ZWaveNodeBaseEntity]
    # the unique ID of the entity
    unique_id: str
    # the entity description to use
    entity_description: EntityDescription | None = None


class ZWaveBaseEntity(Entity):
    """Generic Entity Class for a Z-Wave Device."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    info: ZwaveDiscoveryInfo

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZwaveDiscoveryInfo,
    ) -> None:
        """Initialize a generic Z-Wave device entity."""
        self.config_entry = config_entry
        self.driver = driver
        self.info = info
        self._primary_value_removed = False
        primary_value = info.primary_value
        # entities requiring additional values, can add extra ids to this list
        self.watched_value_ids = {primary_value.value_id}

        if self.info.additional_value_ids_to_watch:
            self.watched_value_ids = self.watched_value_ids.union(
                self.info.additional_value_ids_to_watch
            )

        # Entity class attributes
        self.entity_description = info.entity_description
        # The node device is precreated in the main handler. Endpoint child devices
        # are created on demand via the device_info property for values that the
        # device config assigns to a labeled endpoint or a non-main endpoint group.
        self._endpoint_device: Endpoint | EndpointGroup | None = info.endpoint_device
        # A translated name can't get an endpoint suffix, so a description with a
        # translation key keeps its English name for the entities that need one.
        description = self.entity_description
        if description.translation_key is None or (
            description.name is not Undefined and self._endpoint_suffix()
        ):
            self._attr_name = self._generate_name()
        self._attr_unique_id = get_unique_id(driver, primary_value.value_id)
        self._attr_assumed_state = self.info.assumed_state

    @property
    @override
    def device_info(self) -> DeviceInfo | ChildDeviceInfo | None:
        """Return device info for this entity."""
        if (endpoint_device := self._endpoint_device) is None:
            return DeviceInfo(identifiers={get_device_id(self.driver, self.info.node)})
        parent_device_id = dr.async_get_device_id_by_identifier(
            self.hass,
            get_device_id(self.driver, self.info.node),
            config_entry_id=self.config_entry.entry_id,
        )
        return get_device_info(
            self.driver, self.info.node, endpoint_device, parent_device_id
        )

    @callback
    def on_value_update(self) -> None:
        """Call when one of the watched values change.

        To be overridden by platforms needing this event.
        """

    async def _async_poll_value(self, value_or_id: str | ZwaveValue) -> None:
        """Poll a value."""
        # We log an error instead of raising an exception because this service call
        # occurs in a separate task and we don't want to raise the exception in that
        # separate task because it is confusing to the user.
        try:
            await self.info.node.async_poll_value(value_or_id)
        except BaseZwaveJSServerError as err:
            LOGGER.error("Error while refreshing value %s: %s", value_or_id, err)

    async def async_poll_value(self, refresh_all_values: bool) -> None:
        """Poll a value."""
        if not refresh_all_values:
            await self._async_poll_value(self.info.primary_value)
            LOGGER.info(
                (
                    "Refreshing primary value %s for %s, "
                    "state update may be delayed for devices on battery"
                ),
                self.info.primary_value,
                self.entity_id,
            )
            return

        for value_id in self.watched_value_ids:
            await self._async_poll_value(value_id)

        LOGGER.info(
            (
                "Refreshing values %s for %s, state update may be delayed for "
                "devices on battery"
            ),
            ", ".join(self.watched_value_ids),
            self.entity_id,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added."""
        node_events = (
            self.config_entry.runtime_data.driver_events.controller_events.node_events
        )
        self.async_on_remove(node_events.async_register_disc_info(self.info))
        # Add value_changed callbacks.
        self.async_on_remove(
            self.info.node.on(EVENT_VALUE_UPDATED, self._value_changed)
        )
        self.async_on_remove(self.info.node.on(EVENT_VALUE_ADDED, self._value_added))
        self.async_on_remove(
            self.info.node.on(EVENT_VALUE_REMOVED, self._value_removed)
        )
        self.async_on_remove(
            self.info.node.on(EVENT_METADATA_UPDATED, self._metadata_updated)
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                (
                    f"{DOMAIN}_"
                    f"{get_valueless_base_unique_id(self.driver, self.info.node)}_"
                    "remove_entity"
                ),
                self.async_remove,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                (
                    f"{DOMAIN}_"
                    f"{get_valueless_base_unique_id(self.driver, self.info.node)}_"
                    "remove_entity_on_interview_started"
                ),
                self.async_remove,
            )
        )

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{DOMAIN}_{self.unique_id}_poll_value",
                self.async_poll_value,
            )
        )

    def _generate_name(self, value_name: str | None = None) -> str:
        """Generate the entity name from the description and its name source.

        A name in the description wins over the name source. Pass value_name
        to use a value part that only the entity knows.
        """
        description = self.entity_description
        if description.name is not Undefined:
            name = description.name or ""
        elif value_name is not None:
            name = value_name
        else:
            name = self._name_source_value_name()
        return self._add_endpoint_suffix(name.strip())

    def _name_source_value_name(self) -> str:
        """Return the value part of the name from the description name source."""
        description = self.entity_description
        if not isinstance(description, ZWaveEntityDescription):
            return ""
        primary_value = self.info.primary_value
        match description.name_source:
            case ZWaveNameSource.VALUE_LABEL:
                return (
                    primary_value.metadata.label
                    or primary_value.property_key_name
                    or primary_value.property_name
                    or ""
                )
            case ZWaveNameSource.PROPERTY:
                name = (primary_value.property_name or "").strip()
                if property_key_name := primary_value.property_key_name:
                    name = f"{name} {property_key_name}"
                return name
            case ZWaveNameSource.PROPERTY_KEY:
                return (
                    primary_value.property_key_name
                    or primary_value.metadata.label
                    or primary_value.property_name
                    or ""
                )
        return ""

    def _add_endpoint_suffix(self, name: str) -> str:
        """Add an endpoint suffix to the name if a sibling endpoint has the value."""
        return f"{name} {self._endpoint_suffix()}".strip()

    def _endpoint_suffix(self) -> str:
        """Return the endpoint suffix if a sibling endpoint has the value."""
        primary_value = self.info.primary_value
        # Disambiguate entities that would otherwise share a name because an equivalent
        # value exists on another endpoint of the same device. On the node device a lower
        # endpoint carrying the value appends a numeric suffix (the lowest endpoint stays
        # unsuffixed). On a group child device every endpoint of the group that shares the
        # value is labeled, since each endpoint's label is meaningful on its own. A
        # per-endpoint child device holds a single endpoint, so its entities already get a
        # clean name from that device.
        endpoint = primary_value.endpoint
        endpoint_device = self._endpoint_device
        if not endpoint:
            return ""
        if endpoint_device is None:
            sibling_endpoints: Iterable[int] = range(endpoint)
        elif isinstance(endpoint_device, EndpointGroup):
            sibling_endpoints = [
                group_endpoint.index
                for group_endpoint in endpoint_device.endpoints
                if group_endpoint.index != endpoint
            ]
        else:
            sibling_endpoints = ()
        if any(
            get_value_id_str(
                self.info.node,
                primary_value.command_class,
                primary_value.property_,
                endpoint=sibling_endpoint,
                property_key=primary_value.property_key,
            )
            in self.info.node.values
            for sibling_endpoint in sibling_endpoints
        ):
            return self._endpoint_name_suffix(endpoint)
        return ""

    def _endpoint_name_suffix(self, endpoint: int) -> str:
        """Return a suffix distinguishing an endpoint from its siblings on a device.

        Inside an endpoint-group child device the endpoint's own label is more meaningful
        than a number, so it is preferred, with the redundant group-label prefix removed
        (the child device is already named by the group label). Falls back to the endpoint
        index when no usable label is available.
        """
        if isinstance(self._endpoint_device, EndpointGroup) and (
            label := self.info.node.endpoints[endpoint].endpoint_label
        ):
            group_label = self._endpoint_device.label
            if group_label and label.startswith(group_label):
                label = label[len(group_label) :].strip()
            if label:
                return label
        return f"({endpoint})"

    @property
    @override
    def available(self) -> bool:
        """Return entity availability."""
        return (
            self.driver.client.connected
            and bool(self.info.node.ready)
            and not self._primary_value_removed
        )

    @callback
    def _value_changed(self, event_data: dict) -> None:
        """Call when a value associated with our node changes.

        Should not be overridden by subclasses.
        """
        value_id = event_data["value"].value_id

        if value_id not in self.watched_value_ids:
            return

        value = self.info.node.values[value_id]

        LOGGER.debug(
            "[%s] Value %s/%s changed to: %s",
            self.entity_id,
            value.property_,
            value.property_key_name,
            value.value,
        )

        self.on_value_update()
        self.async_write_ha_state()

    @callback
    def _value_removed(self, event_data: dict) -> None:
        """Call when a value associated with our node is removed.

        Should not be overridden by subclasses.
        """
        value_id = event_data["value"].value_id

        if value_id != self.info.primary_value.value_id:
            return

        LOGGER.debug(
            "[%s] Primary value %s is being removed",
            self.entity_id,
            value_id,
        )

        self._primary_value_removed = True
        self.async_write_ha_state()

    @callback
    def _value_added(self, event_data: dict) -> None:
        """Call when a value associated with our node is added.

        Should not be overridden by subclasses.
        """
        value = event_data["value"]

        if value.value_id != self.info.primary_value.value_id:
            return

        LOGGER.debug(
            "[%s] Primary value %s was added",
            self.entity_id,
            value.value_id,
        )

        self.info.primary_value = value
        self._primary_value_removed = False
        self.on_value_update()
        self.async_write_ha_state()

    @callback
    def should_rediscover_on_metadata_update(self) -> bool:
        """Check if a metadata update requires entity rediscovery.

        To be overridden by subclasses that need to detect metadata changes.
        Return True if the entity needs to be removed and re-discovered.
        """
        return False

    @callback
    def _metadata_updated(self, event_data: dict) -> None:
        """Handle metadata update requiring entity rediscovery.

        Should not be overridden by subclasses.
        """
        value = event_data["value"]
        if value.value_id != self.info.primary_value.value_id:
            return

        if not self.should_rediscover_on_metadata_update():
            return

        LOGGER.debug(
            "[%s] Metadata options changed for %s, removing for rediscovery",
            self.entity_id,
            value.value_id,
        )

        self.hass.async_create_task(self._async_remove_and_rediscover(value))

    async def _async_remove_and_rediscover(self, value: ZwaveValue) -> None:
        """Remove entity and trigger re-discovery with updated metadata."""
        node_events = (
            self.config_entry.runtime_data.driver_events.controller_events.node_events
        )

        # Remove entity first so the unique_id is freed up
        await self.async_remove()

        node_events.async_rediscover_value(value)

    @callback
    def get_zwave_value(
        self,
        value_property: str | int,
        command_class: int | None = None,
        endpoint: int | None = None,
        value_property_key: int | str | None = None,
        add_to_watched_value_ids: bool = True,
        check_all_endpoints: bool = False,
    ) -> ZwaveValue | None:
        """Return specific ZwaveValue on this ZwaveNode."""
        # use commandclass and endpoint from primary value if omitted
        return_value = None
        if command_class is None:
            command_class = self.info.primary_value.command_class
        if endpoint is None:
            endpoint = self.info.primary_value.endpoint

        # lookup value by value_id
        value_id = get_value_id_str(
            self.info.node,
            command_class,
            value_property,
            endpoint=endpoint,
            property_key=value_property_key,
        )
        return_value = self.info.node.values.get(value_id)

        # If we haven't found a value and check_all_endpoints is True, we should
        # return the first value we can find on any other endpoint
        if return_value is None and check_all_endpoints:
            for endpoint_idx in self.info.node.endpoints:
                if endpoint_idx != self.info.primary_value.endpoint:
                    value_id = get_value_id_str(
                        self.info.node,
                        command_class,
                        value_property,
                        endpoint=endpoint_idx,
                        property_key=value_property_key,
                    )
                    return_value = self.info.node.values.get(value_id)
                    if return_value:
                        break

        # add to watched_ids list so we will be triggered when the value updates
        if (
            return_value
            and return_value.value_id not in self.watched_value_ids
            and add_to_watched_value_ids
        ):
            self.watched_value_ids.add(return_value.value_id)
        return return_value

    async def _async_set_value(
        self,
        value: ZwaveValue,
        new_value: Any,
        options: dict | None = None,
        wait_for_result: bool | None = None,
    ) -> SetValueResult | None:
        """Set value on node."""
        try:
            return await self.info.node.async_set_value(
                value, new_value, options=options, wait_for_result=wait_for_result
            )
        except BaseZwaveJSServerError as err:
            raise HomeAssistantError(
                f"Unable to set value {value.value_id}: {err}"
            ) from err


class ZWaveNodeBaseEntity(Entity):
    """Base entity class for Z-Wave node-level (non-value) entities.

    Used for entities that exist for the whole node rather than a specific
    Z-Wave Value (e.g. firmware update, ping button, node status sensor).
    The entities are created from node discovery.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    # Subclasses can opt in to also being removed when a node starts a
    # reinterview. Useful for entities whose existence depends on CCs that
    # may disappear during reinterview.
    _remove_on_reinterview = False

    def __init__(
        self,
        config_entry: ZwaveJSConfigEntry,
        driver: Driver,
        info: ZWaveNodeDiscoveryInfo,
    ) -> None:
        """Initialize a Z-Wave node-level entity."""
        self.config_entry = config_entry
        self.driver = driver
        self.info = info
        self.node = node = info.node

        self._base_unique_id = get_valueless_base_unique_id(driver, node)
        self._attr_unique_id = info.unique_id
        if info.entity_description is not None:
            self.entity_description = info.entity_description
        # device may not be precreated in main handler yet
        self._attr_device_info = get_device_info(driver, node)

    async def async_poll_value(self, _: bool) -> None:
        """Poll a value (no-op for entities not backed by a Z-Wave Value)."""
        # We log an error instead of raising an exception because this service
        # call occurs in a separate task since it is called via the dispatcher
        # and we don't want to raise the exception in that separate task because
        # it is confusing to the user.
        LOGGER.error(
            "There is no value to refresh for %s so the zwave_js.refresh_value"
            " service won't work for it",
            self.entity_id,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Call when entity is added."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{DOMAIN}_{self.unique_id}_poll_value",
                self.async_poll_value,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{DOMAIN}_{self._base_unique_id}_remove_entity",
                self.async_remove,
            )
        )
        if self._remove_on_reinterview:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    f"{DOMAIN}_{self._base_unique_id}_remove_entity_on_interview_started",
                    self.async_remove,
                )
            )
