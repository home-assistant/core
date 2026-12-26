"""Provide diagnostics for Matter."""

from copy import deepcopy
from typing import Any

from chip.clusters import Objects
from matter_server.common.helpers.util import dataclass_to_dict, parse_attribute_path

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .helpers import MatterConfigEntry, get_matter, get_node_from_device_entry

ATTRIBUTES_TO_REDACT = {
    Objects.BasicInformation.Attributes.NodeLabel,
    Objects.BasicInformation.Attributes.Location,
    Objects.BasicInformation.Attributes.SerialNumber,
    Objects.BasicInformation.Attributes.UniqueID,
    Objects.BridgedDeviceBasicInformation.Attributes.NodeLabel,
    Objects.BridgedDeviceBasicInformation.Attributes.SerialNumber,
    Objects.BridgedDeviceBasicInformation.Attributes.UniqueID,
    Objects.GeneralDiagnostics.Attributes.NetworkInterfaces,
    Objects.MeterIdentification.Attributes.PointOfDelivery,
    Objects.MeterIdentification.Attributes.MeterSerialNumber,
    Objects.NetworkCommissioning.Attributes.Networks,
    Objects.NetworkCommissioning.Attributes.LastNetworkID,
    Objects.ThreadNetworkDiagnostics.Attributes.NetworkName,
    Objects.ThreadNetworkDiagnostics.Attributes.PanId,
    Objects.ThreadNetworkDiagnostics.Attributes.ExtendedPanId,
    Objects.ThreadNetworkDiagnostics.Attributes.MeshLocalPrefix,
    Objects.WiFiNetworkDiagnostics.Attributes.Bssid,
}
SERVER_INFO_TO_REDACT = {"wifi_ssid"}


def redact_matter_attributes(node_data: dict[str, Any]) -> dict[str, Any]:
    """Redact Matter cluster attribute."""
    redacted = deepcopy(node_data)
    for attribute_to_redact in ATTRIBUTES_TO_REDACT:
        for attribute_path, value in redacted["attributes"].items():
            # Empty values are kept as they reveal nothing and help debugging
            if value is None or (isinstance(value, str | list) and not value):
                continue
            _, cluster_id, attribute_id = parse_attribute_path(attribute_path)
            if cluster_id != attribute_to_redact.cluster_id:
                continue
            if attribute_id != attribute_to_redact.attribute_id:
                continue
            redacted["attributes"][attribute_path] = REDACTED

    return redacted


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: MatterConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    matter = get_matter(hass)
    server_diagnostics = await matter.matter_client.get_diagnostics()
    data = dataclass_to_dict(server_diagnostics)
    data["info"] = async_redact_data(data["info"], SERVER_INFO_TO_REDACT)
    nodes = [redact_matter_attributes(node_data) for node_data in data["nodes"]]
    data["nodes"] = nodes

    return {"server": data}


async def async_get_device_diagnostics(
    hass: HomeAssistant, config_entry: MatterConfigEntry, device: dr.AnyDeviceEntry
) -> dict[str, Any]:
    """Return diagnostics for a device."""
    matter = get_matter(hass)
    server_diagnostics = await matter.matter_client.get_diagnostics()
    node = get_node_from_device_entry(hass, device)

    return {
        "server_info": async_redact_data(
            dataclass_to_dict(server_diagnostics.info), SERVER_INFO_TO_REDACT
        ),
        "node": redact_matter_attributes(
            dataclass_to_dict(node.node_data) if node else {}
        ),
    }
