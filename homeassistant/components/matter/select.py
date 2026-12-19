"""Matter ModeSelect Cluster Support."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast, override

from chip.clusters import Objects as clusters
from chip.clusters.ClusterObjects import ClusterAttributeDescriptor, ClusterCommand
from chip.clusters.Types import Nullable
from matter_server.common import custom_clusters

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import ZIMI_SWITCH_PRODUCT_IDS, ZIMI_VENDOR_ID
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry
from .models import MatterDiscoverySchema

DOOR_LOCK_OPERATING_MODE_MAP = {
    clusters.DoorLock.Enums.OperatingModeEnum.kNormal: "normal",
    clusters.DoorLock.Enums.OperatingModeEnum.kVacation: "vacation",
    clusters.DoorLock.Enums.OperatingModeEnum.kPrivacy: "privacy",
    clusters.DoorLock.Enums.OperatingModeEnum.kNoRemoteLockUnlock: (
        "no_remote_lock_unlock"
    ),
    clusters.DoorLock.Enums.OperatingModeEnum.kPassage: "passage",
}
DOOR_LOCK_OPERATING_MODE_MAP_REVERSE = {
    v: k for k, v in DOOR_LOCK_OPERATING_MODE_MAP.items()
}

NUMBER_OF_RINSES_STATE_MAP = {
    clusters.LaundryWasherControls.Enums.NumberOfRinsesEnum.kNone: "off",
    clusters.LaundryWasherControls.Enums.NumberOfRinsesEnum.kNormal: "normal",
    clusters.LaundryWasherControls.Enums.NumberOfRinsesEnum.kExtra: "extra",
    clusters.LaundryWasherControls.Enums.NumberOfRinsesEnum.kMax: "max",
    clusters.LaundryWasherControls.Enums.NumberOfRinsesEnum.kUnknownEnumValue: None,
}
NUMBER_OF_RINSES_STATE_MAP_REVERSE = {
    v: k for k, v in NUMBER_OF_RINSES_STATE_MAP.items()
}

PUMP_OPERATION_MODE_MAP = {
    clusters.PumpConfigurationAndControl.Enums.OperationModeEnum.kNormal: "normal",
    clusters.PumpConfigurationAndControl.Enums.OperationModeEnum.kMinimum: "minimum",
    clusters.PumpConfigurationAndControl.Enums.OperationModeEnum.kMaximum: "maximum",
    clusters.PumpConfigurationAndControl.Enums.OperationModeEnum.kLocal: "local",
}
PUMP_OPERATION_MODE_MAP_REVERSE = {v: k for k, v in PUMP_OPERATION_MODE_MAP.items()}

CAMERA_FEATURE_NIGHT_VISION = (
    clusters.CameraAvStreamManagement.Bitmaps.Feature.kNightVision
)

NIGHT_VISION_MAP = {
    clusters.CameraAvStreamManagement.Enums.TriStateAutoEnum.kOff: "off",
    clusters.CameraAvStreamManagement.Enums.TriStateAutoEnum.kOn: "on",
    clusters.CameraAvStreamManagement.Enums.TriStateAutoEnum.kAuto: "auto",
}
NIGHT_VISION_MAP_REVERSE = {v: k for k, v in NIGHT_VISION_MAP.items()}

AQARA_INSTALL_MODE_MAP = {
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.InstallModeEnum.kSideMount: "wall",
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.InstallModeEnum.kTopMount: "ceiling",
}
AQARA_INSTALL_MODE_MAP_REVERSE = {v: k for k, v in AQARA_INSTALL_MODE_MAP.items()}

AQARA_SIDE_INSTALL_MAP = {
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.SideInstallEnum.kWall: "wall",
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.SideInstallEnum.kLeftCorner: "left_corner",
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.SideInstallEnum.kRightCorner: "right_corner",
}
AQARA_SIDE_INSTALL_MAP_REVERSE = {v: k for k, v in AQARA_SIDE_INSTALL_MAP.items()}

AQARA_COORDINATE_REVERSE_MAP = {
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.CoordinateReverseEnum.kDisabled: "disabled",
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.CoordinateReverseEnum.kEnabled: "enabled",
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.CoordinateReverseEnum.kAuto: "auto",
}
AQARA_COORDINATE_REVERSE_MAP_REVERSE = {
    v: k for k, v in AQARA_COORDINATE_REVERSE_MAP.items()
}

AQARA_DETECTION_DIRECTION_MAP = {
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.DetectionDirectionEnum.kOmniDirectional: "omnidirectional",
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.DetectionDirectionEnum.kLeftRight: "left_right",
}
AQARA_DETECTION_DIRECTION_MAP_REVERSE = {
    v: k for k, v in AQARA_DETECTION_DIRECTION_MAP.items()
}

AQARA_PROXIMITY_DISTANCE_LEVEL_MAP = {
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.ProximityDistanceLevelEnum.kFar: "far",
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.ProximityDistanceLevelEnum.kMedium: "medium",
    custom_clusters.AqaraAmbientSensingConfigurationCluster.Enums.ProximityDistanceLevelEnum.kNear: "near",
}
AQARA_PROXIMITY_DISTANCE_LEVEL_MAP_REVERSE = {
    v: k for k, v in AQARA_PROXIMITY_DISTANCE_LEVEL_MAP.items()
}

# Zimi button LED colors: index into the device's palette (0 is no color, off only)
ZIMI_COLORS = {
    1: "red",
    2: "neon_pink",
    3: "fuchsia",
    4: "magenta",
    5: "neon_purple",
    6: "purple",
    7: "indigo",
    8: "neon_blue",
    9: "blue",
    10: "azure",
    11: "sky_blue",
    12: "arctic_blue",
    13: "cyan",
    14: "turquoise",
    15: "aquamarine",
    16: "mint",
    17: "green",
    18: "neon_green",
    19: "lime",
    20: "neon_yellow",
    21: "yellow",
    22: "gold",
    23: "amber",
    24: "orange",
    25: "scarlet",
    26: "2300_k",
    27: "2700_k",
    28: "3000_k",
    29: "3500_k",
    30: "4000_k",
    31: "5000_k",
    32: "6000_k",
    33: "7000_k",
}
ZIMI_OFF_COLORS = {0: "no_color", **ZIMI_COLORS}
ZIMI_COLORS_REVERSE = {v: k for k, v in ZIMI_COLORS.items()}
ZIMI_OFF_COLORS_REVERSE = {v: k for k, v in ZIMI_OFF_COLORS.items()}
ZIMI_LED_MODE_MAP = {
    custom_clusters.ZimiSenoaCluster.Enums.LEDModeEnum.kFixed: "fixed",
    custom_clusters.ZimiSenoaCluster.Enums.LEDModeEnum.kAmbient: "auto_adjust",
}
ZIMI_LED_MODE_MAP_REVERSE = {v: k for k, v in ZIMI_LED_MODE_MAP.items()}
# Zimi white tone: how much white is blended into a button's LED color, 0-100 %. A
# button's own tone is a select in steps, as it also offers the device default (null).
ZIMI_WHITE_TONE_STEPS = {tone: str(tone) for tone in range(0, 101, 10)}
# A button's own setting; null ("device_default") means the device-wide one applies
ZIMI_BUTTON_COLORS = ZIMI_COLORS | {None: "device_default"}
ZIMI_BUTTON_COLORS_REVERSE = {v: k for k, v in ZIMI_BUTTON_COLORS.items()}
ZIMI_BUTTON_OFF_COLORS = ZIMI_OFF_COLORS | {None: "device_default"}
ZIMI_BUTTON_OFF_COLORS_REVERSE = {v: k for k, v in ZIMI_BUTTON_OFF_COLORS.items()}
ZIMI_BUTTON_WHITE_TONES = ZIMI_WHITE_TONE_STEPS | {None: "device_default"}
ZIMI_BUTTON_WHITE_TONES_REVERSE = {v: k for k, v in ZIMI_BUTTON_WHITE_TONES.items()}


def _zimi_button_white_tone(value: int | None) -> str | None:
    """Map a button's own white tone to its nearest step; null is the device default."""
    if value is None:
        return "device_default"
    return ZIMI_WHITE_TONE_STEPS.get(int(value / 10 + 0.5) * 10)


type SelectCluster = (
    clusters.ModeSelect
    | clusters.OvenMode
    | clusters.LaundryWasherMode
    | clusters.RefrigeratorAndTemperatureControlledCabinetMode
    | clusters.RvcRunMode
    | clusters.RvcCleanMode
    | clusters.DishwasherMode
    | clusters.EnergyEvseMode
    | clusters.DeviceEnergyManagementMode
    | clusters.WaterHeaterMode
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matter ModeSelect from Config Entry."""
    matter = config_entry.runtime_data.adapter
    matter.register_platform_handler(Platform.SELECT, async_add_entities)


@dataclass(frozen=True, kw_only=True)
class MatterSelectEntityDescription(SelectEntityDescription, MatterEntityDescription):
    """Describe Matter select entities."""


@dataclass(frozen=True, kw_only=True)
class MatterMapSelectEntityDescription(MatterSelectEntityDescription):
    """Describe Matter select entities for MatterMapSelectEntityDescription."""

    device_to_ha: Callable[[int], str | None]
    ha_to_device: Callable[[str], int | None]

    # list attribute: the attribute descriptor to get the list
    # of values (= list of integers)
    list_attribute: type[ClusterAttributeDescriptor]


@dataclass(frozen=True, kw_only=True)
class MatterListSelectEntityDescription(MatterSelectEntityDescription):
    """Describe Matter select entities for MatterListSelectEntity."""

    # list attribute: the attribute descriptor to get the list
    # of values (= list of strings)
    list_attribute: type[ClusterAttributeDescriptor]
    # command: a custom callback to create the command to send
    # to the device
    # the callback's argument will be the index of the selected
    # list value
    # if omitted the command will just be a write_attribute
    # command to the primary attribute
    command: Callable[[int], ClusterCommand] | None = None


class MatterAttributeSelectEntity(MatterEntity, SelectEntity):
    """Representation of a select entity from Matter Attribute read/write."""

    entity_description: MatterSelectEntityDescription

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected mode."""
        value_convert = self.entity_description.ha_to_device
        if TYPE_CHECKING:
            assert value_convert is not None
        await self.write_attribute(
            value=value_convert(option),
        )

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        value: Nullable | int | None
        value = self.get_matter_attribute_value(self._entity_info.primary_attribute)
        value_convert = self.entity_description.device_to_ha
        if TYPE_CHECKING:
            assert value_convert is not None
        self._attr_current_option = value_convert(value)


class MatterMapSelectEntity(MatterAttributeSelectEntity):
    """Matter select entity where options are from a State map."""

    entity_description: MatterMapSelectEntityDescription

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        # the options can dynamically change based on the state of the device
        available_values = cast(
            list[int] | None,
            self.get_matter_attribute_value(self.entity_description.list_attribute),
        )
        # map available (int) values to string representation
        self._attr_options = [
            mapped_value
            for value in available_values or []
            if (mapped_value := self.entity_description.device_to_ha(value))
        ]
        # use base implementation from
        # MatterAttributeSelectEntity to set the current option
        super()._update_from_device()


class MatterModeSelectEntity(MatterAttributeSelectEntity):
    """Representation of a select entity from Matter (Mode) Cluster attribute(s)."""

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected mode."""
        cluster: SelectCluster = self._endpoint.get_cluster(
            self._entity_info.primary_attribute.cluster_id
        )
        # select the mode ID from the label string
        for mode in cluster.supportedModes:
            if mode.label != option:
                continue
            await self.send_device_command(
                cluster.Commands.ChangeToMode(newMode=mode.mode),
            )
            break

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        # NOTE: cluster can be ModeSelect or a variant of that,
        # such as DishwasherMode. They all have the same characteristics.
        cluster: SelectCluster = self._endpoint.get_cluster(
            self._entity_info.primary_attribute.cluster_id
        )
        modes = {mode.mode: mode.label for mode in cluster.supportedModes}
        self._attr_options = list(modes.values())
        self._attr_current_option = modes.get(cluster.currentMode)
        # handle optional Description attribute as descriptive name for the mode
        if desc := getattr(cluster, "description", None):
            self._attr_name = desc


class MatterChimeSelectEntity(MatterAttributeSelectEntity):
    """Representation of a select entity for the Chime cluster's SelectedChime attribute."""

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected chime sound."""
        cluster: clusters.Chime = self._endpoint.get_cluster(clusters.Chime)
        for sound in cluster.installedChimeSounds:
            if sound.name != option:
                continue
            await self.write_attribute(value=sound.chimeID)
            break

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        cluster: clusters.Chime = self._endpoint.get_cluster(clusters.Chime)
        chime_sounds = {
            sound.chimeID: sound.name for sound in cluster.installedChimeSounds
        }
        self._attr_options = list(chime_sounds.values())
        self._attr_current_option = chime_sounds.get(cluster.selectedChime)


class MatterDoorLockOperatingModeSelectEntity(MatterAttributeSelectEntity):
    """Representation of a Door Lock Operating Mode select entity.

    This entity dynamically filters available operating modes based on the device's
    `SupportedOperatingModes` bitmap attribute. In this bitmap, bit=0 indicates a
    supported mode and bit=1 indicates unsupported (inverted from typical conventions).
    If the bitmap is unavailable, only mandatory modes are included. The mapping from
    bitmap bits to operating mode values is defined by the Matter specification.
    """

    entity_description: MatterMapSelectEntityDescription

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        # Get the bitmap of supported operating modes
        supported_modes_bitmap = self.get_matter_attribute_value(
            self.entity_description.list_attribute
        )

        # Convert bitmap to list of supported mode values
        # NOTE: The Matter spec inverts the usual meaning: bit=0 means supported,
        # bit=1 means not supported, undefined bits must be 1. Mandatory modes are
        # bits 0 (Normal) and 3 (NoRemoteLockUnlock).
        num_mode_bits = supported_modes_bitmap.bit_length()
        supported_mode_values = [
            bit_position
            for bit_position in range(num_mode_bits)
            if not supported_modes_bitmap & (1 << bit_position)
        ]

        # Map supported mode values to their string representations
        self._attr_options = [
            mapped_value
            for mode_value in supported_mode_values
            if (mapped_value := self.entity_description.device_to_ha(mode_value))
        ]

        # Use base implementation to set the current option
        super()._update_from_device()


class MatterListSelectEntity(MatterEntity, SelectEntity):
    """Select entity from Matter list and selected item attributes."""

    entity_description: MatterListSelectEntityDescription

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        option_id = self._attr_options.index(option)

        if TYPE_CHECKING:
            assert option_id is not None

        if self.entity_description.command:
            # custom command defined to set the new value
            await self.send_device_command(
                self.entity_description.command(option_id),
            )
            return
        # regular write attribute to set the new value
        await self.write_attribute(
            value=option_id,
        )

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        list_values_raw = self.get_matter_attribute_value(
            self.entity_description.list_attribute
        )
        # Accept both list[str] and list[int], convert to str
        list_values = [str(v) for v in list_values_raw or []]
        self._attr_options = list_values
        current_option_idx: int | None = self.get_matter_attribute_value(
            self._entity_info.primary_attribute
        )
        if current_option_idx is None:
            self._attr_current_option = None
            return
        try:
            self._attr_current_option = list_values[current_option_idx]
        except IndexError:
            self._attr_current_option = None


# Discovery schema(s) to map Matter Attributes to HA entities
DISCOVERY_SCHEMAS = [
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="MatterModeSelect",
            entity_category=EntityCategory.CONFIG,
            translation_key="mode",
        ),
        entity_class=MatterModeSelectEntity,
        required_attributes=(
            clusters.ModeSelect.Attributes.CurrentMode,
            clusters.ModeSelect.Attributes.SupportedModes,
        ),
        # don't discover this entry if the supported modes list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="MatterOvenMode",
            translation_key="mode",
        ),
        entity_class=MatterModeSelectEntity,
        required_attributes=(
            clusters.OvenMode.Attributes.CurrentMode,
            clusters.OvenMode.Attributes.SupportedModes,
        ),
        # don't discover this entry if the supported modes list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="MatterLaundryWasherMode",
            translation_key="mode",
        ),
        entity_class=MatterModeSelectEntity,
        required_attributes=(
            clusters.LaundryWasherMode.Attributes.CurrentMode,
            clusters.LaundryWasherMode.Attributes.SupportedModes,
        ),
        # don't discover this entry if the supported modes list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="MatterRefrigeratorAndTemperatureControlledCabinetMode",
            translation_key="mode",
        ),
        entity_class=MatterModeSelectEntity,
        required_attributes=(
            clusters.RefrigeratorAndTemperatureControlledCabinetMode.Attributes.CurrentMode,
            clusters.RefrigeratorAndTemperatureControlledCabinetMode.Attributes.SupportedModes,
        ),
        # don't discover this entry if the supported modes list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="MatterRvcCleanMode",
            translation_key="clean_mode",
        ),
        entity_class=MatterModeSelectEntity,
        required_attributes=(
            clusters.RvcCleanMode.Attributes.CurrentMode,
            clusters.RvcCleanMode.Attributes.SupportedModes,
        ),
        # don't discover this entry if the supported modes list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="MatterDishwasherMode",
            translation_key="mode",
        ),
        entity_class=MatterModeSelectEntity,
        required_attributes=(
            clusters.DishwasherMode.Attributes.CurrentMode,
            clusters.DishwasherMode.Attributes.SupportedModes,
        ),
        # don't discover this entry if the supported modes list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="MatterEnergyEvseMode",
            translation_key="mode",
        ),
        entity_class=MatterModeSelectEntity,
        required_attributes=(
            clusters.EnergyEvseMode.Attributes.CurrentMode,
            clusters.EnergyEvseMode.Attributes.SupportedModes,
        ),
        # don't discover this entry if the supported modes list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="MatterDeviceEnergyManagementMode",
            translation_key="device_energy_management_mode",
        ),
        entity_class=MatterModeSelectEntity,
        required_attributes=(
            clusters.DeviceEnergyManagementMode.Attributes.CurrentMode,
            clusters.DeviceEnergyManagementMode.Attributes.SupportedModes,
        ),
        # don't discover this entry if the supported modes list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="MatterStartUpOnOff",
            entity_category=EntityCategory.CONFIG,
            translation_key="startup_on_off",
            options=["on", "off", "toggle", "previous"],
            device_to_ha={
                0: "off",
                1: "on",
                2: "toggle",
                None: "previous",
            }.get,
            ha_to_device={
                "off": 0,
                "on": 1,
                "toggle": 2,
                "previous": None,
            }.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(clusters.OnOff.Attributes.StartUpOnOff,),
        # allow None value for previous state
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="SmokeCOSmokeSensitivityLevel",
            entity_category=EntityCategory.CONFIG,
            translation_key="sensitivity_level",
            options=["high", "standard", "low"],
            device_to_ha={
                0: "high",
                1: "standard",
                2: "low",
            }.get,
            ha_to_device={
                "high": 0,
                "standard": 1,
                "low": 2,
            }.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.SmokeSensitivityLevel,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="TrvTemperatureDisplayMode",
            entity_category=EntityCategory.CONFIG,
            translation_key="temperature_display_mode",
            options=["Celsius", "Fahrenheit"],
            device_to_ha={
                0: "Celsius",
                1: "Fahrenheit",
            }.get,
            ha_to_device={
                "Celsius": 0,
                "Fahrenheit": 1,
            }.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(
            clusters.ThermostatUserInterfaceConfiguration.Attributes.TemperatureDisplayMode,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterListSelectEntityDescription(
            key="TemperatureControlSelectedTemperatureLevel",
            translation_key="temperature_level",
            command=lambda selected_index: (
                clusters.TemperatureControl.Commands.SetTemperature(
                    targetTemperatureLevel=selected_index
                )
            ),
            list_attribute=clusters.TemperatureControl.Attributes.SupportedTemperatureLevels,
        ),
        entity_class=MatterListSelectEntity,
        required_attributes=(
            clusters.TemperatureControl.Attributes.SelectedTemperatureLevel,
            clusters.TemperatureControl.Attributes.SupportedTemperatureLevels,
        ),
        # don't discover this entry if the supported levels list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterListSelectEntityDescription(
            key="LaundryWasherControlsSpinSpeed",
            translation_key="laundry_washer_spin_speed",
            list_attribute=clusters.LaundryWasherControls.Attributes.SpinSpeeds,
        ),
        entity_class=MatterListSelectEntity,
        required_attributes=(
            clusters.LaundryWasherControls.Attributes.SpinSpeedCurrent,
            clusters.LaundryWasherControls.Attributes.SpinSpeeds,
        ),
        # don't discover this entry if the spinspeeds list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterMapSelectEntityDescription(
            key="MatterLaundryWasherNumberOfRinses",
            translation_key="laundry_washer_number_of_rinses",
            list_attribute=clusters.LaundryWasherControls.Attributes.SupportedRinses,
            device_to_ha=NUMBER_OF_RINSES_STATE_MAP.get,
            ha_to_device=NUMBER_OF_RINSES_STATE_MAP_REVERSE.get,
        ),
        entity_class=MatterMapSelectEntity,
        required_attributes=(
            clusters.LaundryWasherControls.Attributes.NumberOfRinses,
            clusters.LaundryWasherControls.Attributes.SupportedRinses,
        ),
        # don't discover this entry if the supported rinses list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterListSelectEntityDescription(
            key="MicrowaveOvenControlSelectedWattIndex",
            translation_key="power_level",
            command=lambda selected_index: (
                clusters.MicrowaveOvenControl.Commands.SetCookingParameters(
                    wattSettingIndex=selected_index
                )
            ),
            list_attribute=clusters.MicrowaveOvenControl.Attributes.SupportedWatts,
        ),
        entity_class=MatterListSelectEntity,
        required_attributes=(
            clusters.MicrowaveOvenControl.Attributes.SelectedWattIndex,
            clusters.MicrowaveOvenControl.Attributes.SupportedWatts,
        ),
        # don't discover this entry if the supported state list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="DoorLockSoundVolume",
            entity_category=EntityCategory.CONFIG,
            translation_key="door_lock_sound_volume",
            options=["silent", "low", "medium", "high"],
            device_to_ha={
                0: "silent",
                1: "low",
                3: "medium",
                2: "high",
            }.get,
            ha_to_device={
                "silent": 0,
                "low": 1,
                "medium": 3,
                "high": 2,
            }.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(clusters.DoorLock.Attributes.SoundVolume,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="PumpConfigurationAndControlOperationMode",
            translation_key="pump_operation_mode",
            options=list(PUMP_OPERATION_MODE_MAP.values()),
            device_to_ha=PUMP_OPERATION_MODE_MAP.get,
            ha_to_device=PUMP_OPERATION_MODE_MAP_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(
            clusters.PumpConfigurationAndControl.Attributes.OperationMode,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="CameraAvStreamManagementNightVision",
            entity_category=EntityCategory.CONFIG,
            translation_key="night_vision",
            options=list(NIGHT_VISION_MAP.values()),
            device_to_ha=NIGHT_VISION_MAP.get,
            ha_to_device=NIGHT_VISION_MAP_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(clusters.CameraAvStreamManagement.Attributes.NightVision,),
        featuremap_contains=CAMERA_FEATURE_NIGHT_VISION,
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="ChimeSelectedChime",
            entity_category=EntityCategory.CONFIG,
            translation_key="selected_chime",
        ),
        entity_class=MatterChimeSelectEntity,
        required_attributes=(
            clusters.Chime.Attributes.SelectedChime,
            clusters.Chime.Attributes.InstalledChimeSounds,
        ),
        # don't discover this entry if the installed chime sounds list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterMapSelectEntityDescription(
            key="DoorLockOperatingMode",
            translation_key="door_lock_operating_mode",
            list_attribute=clusters.DoorLock.Attributes.SupportedOperatingModes,
            device_to_ha=DOOR_LOCK_OPERATING_MODE_MAP.get,
            ha_to_device=DOOR_LOCK_OPERATING_MODE_MAP_REVERSE.get,
            entity_category=EntityCategory.CONFIG,
        ),
        entity_class=MatterDoorLockOperatingModeSelectEntity,
        required_attributes=(
            clusters.DoorLock.Attributes.OperatingMode,
            clusters.DoorLock.Attributes.SupportedOperatingModes,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="WagoSwitchType",
            entity_category=EntityCategory.CONFIG,
            translation_key="switch_type",
            options=["switch", "button"],
            device_to_ha={
                0: "button",
                1: "switch",
            }.get,
            ha_to_device={
                "button": 0,
                "switch": 1,
            }.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(custom_clusters.WagoCluster.Attributes.SwitchType,),
        vendor_id=(5428,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="WagoDirectlyConnected",
            entity_category=EntityCategory.CONFIG,
            translation_key="switch_connection_mode",
            options=["directly_connected", "matter_only"],
            device_to_ha={
                True: "directly_connected",
                False: "matter_only",
            }.get,
            ha_to_device={
                "directly_connected": True,
                "matter_only": False,
            }.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(custom_clusters.WagoCluster.Attributes.DirectlyConnected,),
        vendor_id=(5428,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="WagoManualMode",
            entity_category=EntityCategory.CONFIG,
            translation_key="travel_time_mode",
            options=["automatic", "manual"],
            device_to_ha={
                False: "automatic",
                True: "manual",
            }.get,
            ha_to_device={
                "automatic": False,
                "manual": True,
            }.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(clusters.WindowCovering.Attributes.WagoManualMode,),
        vendor_id=(5428,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="WagoBlindType",
            entity_category=EntityCategory.CONFIG,
            translation_key="blind_type",
            options=["roller_shutter", "venetian_blind"],
            device_to_ha={
                0: "roller_shutter",
                1: "venetian_blind",
            }.get,
            ha_to_device={
                "roller_shutter": 0,
                "venetian_blind": 1,
            }.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(clusters.WindowCovering.Attributes.WagoBlindType,),
        vendor_id=(5428,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="AqaraLedStripMusicSyncEffect",
            translation_key="music_sync_effect",
            entity_category=EntityCategory.CONFIG,
            options=["stretch", "pulse", "dash", "flash"],
            device_to_ha={
                custom_clusters.AqaraLightingCluster.Enums.MusicSyncEffectIDEnum.kStretch: "stretch",
                custom_clusters.AqaraLightingCluster.Enums.MusicSyncEffectIDEnum.kPulse: "pulse",
                custom_clusters.AqaraLightingCluster.Enums.MusicSyncEffectIDEnum.kRunning: "dash",
                custom_clusters.AqaraLightingCluster.Enums.MusicSyncEffectIDEnum.kBlink: "flash",
            }.get,
            ha_to_device={
                "stretch": custom_clusters.AqaraLightingCluster.Enums.MusicSyncEffectIDEnum.kStretch,
                "pulse": custom_clusters.AqaraLightingCluster.Enums.MusicSyncEffectIDEnum.kPulse,
                "dash": custom_clusters.AqaraLightingCluster.Enums.MusicSyncEffectIDEnum.kRunning,
                "flash": custom_clusters.AqaraLightingCluster.Enums.MusicSyncEffectIDEnum.kBlink,
            }.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(
            custom_clusters.AqaraLightingCluster.Attributes.MusicSyncEffect,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterMapSelectEntityDescription(
            key="AqaraAmbientSensingInstallMode",
            translation_key="mounting_location",
            entity_category=EntityCategory.CONFIG,
            device_to_ha=AQARA_INSTALL_MODE_MAP.get,
            ha_to_device=AQARA_INSTALL_MODE_MAP_REVERSE.get,
            list_attribute=(
                custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.SupportedInstallModes
            ),
        ),
        entity_class=MatterMapSelectEntity,
        required_attributes=(
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.InstallModeSelection,
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.SupportedInstallModes,
        ),
        secondary_value_is_not=[],
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterMapSelectEntityDescription(
            key="AqaraAmbientSensingSideInstall",
            translation_key="wall_mounting_position",
            entity_category=EntityCategory.CONFIG,
            device_to_ha=AQARA_SIDE_INSTALL_MAP.get,
            ha_to_device=AQARA_SIDE_INSTALL_MAP_REVERSE.get,
            list_attribute=(
                custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.SupportedSideInstallModes
            ),
        ),
        entity_class=MatterMapSelectEntity,
        required_attributes=(
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.SideInstallSelection,
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.SupportedSideInstallModes,
        ),
        secondary_value_is_not=[],
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="AqaraAmbientSensingCoordinateReverse",
            translation_key="invert_coordinates",
            entity_category=EntityCategory.CONFIG,
            options=list(AQARA_COORDINATE_REVERSE_MAP.values()),
            device_to_ha=AQARA_COORDINATE_REVERSE_MAP.get,
            ha_to_device=AQARA_COORDINATE_REVERSE_MAP_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.CoordinateReverseSetting,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="AqaraAmbientSensingDetectionDirection",
            translation_key="direction_detection",
            entity_category=EntityCategory.CONFIG,
            options=list(AQARA_DETECTION_DIRECTION_MAP.values()),
            device_to_ha=AQARA_DETECTION_DIRECTION_MAP.get,
            ha_to_device=AQARA_DETECTION_DIRECTION_MAP_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.DetectionDirectionSetting,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="AqaraAmbientSensingProximityDistanceLevel",
            translation_key="approach_distance",
            entity_category=EntityCategory.CONFIG,
            options=list(AQARA_PROXIMITY_DISTANCE_LEVEL_MAP.values()),
            device_to_ha=AQARA_PROXIMITY_DISTANCE_LEVEL_MAP.get,
            ha_to_device=AQARA_PROXIMITY_DISTANCE_LEVEL_MAP_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(
            custom_clusters.AqaraAmbientSensingConfigurationCluster.Attributes.ProximityDistanceLevelSetting,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="ZimiSenoaLedMode",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_brightness_mode",
            options=list(ZIMI_LED_MODE_MAP.values()),
            device_to_ha=ZIMI_LED_MODE_MAP.get,
            ha_to_device=ZIMI_LED_MODE_MAP_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(custom_clusters.ZimiSenoaCluster.Attributes.LEDMode,),
        vendor_id=(ZIMI_VENDOR_ID,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="ZimiSenoaOnColor",
            entity_category=EntityCategory.CONFIG,
            translation_key="all_buttons_led_on_color",
            options=list(ZIMI_COLORS.values()),
            device_to_ha=ZIMI_COLORS.get,
            ha_to_device=ZIMI_COLORS_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(custom_clusters.ZimiSenoaCluster.Attributes.OnColor,),
        vendor_id=(ZIMI_VENDOR_ID,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="ZimiSenoaOffColor",
            entity_category=EntityCategory.CONFIG,
            translation_key="all_buttons_led_off_color",
            options=list(ZIMI_OFF_COLORS.values()),
            device_to_ha=ZIMI_OFF_COLORS.get,
            ha_to_device=ZIMI_OFF_COLORS_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(custom_clusters.ZimiSenoaCluster.Attributes.OffColor,),
        vendor_id=(ZIMI_VENDOR_ID,),
        product_id=ZIMI_SWITCH_PRODUCT_IDS,
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="ZimiSwitchOnColor",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_on_color",
            options=list(ZIMI_BUTTON_COLORS.values()),
            device_to_ha=ZIMI_BUTTON_COLORS.get,
            ha_to_device=ZIMI_BUTTON_COLORS_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(custom_clusters.ZimiSwitchCluster.Attributes.OnColor,),
        vendor_id=(ZIMI_VENDOR_ID,),
        # null: the device-wide setting applies
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="ZimiSwitchOnSoftTone",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_on_white_tone",
            options=list(ZIMI_BUTTON_WHITE_TONES.values()),
            device_to_ha=_zimi_button_white_tone,
            ha_to_device=ZIMI_BUTTON_WHITE_TONES_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(custom_clusters.ZimiSwitchCluster.Attributes.OnSoftTone,),
        vendor_id=(ZIMI_VENDOR_ID,),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="ZimiSwitchOffColor",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_off_color",
            options=list(ZIMI_BUTTON_OFF_COLORS.values()),
            device_to_ha=ZIMI_BUTTON_OFF_COLORS.get,
            ha_to_device=ZIMI_BUTTON_OFF_COLORS_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(custom_clusters.ZimiSwitchCluster.Attributes.OffColor,),
        vendor_id=(ZIMI_VENDOR_ID,),
        product_id=ZIMI_SWITCH_PRODUCT_IDS,
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SELECT,
        entity_description=MatterSelectEntityDescription(
            key="ZimiSwitchOffSoftTone",
            entity_category=EntityCategory.CONFIG,
            translation_key="led_off_white_tone",
            options=list(ZIMI_BUTTON_WHITE_TONES.values()),
            device_to_ha=_zimi_button_white_tone,
            ha_to_device=ZIMI_BUTTON_WHITE_TONES_REVERSE.get,
        ),
        entity_class=MatterAttributeSelectEntity,
        required_attributes=(custom_clusters.ZimiSwitchCluster.Attributes.OffSoftTone,),
        vendor_id=(ZIMI_VENDOR_ID,),
        product_id=ZIMI_SWITCH_PRODUCT_IDS,
        allow_none_value=True,
    ),
]
