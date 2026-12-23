"""Support for Ubiquiti's UniFi Protect NVR."""

from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
import logging
from typing import TYPE_CHECKING, override

from uiprotect.data import ModelType, ProtectAdoptableDeviceModel
from uiprotect.data.public_devices import SensorFeatureCapability

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DEVICES_THAT_ADOPT, DOMAIN
from .data import ProtectDeviceType, UFPConfigEntry
from .entity import (
    PermRequired,
    ProtectDeviceEntity,
    ProtectEntityDescription,
    ProtectSettableKeysMixin,
    T,
    async_all_device_entities,
    async_remove_unsupported_sense_entities,
    async_skip_existing,
)
from .utils import async_ufp_instance_command

_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ProtectButtonEntityDescription(
    ProtectSettableKeysMixin[T], ButtonEntityDescription
):
    """Describes UniFi Protect Button entity."""

    ufp_press: str | None = None


ALL_DEVICE_BUTTONS: tuple[ProtectButtonEntityDescription, ...] = (
    ProtectButtonEntityDescription(
        key="reboot",
        entity_registry_enabled_default=False,
        device_class=ButtonDeviceClass.RESTART,
        ufp_press="reboot",
        ufp_perm=PermRequired.WRITE,
    ),
    ProtectButtonEntityDescription(
        key="unadopt",
        translation_key="unadopt_device",
        entity_registry_enabled_default=False,
        ufp_press="unadopt",
        ufp_perm=PermRequired.DELETE,
    ),
)

ADOPT_BUTTON = ProtectButtonEntityDescription[ProtectAdoptableDeviceModel](
    key="adopt",
    translation_key="adopt_device",
    ufp_press="adopt",
)

SENSOR_BUTTONS: tuple[ProtectButtonEntityDescription, ...] = (
    ProtectButtonEntityDescription(
        key="clear_tamper",
        translation_key="clear_tamper",
        ufp_press="clear_tamper",
        ufp_capability=SensorFeatureCapability.TAMPER,
        ufp_perm=PermRequired.WRITE,
    ),
)

CHIME_BUTTONS: tuple[ProtectButtonEntityDescription, ...] = (
    ProtectButtonEntityDescription(
        key="play",
        translation_key="play_chime",
        ufp_press="play",
    ),
    ProtectButtonEntityDescription(
        key="play_buzzer",
        translation_key="play_buzzer",
        ufp_press="play_buzzer",
    ),
)


_MODEL_DESCRIPTIONS: dict[ModelType, Sequence[ProtectEntityDescription]] = {
    ModelType.CHIME: CHIME_BUTTONS,
    ModelType.SENSOR: SENSOR_BUTTONS,
}


@callback
def _async_remove_adopt_button(
    hass: HomeAssistant, device: ProtectAdoptableDeviceModel
) -> None:
    entity_registry = er.async_get(hass)
    if entity_id := entity_registry.async_get_entity_id(
        Platform.BUTTON, DOMAIN, f"{device.mac}_adopt"
    ):
        entity_registry.async_remove(entity_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UFPConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Discover devices on a UniFi Protect NVR."""
    data = entry.runtime_data
    async_remove_unsupported_sense_entities(hass, Platform.BUTTON, data, SENSOR_BUTTONS)

    adopt_entities = partial(
        async_all_device_entities,
        data,
        ProtectAdoptButton,
        unadopted_descs=[ADOPT_BUTTON],
    )
    base_entities = partial(
        async_all_device_entities,
        data,
        ProtectButton,
        all_descs=ALL_DEVICE_BUTTONS,
        model_descriptions=_MODEL_DESCRIPTIONS,
    )

    add_missing = async_skip_existing(async_add_entities)

    @callback
    def _add_new_device(device: ProtectAdoptableDeviceModel) -> None:
        add_missing(
            [*base_entities(ufp_device=device), *adopt_entities(ufp_device=device)]
        )
        _async_remove_adopt_button(hass, device)

    @callback
    def _async_add_unadopted_device(device: ProtectAdoptableDeviceModel) -> None:
        if not device.can_adopt or not device.can_create(data.api.bootstrap.auth_user):
            _LOGGER.debug("Device is not adoptable: %s", device.id)
            return
        async_add_entities(adopt_entities(ufp_device=device))

    data.async_subscribe_adopt(_add_new_device)
    entry.async_on_unload(
        async_dispatcher_connect(hass, data.add_signal, _async_add_unadopted_device)
    )
    async_add_entities([*base_entities(), *adopt_entities()])

    for device in data.get_by_types(DEVICES_THAT_ADOPT):
        _async_remove_adopt_button(hass, device)


class ProtectButton(ProtectDeviceEntity, ButtonEntity):
    """A Ubiquiti UniFi Protect Reboot button."""

    entity_description: ProtectButtonEntityDescription

    @async_ufp_instance_command
    @override
    async def async_press(self) -> None:
        """Press the button."""
        if self.entity_description.ufp_press is not None:
            await getattr(self.device, self.entity_description.ufp_press)()


class ProtectAdoptButton(ProtectButton):
    """A Ubiquiti UniFi Protect Adopt button."""

    @callback
    @override
    def _async_update_device_from_protect(self, device: ProtectDeviceType) -> None:
        super()._async_update_device_from_protect(device)
        if TYPE_CHECKING:
            assert isinstance(device, ProtectAdoptableDeviceModel)
        self._attr_available = device.can_adopt and device.can_create(
            self.data.api.bootstrap.auth_user
        )
