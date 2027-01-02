"""Switch for Midea."""

from dataclasses import asdict, dataclass
from typing import Any, override

from midealocal.const import DeviceType

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .entity import MideaConfigEntry, MideaEntity, midea_api_call

PARALLEL_UPDATES = 0


@dataclass(kw_only=True, frozen=True)
class MideaSwitchEntityDescription(SwitchEntityDescription):
    """Description for a Midea switch entity."""

    models: list[DeviceType]
    capability: str | None = None
    # The device never reports this setting, and midea-local resets it to its
    # own default on every setup, so the last value is restored instead.
    restore: bool = False


@dataclass(frozen=True)
class MideaSwitchExtraStoredData(ExtraStoredData):
    """Switch setting stored for a Midea restore switch."""

    is_on: bool | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the stored data."""
        return asdict(self)


SWITCHES: list[MideaSwitchEntityDescription] = [
    MideaSwitchEntityDescription(
        key="pump",
        translation_key="pump",
        models=[DeviceType.A1],
        capability="pump",
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="aux_heating",
        translation_key="aux_heating",
        models=[DeviceType.AC, DeviceType.CC, DeviceType.CF],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="child_lock",
        translation_key="child_lock",
        models=[
            DeviceType.X34,
            DeviceType.A1,
            DeviceType.C2,
            DeviceType.CE,
            DeviceType.E1,
            DeviceType.ED,
            DeviceType.FA,
            DeviceType.FB,
            DeviceType.FC,
        ],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="prompt_tone",
        translation_key="prompt_tone",
        models=[DeviceType.A1, DeviceType.AC],
        entity_category=EntityCategory.CONFIG,
        restore=True,
    ),
    MideaSwitchEntityDescription(
        key="screen_display",
        translation_key="screen_display",
        models=[DeviceType.AC],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="out_silent",
        translation_key="out_silent",
        models=[DeviceType.AC],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="follow_me",
        translation_key="follow_me",
        models=[DeviceType.AC],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="smart_eye",
        translation_key="smart_eye",
        models=[DeviceType.AC],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="anion",
        translation_key="anion",
        models=[DeviceType.AC, DeviceType.A1],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="sound",
        translation_key="sound",
        models=[DeviceType.AC],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="self_clean",
        translation_key="self_clean",
        models=[DeviceType.AC],
    ),
    MideaSwitchEntityDescription(
        key="disinfect",
        translation_key="disinfect",
        models=[DeviceType.C3],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="tbh",
        translation_key="tbh",
        models=[DeviceType.C3],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="zone1_curve",
        translation_key="zone1_curve",
        models=[DeviceType.C3],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="zone2_curve",
        translation_key="zone2_curve",
        models=[DeviceType.C3],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="night_light",
        translation_key="night_light",
        models=[DeviceType.CC],
        entity_category=EntityCategory.CONFIG,
    ),
    MideaSwitchEntityDescription(
        key="power",
        translation_key="power",
        models=[DeviceType.DA, DeviceType.DB, DeviceType.DC, DeviceType.FC],
        device_class=SwitchDeviceClass.SWITCH,
    ),
    MideaSwitchEntityDescription(
        key="start",
        translation_key="running",
        models=[DeviceType.DA, DeviceType.DB, DeviceType.DC],
        device_class=SwitchDeviceClass.SWITCH,
    ),
    MideaSwitchEntityDescription(
        key="ai_switch",
        translation_key="ai_switch",
        models=[DeviceType.DC],
    ),
    MideaSwitchEntityDescription(
        key="protection",
        translation_key="protection",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        models=[DeviceType.E2],
    ),
    MideaSwitchEntityDescription(
        key="whole_tank_heating",
        translation_key="whole_tank_heating",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        models=[DeviceType.E2],
    ),
    MideaSwitchEntityDescription(
        key="variable_heating",
        translation_key="variable_heating",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        models=[DeviceType.E2],
    ),
    MideaSwitchEntityDescription(
        key="sterilization",
        translation_key="sterilization",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        models=[DeviceType.E2],
    ),
    MideaSwitchEntityDescription(
        key="eplus",
        translation_key="megawater",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        models=[DeviceType.E2],
    ),
    MideaSwitchEntityDescription(
        key="memory",
        translation_key="memo_u",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        models=[DeviceType.E2],
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MideaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up switches for device."""
    device = config_entry.runtime_data

    async_add_entities(
        (MideaRestoreSwitch if description.restore else MideaSwitch)(
            device, description
        )
        for description in SWITCHES
        if device.device_type in description.models
        and description.key in device.attributes
        and (
            description.capability is None
            or (getattr(device, "capabilities", None) or {}).get(
                description.capability, False
            )
        )
    )


class MideaSwitch(MideaEntity, SwitchEntity):
    """Represent a Midea switch."""

    entity_description: MideaSwitchEntityDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if switch is on."""
        value = self._device.get_attribute(self.entity_description.key)
        if not isinstance(value, bool):
            return None
        return value

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on switch."""
        with midea_api_call():
            self._device.set_attribute(attr=self.entity_description.key, value=True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off switch."""
        with midea_api_call():
            self._device.set_attribute(attr=self.entity_description.key, value=False)


class MideaRestoreSwitch(MideaSwitch, RestoreEntity):
    """Represent a Midea switch for a setting the device does not report."""

    @property
    @override
    def extra_restore_state_data(self) -> MideaSwitchExtraStoredData:
        """Return the setting, which stays known while the device is unavailable."""
        return MideaSwitchExtraStoredData(is_on=self.is_on)

    @override
    async def async_added_to_hass(self) -> None:
        """Push the restored setting back into midea-local."""
        await super().async_added_to_hass()
        if (last_extra_data := await self.async_get_last_extra_data()) is None or (
            not isinstance(is_on := last_extra_data.as_dict().get("is_on"), bool)
        ):
            return
        self._device.set_attribute(attr=self.entity_description.key, value=is_on)
