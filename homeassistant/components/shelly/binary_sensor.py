"""Binary sensor for Shelly."""

from dataclasses import dataclass
from typing import Final, cast, override

from aioshelly.const import MODEL_FLOOD_G4, RPC_GENERATIONS

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.entity_registry import RegistryEntry
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    CONF_SLEEP_PERIOD,
    MODEL_FRANKEVER_WATER_VALVE,
    MODEL_LINKEDGO_ST1820_THERMOSTAT,
    ROLE_GENERIC,
)
from .coordinator import ShellyConfigEntry, ShellyRpcCoordinator
from .entity import (
    BlockEntityDescription,
    RestEntityDescription,
    RpcEntityDescription,
    ShellyBlockAttributeEntity,
    ShellyRestAttributeEntity,
    ShellyRpcAttributeEntity,
    ShellySleepingBlockAttributeEntity,
    ShellySleepingRpcAttributeEntity,
    async_setup_entry_block,
    async_setup_entry_rest,
    async_setup_entry_rpc,
    get_entity_blu_trv_device_info,
)
from .utils import (
    async_remove_orphaned_entities,
    get_device_entry_gen,
    get_rpc_custom_name,
    get_rpc_key,
    is_block_momentary_input,
    is_rpc_momentary_input,
    is_view_for_platform,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class BlockBinarySensorDescription(
    BlockEntityDescription, BinarySensorEntityDescription
):
    """Class to describe a BLOCK binary sensor."""


@dataclass(frozen=True, kw_only=True)
class RpcBinarySensorDescription(RpcEntityDescription, BinarySensorEntityDescription):
    """Class to describe a RPC binary sensor."""


@dataclass(frozen=True, kw_only=True)
class RestBinarySensorDescription(RestEntityDescription, BinarySensorEntityDescription):
    """Class to describe a REST binary sensor."""


class RpcBinarySensor(ShellyRpcAttributeEntity, BinarySensorEntity):
    """Represent a RPC binary sensor entity."""

    entity_description: RpcBinarySensorDescription

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcBinarySensorDescription,
    ) -> None:
        """Initialize sensor."""
        super().__init__(coordinator, key, attribute, description)

        if not description.role:
            if description.key != "input":
                self.configure_translation_attributes()
            elif custom_name := get_rpc_custom_name(coordinator.device, key):
                self._attr_name = custom_name
            else:
                _, _, component_id = get_rpc_key(key)
                self._attr_translation_placeholders = {"input_number": component_id}
                self._attr_translation_key = "input_with_number"

    @property
    @override
    def is_on(self) -> bool:
        """Return true if RPC sensor state is on."""
        return bool(self.attribute_value)


class RpcPresenceBinarySensor(RpcBinarySensor):
    """Represent a RPC binary sensor entity for presence component."""

    @property
    @override
    def available(self) -> bool:
        """Available."""
        available = super().available

        return available and self.coordinator.device.config[self.key]["enable"]


class RpcCameraZoneBinarySensor(RpcBinarySensor):
    """Represent a RPC binary sensor entity for camerazone component."""

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcBinarySensorDescription,
    ) -> None:
        """Initialize sensor."""
        super().__init__(coordinator, key, attribute, description)

        if not get_rpc_custom_name(coordinator.device, key):
            _, _, component_id = get_rpc_key(key)
            self._attr_translation_placeholders = {"zone_number": component_id}
            self._attr_translation_key = "zone_motion_with_number"


class RpcBluTrvBinarySensor(RpcBinarySensor):
    """Represent a RPC BluTrv binary sensor."""

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcBinarySensorDescription,
    ) -> None:
        """Initialize."""

        super().__init__(coordinator, key, attribute, description)
        self._attr_device_info = get_entity_blu_trv_device_info(coordinator, key)


BLOCK_SENSORS: dict[tuple[str, str], BlockBinarySensorDescription] = {
    ("device", "overtemp"): BlockBinarySensorDescription(
        key="device|overtemp",
        translation_key="overheating",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ("device", "overpower"): BlockBinarySensorDescription(
        key="device|overpower",
        translation_key="overpowering",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ("light", "overpower"): BlockBinarySensorDescription(
        key="light|overpower",
        translation_key="overpowering",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ("relay", "overpower"): BlockBinarySensorDescription(
        key="relay|overpower",
        translation_key="overpowering",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ("sensor", "dwIsOpened"): BlockBinarySensorDescription(
        key="sensor|dwIsOpened",
        translation_key="door",
        device_class=BinarySensorDeviceClass.OPENING,
        available=lambda block: cast(int, block.dwIsOpened) != -1,
    ),
    ("sensor", "flood"): BlockBinarySensorDescription(
        key="sensor|flood",
        translation_key="flood",
        device_class=BinarySensorDeviceClass.MOISTURE,
    ),
    ("sensor", "gas"): BlockBinarySensorDescription(
        key="sensor|gas",
        device_class=BinarySensorDeviceClass.GAS,
        value=lambda value: value in ["mild", "heavy"],
    ),
    ("sensor", "smoke"): BlockBinarySensorDescription(
        key="sensor|smoke", device_class=BinarySensorDeviceClass.SMOKE
    ),
    ("sensor", "vibration"): BlockBinarySensorDescription(
        key="sensor|vibration",
        device_class=BinarySensorDeviceClass.VIBRATION,
    ),
    ("input", "input"): BlockBinarySensorDescription(
        key="input|input",
        translation_key="input",
        device_class=BinarySensorDeviceClass.POWER,
        removal_condition=is_block_momentary_input,
    ),
    ("relay", "input"): BlockBinarySensorDescription(
        key="relay|input",
        translation_key="input",
        device_class=BinarySensorDeviceClass.POWER,
        removal_condition=is_block_momentary_input,
    ),
    ("device", "input"): BlockBinarySensorDescription(
        key="device|input",
        translation_key="input",
        device_class=BinarySensorDeviceClass.POWER,
        removal_condition=is_block_momentary_input,
    ),
    ("sensor", "extInput"): BlockBinarySensorDescription(
        key="sensor|extInput",
        translation_key="external_input",
        device_class=BinarySensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
    ),
    ("sensor", "motion"): BlockBinarySensorDescription(
        key="sensor|motion", device_class=BinarySensorDeviceClass.MOTION
    ),
}

REST_SENSORS: Final = (
    RestBinarySensorDescription(
        key="cloud",
        translation_key="cloud",
        value=lambda status, _: status["cloud"]["connected"],
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

RPC_SENSORS: Final = (
    RpcBinarySensorDescription(
        key="input",
        components=("input",),
        sub_key="state",
        translation_key="input",
        device_class=BinarySensorDeviceClass.POWER,
        removal_condition=is_rpc_momentary_input,
    ),
    RpcBinarySensorDescription(
        key="cloud",
        components=("cloud",),
        sub_key="connected",
        translation_key="cloud",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    RpcBinarySensorDescription(
        key="external_power",
        components=("devicepower",),
        sub_key="external",
        translation_key="external_power",
        value=lambda status, _: status["present"],
        device_class=BinarySensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    RpcBinarySensorDescription(
        key="cb_output",
        components=("cb",),
        sub_key="output",
        translation_key="output",
        device_class=BinarySensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    RpcBinarySensorDescription(
        key="cb_safety",
        components=("cb",),
        sub_key="safety",
        translation_key="safety_switch",
        device_class=BinarySensorDeviceClass.LOCK,
        value=lambda status, _: not status,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    RpcBinarySensorDescription(
        key="overtemp",
        components=("switch", "cover"),
        sub_key="errors",
        translation_key="overheating",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value=lambda status, _: False if status is None else "overtemp" in status,
        entity_category=EntityCategory.DIAGNOSTIC,
        supported=lambda status: status.get("apower") is not None,
    ),
    RpcBinarySensorDescription(
        key="overpower",
        components=("switch", "cover"),
        sub_key="errors",
        translation_key="overpowering",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value=lambda status, _: False if status is None else "overpower" in status,
        entity_category=EntityCategory.DIAGNOSTIC,
        supported=lambda status: status.get("apower") is not None,
    ),
    RpcBinarySensorDescription(
        key="overvoltage",
        components=("switch", "cover"),
        sub_key="errors",
        translation_key="overvoltage",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value=lambda status, _: False if status is None else "overvoltage" in status,
        entity_category=EntityCategory.DIAGNOSTIC,
        supported=lambda status: status.get("apower") is not None,
    ),
    RpcBinarySensorDescription(
        key="overcurrent",
        components=("switch", "cover"),
        sub_key="errors",
        translation_key="overcurrent",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value=lambda status, _: False if status is None else "overcurrent" in status,
        entity_category=EntityCategory.DIAGNOSTIC,
        supported=lambda status: status.get("apower") is not None,
    ),
    RpcBinarySensorDescription(
        key="smoke",
        components=("smoke",),
        sub_key="alarm",
        device_class=BinarySensorDeviceClass.SMOKE,
    ),
    RpcBinarySensorDescription(
        key="restart",
        components=("sys",),
        sub_key="restart_required",
        translation_key="restart_required",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    RpcBinarySensorDescription(
        key="boolean_generic",
        components=("boolean",),
        sub_key="value",
        removal_condition=lambda config, _, key: (
            not is_view_for_platform(config, key, BINARY_SENSOR_DOMAIN)
        ),
        role=ROLE_GENERIC,
    ),
    RpcBinarySensorDescription(
        key="boolean_has_power",
        components=("boolean",),
        sub_key="value",
        device_class=BinarySensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        role="has_power",
        models={MODEL_FRANKEVER_WATER_VALVE},
    ),
    RpcBinarySensorDescription(
        key="boolean_c1c2_relay_status",
        components=("boolean",),
        sub_key="value",
        translation_key="relay_status",
        device_class=BinarySensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        role="c1c2_relay_status",
        models={MODEL_LINKEDGO_ST1820_THERMOSTAT},
    ),
    RpcBinarySensorDescription(
        key="calibration",
        components=("blutrv",),
        sub_key="errors",
        translation_key="calibration",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value=lambda status, _: False if status is None else "not_calibrated" in status,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_class=RpcBluTrvBinarySensor,
    ),
    RpcBinarySensorDescription(
        key="flood",
        components=("flood",),
        sub_key="alarm",
        translation_key="flood",
        device_class=BinarySensorDeviceClass.MOISTURE,
    ),
    RpcBinarySensorDescription(
        key="mute",
        components=("flood",),
        sub_key="mute",
        translation_key="mute",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    RpcBinarySensorDescription(
        key="flood_cable_unplugged",
        components=("flood",),
        sub_key="errors",
        value=lambda status, _: (
            False if status is None else "cable_unplugged" in status
        ),
        translation_key="cable_unplugged",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        supported=lambda status: status.get("alarm") is not None,
        models={MODEL_FLOOD_G4},
    ),
    RpcBinarySensorDescription(
        key="presence_num_objects",
        components=("presence",),
        sub_key="num_objects",
        value=lambda status, _: bool(status),
        device_class=BinarySensorDeviceClass.OCCUPANCY,
        entity_class=RpcPresenceBinarySensor,
    ),
    RpcBinarySensorDescription(
        key="presencezone_state",
        components=("presencezone",),
        sub_key="value",
        device_class=BinarySensorDeviceClass.OCCUPANCY,
        entity_class=RpcPresenceBinarySensor,
    ),
    RpcBinarySensorDescription(
        key="occupancy",
        components=("occupancy",),
        sub_key="value",
        device_class=BinarySensorDeviceClass.OCCUPANCY,
    ),
    RpcBinarySensorDescription(
        key="cury_tilt",
        components=("cury",),
        sub_key="errors",
        translation_key="tilt",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda status, _: (
            False if status is None else "orientation_tilt" in status
        ),
        supported=lambda status: status.get("slots") is not None,
    ),
    RpcBinarySensorDescription(
        key="cury_rotation",
        components=("cury",),
        sub_key="errors",
        translation_key="rotation",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda status, _: (
            False if status is None else "orientation_plug_rotated" in status
        ),
        supported=lambda status: status.get("slots") is not None,
    ),
    RpcBinarySensorDescription(
        key="camera_motion",
        components=("camera",),
        sub_key="motion",
        device_class=BinarySensorDeviceClass.MOTION,
    ),
    RpcBinarySensorDescription(
        key="camerazone_motion",
        components=("camerazone",),
        sub_key="motion",
        device_class=BinarySensorDeviceClass.MOTION,
        entity_class=RpcCameraZoneBinarySensor,
    ),
    RpcBinarySensorDescription(
        key="motion",
        components=("motion",),
        sub_key="motion",
        device_class=BinarySensorDeviceClass.MOTION,
        removal_condition=lambda config, _, key: not config[key].get("enable", True),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensor entities."""
    if get_device_entry_gen(config_entry) in RPC_GENERATIONS:
        return _async_setup_rpc_entry(hass, config_entry, async_add_entities)

    return _async_setup_block_entry(hass, config_entry, async_add_entities)


@callback
def _async_setup_block_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up entities for BLOCK device."""
    if config_entry.data[CONF_SLEEP_PERIOD]:
        async_setup_entry_block(
            hass,
            config_entry,
            async_add_entities,
            BLOCK_SENSORS,
            BlockSleepingBinarySensor,
        )
    else:
        async_setup_entry_block(
            hass,
            config_entry,
            async_add_entities,
            BLOCK_SENSORS,
            BlockBinarySensor,
        )
        async_setup_entry_rest(
            hass,
            config_entry,
            async_add_entities,
            REST_SENSORS,
            RestBinarySensor,
        )


@callback
def _async_setup_rpc_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up entities for RPC device."""
    if config_entry.data[CONF_SLEEP_PERIOD]:
        async_setup_entry_rpc(
            hass,
            config_entry,
            async_add_entities,
            RPC_SENSORS,
            RpcSleepingBinarySensor,
        )
    else:
        coordinator = config_entry.runtime_data.rpc
        assert coordinator

        async_setup_entry_rpc(
            hass, config_entry, async_add_entities, RPC_SENSORS, RpcBinarySensor
        )

        async_remove_orphaned_entities(
            hass,
            config_entry.entry_id,
            coordinator.mac,
            BINARY_SENSOR_DOMAIN,
            coordinator.device.status,
        )


class BlockBinarySensor(ShellyBlockAttributeEntity, BinarySensorEntity):
    """Represent a block binary sensor entity."""

    entity_description: BlockBinarySensorDescription

    @property
    @override
    def is_on(self) -> bool:
        """Return true if sensor state is on."""
        return bool(self.attribute_value)


class RestBinarySensor(ShellyRestAttributeEntity, BinarySensorEntity):
    """Represent a REST binary sensor entity."""

    entity_description: RestBinarySensorDescription

    @property
    @override
    def is_on(self) -> bool:
        """Return true if REST sensor state is on."""
        return bool(self.attribute_value)


class BlockSleepingBinarySensor(
    ShellySleepingBlockAttributeEntity, BinarySensorEntity, RestoreEntity
):
    """Represent a block sleeping binary sensor."""

    entity_description: BlockBinarySensorDescription

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        self.last_state = await self.async_get_last_state()

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if sensor state is on."""
        if self.block is not None:
            return bool(self.attribute_value)

        if self.last_state is None:
            return None

        return self.last_state.state == STATE_ON


class RpcSleepingBinarySensor(
    ShellySleepingRpcAttributeEntity, BinarySensorEntity, RestoreEntity
):
    """Represent a RPC sleeping binary sensor entity."""

    entity_description: RpcBinarySensorDescription

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcBinarySensorDescription,
        entry: RegistryEntry | None = None,
    ) -> None:
        """Initialize the sleeping sensor."""
        super().__init__(coordinator, key, attribute, description, entry)

        if coordinator.device.initialized:
            self.configure_translation_attributes()

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        self.last_state = await self.async_get_last_state()

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if RPC sensor state is on."""
        if self.coordinator.device.initialized:
            return bool(self.attribute_value)

        if self.last_state is None:
            return None

        return self.last_state.state == STATE_ON
