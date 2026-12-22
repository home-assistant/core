"""Provides the Imou DataUpdateCoordinator."""

import asyncio
from collections.abc import Callable, Iterable
from datetime import timedelta
import logging
from typing import override

from pyimouapi.exceptions import ImouException, InvalidAppIdOrSecretException
from pyimouapi.ha_device import ImouHaDevice, ImouHaDeviceManager

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, UPDATE_TIMEOUT, imou_device_identifier

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=120)
_QUOTA_CODE = "OP1013"

type ImouConfigEntry = ConfigEntry[ImouDataUpdateCoordinator]


class ImouDataUpdateCoordinator(DataUpdateCoordinator[None]):
    """Data update coordinator for Imou devices."""

    config_entry: ImouConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        device_manager: ImouHaDeviceManager,
        config_entry: ImouConfigEntry,
    ) -> None:
        """Initialize the Imou data update coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="ImouDataUpdateCoordinator",
            update_interval=SCAN_INTERVAL,
            config_entry=config_entry,
            always_update=True,
        )
        self._device_manager = device_manager
        self.devices_by_key: dict[str, ImouHaDevice] = {}
        self._devices_initialized = False
        self.new_device_callbacks: list[Callable[[list[ImouHaDevice]], None]] = []
        self.open_api_quota_exceeded = False

    @property
    def devices(self) -> list[ImouHaDevice]:
        """Return the list of devices."""
        return list(self.devices_by_key.values())

    @property
    def active_device_keys(self) -> set[str]:
        """Return registry keys for all active devices and multi-channel parents."""
        return set(self.devices_by_key) | _multi_channel_device_ids(
            self.devices_by_key.values()
        )

    @property
    def device_manager(self) -> ImouHaDeviceManager:
        """Return the device manager."""
        return self._device_manager

    @callback
    def register_new_device_callback(
        self, callback_func: Callable[[list[ImouHaDevice]], None]
    ) -> Callable[[], None]:
        """Register a callback for new devices and return an unregister callback."""
        self.new_device_callbacks.append(callback_func)

        @callback
        def remove_callback() -> None:
            self.new_device_callbacks.remove(callback_func)

        return remove_callback

    def get_device(self, device_key: str) -> ImouHaDevice | None:
        """Return the current device for device_key, if still on the account."""
        return self.devices_by_key.get(device_key)

    @callback
    def async_register_devices(self) -> None:
        """Register Imou devices in the device registry, parents before children."""
        device_registry = dr.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        devices = list(self.devices_by_key.values())
        multi_channel_ids = _multi_channel_device_ids(devices)

        synthetic_parents: dict[str, ImouHaDevice] = {}
        for device in devices:
            if device.device_id not in multi_channel_ids:
                continue
            if device.device_id not in synthetic_parents or (
                not synthetic_parents[device.device_id].parent_device_id
                and device.parent_device_id
            ):
                synthetic_parents[device.device_id] = device

        # Register standalone top-level devices first (e.g. gateways) so
        # synthetic parents and accessories can link to them.
        for device in devices:
            if device.device_id in multi_channel_ids or device.parent_device_id:
                continue
            device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={(DOMAIN, imou_device_identifier(device))},
                name=device.channel_name or device.device_name,
                manufacturer=device.manufacturer,
                model=device.model,
                sw_version=device.swversion,
                serial_number=device.device_id,
                via_device_id=None,
            )

        # Register synthetic parents for multi-channel devices (unparented first,
        # then gateway-backed parents linked to their gateway).
        for device_id, device in sorted(
            synthetic_parents.items(),
            key=lambda item: bool(item[1].parent_device_id),
        ):
            via_device_id: str | None = None
            if (
                device.parent_device_id
                and (
                    gateway_key := _gateway_device_key(
                        self.devices_by_key,
                        multi_channel_ids,
                        device.parent_device_id,
                        exclude_key=device_id,
                    )
                )
                and (
                    gateway_entry := device_registry.async_get_device_by_identifier(
                        (DOMAIN, gateway_key), entry_id
                    )
                )
            ):
                via_device_id = gateway_entry.id
            device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={(DOMAIN, device_id)},
                name=device.device_name,
                manufacturer=device.manufacturer,
                model=device.model,
                sw_version=device.swversion,
                serial_number=device_id,
                via_device_id=via_device_id,
            )

        # Register channels under their synthetic parent and single-device
        # accessories under their gateway.
        for device in devices:
            if (
                device.device_id not in multi_channel_ids
                and not device.parent_device_id
            ):
                continue
            if device.channel_id is not None and device.device_id in multi_channel_ids:
                parent_key: str | None = device.device_id
            else:
                parent_key = _gateway_device_key(
                    self.devices_by_key,
                    multi_channel_ids,
                    device.parent_device_id or "",
                    exclude_key=imou_device_identifier(device),
                )
            via_device_id = None
            if parent_key is not None and (
                parent_entry := device_registry.async_get_device_by_identifier(
                    (DOMAIN, parent_key), entry_id
                )
            ):
                via_device_id = parent_entry.id
            device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={(DOMAIN, imou_device_identifier(device))},
                name=device.channel_name or device.device_name,
                manufacturer=device.manufacturer,
                model=device.model,
                sw_version=device.swversion,
                serial_number=device.device_id,
                via_device_id=via_device_id,
            )

        # Clean up persisted synthetic parents for devices that lost channels
        # while Home Assistant was stopped or the entry was unloaded.
        current_device_ids = {device.device_id for device in devices}
        active_keys = set(self.devices_by_key) | multi_channel_ids
        for reg_device in dr.async_entries_for_config_entry(device_registry, entry_id):
            imou_ids = {
                identifier[1]
                for identifier in reg_device.identifiers
                if identifier[0] == DOMAIN
            }
            if (
                imou_ids
                and not imou_ids.intersection(active_keys)
                and imou_ids.intersection(current_device_ids)
            ):
                device_registry.async_remove_device(reg_device.id)

    @override
    async def _async_update_data(self) -> None:
        """Update coordinator data."""
        try:
            async with asyncio.timeout(UPDATE_TIMEOUT):
                fresh_devices = await self._device_manager.async_get_devices()
        except TimeoutError as err:
            self.open_api_quota_exceeded = False
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_timeout",
            ) from err
        except InvalidAppIdOrSecretException as err:
            self.open_api_quota_exceeded = False
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except ImouException as err:
            raise self._update_failed(err, "fetch_devices_failed") from err

        fresh_by_key = {
            imou_device_identifier(device): device for device in fresh_devices
        }
        self._async_add_remove_devices(fresh_by_key)
        devices = list(self.devices_by_key.values())
        if not devices:
            self.open_api_quota_exceeded = False
            return

        try:
            async with asyncio.timeout(UPDATE_TIMEOUT):
                await self._device_manager.async_update_devices_status(devices)
        except TimeoutError as err:
            self.open_api_quota_exceeded = False
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_timeout",
            ) from err
        except InvalidAppIdOrSecretException as err:
            self.open_api_quota_exceeded = False
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except ImouException as err:
            raise self._update_failed(err, "update_devices_failed") from err

        self.open_api_quota_exceeded = False

    def _update_failed(
        self, error: ImouException, translation_key: str
    ) -> UpdateFailed:
        """Record whether this failure is a used-up monthly quota."""
        if _quota_exceeded(error):
            self.open_api_quota_exceeded = True
            translation_key = "quota_exceeded"
        else:
            self.open_api_quota_exceeded = False
        return UpdateFailed(
            translation_domain=DOMAIN,
            translation_key=translation_key,
        )

    def _async_add_remove_devices(self, fresh_by_key: dict[str, ImouHaDevice]) -> None:
        """Add new devices, remove devices no longer in the account.

        This only tracks which devices exist on the account; per-device state
        is updated in place by `async_update_devices_status`, so devices that
        remain on the account keep their existing object and are not replaced.
        """
        if not self._devices_initialized:
            self.devices_by_key = fresh_by_key
            self._devices_initialized = True
            return

        current_keys = set(fresh_by_key)
        known_keys = set(self.devices_by_key)

        metadata_changed = False
        for device_key, existing in self.devices_by_key.items():
            if (fresh := fresh_by_key.get(device_key)) is None:
                continue
            new_parent_id = fresh.parent_device_id or ""
            if (existing.parent_device_id or "") != new_parent_id:
                existing.set_parent_device_id(new_parent_id)
                metadata_changed = True
            if (
                existing.device_name != fresh.device_name
                or existing.channel_name != fresh.channel_name
                or existing.model != fresh.model
                or existing.swversion != fresh.swversion
            ):
                existing.apply_identity(fresh)
                metadata_changed = True

        if current_keys == known_keys and not metadata_changed:
            return

        old_multi_channel_ids = _multi_channel_device_ids(self.devices_by_key.values())
        device_registry = dr.async_get(self.hass)

        if removed_keys := known_keys - current_keys:
            _LOGGER.debug("Removed Imou device(s): %s", ", ".join(removed_keys))
            for device_key in removed_keys:
                del self.devices_by_key[device_key]
                if device := device_registry.async_get_device_by_identifier(
                    (DOMAIN, device_key), self.config_entry.entry_id
                ):
                    device_registry.async_remove_device(device.id)

        new_devices: list[ImouHaDevice] = []
        if new_keys := current_keys - known_keys:
            _LOGGER.debug("New Imou device(s) found: %s", ", ".join(new_keys))
            for device_key in new_keys:
                self.devices_by_key[device_key] = fresh_by_key[device_key]
                new_devices.append(fresh_by_key[device_key])

        new_multi_channel_ids = _multi_channel_device_ids(self.devices_by_key.values())
        for stale_parent_id in (old_multi_channel_ids - new_multi_channel_ids) - set(
            self.devices_by_key
        ):
            if parent := device_registry.async_get_device_by_identifier(
                (DOMAIN, stale_parent_id), self.config_entry.entry_id
            ):
                device_registry.async_remove_device(parent.id)

        self.async_register_devices()

        if new_devices:
            for new_device_callback in self.new_device_callbacks:
                new_device_callback(new_devices)


def _multi_channel_device_ids(devices: Iterable[ImouHaDevice]) -> set[str]:
    """Return account device ids that have more than one channel."""
    channels_by_id: dict[str, set[str]] = {}
    for device in devices:
        if device.channel_id is not None:
            channels_by_id.setdefault(device.device_id, set()).add(device.channel_id)
    return {
        device_id for device_id, channels in channels_by_id.items() if len(channels) > 1
    }


def _gateway_device_key(
    devices_by_key: dict[str, ImouHaDevice],
    multi_channel_ids: set[str],
    parent_id: str,
    *,
    exclude_key: str,
) -> str | None:
    """Return the registry key of a gateway matching parent_id, or None."""
    if not parent_id:
        return None
    if parent_id != exclude_key and (
        parent_id in devices_by_key or parent_id in multi_channel_ids
    ):
        return parent_id
    for candidate_key, candidate in devices_by_key.items():
        if candidate.device_id == parent_id and candidate_key != exclude_key:
            return candidate_key
    return None


def _quota_exceeded(error: ImouException) -> bool:
    """Return True when the Open Platform monthly call limit is used up."""
    return _QUOTA_CODE in error.message
