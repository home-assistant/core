"""Helper functions for the Broadlink integration."""

from base64 import b64decode
from typing import Any

from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN

# Where an RM4 pro was measured receiving, in Hz. Narrower than where it
# sends: nothing was heard between 431 and 433.42 MHz.
RM4_PRO_RF_LEARN_RANGES: list[tuple[int, int]] = [
    (305_000_000, 335_000_000),
    (433_420_000, 438_000_000),
]


def data_packet(value: Any) -> bytes:
    """Decode a data packet given for a Broadlink remote."""
    value = cv.string(value)
    extra = len(value) % 4
    if extra > 0:
        value = value + ("=" * (4 - extra))
    return b64decode(value)


def mac_address(mac: Any) -> bytes:
    """Validate and convert a MAC address to bytes."""
    mac = cv.string(mac)
    if len(mac) == 17:
        mac = "".join(mac[i : i + 2] for i in range(0, 17, 3))
    elif len(mac) == 14:
        mac = "".join(mac[i : i + 4] for i in range(0, 14, 5))
    elif len(mac) != 12:
        raise ValueError("Invalid MAC address")
    return bytes.fromhex(mac)


def format_mac(mac: bytes) -> str:
    """Format a MAC address."""
    return ":".join([format(octet, "02x") for octet in mac])


def import_device(hass: HomeAssistant, host: str) -> None:
    """Create a config flow for a device."""
    configured_hosts = {
        entry.data.get(CONF_HOST) for entry in hass.config_entries.async_entries(DOMAIN)
    }

    if host not in configured_hosts:
        task = hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IMPORT},
            data={CONF_HOST: host},
        )
        hass.async_create_task(task)


def validate_rf_learn_frequency(frequency: float) -> None:
    """Raise if an RM4 pro can't learn RF codes on this frequency in MHz."""
    if any(
        low <= round(frequency * 1_000_000) <= high
        for low, high in RM4_PRO_RF_LEARN_RANGES
    ):
        return
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="rf_learn_frequency_not_supported",
        translation_placeholders={
            "frequency": f"{frequency:g}",
            "ranges": ", ".join(
                f"{low / 1_000_000:g}-{high / 1_000_000:g} MHz"
                for low, high in RM4_PRO_RF_LEARN_RANGES
            ),
        },
    )
