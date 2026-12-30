"""Home Assistant Hardware firmware utilities."""

from homeassistant.components.homeassistant_hardware.util import (
    ApplicationType,
    FirmwareInfo,
    OwningIntegration,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .helpers import get_zha_gateway

# Radio types with a firmware type known to the hardware integrations
RADIO_TYPE_FIRMWARE = {
    "ezsp": ApplicationType.EZSP,
    "ziggurat": ApplicationType.SPINEL_ZIGGURAT,
}


@callback
def get_firmware_info(
    hass: HomeAssistant, config_entry: ConfigEntry
) -> FirmwareInfo | None:
    """Return firmware information for the ZHA instance, synchronously."""

    firmware_type = RADIO_TYPE_FIRMWARE.get(config_entry.data.get("radio_type", ""))
    if firmware_type is None:
        return None

    if (device := config_entry.data.get("device", {}).get("path")) is None:
        return None

    try:
        gateway = get_zha_gateway(hass)
    except ValueError:
        firmware_version = None
    else:
        firmware_version = gateway.state.node_info.version

    return FirmwareInfo(
        device=device,
        firmware_type=firmware_type,
        firmware_version=firmware_version,
        source=DOMAIN,
        owners=[OwningIntegration(config_entry_id=config_entry.entry_id)],
    )
