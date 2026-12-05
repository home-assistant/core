"""Base entity for the Electra Smart integration."""

import logging
from typing import override

from electrasmart.api import ElectraApiError, WriteOutcome
from electrasmart.device import ElectraAirConditioner

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, UNAVAILABLE_THRESH_SEC
from .coordinator import ElectraSmartCoordinator

_LOGGER = logging.getLogger(__name__)


class ElectraCommandUncertainError(HomeAssistantError):
    """Raised when a write went out without a definite answer from the cloud.

    The cloud can apply a write whose answer was lost, so what the device
    object carries is not the state the integration may build on.
    """


class ElectraEntity(CoordinatorEntity[ElectraSmartCoordinator]):
    """Define a base Electra AC entity."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: ElectraSmartCoordinator, device: ElectraAirConditioner
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._device = device
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.mac)},
            connections={(CONNECTION_NETWORK_MAC, device.mac)},
            name=device.name,
            model=device.model or None,
            manufacturer=device.manufactor or None,
            serial_number=device.serial_number or None,
            sw_version=device.fm_version or None,
            hw_version=device.hw_version or None,
        )

    @property
    @override
    def available(self) -> bool:
        """Return True if the AC is available.

        The coordinator reports a failed poll as a successful refresh, so its
        availability says nothing about a single AC. Report an AC that has
        stopped sending telemetry as unavailable instead of serving the state
        it last reported.
        """
        return (
            not self._device.is_disconnected(UNAVAILABLE_THRESH_SEC)
            and super().available
        )

    async def async_send_operation_state(self) -> None:
        """Send the operation state a command just set.

        The API keeps serving the previous state for a few seconds after a
        write, so the polls of this device are skipped until it catches up.

        The caller holds the command of the AC, so the change it made and this
        write stay in the same critical section. A write whose answer never
        came, or whose answer cannot be read, is left for the caller to
        reconcile, because the cloud may have taken it.
        """
        try:
            result = await self.coordinator.api.set_state(self._device)
        except ElectraApiError as exp:
            # The failure the API is documented to answer with, and it does not
            # say whether the cloud took the write. The detail stays in the log,
            # where the exception chain carries it too.
            _LOGGER.debug("Error communicating with Electra API: %s", exp)
            raise ElectraCommandUncertainError(
                translation_domain=DOMAIN,
                translation_key="communication_failed",
            ) from exp
        except Exception as exp:
            # Not a failure the API answers with, but the write may have landed.
            _LOGGER.exception(
                "Unexpected error writing the state of %s", self.entity_id
            )
            raise ElectraCommandUncertainError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
            ) from exp

        # Only a refusal says the cloud turned the write down.
        if result.outcome is WriteOutcome.UNREADABLE:
            _LOGGER.debug(
                "Unreadable answer for %s: %s", self.entity_id, result.response
            )
            raise ElectraCommandUncertainError(
                translation_domain=DOMAIN,
                translation_key="unreadable_answer",
            )

        if result.outcome is WriteOutcome.REFUSED:
            _LOGGER.debug("Refused answer for %s: %s", self.entity_id, result.response)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_refused",
            )

        self.coordinator.async_command_sent(self._device.mac)
