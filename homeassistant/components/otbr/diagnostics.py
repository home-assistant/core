"""Diagnostics support for the OpenThread Border Router integration."""

from typing import Any, cast

from python_otbr_api import tlv_parser
from python_otbr_api.tlv_parser import MeshcopTLVType

from homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon import (
    is_multiprotocol_url,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .types import OTBRConfigEntry
from .util import Dataset, get_dataset_channel


def _active_dataset_info(dataset: Dataset) -> dict[str, Any]:
    """Return the diagnostics of an active dataset."""
    # Network name, PAN IDs, mesh local prefix and keys are omitted on purpose
    active_timestamp = cast(
        tlv_parser.Timestamp | None, dataset.get(MeshcopTLVType.ACTIVETIMESTAMP)
    )
    channel_mask = dataset.get(MeshcopTLVType.CHANNELMASK)
    security_policy = dataset.get(MeshcopTLVType.SECURITYPOLICY)
    return {
        "active_timestamp": (
            {
                "authoritative": active_timestamp.authoritative,
                "seconds": active_timestamp.seconds,
                "ticks": active_timestamp.ticks,
            }
            if active_timestamp
            else None
        ),
        "channel": get_dataset_channel(dataset),
        "channel_mask": channel_mask.data.hex() if channel_mask else None,
        "security_policy": security_policy.data.hex() if security_policy else None,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: OTBRConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    otbrdata = entry.runtime_data
    active_dataset_info: dict[str, Any] | None
    try:
        active_dataset = await otbrdata.get_active_dataset()
    except HomeAssistantError as err:
        active_dataset_info = {"error": str(err)}
    else:
        active_dataset_info = (
            _active_dataset_info(active_dataset) if active_dataset is not None else None
        )
    coprocessor_version: str | None
    try:
        coprocessor_version = await otbrdata.get_coprocessor_version()
    except HomeAssistantError:
        coprocessor_version = None
    return {
        "multiprotocol": is_multiprotocol_url(otbrdata.url),
        "api_version": await otbrdata.api.get_api_version(),
        "coprocessor_version": coprocessor_version,
        "active_dataset": active_dataset_info,
        "pending_dataset": await otbrdata.get_pending_dataset_tlvs() is not None,
    }
