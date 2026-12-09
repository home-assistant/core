"""Data update coordinators for Intesis Modbus gateways."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Final, override

from intesis_gw_modbus import ErrorState, IntesisSingleUnitGateway, WrongGatewayError
from modbus_connection import ModbusError
from modbus_connection.model import UpdateReport

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN, ISSUE_WRONG_MODEL

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=15)

# What the gateway reports when it has nothing to say about the air conditioner.
# While it starts up, it reads placeholders that look like a state of the unit.
_UNREACHABLE: Final = {
    ErrorState.COMMUNICATION_ERROR: "unit_unreachable",
    ErrorState.INITIALISING: "gateway_initialising",
}

type IntesisConfigEntry = ConfigEntry[IntesisData]


@dataclass(frozen=True, kw_only=True)
class IntesisData:
    """The coordinators of one config entry."""

    gateway: IntesisCoordinator
    unit: IntesisUnitCoordinator


@callback
def async_create_reconfigure_issue(
    hass: HomeAssistant,
    entry: IntesisConfigEntry,
    issue: str,
    placeholders: Mapping[str, str] | None = None,
) -> None:
    """Raise a repair issue that is fixed by reconfiguring the entry."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{issue}_{entry.entry_id}",
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=issue,
        translation_placeholders={"name": entry.title, **(placeholders or {})},
    )


class IntesisCoordinator(DataUpdateCoordinator[UpdateReport]):
    """Poll one gateway and hand its update report to its entities."""

    config_entry: IntesisConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IntesisConfigEntry,
        device: IntesisSingleUnitGateway,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=SCAN_INTERVAL,
        )
        self.last_report: UpdateReport | None = None
        self.device = device
        self._failing: set[str] = set()

    @override
    async def _async_update_data(self) -> UpdateReport:
        # Kept for diagnostics: data only holds the last poll that succeeded
        self.last_report = None
        try:
            report: UpdateReport = await self.device.async_update()
        except WrongGatewayError as err:
            async_create_reconfigure_issue(
                self.hass, self.config_entry, ISSUE_WRONG_MODEL
            )
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="wrong_model"
            ) from err
        except ModbusError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="modbus_error"
            ) from err
        # The gateway answered as the model of the entry
        ir.async_delete_issue(
            self.hass, DOMAIN, f"{ISSUE_WRONG_MODEL}_{self.config_entry.entry_id}"
        )
        self.last_report = report
        if not report.updated:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="no_component_answered"
            ) from ExceptionGroup(
                "every sub-system failed to refresh", list(report.failed.values())
            )
        self._log_component_changes(report)
        return report

    @property
    def device_info(self) -> DeviceInfo:
        """The gateway, which the entry registers when it sets up."""
        return DeviceInfo(identifiers={(DOMAIN, self.config_entry.entry_id)})

    def _log_component_changes(self, report: UpdateReport) -> None:
        """Log a sub-system's first failure and its recovery, once each."""
        for name, cause in report.failed.items():
            if name not in self._failing:
                self._failing.add(name)
                _LOGGER.info(
                    "%s: %s failed to refresh, its entities are unavailable: %s",
                    self.name,
                    name,
                    cause,
                )
        for name in report.updated & self._failing:
            self._failing.discard(name)
            _LOGGER.info("%s: %s is available again", self.name, name)


class IntesisUnitCoordinator(DataUpdateCoordinator[UpdateReport]):
    """Follow the air conditioner behind a gateway.

    The gateway coordinator does the polling. This one passes its report on to
    the entities of the air conditioner, unless the gateway cannot reach it or
    is still starting up.
    """

    config_entry: IntesisConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IntesisConfigEntry,
        gateway: IntesisCoordinator,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{entry.title} air conditioner",
        )
        self.gateway = gateway
        self.device = gateway.device

    @property
    def device_info(self) -> DeviceInfo:
        """The air conditioner, a device of its own behind the gateway."""
        entry = self.config_entry
        return DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_unit")},
            manufacturer=self.device.brand.name,
            translation_key="air_conditioner",
            translation_placeholders={"gateway": entry.title},
            via_device_id=dr.async_get_device_id_by_identifier(
                self.hass,
                (DOMAIN, entry.entry_id),
                config_entry_id=entry.entry_id,
            ),
        )

    @callback
    def async_follow_gateway(self) -> None:
        """Refresh after each poll of the gateway."""
        self.config_entry.async_create_background_task(
            self.hass, self.async_refresh(), f"{DOMAIN}_{self.name}_refresh"
        )

    @override
    async def async_request_refresh(self) -> None:
        """Ask the gateway for a poll, which this coordinator then follows."""
        await self.gateway.async_request_refresh()

    @override
    async def _async_update_data(self) -> UpdateReport:
        if not self.gateway.last_update_success:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN, translation_key="gateway_unavailable"
            ) from self.gateway.last_exception
        error = self.device.error
        if error is not None and error.state in _UNREACHABLE:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN, translation_key=_UNREACHABLE[error.state]
            )
        return self.gateway.data
