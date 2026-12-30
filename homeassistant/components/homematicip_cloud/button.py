"""Support for HomematicIP Cloud button devices."""

from typing import override

from homematicip.base.enums import FunctionalChannelType, UserRole
from homematicip.base.functionalChannels import (
    AccessAuthorizationChannel,
    DeviceBaseChannel,
    ImpulseOutputChannel,
)

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HomematicipGenericEntity
from .hap import HomematicIPConfigEntry, HomematicipHAP
from .helpers import (
    get_channels_from_device,
    get_door_opener_authorization_channel,
    get_own_client,
    handle_errors,
)

DOOR_OPENER_MODELS = {"HmIP-FLC", "HmIP-FDC"}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HomematicIPConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the HomematicIP button from a config entry."""
    hap = config_entry.runtime_data

    entities: list[ButtonEntity] = [
        # the unique id has no channel, so one button per device
        HomematicipGarageDoorControllerButton(hap, device, channels[0])
        for device in hap.home.devices
        if (
            channels := get_channels_from_device(
                device, FunctionalChannelType.IMPULSE_OUTPUT_CHANNEL
            )
        )
    ]
    entities.extend(
        HomematicipDoorOpenerButton(hap, device, auth_channel)
        for device in hap.home.devices
        if getattr(device, "modelType", None) in DOOR_OPENER_MODELS
        and (auth_channel := get_door_opener_authorization_channel(device)) is not None
    )
    # a restricted client gets CLIENT_ACCESS_DENIED on identify
    own_client = get_own_client(config_entry)
    if own_client is None or own_client.userRole is not UserRole.RESTRICTED_USER:
        entities.extend(
            HomematicipIdentifyButton(hap, device)
            for device in hap.home.devices
            for channel in device.functionalChannels
            if isinstance(channel, DeviceBaseChannel)
            and channel.index == 0
            and channel.identifySupported
        )
    async_add_entities(entities)


class HomematicipGarageDoorControllerButton(HomematicipGenericEntity, ButtonEntity):
    """Representation of the HomematicIP Wall mounted Garage Door Controller."""

    def __init__(
        self, hap: HomematicipHAP, device, impulse_channel: ImpulseOutputChannel
    ) -> None:
        """Initialize a wall mounted garage door controller."""
        super().__init__(hap, device, feature_id="garage_button")
        self._attr_icon = "mdi:arrow-up-down"
        self._impulse_channel = impulse_channel

    @override
    async def async_press(self) -> None:
        """Handle the button press."""
        await self._impulse_channel.async_send_start_impulse()


class HomematicipDoorOpenerButton(HomematicipGenericEntity, ButtonEntity):
    """Representation of a HomematicIP door opener (HmIP-FLC, HmIP-FDC)."""

    def __init__(
        self,
        hap: HomematicipHAP,
        device,
        auth_channel: AccessAuthorizationChannel,
    ) -> None:
        """Initialize the door opener button."""
        super().__init__(
            hap, device, post="Door opener", feature_id="lock_opener_button"
        )
        self._attr_icon = "mdi:door-open"
        self._auth_channel = auth_channel

    @handle_errors
    @override
    async def async_press(self) -> None:
        """Pull the latch via the access-authorization channel.

        This is the only path non-admin clients may use; the door-switch
        channel rejects them with CLIENT_ACCESS_DENIED.
        """
        return await self._auth_channel.async_pull_latch()


class HomematicipIdentifyButton(HomematicipGenericEntity, ButtonEntity):
    """Representation of the identify button of a HomematicIP device."""

    _attr_device_class = ButtonDeviceClass.IDENTIFY
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hap: HomematicipHAP, device) -> None:
        """Initialize the identify button."""
        super().__init__(
            hap,
            device,
            channel_real_index=0,
            feature_id="identify",
            use_description_name=True,
        )

    @handle_errors
    @override
    async def async_press(self) -> None:
        """Make the device signal its location."""
        return await self.get_channel_or_raise().async_set_identify()
