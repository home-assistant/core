"""Test websocket commands for the panel."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import dynalite, frontend
from homeassistant.components.cover import DEVICE_CLASSES
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant


async def test_get_config(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Get the config via websocket."""
    host = "1.2.3.4"
    port = 765

    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: host, CONF_PORT: port},
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/get-config",
        }
    )

    msg = await client.receive_json()
    assert msg["success"]
    result = msg["result"]
    entry_id = entry.entry_id
    assert result == {
        "config": {entry_id: {CONF_HOST: host, CONF_PORT: port}},
        "default": {
            "DEFAULT_NAME": dynalite.const.DEFAULT_NAME,
            "DEFAULT_PORT": dynalite.const.DEFAULT_PORT,
            "DEVICE_CLASSES": DEVICE_CLASSES,
        },
    }


async def test_save_config(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Save the config via websocket."""
    host1 = "1.2.3.4"
    port1 = 765
    host2 = "5.6.7.8"
    port2 = 432

    entry1 = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: host1, CONF_PORT: port1},
    )
    entry1.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry1.entry_id)
        await hass.async_block_till_done()
    entry2 = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: host2, CONF_PORT: port2},
    )
    entry2.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry2.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/save-config",
            "entry_id": entry2.entry_id,
            "config": {CONF_HOST: host2, CONF_PORT: port2, CONF_NAME: "House"},
        }
    )

    msg = await client.receive_json()
    await hass.async_block_till_done()
    assert msg["success"]
    assert msg["result"] == {}

    existing_entry = hass.config_entries.async_get_entry(entry1.entry_id)
    assert existing_entry.data == {CONF_HOST: host1, CONF_PORT: port1}
    modified_entry = hass.config_entries.async_get_entry(entry2.entry_id)
    assert modified_entry.data[CONF_HOST] == host2
    assert modified_entry.data[CONF_PORT] == port2
    assert modified_entry.data[CONF_NAME] == "House"


@pytest.mark.parametrize(
    "address",
    [
        pytest.param({CONF_HOST: "1.2.3.4", CONF_PORT: 765}, id="with port"),
        pytest.param({CONF_HOST: "1.2.3.4"}, id="without port"),
    ],
)
@pytest.mark.parametrize(
    "sent_address",
    [
        pytest.param({CONF_HOST: "1.2.3.4", CONF_PORT: 765}, id="same address"),
        pytest.param({CONF_HOST: "5.6.7.8", CONF_PORT: 432}, id="old address"),
    ],
)
async def test_save_config_keeps_address(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    address: dict[str, Any],
    sent_address: dict[str, Any],
) -> None:
    """Test saving settings updates them in place and never moves the gateway.

    A panel opened before a reconfigure still sends the old address.
    """
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data=address)
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    bridge = entry.runtime_data

    client = await hass_ws_client(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.configure"
    ) as mock_configure:
        await client.send_json_auto_id(
            {
                "type": "dynalite/save-config",
                "entry_id": entry.entry_id,
                "config": {**sent_address, "area": {"1": {"name": "Kitchen"}}},
            }
        )
        msg = await client.receive_json()
        await hass.async_block_till_done()
    assert msg["success"]

    assert {
        conf: entry.data[conf] for conf in (CONF_HOST, CONF_PORT) if conf in entry.data
    } == address
    # The entry was not set up again
    assert entry.runtime_data is bridge
    mock_configure.assert_called_once()
    assert mock_configure.call_args.args[0]["area"] == {"1": {"name": "Kitchen"}}


async def test_save_config_keeps_other_settings(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test saving from the panel keeps settings the panel does not manage."""
    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={
            CONF_HOST: "1.2.3.4",
            "polltimer": 2.5,
            "area": {"1": {"name": "Old"}},
            "template": {"room": {"room_on": "1", "room_off": "4"}},
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "dynalite/save-config",
            "entry_id": entry.entry_id,
            "config": {CONF_HOST: "1.2.3.4", "area": {"2": {"name": "New"}}},
        }
    )
    msg = await client.receive_json()
    assert msg["success"]

    assert entry.data["polltimer"] == 2.5
    assert entry.data["area"] == {"2": {"name": "New"}}
    # Settings the panel manages are still removed when the panel leaves them out
    assert "template" not in entry.data


async def test_save_config_invalid_entry(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Try to update nonexistent entry."""
    host1 = "1.2.3.4"
    port1 = 765
    host2 = "5.6.7.8"
    port2 = 432

    entry = MockConfigEntry(
        domain=dynalite.DOMAIN,
        data={CONF_HOST: host1, CONF_PORT: port1},
    )
    entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
        return_value=True,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 24,
            "type": "dynalite/save-config",
            "entry_id": "junk",
            "config": {CONF_HOST: host2, CONF_PORT: port2},
        }
    )

    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] == {"error": True}

    existing_entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert existing_entry.data == {CONF_HOST: host1, CONF_PORT: port1}


async def test_panel_registration(hass: HomeAssistant) -> None:
    """Test that the dynalite panel is registered with correct module URL format."""
    entry = MockConfigEntry(domain=dynalite.DOMAIN, data={CONF_HOST: "1.2.3.4"})
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.dynalite.panel.locate_dir",
            return_value="/mock/path",
        ),
        patch(
            "homeassistant.components.dynalite.panel.get_build_id", return_value="1.2.3"
        ),
        patch(
            "homeassistant.components.dynalite.bridge.DynaliteDevices.async_setup",
            return_value=True,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    panels = hass.data.get(frontend.DATA_PANELS, {})
    assert dynalite.DOMAIN in panels

    panel = panels[dynalite.DOMAIN]

    # Verify the panel configuration
    assert panel.frontend_url_path == dynalite.DOMAIN
    assert panel.config_panel_domain == dynalite.DOMAIN
    assert panel.require_admin is True

    # Verify the module_url uses dash format (entrypoint-1.2.3.js) not dot format
    module_url = panel.config["_panel_custom"]["module_url"]
    assert module_url == "/dynalite_static/entrypoint-1.2.3.js"
    assert "entrypoint.1.2.3.js" not in module_url  # Ensure wrong format is not used
