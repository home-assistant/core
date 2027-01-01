"""Wire-facing entity description shared by the bridge and the proxy entities."""

from dataclasses import dataclass, field
from typing import Any

from ._proto import sandbox_pb2 as pb
from .messages import decode_json_dict, device_info_from_proto


@dataclass
class SandboxEntityDescription:
    """Snapshot of a sandbox-side entity, sent at registration time."""

    entry_id: str
    domain: str
    sandbox_entity_id: str
    config_subentry_id: str | None = None
    unique_id: str | None = None
    name: str | None = None
    icon: str | None = None
    has_entity_name: bool = False
    entity_category: str | None = None
    device_class: str | None = None
    supported_features: int = 0
    capabilities: dict[str, Any] = field(default_factory=dict)
    initial_state: str | None = None
    initial_attributes: dict[str, Any] = field(default_factory=dict)
    device_info: dict[str, Any] | None = None
    disabled_by: str | None = None

    @classmethod
    def from_proto(cls, msg: pb.EntityDescription) -> SandboxEntityDescription:
        """Build a description from the typed ``EntityDescription`` message."""
        description = msg.info.description
        initial = msg.initial
        device_info = (
            device_info_from_proto(msg.info.device_info)
            if msg.info.HasField("device_info")
            else None
        )
        return cls(
            entry_id=msg.entry_id,
            domain=msg.domain,
            sandbox_entity_id=msg.sandbox_entity_id,
            config_subentry_id=(
                msg.config_subentry_id if msg.HasField("config_subentry_id") else None
            ),
            unique_id=msg.unique_id if msg.HasField("unique_id") else None,
            name=description.name if description.HasField("name") else None,
            icon=description.icon if description.HasField("icon") else None,
            has_entity_name=msg.has_entity_name,
            entity_category=(
                description.entity_category
                if description.HasField("entity_category")
                else None
            ),
            device_class=(
                description.device_class
                if description.HasField("device_class")
                else None
            ),
            supported_features=description.supported_features,
            capabilities=decode_json_dict(initial.capabilities),
            initial_state=initial.state if initial.HasField("state") else None,
            initial_attributes=decode_json_dict(initial.attributes),
            device_info=device_info,
            disabled_by=msg.disabled_by if msg.HasField("disabled_by") else None,
        )


__all__ = ["SandboxEntityDescription"]
