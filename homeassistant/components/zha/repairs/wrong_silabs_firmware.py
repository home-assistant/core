"""ZHA repairs for common environmental and device problems."""

import enum
import logging

from homeassistant.components.homeassistant_connect_zbt2 import (
    hardware as connect_zbt2_hardware,
)
from homeassistant.components.homeassistant_hardware.util import (
    ApplicationType,
    probe_silabs_firmware_type,
)
from homeassistant.components.homeassistant_sky_connect import (
    hardware as skyconnect_hardware,
)
from homeassistant.components.homeassistant_yellow import (
    RADIO_DEVICE as YELLOW_RADIO_DEVICE,
    hardware as yellow_hardware,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from ..const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class AlreadyRunningEZSP(Exception):
    """The device is already running EZSP firmware."""


class HardwareType(enum.StrEnum):
    """Detected Zigbee hardware type."""

    SKYCONNECT = "skyconnect"
    CONNECT_ZBT2 = "connect_zbt2"
    YELLOW = "yellow"
    OTHER = "other"


ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED = "wrong_silabs_firmware_installed"


def _detect_radio_hardware(hass: HomeAssistant, device: str) -> HardwareType:
    """Identify the radio hardware with the given serial port."""
    try:
        yellow_hardware.async_info(hass)
    except HomeAssistantError:
        pass
    else:
        if device == YELLOW_RADIO_DEVICE:
            return HardwareType.YELLOW

    for hardware, hardware_type in (
        (skyconnect_hardware, HardwareType.SKYCONNECT),
        (connect_zbt2_hardware, HardwareType.CONNECT_ZBT2),
    ):
        try:
            info = hardware.async_info(hass)
        except HomeAssistantError:
            continue

        for hardware_info in info:
            for entry_id in hardware_info.config_entries or []:
                entry = hass.config_entries.async_get_entry(entry_id)

                if entry is not None and entry.data["device"] == device:
                    return hardware_type

    return HardwareType.OTHER


async def warn_on_wrong_silabs_firmware(
    hass: HomeAssistant, device: str, config_entry_id: str | None = None
) -> bool:
    """Create a repair issue if the wrong type of SiLabs firmware is detected."""
    # Only consider actual serial ports
    if device.startswith("socket://"):
        return False

    app_type = await probe_silabs_firmware_type(
        hass,
        device,
        application_probe_methods=[
            (ApplicationType.GECKO_BOOTLOADER, 115200),
            (ApplicationType.EZSP, 115200),
            (ApplicationType.EZSP, 460800),
            (ApplicationType.SPINEL, 460800),
            (ApplicationType.CPC, 460800),
            (ApplicationType.CPC, 230400),
            (ApplicationType.CPC, 115200),
            (ApplicationType.ROUTER, 115200),
        ],
    )

    if app_type is None:
        # Failed to probe, we can't tell if the wrong firmware is installed
        return False

    if app_type == ApplicationType.EZSP:
        # If connecting fails but we somehow probe EZSP (e.g. stuck in bootloader),
        # reconnect, it should work
        raise AlreadyRunningEZSP

    if app_type == ApplicationType.SPINEL_ZIGGURAT:
        # ZHA uses this firmware through the Ziggurat radio type
        return False

    # The entry may have been removed or disabled while probing, issues linked to
    # disabled entries are hidden
    if config_entry_id is not None and (
        (entry := hass.config_entries.async_get_entry(config_entry_id)) is None
        or entry.disabled_by is not None
    ):
        config_entry_id = None

    hardware_type = _detect_radio_hardware(hass, device)
    ir.async_create_issue(
        hass,
        domain=DOMAIN,
        issue_id=ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
        config_entry_id=config_entry_id,
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=(
            ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED
            + ("_nabucasa" if hardware_type != HardwareType.OTHER else "_other")
        ),
        translation_placeholders={"firmware_type": app_type.name},
    )

    return True
