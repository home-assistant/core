"""SwitchBot via API integration."""

from asyncio import Lock, gather
from collections.abc import Awaitable, Callable
import contextlib
from dataclasses import dataclass, field
from datetime import datetime
from logging import getLogger
from typing import Any

from aiohttp import web
from switchbot_api import (
    Device,
    Remote,
    SwitchBotAPI,
    SwitchBotAuthenticationError,
    SwitchBotConnectionError,
    SwitchBotDeviceOfflineError,
)
from switchbot_api.vacuum import ROBOT_VACUUM_K11_PRO

from homeassistant.components import cloud, webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_API_TOKEN, CONF_WEBHOOK_ID, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CLOUDHOOK_URL,
    DEVICE_SUPPORT_MAP,
    DOMAIN,
    ENTRY_TITLE,
    MOTION_BRIGHTNESS_REFRESH_INTERVAL,
)
from .coordinator import SwitchBotCoordinator
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema("switchbot_cloud")

_LOGGER = getLogger(__name__)
PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.FAN,
    Platform.HUMIDIFIER,
    Platform.IMAGE,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VACUUM,
]


@dataclass
class SwitchbotDevices:
    """Switchbot devices data."""

    binary_sensors: list[tuple[Device, SwitchBotCoordinator]] = field(
        default_factory=list
    )
    buttons: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)
    climates: list[tuple[Remote | Device, SwitchBotCoordinator]] = field(
        default_factory=list
    )
    covers: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)
    switches: list[tuple[Device | Remote, SwitchBotCoordinator]] = field(
        default_factory=list
    )
    selects: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)
    sensors: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)
    vacuums: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)
    locks: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)
    fans: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)
    lights: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)
    humidifiers: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)
    images: list[tuple[Device, SwitchBotCoordinator]] = field(default_factory=list)


@dataclass
class SwitchbotCloudData:
    """Data to use in platforms."""

    api: SwitchBotAPI
    devices: SwitchbotDevices
    webhook_registered: bool = False


type SwitchbotCloudConfigEntry = ConfigEntry[SwitchbotCloudData]


class _MotionBrightnessRefresher:
    """Queue throttled Motion Sensor brightness refreshes for a config entry."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the refresher."""
        self._hass = hass
        self._pending: dict[SwitchBotCoordinator, dict[str, Any]] = {}
        self._last_refresh: datetime | None = None
        self._unsub: CALLBACK_TYPE | None = None
        self._refreshing = False

    async def async_request(
        self, coordinator: SwitchBotCoordinator, context: dict[str, Any]
    ) -> None:
        """Queue a brightness refresh for a coordinator."""
        self._pending[coordinator] = context
        if self._refreshing or self._unsub is not None:
            return
        if (
            self._last_refresh is not None
            and dt_util.utcnow() - self._last_refresh
            < MOTION_BRIGHTNESS_REFRESH_INTERVAL
        ):
            self._schedule_next()
            return
        await self._async_refresh_next()

    async def _async_handle_scheduled_refresh(self, _now: datetime) -> None:
        """Handle a scheduled brightness refresh."""
        self._unsub = None
        await self._async_refresh_next()

    async def _async_refresh_next(self) -> None:
        """Refresh the least recently queued coordinator."""
        if self._refreshing or not self._pending:
            return
        self._refreshing = True
        coordinator, context = next(iter(self._pending.items()))
        del self._pending[coordinator]
        self._last_refresh = dt_util.utcnow()
        try:
            await coordinator.async_refresh_motion_brightness(context)
        finally:
            self._refreshing = False
            self._schedule_next()

    def _schedule_next(self) -> None:
        """Schedule the next queued refresh once the rate limit allows it."""
        if self._refreshing or self._unsub is not None or not self._pending:
            return
        delay = 0.0
        if self._last_refresh is not None:
            remaining = (
                self._last_refresh
                + MOTION_BRIGHTNESS_REFRESH_INTERVAL
                - dt_util.utcnow()
            )
            delay = max(0.0, remaining.total_seconds())
        self._unsub = async_call_later(
            self._hass, delay, self._async_handle_scheduled_refresh
        )

    def async_stop(self) -> None:
        """Cancel scheduled refreshes and clear pending work."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        self._pending.clear()


async def coordinator_for_device(
    hass: HomeAssistant,
    entry: SwitchbotCloudConfigEntry,
    api: SwitchBotAPI,
    device: Device | Remote,
    coordinators_by_id: dict[str, SwitchBotCoordinator],
    manageable_by_webhook: bool = False,
) -> SwitchBotCoordinator:
    """Instantiate coordinator and adds to list for gathering."""
    coordinator = coordinators_by_id.get(device.device_id)
    if coordinator is None:
        coordinator = SwitchBotCoordinator(
            hass, entry, api, device, manageable_by_webhook
        )
        coordinators_by_id[device.device_id] = coordinator

    if coordinator.data is None:
        await coordinator.async_config_entry_first_refresh()

    return coordinator


async def make_switchbot_devices(
    hass: HomeAssistant,
    entry: SwitchbotCloudConfigEntry,
    api: SwitchBotAPI,
    devices: list[Device | Remote],
    coordinators_by_id: dict[str, SwitchBotCoordinator],
) -> SwitchbotDevices:
    """Make SwitchBot devices."""
    devices_data = SwitchbotDevices()
    await gather(
        *[
            make_device_data(hass, entry, api, device, devices_data, coordinators_by_id)
            for device in devices
        ]
    )
    return devices_data


async def make_device_data(
    hass: HomeAssistant,
    entry: SwitchbotCloudConfigEntry,
    api: SwitchBotAPI,
    device: Device | Remote,
    devices_data: SwitchbotDevices,
    coordinators_by_id: dict[str, SwitchBotCoordinator],
) -> None:
    """Make device data."""
    if isinstance(device, Remote) and device.device_type.endswith("Air Conditioner"):
        coordinator = await coordinator_for_device(
            hass, entry, api, device, coordinators_by_id
        )
        devices_data.climates.append((device, coordinator))
    if isinstance(device, Device) and device.device_type in [
        "K10+",
        "K10+ Pro",
        "Robot Vacuum Cleaner S1",
        "Robot Vacuum Cleaner S1 Plus",
        "K20+ Pro",
        "Robot Vacuum Cleaner K10+ Pro Combo",
        "Robot Vacuum Cleaner S10",
        "Robot Vacuum Cleaner S20",
        "S20",
        "Robot Vacuum Cleaner K11 Plus",
    ]:
        coordinator = await coordinator_for_device(
            hass, entry, api, device, coordinators_by_id, True
        )
        devices_data.vacuums.append((device, coordinator))

    if isinstance(device, Device) and device.device_type == "Bot":
        coordinator = await coordinator_for_device(
            hass, entry, api, device, coordinators_by_id, True
        )
        devices_data.sensors.append((device, coordinator))
        if coordinator.data is not None:
            device_mode = coordinator.data.get("deviceMode")
            match device_mode:
                case "pressMode":
                    devices_data.buttons.append((device, coordinator))
                case "switchMode":
                    devices_data.switches.append((device, coordinator))
                case "customizeMode":
                    devices_data.buttons.append((device, coordinator))
                case _:
                    pass

    if isinstance(device, Device) and device.device_type.startswith("Air Purifier"):
        coordinator = await coordinator_for_device(
            hass, entry, api, device, coordinators_by_id
        )
        devices_data.fans.append((device, coordinator))

    if isinstance(device, Remote):
        coordinator = await coordinator_for_device(
            hass, entry, api, device, coordinators_by_id
        )
        devices_data.switches.append((device, coordinator))

    await make_new_device_data(
        hass, entry, api, device, devices_data, coordinators_by_id
    )


async def make_new_device_data(
    hass: HomeAssistant,
    entry: SwitchbotCloudConfigEntry,
    api: SwitchBotAPI,
    device: Device | Remote,
    devices_data: SwitchbotDevices,
    coordinators_by_id: dict[str, SwitchBotCoordinator],
) -> None:
    """Make device data."""
    if device.device_type not in DEVICE_SUPPORT_MAP:
        return

    default_config = DEVICE_SUPPORT_MAP[device.device_type]
    coordinator = await coordinator_for_device(
        hass,
        entry,
        api,
        device,
        coordinators_by_id,
        manageable_by_webhook=default_config.webhook,
    )

    _platform_list_map: dict[Platform, list] = {
        Platform.BINARY_SENSOR: devices_data.binary_sensors,
        Platform.BUTTON: devices_data.buttons,
        Platform.CLIMATE: devices_data.climates,
        Platform.COVER: devices_data.covers,
        Platform.FAN: devices_data.fans,
        Platform.HUMIDIFIER: devices_data.humidifiers,
        Platform.IMAGE: devices_data.images,
        Platform.LIGHT: devices_data.lights,
        Platform.LOCK: devices_data.locks,
        Platform.SELECT: devices_data.selects,
        Platform.SENSOR: devices_data.sensors,
        Platform.SWITCH: devices_data.switches,
        Platform.VACUUM: devices_data.vacuums,
    }

    for platform in default_config.entity_config:
        target_list = _platform_list_map.get(platform)
        if target_list is None:
            continue
        existing_ids = {item[0].device_id for item in target_list}
        if device.device_id not in existing_ids:
            target_list.append((device, coordinator))


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Switchbot Cloud."""
    async_setup_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: SwitchbotCloudConfigEntry
) -> None:
    """Set up SwitchBot via API from a config entry."""
    token = entry.data[CONF_API_TOKEN]
    secret = entry.data[CONF_API_KEY]
    api = SwitchBotAPI(
        token=token, secret=secret, session=async_get_clientsession(hass)
    )
    try:
        devices = await api.list_devices()
    except SwitchBotAuthenticationError as ex:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="invalid_auth",
        ) from ex
    except SwitchBotConnectionError as ex:
        raise ConfigEntryNotReady from ex
    _LOGGER.debug("Devices: %s", devices)
    coordinators_by_id: dict[str, SwitchBotCoordinator] = {}

    switchbot_devices = await make_switchbot_devices(
        hass, entry, api, devices, coordinators_by_id
    )
    entry.runtime_data = SwitchbotCloudData(api=api, devices=switchbot_devices)

    motion_brightness_refresher = _MotionBrightnessRefresher(hass)
    entry.async_on_unload(motion_brightness_refresher.async_stop)

    # One at a time, so the cloud connecting cannot register a webhook next to
    # the one being registered here
    webhook_lock = Lock()

    async def _async_initialize_webhook() -> None:
        async with webhook_lock:
            await _initialize_webhook(
                hass,
                entry,
                api,
                coordinators_by_id,
                motion_brightness_refresher,
            )

    async def _handle_cloud_connection_change(
        state: cloud.CloudConnectionState,
    ) -> None:
        """Re-register the SwitchBot webhook when the cloud (re)connects.

        On a local-only install the cloud may only become available after this
        entry is set up. When that happens we create (and persist) a cloudhook
        and re-register it with SwitchBot's cloud so push devices work.
        """
        if state is cloud.CloudConnectionState.CLOUD_CONNECTED:
            await _async_initialize_webhook()

    # Listening before the first attempt, so a cloud that connects while the
    # entry is still setting up is not missed
    entry.async_on_unload(
        cloud.async_listen_connection_change(hass, _handle_cloud_connection_change)
    )

    await _async_initialize_webhook()

    # Forwarded last, so a failure above cannot leave the platforms set up for a
    # retry to set up a second time
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: SwitchbotCloudConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

    if CONF_WEBHOOK_ID in entry.data:
        webhook.async_unregister(hass, entry.data[CONF_WEBHOOK_ID])


async def _initialize_webhook(
    hass: HomeAssistant,
    entry: SwitchbotCloudConfigEntry,
    api: SwitchBotAPI,
    coordinators_by_id: dict[str, SwitchBotCoordinator],
    motion_brightness_refresher: _MotionBrightnessRefresher,
) -> None:
    """Initialize webhook if needed."""
    if any(
        coordinator.manageable_by_webhook()
        for coordinator in coordinators_by_id.values()
    ):
        if CONF_WEBHOOK_ID not in entry.data:
            new_data = entry.data.copy()
            if CONF_WEBHOOK_ID not in new_data:
                # create new id and new conf
                new_data[CONF_WEBHOOK_ID] = webhook.async_generate_id()

            hass.config_entries.async_update_entry(entry, data=new_data)

        try:
            webhook_url = await _async_get_webhook_url(hass, entry)
        except NoURLAvailableError:
            _LOGGER.warning(
                "SwitchBot Cloud webhook not configured because no external URL is available"
            )
            return

        webhook_name = ENTRY_TITLE
        if entry.title != ENTRY_TITLE:
            webhook_name = f"{ENTRY_TITLE} {entry.title}"

        webhook.async_unregister(hass, entry.data[CONF_WEBHOOK_ID])
        webhook.async_register(
            hass,
            DOMAIN,
            webhook_name,
            entry.data[CONF_WEBHOOK_ID],
            _create_handle_webhook(coordinators_by_id, motion_brightness_refresher),
        )

        # check if webhook is configured in switchbot cloud

        entry.runtime_data.webhook_registered = False
        try:
            check_webhook_result = None
            with contextlib.suppress(Exception):
                check_webhook_result = await api.get_webook_configuration()

            actual_webhook_urls = (
                check_webhook_result["urls"]
                if check_webhook_result and "urls" in check_webhook_result
                else []
            )
            need_add_webhook = (
                len(actual_webhook_urls) == 0 or webhook_url not in actual_webhook_urls
            )
            need_clean_previous_webhook = (
                len(actual_webhook_urls) > 0 and webhook_url not in actual_webhook_urls
            )

            if need_clean_previous_webhook:
                # it seems is impossible to register multiple webhook.
                # So, if webhook already exists, we delete it
                await api.delete_webhook(actual_webhook_urls[0])
                _LOGGER.debug(
                    "Deleted previous Switchbot cloud webhook url: %s",
                    actual_webhook_urls[0],
                )

            if need_add_webhook:
                # call api for register webhookurl
                await api.setup_webhook(webhook_url)
                _LOGGER.debug(
                    "Registered Switchbot cloud webhook at hass: %s", webhook_url
                )

            _LOGGER.debug("Registered Switchbot cloud webhook at: %s", webhook_url)
            entry.runtime_data.webhook_registered = True
        except SwitchBotDeviceOfflineError as e:
            _LOGGER.error("Failed to connect Switchbot cloud device: %s", e)
        except SwitchBotConnectionError as e:
            _LOGGER.error("Failed to connect Switchbot cloud device: %s", e)


async def _async_get_webhook_url(
    hass: HomeAssistant, entry: SwitchbotCloudConfigEntry
) -> str:
    """Return the URL to register with SwitchBot's cloud for this entry.

    When a Nabu Casa cloud subscription is active we create (and persist) a
    cloudhook and prefer it, so local-only installs without a public
    ``external_url`` can still receive SwitchBot push events. Creating a
    cloudhook requires the cloud connection to be established; when a
    subscription is active but not yet connected, we fall back to the local URL
    and let the connection-change listener create the cloudhook once connected.
    Without a subscription we use the locally generated webhook URL.
    """
    if cloud.async_active_subscription(hass):
        if CONF_CLOUDHOOK_URL in entry.data:
            return str(entry.data[CONF_CLOUDHOOK_URL])
        if cloud.async_is_connected(hass):
            webhook_id = entry.data[CONF_WEBHOOK_ID]
            # The cloud can go away between being asked and being used
            with contextlib.suppress(cloud.CloudNotAvailable):
                cloudhook_url = await cloud.async_get_or_create_cloudhook(
                    hass, webhook_id
                )
                hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_CLOUDHOOK_URL: cloudhook_url}
                )
                _LOGGER.debug("Created SwitchBot Cloud cloudhook: %s", cloudhook_url)
                return cloudhook_url

    return webhook.async_generate_url(
        hass,
        entry.data[CONF_WEBHOOK_ID],
        allow_internal=False,
    )


async def async_remove_entry(
    hass: HomeAssistant, entry: SwitchbotCloudConfigEntry
) -> None:
    """Clean up the cloudhook (if any) when the entry is removed."""
    if CONF_CLOUDHOOK_URL not in entry.data:
        return
    with contextlib.suppress(cloud.CloudNotAvailable):
        await cloud.async_delete_cloudhook(hass, entry.data[CONF_WEBHOOK_ID])
        _LOGGER.debug(
            "Removed SwitchBot Cloud cloudhook (%s)", entry.data[CONF_WEBHOOK_ID]
        )


def _create_handle_webhook(
    coordinators_by_id: dict[str, SwitchBotCoordinator],
    motion_brightness_refresher: _MotionBrightnessRefresher,
) -> Callable[[HomeAssistant, str, web.Request], Awaitable[None]]:
    """Create a webhook handler."""

    async def _internal_handle_webhook(
        hass: HomeAssistant, webhook_id: str, request: web.Request
    ) -> None:
        """Handle webhook callback."""
        if not request.body_exists:
            _LOGGER.debug("Received invalid request from switchbot webhook")
            return

        data = await request.json()
        # Structure validation
        if (
            not isinstance(data, dict)
            or "eventType" not in data
            or data["eventType"] != "changeReport"
            or "eventVersion" not in data
            or data["eventVersion"] != "1"
            or "context" not in data
            or not isinstance(data["context"], dict)
            or "deviceType" not in data["context"]
            or "deviceMac" not in data["context"]
        ):
            _LOGGER.debug("Received invalid data from switchbot webhook %s", repr(data))
            return
        _LOGGER.debug("Received data from switchbot webhook: %s", repr(data))
        device_mac = data["context"]["deviceMac"]

        registered_device_macs = [
            coordinator.data.get("deviceMac") or coordinator.data.get("deviceId")
            for coordinator in coordinators_by_id.values()
            if coordinator.manageable_by_webhook() and coordinator.data is not None
        ]
        if device_mac not in registered_device_macs:
            _LOGGER.debug(
                "Received data for an unregistered webhook entity from SwitchBot Webhook: %s",
                data,
            )
            return
        coordinator = coordinators_by_id[device_mac]
        coordinator.webhook_subscription_listener(True)
        context = data["context"]
        if context["deviceType"] == ROBOT_VACUUM_K11_PRO:
            # Keep the last battery reading when an event only reports activity.
            context = (coordinator.data or {}) | context
        if context["deviceType"] == "WoPresence":
            # The Motion Sensor webhook may carry a stale brightness value.
            # Publish motion immediately with the cached status brightness,
            # then refresh the brightness from the status API, throttled to
            # avoid exhausting the API quota.
            if coordinator.last_brightness is not None:
                context = context | {"brightness": coordinator.last_brightness}
            coordinator.async_set_updated_data(context)
            await motion_brightness_refresher.async_request(coordinator, context)
            return
        coordinator.async_set_updated_data(context)

    return _internal_handle_webhook
