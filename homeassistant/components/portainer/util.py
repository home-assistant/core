"""Utility functions for the Portainer integration."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

if TYPE_CHECKING:
    from .coordinator import PortainerContainerData

# Recreating these through Portainer cuts it off from the environment
PORTAINER_IMAGES = (
    "portainer/agent",
    "portainer/portainer-ce",
    "portainer/portainer-ee",
)


def sanitize_container_name(container_name: str) -> str:
    """Sanitize to get a proper container name."""
    return container_name.replace("/", " ").strip()


def _is_portainer_image(image: str) -> bool:
    """Return whether an image reference is a Portainer server or agent image."""
    repository = image.partition("@")[0]
    name, _, tag = repository.rpartition(":")
    # A colon before the last slash is a registry port, not a tag
    if name and "/" not in tag:
        repository = name
    return any(
        repository == path or repository.endswith(f"/{path}")
        for path in PORTAINER_IMAGES
    )


def is_portainer_container(container: PortainerContainerData) -> bool:
    """Return whether the container runs Portainer itself or its agent."""
    config = container.container_inspect.config
    return any(
        image and _is_portainer_image(image)
        for image in (config and config.image, container.container.image)
    )


def async_add_entities_by_subentry(
    async_add_entities: AddConfigEntryEntitiesCallback,
    subentry_id_for_endpoint: Callable[[int], str | None],
    entities: Iterable[tuple[Entity, int]],
) -> None:
    """Add entities to Home Assistant, grouped by their endpoint's subentry."""
    grouped: dict[str, list[Entity]] = defaultdict(list)
    for entity, endpoint_id in entities:
        if (subentry_id := subentry_id_for_endpoint(endpoint_id)) is not None:
            grouped[subentry_id].append(entity)

    for subentry_id, group in grouped.items():
        async_add_entities(group, config_subentry_id=subentry_id)
