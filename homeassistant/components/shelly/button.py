"""Button for Shelly."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, override

from aioshelly.const import RPC_GENERATIONS
from aioshelly.exceptions import DeviceConnectionError, InvalidAuthError, RpcCallError

from homeassistant.components.button import (
    DOMAIN as BUTTON_DOMAIN,
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_SLEEP_PERIOD,
    DOMAIN,
    MODEL_FRANKEVER_WATER_VALVE,
    ROLE_GENERIC,
    SHELLY_GAS_MODELS,
    SHELLY_WALL_DISPLAY_MODEL_PREFIX,
)
from .coordinator import ShellyBlockCoordinator, ShellyConfigEntry, ShellyRpcCoordinator
from .entity import (
    RpcEntityDescription,
    ShellyRpcAttributeEntity,
    ShellySleepingRpcAttributeEntity,
    async_setup_entry_rpc,
    get_entity_block_device_info,
    get_entity_blu_trv_device_info,
    get_entity_rpc_device_info,
    rpc_call,
)
from .utils import (
    async_remove_orphaned_entities,
    async_remove_shelly_entity,
    format_ble_addr,
    get_device_entry_gen,
    get_ir_device_info,
    get_rpc_custom_name,
    get_rpc_key_id,
    get_rpc_key_instances,
    get_virtual_component_ids,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ShellyButtonDescription[
    _ShellyCoordinatorT: ShellyBlockCoordinator | ShellyRpcCoordinator
](ButtonEntityDescription):
    """Class to describe a Button entity."""

    press_action: Callable[[_ShellyCoordinatorT], Awaitable[None]]

    supported: Callable[[_ShellyCoordinatorT], bool] = lambda _: True


@dataclass(frozen=True, kw_only=True)
class RpcButtonDescription(RpcEntityDescription, ButtonEntityDescription):
    """Class to describe a RPC button."""


BUTTONS: Final[list[ShellyButtonDescription[Any]]] = [
    ShellyButtonDescription[ShellyBlockCoordinator | ShellyRpcCoordinator](
        key="reboot",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        press_action=lambda coordinator: coordinator.device.trigger_reboot(),
        supported=lambda coordinator: coordinator.sleep_period == 0,
    ),
    ShellyButtonDescription[ShellyBlockCoordinator](
        key="self_test",
        translation_key="self_test",
        entity_category=EntityCategory.DIAGNOSTIC,
        press_action=lambda coordinator: (
            coordinator.device.trigger_shelly_gas_self_test()
        ),
        supported=lambda coordinator: coordinator.model in SHELLY_GAS_MODELS,
    ),
    ShellyButtonDescription[ShellyBlockCoordinator](
        key="mute",
        translation_key="mute_alarm",
        entity_category=EntityCategory.CONFIG,
        press_action=lambda coordinator: coordinator.device.trigger_shelly_gas_mute(),
        supported=lambda coordinator: coordinator.model in SHELLY_GAS_MODELS,
    ),
    ShellyButtonDescription[ShellyBlockCoordinator](
        key="unmute",
        translation_key="unmute_alarm",
        entity_category=EntityCategory.CONFIG,
        press_action=lambda coordinator: coordinator.device.trigger_shelly_gas_unmute(),
        supported=lambda coordinator: coordinator.model in SHELLY_GAS_MODELS,
    ),
    ShellyButtonDescription[ShellyRpcCoordinator](
        key="turn_on_screen",
        translation_key="turn_on_the_screen",
        press_action=lambda coordinator: coordinator.device.wall_display_set_screen(
            value=True
        ),
        supported=lambda coordinator: coordinator.model.startswith(
            SHELLY_WALL_DISPLAY_MODEL_PREFIX
        ),
    ),
    ShellyButtonDescription[ShellyRpcCoordinator](
        key="turn_off_screen",
        translation_key="turn_off_the_screen",
        press_action=lambda coordinator: coordinator.device.wall_display_set_screen(
            value=False
        ),
        supported=lambda coordinator: coordinator.model.startswith(
            SHELLY_WALL_DISPLAY_MODEL_PREFIX
        ),
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up button entities."""
    entry_data = config_entry.runtime_data
    coordinator: ShellyRpcCoordinator | ShellyBlockCoordinator | None
    device_gen = get_device_entry_gen(config_entry)
    if device_gen in RPC_GENERATIONS:
        coordinator = entry_data.rpc
    else:
        coordinator = entry_data.block

    if TYPE_CHECKING:
        assert coordinator is not None

    # Remove the 'restart' button for sleeping devices as it was mistakenly
    # added in https://github.com/home-assistant/core/pull/154673
    entry_sleep_period = config_entry.data[CONF_SLEEP_PERIOD]
    if device_gen in RPC_GENERATIONS and entry_sleep_period:
        async_remove_shelly_entity(hass, BUTTON_DOMAIN, f"{coordinator.mac}-reboot")

    entities: list[ShellyButton] = []

    entities.extend(
        ShellyButton(coordinator, button)
        for button in BUTTONS
        if button.supported(coordinator)
    )

    async_add_entities(entities)

    if not isinstance(coordinator, ShellyRpcCoordinator):
        return

    # add RPC buttons
    if entry_sleep_period:
        async_setup_entry_rpc(
            hass,
            config_entry,
            async_add_entities,
            RPC_BUTTONS,
            RpcSleepingSmokeMuteButton,
        )
    else:
        # A deleted IR code's id can be given to a new code. If that happens
        # while Home Assistant is not connected, there is no reload to remove
        # the old entity, so remove entities whose uid is no longer on the device.
        status = coordinator.device.status
        current_ir_unique_ids = {
            f"{coordinator.mac}-{key}-ircode-{status[key]['uid']}"
            if status[key]["uid"] is not None
            else f"{coordinator.mac}-{key}-ircode"
            for key in get_rpc_key_instances(status, "ircode")
        }
        for entry in er.async_entries_for_config_entry(
            er.async_get(hass), config_entry.entry_id
        ):
            if (
                entry.domain == BUTTON_DOMAIN
                and entry.unique_id.startswith(f"{coordinator.mac}-ircode:")
                and entry.unique_id not in current_ir_unique_ids
            ):
                async_remove_shelly_entity(hass, BUTTON_DOMAIN, entry.unique_id)

        async_setup_entry_rpc(
            hass, config_entry, async_add_entities, RPC_BUTTONS, RpcVirtualButton
        )

        # the user can remove virtual components from the device configuration, so
        # we need to remove orphaned entities
        virtual_button_component_ids = get_virtual_component_ids(
            coordinator.device.config, BUTTON_DOMAIN
        )
        async_remove_orphaned_entities(
            hass,
            config_entry.entry_id,
            coordinator.mac,
            BUTTON_DOMAIN,
            [
                *virtual_button_component_ids,
                *get_rpc_key_instances(coordinator.device.status, "ledstrip"),
            ],
        )


class ShellyBaseButton(
    CoordinatorEntity[ShellyRpcCoordinator | ShellyBlockCoordinator], ButtonEntity
):
    """Defines a Shelly base button."""

    _attr_has_entity_name = True
    entity_description: ShellyButtonDescription[
        ShellyRpcCoordinator | ShellyBlockCoordinator
    ]

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator | ShellyBlockCoordinator,
        description: ShellyButtonDescription[
            ShellyRpcCoordinator | ShellyBlockCoordinator
        ],
    ) -> None:
        """Initialize Shelly button."""
        super().__init__(coordinator)

        self.entity_description = description

    @override
    async def async_press(self) -> None:
        """Triggers the Shelly button press service."""
        try:
            await self._press_method()
        except DeviceConnectionError as err:
            self.coordinator.last_update_success = False
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_communication_action_error",
                translation_placeholders={
                    "entity": self.entity_id,
                    "device": self.coordinator.name,
                },
            ) from err
        except RpcCallError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="rpc_call_action_error",
                translation_placeholders={
                    "entity": self.entity_id,
                    "device": self.coordinator.name,
                },
            ) from err
        except InvalidAuthError:
            await self.coordinator.async_shutdown_device_and_start_reauth()

    async def _press_method(self) -> None:
        """Press method."""
        raise NotImplementedError


class ShellyButton(ShellyBaseButton):
    """Defines a Shelly button."""

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator | ShellyBlockCoordinator,
        description: ShellyButtonDescription[
            ShellyRpcCoordinator | ShellyBlockCoordinator
        ],
    ) -> None:
        """Initialize Shelly button."""
        super().__init__(coordinator, description)

        self._attr_unique_id = f"{coordinator.mac}-{description.key}"
        if isinstance(coordinator, ShellyBlockCoordinator):
            self._attr_device_info = get_entity_block_device_info(coordinator)
        else:
            self._attr_device_info = get_entity_rpc_device_info(coordinator)

    @override
    async def _press_method(self) -> None:
        """Press method."""
        await self.entity_description.press_action(self.coordinator)


class ShellyBluTrvButton(ShellyRpcAttributeEntity, ButtonEntity):
    """Represent a Shelly BLU TRV button."""

    entity_description: RpcButtonDescription
    _id: int

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcButtonDescription,
    ) -> None:
        """Initialize button."""
        super().__init__(coordinator, key, attribute, description)

        ble_addr: str = coordinator.device.config[key]["addr"]

        self._attr_unique_id = f"{format_ble_addr(ble_addr)}-{key}-{attribute}"
        self._attr_device_info = get_entity_blu_trv_device_info(coordinator, key)

    @rpc_call
    @override
    async def async_press(self) -> None:
        """Triggers the Shelly button press service."""
        await self.coordinator.device.trigger_blu_trv_calibration(self._id)


class RpcVirtualButton(ShellyRpcAttributeEntity, ButtonEntity):
    """Defines a Shelly RPC virtual component button."""

    entity_description: RpcButtonDescription
    _id: int

    @rpc_call
    @override
    async def async_press(self) -> None:
        """Triggers the Shelly button press service."""
        if TYPE_CHECKING:
            assert isinstance(self.coordinator, ShellyRpcCoordinator)

        await self.coordinator.device.button_trigger(self._id, "single_push")


class RpcIrCodeButton(ShellyRpcAttributeEntity, ButtonEntity):
    """Defines a Shelly IRCode button."""

    entity_description: RpcButtonDescription

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcButtonDescription,
    ) -> None:
        """Initialize IRCode button."""
        super().__init__(coordinator, key, attribute, description)

        # uid is null for IR codes stored by firmware older than 2.2.2
        if (uid := self.status["uid"]) is not None:
            self._attr_unique_id = f"{super().unique_id}-{uid}"

        if (custom_name := get_rpc_custom_name(coordinator.device, key)) is not None:
            self._attr_name = custom_name
        else:
            self._attr_translation_key = "ir_code"
            self._attr_translation_placeholders = {"id": str(self._id)}
        self._attr_device_info = get_ir_device_info(
            coordinator.hass,
            coordinator.config_entry.entry_id,
            coordinator.device,
            coordinator.mac,
            key,
        )

    @rpc_call
    @override
    async def async_press(self) -> None:
        """Emit IR code."""
        if TYPE_CHECKING:
            assert isinstance(self.coordinator, ShellyRpcCoordinator)
            assert self._id is not None

        await self.coordinator.device.ircode_emit(self._id)


class RpcLedStripNextEffectButton(ShellyRpcAttributeEntity, ButtonEntity):
    """Defines a Shelly LED strip next effect button."""

    entity_description: RpcButtonDescription
    _id: int

    @rpc_call
    @override
    async def async_press(self) -> None:
        """Switch the LED strip to the next effect."""
        await self.coordinator.device.ledstrip_next_effect(self._id)


class RpcSleepingSmokeMuteButton(ShellySleepingRpcAttributeEntity, ButtonEntity):
    """Defines a Shelly RPC Smoke mute alarm button."""

    entity_description: RpcButtonDescription

    @rpc_call
    @override
    async def async_press(self) -> None:
        """Triggers the Shelly button press service."""
        if TYPE_CHECKING:
            assert isinstance(self.coordinator, ShellyRpcCoordinator)

        await self.coordinator.device.smoke_mute_alarm(get_rpc_key_id(self.key))

    @property
    @override
    def available(self) -> bool:
        """Available."""
        available = super().available

        if self.coordinator.device.initialized:
            return available and self.status["alarm"]

        return False


RPC_BUTTONS = (
    RpcButtonDescription(
        key="button_generic",
        components=("button",),
        role=ROLE_GENERIC,
    ),
    RpcButtonDescription(
        key="button_open",
        components=("button",),
        translation_key="open",
        entity_registry_enabled_default=False,
        role="open",
        models={MODEL_FRANKEVER_WATER_VALVE},
    ),
    RpcButtonDescription(
        key="button_close",
        components=("button",),
        translation_key="close",
        entity_registry_enabled_default=False,
        role="close",
        models={MODEL_FRANKEVER_WATER_VALVE},
    ),
    RpcButtonDescription(
        key="calibrate",
        components=("blutrv",),
        translation_key="calibrate",
        entity_category=EntityCategory.CONFIG,
        entity_class=ShellyBluTrvButton,
    ),
    RpcButtonDescription(
        key="smoke_mute",
        components=("smoke",),
        sub_key="mute",
        translation_key="mute_alarm",
    ),
    RpcButtonDescription(
        key="ircode",
        components=("ircode",),
        entity_class=RpcIrCodeButton,
    ),
    RpcButtonDescription(
        key="ledstrip_next_effect",
        components=("ledstrip",),
        translation_key="next_effect",
        entity_class=RpcLedStripNextEffectButton,
    ),
)
