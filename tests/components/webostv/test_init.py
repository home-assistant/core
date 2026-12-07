"""The tests for the LG webOS TV platform."""

from datetime import datetime
from unittest.mock import MagicMock

from aiowebostv import WebOsTvPairError
import pytest

from homeassistant.components.media_player import MediaPlayerEntityCapabilityAttribute
from homeassistant.components.ssdp import SsdpChange
from homeassistant.components.webostv.const import CONF_SOURCES, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_CLIENT_SECRET, CONF_HOST, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.ssdp import ATTR_UPNP_UDN, SsdpServiceInfo

from . import setup_webostv
from .const import ENTITY_ID, FAKE_UUID, HOST

NEW_HOST = "1.2.3.5"
WEBOS_ST = "urn:lge-com:service:webos-second-screen:1"
OLD_TIME = datetime(2026, 12, 1, 10, 0, 0)
NEW_TIME = datetime(2026, 12, 1, 10, 5, 0)


def _ssdp_info(
    location: str | None, timestamp: datetime = NEW_TIME, st: str = "upnp:rootdevice"
) -> SsdpServiceInfo:
    """Return SSDP discovery info for the TV."""
    return SsdpServiceInfo(
        ssdp_usn=f"uuid:{FAKE_UUID}::{st}",
        ssdp_st=st,
        ssdp_location=location,
        ssdp_headers={"_timestamp": timestamp},
        upnp={ATTR_UPNP_UDN: f"uuid:{FAKE_UUID}"},
    )


async def test_reauth_setup_entry(hass: HomeAssistant, client) -> None:
    """Test reauth flow triggered by setup entry."""
    client.is_connected.return_value = False
    client.connect.side_effect = WebOsTvPairError
    entry = await setup_webostv(hass)

    assert entry.state is ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_key_update_setup_entry(hass: HomeAssistant, client) -> None:
    """Test key update from setup entry."""
    client.is_connected.return_value = False
    client.client_key = "new_key"
    entry = await setup_webostv(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_CLIENT_SECRET] == "new_key"


async def test_update_options(hass: HomeAssistant, client) -> None:
    """Test update options triggers reload."""
    config_entry = await setup_webostv(hass)

    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.update_listeners is not None
    sources = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]
    assert sources == ["Input01", "Input02", "Live TV"]

    # remove Input01 and reload
    new_options = config_entry.options.copy()
    new_options[CONF_SOURCES] = ["Input02", "Live TV"]
    hass.config_entries.async_update_entry(config_entry, options=new_options)
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    sources = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]
    assert sources == ["Input02", "Live TV"]


async def test_disconnect_on_stop(hass: HomeAssistant, client) -> None:
    """Test we disconnect the client and clear callbacks when Home Assistants stops."""
    config_entry = await setup_webostv(hass)

    assert client.disconnect.call_count == 0
    assert client.clear_state_update_callbacks.call_count == 0
    assert config_entry.state is ConfigEntryState.LOADED

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert client.disconnect.call_count == 1
    assert client.clear_state_update_callbacks.call_count == 1
    assert config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("change", [SsdpChange.ALIVE, SsdpChange.UPDATE])
async def test_ssdp_host_update(
    hass: HomeAssistant,
    client: MagicMock,
    ssdp_scanner_mock: MagicMock,
    change: SsdpChange,
) -> None:
    """Test the host is updated from the most recent SSDP location."""
    # Service types not yet seen at the new address keep the old location
    ssdp_scanner_mock.async_get_discovery_info_by_udn.return_value = [
        _ssdp_info(f"http://{HOST}:1026/", OLD_TIME, WEBOS_ST),
        _ssdp_info(f"http://{NEW_HOST}:1026/", NEW_TIME),
        _ssdp_info(f"http://{HOST}:1026/", OLD_TIME),
    ]
    entry = await setup_webostv(hass)

    register_callback = ssdp_scanner_mock.async_register_callback
    register_callback.assert_awaited_once()
    assert register_callback.call_args.args[1] == {"_udn": f"uuid:{FAKE_UUID}"}

    await register_callback.call_args.args[0].target(
        _ssdp_info(f"http://{HOST}:1026/", OLD_TIME, WEBOS_ST), change
    )
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_HOST] == NEW_HOST
    assert client.disconnect.call_count == 1
    ssdp_scanner_mock.async_get_discovery_info_by_udn.assert_awaited_with(
        f"uuid:{FAKE_UUID}"
    )
    # Reload registered a new callback and unregistered the old one
    assert register_callback.await_count == 2
    assert register_callback.return_value.call_count == 1

    # Replaying the stale cached location after the reload keeps the new host
    await register_callback.call_args.args[0].target(
        _ssdp_info(f"http://{HOST}:1026/", OLD_TIME, WEBOS_ST), SsdpChange.ALIVE
    )
    await hass.async_block_till_done()

    assert entry.data[CONF_HOST] == NEW_HOST
    assert client.disconnect.call_count == 1
    assert register_callback.await_count == 2


@pytest.mark.parametrize(
    ("cached", "change"),
    [
        pytest.param(
            [
                _ssdp_info(f"http://{NEW_HOST}:1026/", OLD_TIME),
                _ssdp_info(f"http://{HOST}:1026/", NEW_TIME, WEBOS_ST),
            ],
            SsdpChange.ALIVE,
            id="latest_is_same_host",
        ),
        pytest.param(
            [_ssdp_info(f"http://{NEW_HOST}:1026/")],
            SsdpChange.BYEBYE,
            id="byebye",
        ),
        pytest.param([_ssdp_info(None)], SsdpChange.ALIVE, id="no_location"),
        pytest.param([], SsdpChange.ALIVE, id="not_cached"),
    ],
)
async def test_ssdp_host_not_updated(
    hass: HomeAssistant,
    client: MagicMock,
    ssdp_scanner_mock: MagicMock,
    cached: list[SsdpServiceInfo],
    change: SsdpChange,
) -> None:
    """Test SSDP messages that must not update the host."""
    ssdp_scanner_mock.async_get_discovery_info_by_udn.return_value = cached
    entry = await setup_webostv(hass)

    register_callback = ssdp_scanner_mock.async_register_callback
    await register_callback.call_args.args[0].target(
        _ssdp_info(f"http://{NEW_HOST}:1026/"), change
    )
    await hass.async_block_till_done()

    assert entry.data[CONF_HOST] == HOST
    assert client.disconnect.call_count == 0
    assert register_callback.await_count == 1
    assert register_callback.return_value.call_count == 0
