"""Tests for Logger Websocket API commands."""

import logging
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockModule,
    MockUser,
    mock_config_flow,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant import config_entries, loader
from homeassistant.components.logger import DOMAIN
from homeassistant.components.logger.helpers import DATA_LOGGER
from homeassistant.components.websocket_api import TYPE_RESULT
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


async def test_integration_log_info(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test fetching integration log info."""

    assert await async_setup_component(hass, DOMAIN, {})

    logging.getLogger("homeassistant.components.http").setLevel(logging.DEBUG)
    logging.getLogger("homeassistant.components.websocket_api").setLevel(logging.DEBUG)

    websocket_client = await hass_ws_client()
    await websocket_client.send_json({"id": 7, "type": "logger/log_info"})

    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    assert {"domain": "http", "level": logging.DEBUG} in msg["result"]


async def test_integration_log_info_discovered_flows(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test that log info includes discovered flows."""
    assert await async_setup_component(hass, DOMAIN, {})

    # Set up a discovery flow (zeroconf)
    mock_integration(hass, MockModule("discovered_integration"))
    mock_platform(hass, "discovered_integration.config_flow", None)

    class DiscoveryFlow(config_entries.ConfigFlow, domain="discovered_integration"):
        """Test discovery flow."""

        VERSION = 1

        async def async_step_zeroconf(self, discovery_info=None):
            """Test zeroconf step."""
            return self.async_show_form(step_id="zeroconf")

    # Set up a user flow (non-discovery)
    mock_integration(hass, MockModule("user_flow_integration"))
    mock_platform(hass, "user_flow_integration.config_flow", None)

    class UserFlow(config_entries.ConfigFlow, domain="user_flow_integration"):
        """Test user flow."""

        VERSION = 1

        async def async_step_user(self, user_input=None):
            """Test user step."""
            return self.async_show_form(step_id="user")

    with (
        mock_config_flow("discovered_integration", DiscoveryFlow),
        mock_config_flow("user_flow_integration", UserFlow),
    ):
        # Start both flows
        await hass.config_entries.flow.async_init(
            "discovered_integration",
            context={"source": config_entries.SOURCE_ZEROCONF},
        )
        await hass.config_entries.flow.async_init(
            "user_flow_integration",
            context={"source": config_entries.SOURCE_USER},
        )

        # Verify both flows are in progress
        flows = hass.config_entries.flow.async_progress()
        assert len(flows) == 2

        websocket_client = await hass_ws_client()
        await websocket_client.send_json({"id": 7, "type": "logger/log_info"})

        msg = await websocket_client.receive_json()
        assert msg["id"] == 7
        assert msg["type"] == TYPE_RESULT
        assert msg["success"]

        domains = [item["domain"] for item in msg["result"]]
        # Discovery flow should be included
        assert "discovered_integration" in domains
        # User flow should NOT be included (not a discovery source)
        assert "user_flow_integration" not in domains


async def test_integration_log_info_with_settings(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test that log info includes integrations with custom log settings."""
    assert await async_setup_component(hass, DOMAIN, {})

    # Set up a mock integration that is not loaded
    mock_integration(hass, MockModule("unloaded_integration"))

    # Set a log level for this unloaded integration
    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 1,
            "type": "logger/integration_log_level",
            "integration": "unloaded_integration",
            "level": "DEBUG",
            "persistence": "none",
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]

    # Now check log_info includes the unloaded integration with settings
    await websocket_client.send_json({"id": 2, "type": "logger/log_info"})

    msg = await websocket_client.receive_json()
    assert msg["id"] == 2
    assert msg["success"]

    domains = [item["domain"] for item in msg["result"]]
    assert "unloaded_integration" in domains


async def test_integration_log_level_logger_not_loaded(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test setting integration log level."""
    websocket_client = await hass_ws_client()
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logger/log_level",
            "integration": "websocket_api",
            "level": logging.DEBUG,
            "persistence": "none",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]


async def test_integration_log_level(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test setting integration log level."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(hass, DOMAIN, {})

    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logger/integration_log_level",
            "integration": "websocket_api",
            "level": "DEBUG",
            "persistence": "none",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.DEBUG
    }


@pytest.mark.parametrize(
    ("yaml_level", "expected_level"),
    [
        pytest.param("warning", logging.WARNING, id="warning"),
        pytest.param("notset", logging.NOTSET, id="notset"),
    ],
)
async def test_integration_log_level_notset_restores_yaml(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    yaml_level: str,
    expected_level: int,
) -> None:
    """Test removing an integration log level restores the level from YAML."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(
        hass,
        DOMAIN,
        {"logger": {"logs": {"homeassistant.components.websocket_api": yaml_level}}},
    )

    for msg_id, level in ((7, "DEBUG"), (8, "NOTSET")):
        await websocket_client.send_json(
            {
                "id": msg_id,
                "type": "logger/integration_log_level",
                "integration": "websocket_api",
                "level": level,
                "persistence": "none",
            }
        )
        msg = await websocket_client.receive_json()
        assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": expected_level
    }


async def test_integration_log_level_notset_restores_action_level(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test removing an integration log level restores the level from the action."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(
        hass,
        DOMAIN,
        {"logger": {"logs": {"homeassistant.components.websocket_api": "error"}}},
    )
    await hass.services.async_call(
        DOMAIN,
        "set_level",
        {"homeassistant.components.websocket_api": "warning"},
        blocking=True,
    )

    for msg_id, level in ((7, "DEBUG"), (8, "NOTSET")):
        await websocket_client.send_json(
            {
                "id": msg_id,
                "type": "logger/integration_log_level",
                "integration": "websocket_api",
                "level": level,
                "persistence": "none",
            }
        )
        msg = await websocket_client.receive_json()
        assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.WARNING
    }


@pytest.mark.parametrize(
    ("yaml_logs", "action_logs"),
    [
        pytest.param(
            {"homeassistant.components.websocket_api": "debug"}, {}, id="yaml"
        ),
        pytest.param(
            {}, {"homeassistant.components.websocket_api": "debug"}, id="action"
        ),
    ],
)
async def test_integration_log_level_notset_without_setting(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    yaml_logs: dict[str, str],
    action_logs: dict[str, str],
) -> None:
    """Test removing a level that is not stored turns off the level."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(hass, DOMAIN, {"logger": {"logs": yaml_logs}})
    await hass.services.async_call(DOMAIN, "set_level", action_logs, blocking=True)

    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logger/integration_log_level",
            "integration": "websocket_api",
            "level": "NOTSET",
            "persistence": "none",
        }
    )
    msg = await websocket_client.receive_json()
    assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.NOTSET
    }
    assert hass.data[DATA_LOGGER].runtime_levels == {
        "homeassistant.components.websocket_api": logging.NOTSET
    }


@pytest.mark.parametrize(
    ("yaml_logs", "action_logs"),
    [
        pytest.param(
            {"homeassistant.components.websocket_api": "debug"}, {}, id="yaml"
        ),
        pytest.param(
            {}, {"homeassistant.components.websocket_api": "debug"}, id="action"
        ),
    ],
)
async def test_integration_log_level_notset_keeps_stored_module_level(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    yaml_logs: dict[str, str],
    action_logs: dict[str, str],
) -> None:
    """Test removing an integration level restores a stored module level first."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(hass, DOMAIN, {"logger": {"logs": yaml_logs}})
    await hass.services.async_call(DOMAIN, "set_level", action_logs, blocking=True)

    for msg_id, msg_type, target, level in (
        (
            7,
            "logger/log_level",
            {"module": "homeassistant.components.websocket_api"},
            "ERROR",
        ),
        (8, "logger/integration_log_level", {"integration": "websocket_api"}, "DEBUG"),
        (9, "logger/integration_log_level", {"integration": "websocket_api"}, "NOTSET"),
    ):
        await websocket_client.send_json(
            {
                "id": msg_id,
                "type": msg_type,
                **target,
                "level": level,
                "persistence": "none",
            }
        )
        msg = await websocket_client.receive_json()
        assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.ERROR
    }


async def test_integration_log_level_notset_restores_newest_shared_level(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test removing a level restores the newest level of a shared logger."""
    for domain in ("first", "second", "third"):
        mock_integration(
            hass, MockModule(domain, partial_manifest={"loggers": ["shared_lib"]})
        )
    websocket_client = await hass_ws_client()
    assert await async_setup_component(hass, DOMAIN, {})

    for msg_id, (integration, level) in enumerate(
        (
            ("first", "WARNING"),
            ("second", "ERROR"),
            ("first", "DEBUG"),
            ("third", "INFO"),
            ("third", "NOTSET"),
        ),
        start=7,
    ):
        await websocket_client.send_json(
            {
                "id": msg_id,
                "type": "logger/integration_log_level",
                "integration": integration,
                "level": level,
                "persistence": "none",
            }
        )
        msg = await websocket_client.receive_json()
        assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides["shared_lib"] == logging.DEBUG


@pytest.mark.parametrize(
    ("yaml_logs", "module_levels"),
    [
        pytest.param(
            {"homeassistant.components.websocket_api": "debug"}, (), id="yaml"
        ),
        pytest.param({}, ("DEBUG",), id="module"),
    ],
)
async def test_integration_log_level_reset_survives_debug_session(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    yaml_logs: dict[str, str],
    module_levels: tuple[str, ...],
) -> None:
    """Test a reset of a YAML or module level stays after a later debug session."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(hass, DOMAIN, {"logger": {"logs": yaml_logs}})

    messages = [
        (
            "logger/log_level",
            {"module": "homeassistant.components.websocket_api"},
            level,
        )
        for level in module_levels
    ] + [
        ("logger/integration_log_level", {"integration": "websocket_api"}, level)
        for level in ("NOTSET", "DEBUG", "NOTSET")
    ]
    for msg_id, (msg_type, target, level) in enumerate(messages, start=7):
        await websocket_client.send_json(
            {
                "id": msg_id,
                "type": msg_type,
                **target,
                "level": level,
                "persistence": "none",
            }
        )
        msg = await websocket_client.receive_json()
        assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.NOTSET
    }


async def test_custom_integration_log_level(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test setting integration log level."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(hass, DOMAIN, {})

    integration = loader.Integration(
        hass,
        "custom_components.hue",
        None,
        {
            "name": "Hue",
            "dependencies": [],
            "requirements": [],
            "domain": "hue",
            "loggers": ["some_other_logger"],
        },
    )

    with (
        patch(
            "homeassistant.components.logger.helpers.async_get_integration",
            return_value=integration,
        ),
        patch(
            "homeassistant.components.logger.websocket_api.async_get_integration",
            return_value=integration,
        ),
    ):
        await websocket_client.send_json(
            {
                "id": 7,
                "type": "logger/integration_log_level",
                "integration": "hue",
                "level": "DEBUG",
                "persistence": "none",
            }
        )

        msg = await websocket_client.receive_json()
        assert msg["id"] == 7
        assert msg["type"] == TYPE_RESULT
        assert msg["success"]

        assert hass.data[DATA_LOGGER].overrides == {
            "homeassistant.components.hue": logging.DEBUG,
            "custom_components.hue": logging.DEBUG,
            "some_other_logger": logging.DEBUG,
        }


async def test_integration_log_level_unknown_integration(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test setting integration log level for an unknown integration."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(hass, DOMAIN, {})

    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logger/integration_log_level",
            "integration": "websocket_api_123",
            "level": "DEBUG",
            "persistence": "none",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert not msg["success"]


async def test_module_log_level(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test setting integration log level."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(
        hass,
        DOMAIN,
        {"logger": {"logs": {"homeassistant.components.other_component": "warning"}}},
    )

    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logger/log_level",
            "module": "homeassistant.components.websocket_api",
            "level": "DEBUG",
            "persistence": "none",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.DEBUG,
        "homeassistant.components.other_component": logging.WARNING,
    }


async def test_module_log_level_override(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test override yaml integration log level."""
    websocket_client = await hass_ws_client()
    assert await async_setup_component(
        hass,
        DOMAIN,
        {"logger": {"logs": {"homeassistant.components.websocket_api": "warning"}}},
    )

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.WARNING
    }

    await websocket_client.send_json(
        {
            "id": 6,
            "type": "logger/log_level",
            "module": "homeassistant.components.websocket_api",
            "level": "ERROR",
            "persistence": "none",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == 6
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.ERROR
    }

    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logger/log_level",
            "module": "homeassistant.components.websocket_api",
            "level": "DEBUG",
            "persistence": "none",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == 7
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.DEBUG
    }

    await websocket_client.send_json(
        {
            "id": 8,
            "type": "logger/log_level",
            "module": "homeassistant.components.websocket_api",
            "level": "NOTSET",
            "persistence": "none",
        }
    )

    msg = await websocket_client.receive_json()
    assert msg["id"] == 8
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]

    assert hass.data[DATA_LOGGER].overrides == {
        "homeassistant.components.websocket_api": logging.WARNING
    }


async def test_integration_log_level_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test setting integration log level requires admin."""
    assert await async_setup_component(hass, DOMAIN, {})

    websocket_client = await hass_ws_client(hass, hass_read_only_access_token)
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logger/integration_log_level",
            "integration": "websocket_api",
            "level": "DEBUG",
            "persistence": "none",
        }
    )

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


async def test_module_log_level_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test setting module log level requires admin."""
    assert await async_setup_component(hass, DOMAIN, {})

    websocket_client = await hass_ws_client(hass, hass_read_only_access_token)
    await websocket_client.send_json(
        {
            "id": 7,
            "type": "logger/log_level",
            "module": "homeassistant.components.websocket_api",
            "level": "DEBUG",
            "persistence": "none",
        }
    )

    msg = await websocket_client.receive_json()
    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"
