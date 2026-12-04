"""Support for the Electra switches."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from electrasmart.device import ElectraAirConditioner

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ElectraSmartConfigEntry, ElectraSmartCoordinator
from .entity import ElectraEntity

# Coordinator is used to centralize the data updates
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ElectraSwitchEntityDescription(SwitchEntityDescription):
    """Describe an Electra switch."""

    is_supported: Callable[[ElectraAirConditioner], bool]
    value_fn: Callable[[ElectraAirConditioner], bool | None]
    set_fn: Callable[[ElectraAirConditioner, bool], None]


SWITCHES: tuple[ElectraSwitchEntityDescription, ...] = (
    ElectraSwitchEntityDescription(
        key="sleep",
        # Sleep is an independent operation flag rather than a preset: Home
        # Assistant presets are single-select, while the unit can be in sleep
        # and Shabat at the same time.
        #
        # The entity only exists for a unit that reports the flag, because a
        # unit that never sends it cannot act on the write either.
        is_supported=lambda device: device.get_sleep_mode() is not None,
        value_fn=lambda device: device.get_sleep_mode(),
        set_fn=lambda device, enable: device.set_sleep_mode(enable),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ElectraSmartConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switches of every AC on the account."""
    coordinator = entry.runtime_data
    added: set[tuple[str, str]] = set()

    @callback
    def _add_missing_switches() -> None:
        """Add a switch for every flag an AC reports.

        An AC reports a subset of the operation state, and one that was offline
        when the integration set up reports nothing at all, so the flags are
        re-read on every update instead of only at setup.
        """
        entities: list[ElectraSwitchEntity] = []
        for device in coordinator.api.devices:
            for description in SWITCHES:
                if (device.mac, description.key) in added or not (
                    description.is_supported(device)
                ):
                    continue
                added.add((device.mac, description.key))
                entities.append(ElectraSwitchEntity(coordinator, device, description))

        if entities:
            async_add_entities(entities)

    _add_missing_switches()
    entry.async_on_unload(coordinator.async_add_listener(_add_missing_switches))


class ElectraSwitchEntity(ElectraEntity, SwitchEntity):
    """Define an Electra switch."""

    entity_description: ElectraSwitchEntityDescription

    def __init__(
        self,
        coordinator: ElectraSmartCoordinator,
        device: ElectraAirConditioner,
        description: ElectraSwitchEntityDescription,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device)
        self.entity_description = description
        self._attr_translation_key = description.key
        self._attr_unique_id = f"{device.mac}_{description.key}"
        self._attr_is_on = description.value_fn(device)
        self._command_in_flight = False

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Take the flag from a refresh that fetched this AC.

        The library writes the flag a command set onto the device before the
        cloud confirms it, and a paused or failed poll leaves that unconfirmed
        value in place, so only a confirmed refresh may be published. A refresh
        that lands while a write is still in flight may not be published
        either: it reads the value the setter wrote, not the cloud's answer.
        """
        if not self._command_in_flight and self.coordinator.last_refresh_confirmed(
            self._device.mac
        ):
            self._attr_is_on = self.entity_description.value_fn(self._device)

        super()._handle_coordinator_update()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the flag on."""
        await self._async_set_flag(enable=True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the flag off."""
        await self._async_set_flag(enable=False)

    async def _async_set_flag(self, enable: bool) -> None:
        """Set the flag on the device and send the new operation state.

        The state is only adopted once the cloud accepted the write, and a
        refused write puts the flag back on the device. The library writes the
        flag onto the device before the cloud answers and keeps it there even
        when the answer is a refusal, and the device is shared with the climate
        entity, which sends the whole operation state again: without putting it
        back, a rejected sleep command would be resent by the next climate
        command and would enable sleep while this switch reports it off.

        The whole sequence runs under the command lock of the AC, so two
        commands to the same unit cannot interleave: the read of the value to
        put back, the change and the write are one operation, and a rollback
        cannot undo a command that the cloud accepted afterwards.
        """
        async with self.coordinator.command_lock(self._device.mac):
            # Read under the lock, where no fetch is in flight, so the device
            # carries the last value the cloud confirmed. The published state
            # can still be the one from before a refresh that finished while
            # the other ACs of the account were still being fetched, and
            # putting that stale value back would resend it to the cloud.
            previous = self.entity_description.value_fn(self._device)
            if previous is None:
                # A unit that stopped reporting the flag cannot act on it, and
                # writing one would switch something the unit does not send.
                raise ServiceValidationError(
                    f"{self.entity_id} does not report the sleep flag"
                )

            self.entity_description.set_fn(self._device, enable)
            self._command_in_flight = True
            try:
                await self.async_send_operation_state()
            except HomeAssistantError, asyncio.CancelledError:
                # A refused or cancelled command leaves the flag on the device
                # the same way, so it goes back - and the state goes back with
                # it, because a refresh that landed mid-write was not
                # published and the state may still be the one from before it.
                self.entity_description.set_fn(self._device, previous)
                self._attr_is_on = previous
                self._async_write_ha_state()
                raise
            finally:
                self._command_in_flight = False

            self._attr_is_on = enable

        self._async_write_ha_state()
