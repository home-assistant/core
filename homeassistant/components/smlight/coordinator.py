"""DataUpdateCoordinator for Smlight."""

from abc import abstractmethod
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, override

from pysmlight import Api2, Info, Sensors
from pysmlight.const import Settings, SettingsProp
from pysmlight.exceptions import SmlightAuthError, SmlightConnectionError
from pysmlight.models import AmbilightPayload, FirmwareList

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.issue_registry import IssueSeverity
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    ATTR_MANUFACTURER,
    DOMAIN,
    LOGGER,
    SCAN_FIRMWARE_INTERVAL,
    SCAN_INTERVAL,
)


@dataclass(kw_only=True)
class SmlightData:
    """Coordinator data class."""

    data: SmDataUpdateCoordinator
    firmware: SmFirmwareUpdateCoordinator


@dataclass
class SmData:
    """SMLIGHT data stored in the DataUpdateCoordinator."""

    sensors: Sensors
    info: Info


@dataclass
class SmFwData:
    """SMLIGHT firmware data stored in the FirmwareUpdateCoordinator."""

    info: Info
    esp_firmware: FirmwareList
    zb_firmware: list[FirmwareList]


type SmConfigEntry = ConfigEntry[SmlightData]


def base_device_info(info: Info, host: str) -> DeviceInfo:
    """Return device registry information."""
    return DeviceInfo(
        configuration_url=f"http://{host}",
        connections={(CONNECTION_NETWORK_MAC, str(info.MAC))},
        manufacturer=ATTR_MANUFACTURER,
        model=info.model,
        sw_version=f"core: {info.sw_version} / zigbee: {info.zb_version}",
    )


class SmBaseDataUpdateCoordinator[_DataT](DataUpdateCoordinator[_DataT]):
    """Base Coordinator for SMLIGHT."""

    config_entry: SmConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: SmConfigEntry, client: Api2
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{config_entry.data[CONF_HOST]}",
            update_interval=SCAN_INTERVAL,
        )

        self.client = client
        self.unique_id: str | None = None
        self.legacy_api: int = 0

    def _verify_device(self, info: Info) -> None:
        """Raise if another device answers at the configured host."""
        if (found := format_mac(info.MAC)) != self.config_entry.unique_id:
            if self.config_entry.state is ConfigEntryState.LOADED:
                # Unload everything and let setup retry until the device is back.
                self.hass.config_entries.async_schedule_reload(
                    self.config_entry.entry_id
                )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="unexpected_device",
                translation_placeholders={
                    "host": self.config_entry.data[CONF_HOST],
                    "expected": str(self.config_entry.unique_id),
                    "found": found,
                },
            )

    @override
    async def _async_setup(self) -> None:
        """Authenticate if needed during initial setup."""
        try:
            if (
                CONF_USERNAME in self.config_entry.data
                and CONF_PASSWORD in self.config_entry.data
            ):
                await self.client.authenticate(
                    self.config_entry.data[CONF_USERNAME],
                    self.config_entry.data[CONF_PASSWORD],
                )
            elif await self.client.check_auth_needed():
                raise ConfigEntryAuthFailed

            info = await self.client.get_info()
        except SmlightAuthError as err:
            raise ConfigEntryAuthFailed from err

        self._verify_device(info)
        self.unique_id = format_mac(info.MAC)
        self.legacy_api = info.legacy_api

        issue_id = f"unsupported_firmware_{self.config_entry.entry_id}"
        if info.legacy_api == 2:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                is_persistent=False,
                learn_more_url="https://smlight.tech/flasher/#SLZB-06",
                severity=IssueSeverity.ERROR,
                translation_key="unsupported_firmware",
                translation_placeholders={"name": self.config_entry.title},
                config_entry_id=self.config_entry.entry_id,
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    @override
    async def _async_update_data(self) -> _DataT:
        try:
            return await self._internal_update_data()
        except SmlightAuthError as err:
            raise ConfigEntryAuthFailed from err

        except SmlightConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect_device",
                translation_placeholders={"error": str(err)},
            ) from err

    @abstractmethod
    async def _internal_update_data(self) -> _DataT:
        """Update coordinator data."""

    async def async_execute_command(
        self,
        command: Callable[..., Coroutine[Any, Any, Any]],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """Execute an API command and handle connection errors."""
        try:
            return await command(*args, **kwargs)
        except SmlightAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except SmlightConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect_device",
                translation_placeholders={"error": str(err)},
            ) from err


class SmDataUpdateCoordinator(SmBaseDataUpdateCoordinator[SmData]):
    """Class to manage fetching SMLIGHT sensor data."""

    def _async_push_updated(self) -> None:
        """Update listeners after a pushed change."""
        if not self.last_update_success:
            # A push does not prove which device answers, so poll it to recover.
            self.config_entry.async_create_task(self.hass, self.async_request_refresh())
        self.async_update_listeners()

    def update_setting(self, setting: Settings, value: bool | int) -> None:
        """Update the sensor value from event."""

        prop = SettingsProp[setting.name].value
        setattr(self.data.sensors, prop, value)

        self._async_push_updated()

    def update_ambilight(self, changes: dict) -> None:
        """Update the ambilight state from event."""
        for key in ("ultLedColor", "ultLedColor2"):
            if isinstance(color := changes.get(key), int):
                changes[key] = f"#{color:06x}"
        self.data.sensors.ambilight = AmbilightPayload(**changes)
        self._async_push_updated()

    @override
    async def _internal_update_data(self) -> SmData:
        """Fetch sensor data from the SMLIGHT device."""
        info = await self.client.get_info()
        self._verify_device(info)

        sensors = Sensors()
        if not self.legacy_api:
            sensors = await self.client.get_sensors()

        return SmData(sensors=sensors, info=info)


class SmFirmwareUpdateCoordinator(SmBaseDataUpdateCoordinator[SmFwData]):
    """Class to manage fetching SMLIGHT firmware update data from cloud."""

    def __init__(
        self, hass: HomeAssistant, config_entry: SmConfigEntry, client: Api2
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, config_entry, client)

        self.update_interval = SCAN_FIRMWARE_INTERVAL
        # only one update can run at a time (core or zibgee)
        self.in_progress = False

    @override
    async def _internal_update_data(self) -> SmFwData:
        """Fetch data from the SMLIGHT device."""
        info = await self.client.get_info()
        self._verify_device(info)

        # Defer cloud discovery until the platforms have loaded.
        if (data := self.data_or_none) is None:
            return SmFwData(info=info, esp_firmware=[], zb_firmware=[])

        if self.in_progress:
            return SmFwData(
                info=info,
                esp_firmware=data.esp_firmware,
                zb_firmware=data.zb_firmware,
            )

        esp_firmware: FirmwareList = []
        zb_firmware: list[FirmwareList] = []
        channel = info.sel_fw_channel or info.fw_channel

        try:
            esp_firmware = await self.client.get_firmware_version(
                channel, device=info.model
            )
            zb_firmware.extend(
                [
                    await self.client.get_firmware_version(
                        channel,
                        device=info.model,
                        mode="zigbee",
                        zb_type=r.zb_type,
                        idx=idx,
                    )
                    if r.zb_type != -1
                    else []
                    for idx, r in enumerate(info.radios)
                ]
            )

        except SmlightConnectionError as err:
            LOGGER.error("Error fetching firmware catalog for %s: %s", self.name, err)

        return SmFwData(
            info=info,
            esp_firmware=esp_firmware,
            zb_firmware=zb_firmware,
        )
