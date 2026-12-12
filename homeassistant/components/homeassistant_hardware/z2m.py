"""Firmware version of an adapter used by Zigbee2MQTT.

Zigbee2MQTT holds the serial port, so the adapter cannot be probed while it runs.
It does publish what the coordinator reports in its retained `bridge/info` MQTT
message. When a running Zigbee2MQTT app owns the adapter, that version is passed
on like ZHA and OTBR pass on theirs.
"""

import asyncio
from collections.abc import Callable, Collection, Coroutine
import json
import logging
from typing import Any

from homeassistant.components import mqtt
from homeassistant.components.hassio import (
    AddonError,
    HassioNotReadyError,
    get_apps_list,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.start import async_at_started

from .const import Z2M_ADDON_SLUG_REGEX
from .helpers import async_is_firmware_update_in_progress, async_notify_firmware_info
from .util import (
    ApplicationType,
    FirmwareInfo,
    get_z2m_addon_firmware_info,
    get_z2m_addon_manager,
)

_LOGGER = logging.getLogger(__name__)

Z2M_SOURCE_PREFIX = "zigbee2mqtt"
Z2M_DEFAULT_BASE_TOPIC = "zigbee2mqtt"
Z2M_COORDINATOR_TYPE = "EmberZNet"


def parse_ember_version(payload: Any) -> str | None:
    """Return the EmberZNet version of a `bridge/info` payload.

    The format matches what a probe of the adapter returns ("7.4.4.0 build 0").
    """
    if not isinstance(payload, dict):
        return None

    coordinator = payload.get("coordinator")
    if not isinstance(coordinator, dict) or coordinator.get("type") != (
        Z2M_COORDINATOR_TYPE
    ):
        return None

    meta = coordinator.get("meta")
    if not isinstance(meta, dict):
        return None

    parts: list[int] = []
    for key in ("major", "minor", "patch", "special", "build"):
        value = meta.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        parts.append(value)

    major, minor, patch, special, build = parts

    # Zigbee2MQTT reports 0.0.0 before the adapter has answered
    if major == minor == patch == 0:
        return None

    return f"{major}.{minor}.{patch}.{special} build {build}"


def serial_port(payload: Any) -> str | None:
    """Return the serial port a `bridge/info` payload says Zigbee2MQTT uses."""
    if not isinstance(payload, dict):
        return None

    config = payload.get("config")
    serial = config.get("serial") if isinstance(config, dict) else None
    port = serial.get("port") if isinstance(serial, dict) else None

    return port if isinstance(port, str) else None


def base_topic(options: Any) -> str:
    """Return the MQTT base topic of a Zigbee2MQTT app from its options."""
    mqtt_options = options.get("mqtt") if isinstance(options, dict) else None
    topic = mqtt_options.get("base_topic") if isinstance(mqtt_options, dict) else None

    if isinstance(topic, str) and topic.strip("/"):
        return topic.strip("/")

    return Z2M_DEFAULT_BASE_TOPIC


async def _async_z2m_owners(hass: HomeAssistant, device: str) -> list[FirmwareInfo]:
    """Return the Zigbee2MQTT apps that use the device.

    Only the Zigbee2MQTT apps are asked, not the integrations (ZHA, OTBR)
    that may own other adapters.
    """
    if not is_hassio(hass):
        return []

    try:
        apps = get_apps_list(hass)
    except HassioNotReadyError:
        return []

    owners: list[FirmwareInfo] = []
    for app in apps:
        slug = app.get("slug")
        if not isinstance(slug, str) or Z2M_ADDON_SLUG_REGEX.fullmatch(slug) is None:
            continue

        info = await get_z2m_addon_firmware_info(
            hass, get_z2m_addon_manager(hass, slug)
        )
        if info is not None and info.device == device:
            owners.append(info)

    return owners


async def _async_base_topics(hass: HomeAssistant, device: str) -> dict[str, set[str]]:
    """Return the base topics of the Zigbee2MQTT apps that use the device.

    Each topic maps to the slugs of the apps that publish on it.
    """
    topics: dict[str, set[str]] = {}

    for info in await _async_z2m_owners(hass, device):
        for owner in info.owners:
            if (slug := getattr(owner, "slug", None)) is None:
                continue

            try:
                addon_info = await get_z2m_addon_manager(
                    hass, slug
                ).async_get_addon_info()
            except AddonError:
                continue

            topics.setdefault(base_topic(addon_info.options), set()).add(slug)

    return topics


async def async_handle_bridge_info(
    hass: HomeAssistant,
    device: str,
    raw_payload: str | bytes | bytearray,
    known_version: str | None = None,
    *,
    slugs: Collection[str] | None = None,
) -> str | None:
    """Pass on the firmware version of a `bridge/info` message for the device.

    Returns the version that was passed on. A version equal to known_version
    is not passed on again. With slugs, the message is only used if one of
    those apps (the ones publishing on its topic) is running.
    """
    try:
        payload = json.loads(raw_payload)
    except TypeError, ValueError:
        return None

    if (version := parse_ember_version(payload)) is None or version == known_version:
        return None

    # Another Zigbee2MQTT instance on the same broker may use another adapter
    if (port := serial_port(payload)) is not None and port != device:
        return None

    owner = None
    for info in await _async_z2m_owners(hass, device):
        if slugs is not None and not any(
            getattr(app, "slug", None) in slugs for app in info.owners
        ):
            continue
        if await info.is_running(hass):
            owner = info
            break

    if owner is None:
        return None

    # During a flash the flasher reports the new version itself. Checked
    # after the awaits above, as a flash may have started meanwhile.
    if async_is_firmware_update_in_progress(hass, device):
        return None

    _LOGGER.debug("Zigbee2MQTT reports firmware %s on %s", version, device)
    await async_notify_firmware_info(
        hass,
        Z2M_SOURCE_PREFIX,
        FirmwareInfo(
            device=device,
            firmware_type=ApplicationType.EZSP,
            firmware_version=version,
            source=owner.source,
            owners=owner.owners,
        ),
    )
    return version


@callback
def async_track_z2m_firmware_info(hass: HomeAssistant, device: str) -> CALLBACK_TYPE:
    """Follow the firmware version Zigbee2MQTT reports for the device.

    Returns a function that stops following.
    """
    unsubscribes: list[Callable[[], None]] = []
    stopped = False
    last_version: str | None = None
    # MQTT runs each message in its own task: handle them one at a time, in
    # the order they arrived, so a version is passed on once and never
    # replaced by an older message that finished later
    lock = asyncio.Lock()
    handlers: set[asyncio.Task[Any]] = set()

    async def _async_start(hass: HomeAssistant) -> None:
        """Subscribe once Home Assistant has started."""
        if not hass.config_entries.async_entries(mqtt.DOMAIN):
            return

        if not (topics := await _async_base_topics(hass, device)):
            return

        if not await mqtt.async_wait_for_mqtt_client(hass):
            return

        def _message_handler(
            slugs: set[str],
        ) -> Callable[[mqtt.ReceiveMessage], Coroutine[Any, Any, None]]:
            """Return the handler of the messages on the topic of these apps."""

            async def _async_message(msg: mqtt.ReceiveMessage) -> None:
                nonlocal last_version
                if msg.payload == "" or stopped:
                    return
                # Cancelled when the tracker stops, so nothing is passed on
                # for a device that is no longer followed
                if (task := asyncio.current_task()) is not None:
                    handlers.add(task)
                try:
                    async with lock:
                        # Zigbee2MQTT publishes this message again on every change
                        try:
                            version = await async_handle_bridge_info(
                                hass, device, msg.payload, last_version, slugs=slugs
                            )
                        except Exception:
                            _LOGGER.exception("Cannot use the Zigbee2MQTT bridge info")
                            return
                        if version is not None:
                            last_version = version
                finally:
                    handlers.discard(task)

            return _async_message

        for topic, slugs in sorted(topics.items()):
            if stopped:
                return
            unsubscribes.append(
                await mqtt.async_subscribe(
                    hass, f"{topic}/bridge/info", _message_handler(slugs)
                )
            )

    cancel_start = async_at_started(hass, _async_start)

    @callback
    def _async_stop() -> None:
        nonlocal stopped
        stopped = True
        cancel_start()
        while unsubscribes:
            unsubscribes.pop()()
        for task in handlers:
            task.cancel()

    return _async_stop
