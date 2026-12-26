"""Tests for the Portainer integration."""

from typing import Any, cast
from unittest.mock import AsyncMock

from pyportainer.models.docker import DockerContainer
from pyportainer.models.docker_inspect import DockerInspect
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_array_fixture,
    load_json_value_fixture,
)

from homeassistant.components.portainer.const import DOMAIN
from homeassistant.core import HomeAssistant

IMAGE_DIGEST = "sha256:3f8a4339a5c5d5d37d1262630108ab308d3e9ec7ed1c3286a32fe09856619a78"

# config_image, container_image, is_portainer
CONTAINER_IMAGE_CASES = [
    pytest.param("portainer/agent:2.21.0", "portainer/agent:2.21.0", True, id="agent"),
    pytest.param(
        "docker.io/portainer/portainer-ce:lts",
        "docker.io/portainer/portainer-ce:lts",
        True,
        id="ce_registry_tag",
    ),
    pytest.param(
        f"registry.example.com:5000/mirror/portainer/portainer-ee@{IMAGE_DIGEST}",
        IMAGE_DIGEST,
        True,
        id="ee_registry_port_digest",
    ),
    pytest.param(None, "portainer/agent", True, id="agent_container_image_only"),
    pytest.param(
        "example-image:1.0", "docker.io/library/ubuntu:latest", False, id="ordinary"
    ),
    pytest.param(
        "myportainer/agent:latest",
        "myportainer/agent:latest",
        False,
        id="lookalike",
    ),
]


def mock_container_images(
    client: AsyncMock, config_image: str | None, container_image: str
) -> None:
    """Give every container the given images."""
    inspect = cast(
        dict[str, Any], load_json_value_fixture("container_inspect.json", DOMAIN)
    )
    inspect["Config"]["Image"] = config_image
    client.inspect_container.return_value = DockerInspect.from_dict(inspect)
    client.get_containers.return_value = [
        DockerContainer.from_dict({**container, "Image": container_image})
        for container in load_json_array_fixture("containers.json", DOMAIN)
    ]


async def setup_integration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Set up the Portainer integration for testing."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
