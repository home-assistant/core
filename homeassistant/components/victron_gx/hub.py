"""Main Hub class."""

from collections.abc import Callable
import logging
from typing import TYPE_CHECKING, Any

from victron_mqtt import (
    UPDATE_FREQUENCY_AUTO,
    AuthenticationError,
    CannotConnectError,
    Device as VictronVenusDevice,
    FirmwareUpdateInfo,
    FirmwareUpdateState,
    Hub as VictronVenusHub,
    Metric as VictronVenusMetric,
    MetricKind,
    MetricType,
    OperationMode,
    ValueType,
    VictronEnum,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.redact import async_redact_data
from homeassistant.helpers.storage import STORAGE_DIR

from .const import CONF_INSTALLATION_ID, DOMAIN

_LOGGER = logging.getLogger(__name__)

TO_REDACT = {CONF_USERNAME, CONF_PASSWORD}

type VictronGxConfigEntry = ConfigEntry[Hub]

type NewMetricCallback = Callable[
    [VictronVenusDevice, VictronVenusMetric, dr.DeviceInfo, str], None
]
type FirmwareUpdateCallback = Callable[[FirmwareUpdateInfo], None]


def checkpoint_path(hass: HomeAssistant, entry_id: str) -> str:
    """Return the energy checkpoint path for a config entry."""
    return hass.config.path(STORAGE_DIR, DOMAIN, f"{entry_id}.json")


class Hub:
    """Victron MQTT Hub for managing communication and sensors."""

    def __init__(self, hass: HomeAssistant, entry: VictronGxConfigEntry) -> None:
        """Initialize Victron MQTT Hub.

        Args:
            hass: Home Assistant instance
            entry: ConfigEntry containing configuration

        """

        _LOGGER.debug(
            "Initializing hub. ConfigEntry: %s, data: %s",
            entry,
            async_redact_data({**entry.data, **entry.options}, TO_REDACT),
        )
        config = {**entry.data, **entry.options}
        self.hass = hass
        self.host = config[CONF_HOST]
        self._config_entry_id = entry.entry_id
        self._device_registry = dr.async_get(hass)

        self._hub = VictronVenusHub(
            host=self.host,
            port=config.get(CONF_PORT, 1883),
            username=config.get(CONF_USERNAME) or None,
            password=config.get(CONF_PASSWORD) or None,
            use_ssl=config.get(CONF_SSL, False),
            installation_id=config.get(CONF_INSTALLATION_ID) or None,
            operation_mode=OperationMode.FULL,
            update_frequency_seconds=UPDATE_FREQUENCY_AUTO,
            checkpoint_path=checkpoint_path(hass, entry.entry_id),
        )
        self._hub.on_new_metric = self._on_new_metric
        self._hub.on_firmware_update = self._on_firmware_update
        self.new_metric_callbacks: dict[MetricKind, NewMetricCallback] = {}
        self._firmware_update_callback: FirmwareUpdateCallback | None = None

    async def start(self) -> None:
        """Start the Victron MQTT hub."""
        _LOGGER.info("Starting hub")
        try:
            await self._hub.connect()
            self._hub.check_firmware_update()
        except AuthenticationError as auth_error:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="authentication_failed",
                translation_placeholders={"host": self.host},
            ) from auth_error
        except CannotConnectError as connect_error:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"host": self.host},
            ) from connect_error

    async def stop(self) -> None:
        """Stop the Victron MQTT hub."""
        _LOGGER.info("Stopping hub")
        try:
            await self._hub.disconnect()
        except Exception as err:
            _LOGGER.warning(
                "Ignoring error while disconnecting from hub %s during shutdown",
                self.host,
                exc_info=err,
            )

    @property
    def firmware_update_info(self) -> FirmwareUpdateInfo | None:
        """Return the library's current firmware update snapshot."""
        return self._hub.firmware_update_info

    def register_firmware_update_callback(
        self, firmware_update_callback: FirmwareUpdateCallback
    ) -> None:
        """Register the firmware update callback."""
        self._firmware_update_callback = firmware_update_callback

    def unregister_firmware_update_callback(self) -> None:
        """Unregister the firmware update callback."""
        self._firmware_update_callback = None

    async def install_firmware_update(
        self, progress_callback: Callable[[int], None] | None = None
    ) -> None:
        """Install available firmware using the library lifecycle handler."""
        await self._hub.install_firmware_update(progress_callback)

    def _on_firmware_update(
        self, hub: VictronVenusHub, info: FirmwareUpdateInfo
    ) -> None:
        """Handle updated firmware information."""
        # Transient checks must not clear Home Assistant's skipped version.
        if info.state in {
            FirmwareUpdateState.CHECKING,
            FirmwareUpdateState.ERROR_DURING_CHECK,
        }:
            return
        if self._firmware_update_callback is not None:
            self._firmware_update_callback(info)

    def _on_new_metric(
        self,
        hub: VictronVenusHub,
        device: VictronVenusDevice,
        metric: VictronVenusMetric,
    ) -> None:
        if metric.value_type is ValueType.JSON:
            _LOGGER.debug(
                "Skipping entity creation for JSON metric: %s", metric.unique_id
            )
            return

        _LOGGER.debug("New metric received. Device: %s, Metric: %s", device, metric)
        if TYPE_CHECKING:
            assert hub.installation_id is not None
        device_info = Hub._map_device_info(device, hub.installation_id)
        if device.parent_device is not None:
            device_info.via_device_id = self._ensure_device_registered(
                device.parent_device, hub.installation_id
            )
        callback = self.new_metric_callbacks.get(metric.metric_kind)
        if callback is not None:
            callback(device, metric, device_info, hub.installation_id)

    def _ensure_device_registered(
        self, device: VictronVenusDevice, installation_id: str
    ) -> str:
        """Register a device and its ancestors (parents first), returning its id.

        Devices are discovered lazily as their metrics arrive, so a child's parent
        may not be in the registry yet; registering the ancestor chain here lets
        children link to it via via_device_id instead of the deprecated via_device.
        """
        device_info = Hub._map_device_info(device, installation_id)
        if device.parent_device is not None:
            device_info.via_device_id = self._ensure_device_registered(
                device.parent_device, installation_id
            )
        device_entry = self._device_registry.async_get_or_create_from_info(
            config_entry_id=self._config_entry_id,
            device_info=device_info,
        )
        return device_entry.id

    @staticmethod
    def _map_device_info(
        device: VictronVenusDevice, installation_id: str
    ) -> dr.DeviceInfo:
        return dr.DeviceInfo(
            identifiers={(DOMAIN, f"{installation_id}_{device.unique_id}")},
            manufacturer=(
                device.manufacturer
                if device.manufacturer is not None
                else "Victron Energy"
            ),
            name=device.name,
            model=device.model,
            serial_number=device.serial_number,
        )

    def is_device_connected(self, device_identifiers: set[tuple[str, str]]) -> bool:
        """Check if a device is currently known to the hub."""
        known_devices = self._hub.devices
        return any(
            identifier[1].removeprefix(f"{self._hub.installation_id}_") in known_devices
            for identifier in device_identifiers
            if identifier[0] == DOMAIN
        )

    def get_diagnostics_data(self) -> dict[str, Any]:
        """Return diagnostics data for the hub's device and entity tree."""
        return {
            device_id: {
                "name": device.name,
                "model": device.model,
                "manufacturer": device.manufacturer,
                "firmware_version": device.firmware_version,
                "device_type": device.device_type.string,
                "metrics": {
                    metric.short_id: {
                        "name": metric.name,
                        "value": "**REDACTED**"
                        if metric.metric_type is MetricType.LOCATION
                        else metric.value
                        if not isinstance(metric.value, VictronEnum)
                        else metric.value.id,
                        "unit": metric.unit_of_measurement,
                        "kind": metric.metric_kind.name,
                        "type": metric.metric_type.name,
                    }
                    for metric in device.metrics
                },
            }
            for device_id, device in self._hub.devices.items()
        }

    def register_new_metric_callback(
        self, kind: MetricKind, new_metric_callback: NewMetricCallback
    ) -> None:
        """Register a callback to handle a new specific metric kind."""
        _LOGGER.debug("Registering NewMetricCallback. kind: %s", kind)
        self.new_metric_callbacks[kind] = new_metric_callback

    def unregister_all_new_metric_callbacks(self) -> None:
        """Unregister all callbacks to handle new metrics for all metric kinds."""
        _LOGGER.debug("Unregistering NewMetricCallback")
        self.new_metric_callbacks.clear()
