"""Matter entity base class."""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
import functools
import logging
from typing import TYPE_CHECKING, Any, Concatenate, cast, override

from chip.clusters import Objects as clusters
from chip.clusters.Objects import ClusterAttributeDescriptor, ClusterCommand, NullValue
from matter_server.common.errors import MatterError
from matter_server.common.helpers.util import (
    create_attribute_path,
    create_attribute_path_from_attribute,
)
from matter_server.common.models import EventType, ServerInfoMessage
from propcache.api import cached_property

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.typing import Undefined

from .const import DOMAIN, FEATUREMAP_ATTRIBUTE_ID, ID_TYPE_DEVICE_ID, USER_LABEL_NAME
from .helpers import (
    MatterConfigEntry,
    get_child_device_identifier,
    get_child_device_names,
    get_device_id,
    get_discovery_key,
    get_entity_child_device_owner,
    get_entity_unique_id,
)
from .semantic_tags import get_labeling_list
from .util import get_clean_name

if TYPE_CHECKING:
    from matter_server.client import MatterClient
    from matter_server.client.models.node import MatterEndpoint

    from .models import MatterEntityInfo

LOGGER = logging.getLogger(__name__)


def catch_matter_error[_R, **P](
    func: Callable[Concatenate[MatterEntity, P], Coroutine[Any, Any, _R]],
) -> Callable[Concatenate[MatterEntity, P], Coroutine[Any, Any, _R]]:
    """Catch Matter errors and convert to Home Assistant error."""

    @functools.wraps(func)
    async def wrapper(self: MatterEntity, *args: P.args, **kwargs: P.kwargs) -> _R:
        """Catch Matter errors and convert to Home Assistant error."""
        try:
            return await func(self, *args, **kwargs)
        except MatterError as err:
            error_msg = str(err) or err.__class__.__name__
            raise HomeAssistantError(error_msg) from err

    return wrapper


@dataclass(frozen=True, kw_only=True)
class MatterEntityDescription(EntityDescription):
    """Describe the Matter entity."""

    # convert the value from the primary attribute to the value used by HA
    device_to_ha: Callable[[Any], Any] | None = None
    ha_to_device: Callable[[Any], Any] | None = None
    command_timeout: int | None = None


class MatterEntity(Entity):
    """Entity class for Matter devices."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _name_postfix: str | None = None
    _platform_translation_key: str | None = None
    # Cooldown in seconds to debounce state writes on updates from the device.
    # Platforms which derive their state from multiple attributes can set this
    # to coalesce attribute updates which arrive as separate events.
    _write_state_debounce_cooldown: float | None = None
    _write_state_debouncer: Debouncer[None] | None = None
    _removal_scheduled = False

    def __init__(
        self,
        matter_client: MatterClient,
        endpoint: MatterEndpoint,
        entity_info: MatterEntityInfo,
    ) -> None:
        """Initialize the entity."""
        self.matter_client = matter_client
        self._endpoint = endpoint
        self._entity_info = entity_info
        self.entity_description = entity_info.entity_description
        # for fast lookups we create a mapping to the attribute paths
        self._attributes_map: dict[type, str] = {}
        # The server info is set when the client connects to the server.
        server_info = cast(ServerInfoMessage, self.matter_client.server_info)
        # create unique_id based on "Operational Instance Name" and endpoint/device type
        node_device_id = get_device_id(server_info, endpoint)
        self._attr_unique_id = get_entity_unique_id(
            node_device_id, endpoint, entity_info
        )
        self._child_device_endpoint = get_entity_child_device_owner(
            endpoint, entity_info.primary_attribute
        )
        self._attr_available = (
            self._endpoint.node.available and self._get_bridged_reachable()
        )
        # mark endpoint postfix if another endpoint of the same HA device has the
        # primary attribute; a child device's own endpoint is named by the child.
        # Bridged endpoints only share a device with their composed parts, so this
        # also covers a composed device behind a bridge (e.g. a bridged heat pump
        # exposing two Thermostat endpoints).
        owner = self._child_device_endpoint
        if owner != self._endpoint and any(
            ep
            for ep in self._endpoint.node.endpoints.values()
            if ep != self._endpoint
            and ep.has_attribute(None, entity_info.primary_attribute)
            and get_device_id(server_info, ep) == node_device_id
            and get_entity_child_device_owner(ep, entity_info.primary_attribute)
            == owner
        ):
            self._name_postfix = str(self._endpoint.endpoint_id)
        # Always set translation_key for state_attributes translations.
        # For primary entities (no postfix), suppress the translated name,
        # so only the device name is used.
        if self._platform_translation_key and not self.translation_key:
            self._attr_translation_key = self._platform_translation_key
            if not self._name_postfix:
                self._attr_name = None

        self._endpoint_name_postfix = self._name_postfix
        # Matter labels can be used to modify the entity name by appending the
        # text. Entities on a child device are named by the child.
        if self._child_device_endpoint is None and (
            name_modifier := self._get_name_modifier()
        ):
            self._name_postfix = name_modifier

        # make sure to update the attributes once
        self._update_from_device()

    @property
    @override
    def device_info(self) -> DeviceInfo | ChildDeviceInfo | None:
        """Return device info for this entity.

        An endpoint that is split into its own child device declares that child
        (created on demand by the entity platform); all other endpoints belong to
        the node device.
        """
        server_info = cast(ServerInfoMessage, self.matter_client.server_info)
        node_device_id = get_device_id(server_info, self._endpoint)
        node_identifier = (DOMAIN, f"{ID_TYPE_DEVICE_ID}_{node_device_id}")
        # The name can only be missing if the node changed since the entity was
        # created; the entity then stays on the node device.
        if (child_device_endpoint := self._child_device_endpoint) is None or (
            child_device_name := get_child_device_names(self._endpoint.node).get(
                child_device_endpoint.endpoint_id
            )
        ) is None:
            return DeviceInfo(identifiers={node_identifier})
        # The node device is pre-created in the adapter before entities are added,
        # so it resolves here for use as the child device's parent.
        config_entry = cast(MatterConfigEntry, self.platform.config_entry)
        parent_device_id = dr.async_get_device_id_by_identifier(
            self.hass,
            node_identifier,
            config_entry_id=config_entry.entry_id,
        )
        return ChildDeviceInfo(
            identifiers={
                get_child_device_identifier(server_info, child_device_endpoint)
            },
            name=child_device_name.name,
            translation_key=child_device_name.translation_key,
            translation_placeholders=dict(
                child_device_name.translation_placeholders or ()
            ),
            parent_device_id=parent_device_id,
        )

    def _find_matching_labels(self) -> list[str]:
        """Find all labels for a Matter entity."""

        # get the labels from the UserLabel and FixedLabel clusters
        user_label_list: list[clusters.UserLabel.Structs.LabelStruct] = (
            self.get_matter_attribute_value(clusters.UserLabel.Attributes.LabelList)
            or []
        )
        fixed_label_list: list[clusters.FixedLabel.Structs.LabelStruct] = (
            self.get_matter_attribute_value(clusters.FixedLabel.Attributes.LabelList)
            or []
        )

        labeling_list = get_labeling_list(self._endpoint)
        # A UserLabel is set by the user, so it wins over a vendor FixedLabel.
        return [
            value
            for label_names, label_list in (
                ((*labeling_list, USER_LABEL_NAME), user_label_list),
                (labeling_list, fixed_label_list),
            )
            for label in label_names
            for lbl in label_list
            if lbl.label.lower() == label and (value := get_clean_name(lbl.value))
        ]

    def _get_name_modifier(self) -> str | None:
        """Get the name modifier for the entity."""

        if found_labels := self._find_matching_labels():
            return found_labels[0]
        return None

    @override
    async def async_added_to_hass(self) -> None:
        """Handle being added to Home Assistant."""
        await super().async_added_to_hass()

        if self._write_state_debounce_cooldown is not None:
            self._write_state_debouncer = Debouncer(
                self.hass,
                LOGGER,
                cooldown=self._write_state_debounce_cooldown,
                immediate=False,
                function=self.async_write_ha_state,
            )

        # Subscribe to attribute updates.
        sub_paths: list[str] = []
        for attr_cls in self._entity_info.attributes_to_watch:
            attr_path = self.get_matter_attribute_path(attr_cls)
            if attr_path in sub_paths:
                # prevent duplicate subscriptions
                continue
            self._attributes_map[attr_cls] = attr_path
            sub_paths.append(attr_path)
            self.async_on_remove(
                self.matter_client.subscribe_events(
                    callback=self._on_matter_event,
                    event_filter=EventType.ATTRIBUTE_UPDATED,
                    node_filter=self._endpoint.node.node_id,
                    attr_path_filter=attr_path,
                )
            )
        # subscribe to node (availability changes)
        self.async_on_remove(
            self.matter_client.subscribe_events(
                callback=self._on_matter_event,
                event_filter=EventType.NODE_UPDATED,
                node_filter=self._endpoint.node.node_id,
            )
        )
        # Subscribe to BridgedDeviceBasicInformation Reachable
        # attribute (AttributeId: 17) for devices connected via a
        # Matter bridge, to reflect real reachability status.
        if self._endpoint.has_attribute(
            None, clusters.BridgedDeviceBasicInformation.Attributes.Reachable
        ):
            reachable_attr_path = self.get_matter_attribute_path(
                clusters.BridgedDeviceBasicInformation.Attributes.Reachable
            )
            if reachable_attr_path not in sub_paths:
                sub_paths.append(reachable_attr_path)
                self.async_on_remove(
                    self.matter_client.subscribe_events(
                        callback=self._on_matter_event,
                        event_filter=EventType.ATTRIBUTE_UPDATED,
                        node_filter=self._endpoint.node.node_id,
                        attr_path_filter=reachable_attr_path,
                    )
                )
        # If we are a composed device subscribe to the parent's Reachable attribute
        if self._compose_parent is not None and self._compose_parent.has_attribute(
            None, clusters.BridgedDeviceBasicInformation.Attributes.Reachable
        ):
            parent_reachable_attr_path = create_attribute_path(
                self._compose_parent.endpoint_id,
                clusters.BridgedDeviceBasicInformation.Attributes.Reachable.cluster_id,
                clusters.BridgedDeviceBasicInformation.Attributes.Reachable.attribute_id,
            )
            if parent_reachable_attr_path not in sub_paths:
                sub_paths.append(parent_reachable_attr_path)
                self.async_on_remove(
                    self.matter_client.subscribe_events(
                        callback=self._on_matter_event,
                        event_filter=EventType.ATTRIBUTE_UPDATED,
                        node_filter=self._compose_parent.node.node_id,
                        attr_path_filter=parent_reachable_attr_path,
                    )
                )
        # The UserLabel can be changed by the user, so the name follows it.
        if self._child_device_endpoint is None and self._endpoint.has_attribute(
            None, clusters.UserLabel.Attributes.LabelList
        ):
            self.async_on_remove(
                self.matter_client.subscribe_events(
                    callback=self._on_user_label_update,
                    event_filter=EventType.ATTRIBUTE_UPDATED,
                    node_filter=self._endpoint.node.node_id,
                    attr_path_filter=self.get_matter_attribute_path(
                        clusters.UserLabel.Attributes.LabelList
                    ),
                )
            )
        # subscribe to FeatureMap attribute (as that can dynamically change)
        self.async_on_remove(
            self.matter_client.subscribe_events(
                callback=self._on_featuremap_update,
                event_filter=EventType.ATTRIBUTE_UPDATED,
                node_filter=self._endpoint.node.node_id,
                attr_path_filter=create_attribute_path(
                    endpoint=self._endpoint.endpoint_id,
                    cluster_id=self._entity_info.primary_attribute.cluster_id,
                    attribute_id=FEATUREMAP_ATTRIBUTE_ID,
                ),
            )
        )

    @cached_property
    @override
    def name(self) -> str | Undefined | None:
        """Return the name of the entity."""
        if hasattr(self, "_attr_name"):
            # an explicit entity name was defined, we use that
            return self._attr_name
        name = super().name
        if name and self._name_postfix:
            name = f"{name} ({self._name_postfix})"
        return name

    @cached_property
    def _compose_parent(self) -> MatterEndpoint | None:
        """Return the composed parent endpoint, if any."""
        return self._endpoint.node.get_compose_parent(self._endpoint.endpoint_id)

    @callback
    def _get_bridged_reachable(self) -> bool:
        """Return reachability state for bridged endpoints, True if not applicable."""
        # if we are the endpoint of a composed device, we have to check the
        # parent endpoint's reachable attribute
        if self._compose_parent is not None:
            compose_parent_reachable = self._compose_parent.get_attribute_value(
                None, clusters.BridgedDeviceBasicInformation.Attributes.Reachable
            )
            # assume unreachable only if there is an attribute present that
            # explicitly states reachable=false for the parent
            if compose_parent_reachable is not None and not compose_parent_reachable:
                return False
        # check if our endpoint has a reachable attribute
        # absence of reachable attribute is assumed as reachable (non-bridged devices)
        reachable = self.get_matter_attribute_value(
            clusters.BridgedDeviceBasicInformation.Attributes.Reachable
        )
        if reachable is None:
            return True
        return bool(reachable)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Handle being removed from Home Assistant."""
        await super().async_will_remove_from_hass()
        if self._write_state_debouncer is not None:
            self._write_state_debouncer.async_shutdown()
            self._write_state_debouncer = None

    @callback
    def _on_matter_event(self, event: EventType, data: Any = None) -> None:
        """Call on update from the device."""
        if event is EventType.NODE_UPDATED and self._required_attribute_removed():
            self._async_remove_unsupported()
            return
        self._attr_available = (
            self._endpoint.node.available and self._get_bridged_reachable()
        )
        self._update_from_device()
        if self._write_state_debouncer is not None:
            self._write_state_debouncer.async_schedule_call()
        else:
            self.async_write_ha_state()

    @callback
    def _on_user_label_update(self, event: EventType, data: Any = None) -> None:
        """Rename the entity when the UserLabel of its endpoint changes."""
        name_postfix = self._get_name_modifier() or self._endpoint_name_postfix
        if name_postfix == self._name_postfix:
            return
        self._name_postfix = name_postfix
        # Invalidate the cached name; writing the state updates the registry.
        self.__dict__.pop("name", None)
        self.async_write_ha_state()

    @callback
    def _on_featuremap_update(self, event: EventType, data: int | None) -> None:
        """Handle FeatureMap attribute updates."""
        if data is None:
            return
        # handle edge case where a Feature is removed from a cluster
        if self._feature_removed(data):
            # this entity is no longer supported by the device
            self._async_remove_unsupported()
            return
        # all other cases, just update the entity
        self._on_matter_event(event, data)

    @callback
    def _feature_removed(self, feature_map: int | None) -> bool:
        """Return if the FeatureMap no longer has all the features this entity needs."""
        featuremap_contains = self._entity_info.discovery_schema.featuremap_contains
        return (
            feature_map is not None
            and featuremap_contains is not None
            and (feature_map & featuremap_contains) != featuremap_contains
        )

    @callback
    def _required_attribute_removed(self) -> bool:
        """Return if the node data no longer has a required attribute."""
        # Entities of an endpoint that left the node data are left to the endpoint removal
        if not self._endpoint.has_attribute(
            None, clusters.Descriptor.Attributes.DeviceTypeList
        ):
            return False
        return not all(
            self._endpoint.has_attribute(None, attribute)
            for attribute in self._entity_info.discovery_schema.required_attributes
        )

    @callback
    def _unsupported(self) -> bool:
        """Return if the device no longer supports this entity."""
        return self._required_attribute_removed() or self._feature_removed(
            self._endpoint.get_attribute_value(
                self._entity_info.primary_attribute.cluster_id,
                FEATUREMAP_ATTRIBUTE_ID,
            )
        )

    @callback
    def _async_remove_unsupported(self) -> None:
        """Remove this entity because the device no longer supports it."""
        if self._removal_scheduled:
            return
        self._removal_scheduled = True
        # Removing unsubscribes the entity, which must wait until the client has
        # finished calling the subscribers of the current event
        self.hass.loop.call_soon(self._async_remove_from_registry)

    @callback
    def _async_remove_from_registry(self) -> None:
        """Remove this entity from the entity registry if it is still unsupported."""
        self._removal_scheduled = False
        # a later event of the same batch may have restored the support
        if not self._unsupported():
            return
        entry = cast(MatterConfigEntry, self.platform.config_entry)
        # let discovery add the entity again if the device supports it later
        entry.runtime_data.adapter.discovered_entities.get(
            (self._endpoint.node.node_id, self._endpoint.endpoint_id), set()
        ).discard(get_discovery_key(self._endpoint, self._entity_info))
        er.async_get(self.hass).async_remove(self.entity_id)

    @callback
    def _update_from_device(self) -> None:
        """Update data from Matter device."""

    @callback
    def get_matter_attribute_value(
        self, attribute: type[ClusterAttributeDescriptor], null_as_none: bool = True
    ) -> Any:
        """Get current value for given attribute."""
        value = self._endpoint.get_attribute_value(None, attribute)
        if null_as_none and value == NullValue:
            return None
        return value

    @callback
    def get_matter_attribute_path(
        self, attribute: type[ClusterAttributeDescriptor]
    ) -> str:
        """Return AttributePath by providing the endpoint and Attribute class."""
        return create_attribute_path(
            self._endpoint.endpoint_id, attribute.cluster_id, attribute.attribute_id
        )

    @catch_matter_error
    async def send_device_command(
        self,
        command: ClusterCommand,
        *,
        endpoint: MatterEndpoint | None = None,
        **kwargs: Any,
    ) -> Any:
        """Send device command on the given endpoint (defaults to the primary endpoint).

        `endpoint` is only needed for entities composed of multiple endpoints,
        e.g. a Closure entity commanding one of its ClosurePanel children.
        """
        target_endpoint = endpoint or self._endpoint
        return await self.matter_client.send_device_command(
            node_id=target_endpoint.node.node_id,
            endpoint_id=target_endpoint.endpoint_id,
            command=command,
            **kwargs,
        )

    @catch_matter_error
    async def write_attribute(
        self,
        value: Any,
        matter_attribute: type[ClusterAttributeDescriptor] | None = None,
    ) -> Any:
        """Write an attribute(value) on the primary endpoint.

        If matter_attribute is not provided, the primary attribute is used.
        """
        if matter_attribute is None:
            matter_attribute = self._entity_info.primary_attribute
        return await self.matter_client.write_attribute(
            node_id=self._endpoint.node.node_id,
            attribute_path=create_attribute_path_from_attribute(
                self._endpoint.endpoint_id,
                matter_attribute,
            ),
            value=value,
        )
