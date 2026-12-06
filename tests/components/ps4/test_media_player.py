"""Tests for the PS4 media player platform."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from pyps4_2ndscreen.credential import get_ddp_message
from pyps4_2ndscreen.ddp import DEFAULT_UDP_PORT
from pyps4_2ndscreen.media_art import TYPE_APP as PS_TYPE_APP
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import ps4
from homeassistant.components.media_player import (
    ATTR_MEDIA_CONTENT_TYPE,
    ATTR_MEDIA_TITLE,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityStateAttribute,
    MediaPlayerServiceArgument,
    MediaType,
)
from homeassistant.components.ps4.const import (
    ATTR_MEDIA_IMAGE_URL,
    CONFIG_ENTRY_VERSION as VERSION,
    DEFAULT_REGION,
    DOMAIN,
    GAMES_FILE,
    PS4_DATA,
)
from homeassistant.components.ps4.media_player import PS4Device
from homeassistant.components.ps4.services import PS4ServiceArgument
from homeassistant.const import (
    ATTR_LOCKED,
    CONF_HOST,
    CONF_NAME,
    CONF_REGION,
    CONF_TOKEN,
    STATE_IDLE,
    STATE_OFF,
    STATE_PLAYING,
    STATE_UNKNOWN,
    CommonServiceArgument,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

MOCK_CREDS = "123412341234abcd12341234abcd12341234abcd12341234abcd12341234abcd"
MOCK_NAME = "ha_ps4_name"
MOCK_REGION = DEFAULT_REGION
MOCK_GAMES_FILE = GAMES_FILE
MOCK_HOST = "192.168.0.2"
MOCK_HOST_NAME = "Fake PS4"
MOCK_HOST_ID = "A0000A0AA000"
MOCK_HOST_VERSION = "09879011"
MOCK_HOST_TYPE = "PS4"
MOCK_STATUS_REST = "Server Standby"
MOCK_STATUS_ON = "Ok"
MOCK_STANDBY_CODE = 620
MOCK_ON_CODE = 200
MOCK_TCP_PORT = 997
MOCK_DDP_PORT = 987
MOCK_DDP_VERSION = "00020020"
MOCK_RANDOM_PORT = "1234"

MOCK_TITLE_ID = "CUSA00000"
MOCK_TITLE_NAME = "Random Game"
MOCK_TITLE_TYPE = MediaType.GAME
MOCK_TITLE_ART_URL = "https://somecoverurl"

MOCK_GAMES_DATA = {
    ATTR_LOCKED: False,
    ATTR_MEDIA_CONTENT_TYPE: MediaType.GAME,
    ATTR_MEDIA_IMAGE_URL: MOCK_TITLE_ART_URL,
    ATTR_MEDIA_TITLE: MOCK_TITLE_NAME,
}

MOCK_GAMES_DATA_LOCKED = {
    ATTR_LOCKED: True,
    ATTR_MEDIA_CONTENT_TYPE: MediaType.GAME,
    ATTR_MEDIA_IMAGE_URL: MOCK_TITLE_ART_URL,
    ATTR_MEDIA_TITLE: MOCK_TITLE_NAME,
}

MOCK_STATUS_PLAYING = {
    "host-type": MOCK_HOST_TYPE,
    "host-ip": MOCK_HOST,
    "host-request-port": MOCK_TCP_PORT,
    "host-id": MOCK_HOST_ID,
    "host-name": MOCK_HOST_NAME,
    "running-app-titleid": MOCK_TITLE_ID,
    "running-app-name": MOCK_TITLE_NAME,
    "status": MOCK_STATUS_ON,
    "status_code": MOCK_ON_CODE,
    "device-discovery-protocol-version": MOCK_DDP_VERSION,
    "system-version": MOCK_HOST_VERSION,
}

MOCK_STATUS_IDLE = {
    "host-type": MOCK_HOST_TYPE,
    "host-ip": MOCK_HOST,
    "host-request-port": MOCK_TCP_PORT,
    "host-id": MOCK_HOST_ID,
    "host-name": MOCK_HOST_NAME,
    "status": MOCK_STATUS_ON,
    "status_code": MOCK_ON_CODE,
    "device-discovery-protocol-version": MOCK_DDP_VERSION,
    "system-version": MOCK_HOST_VERSION,
}

MOCK_STATUS_STANDBY = {
    "host-type": MOCK_HOST_TYPE,
    "host-ip": MOCK_HOST,
    "host-request-port": MOCK_TCP_PORT,
    "host-id": MOCK_HOST_ID,
    "host-name": MOCK_HOST_NAME,
    "status": MOCK_STATUS_REST,
    "status_code": MOCK_STANDBY_CODE,
    "device-discovery-protocol-version": MOCK_DDP_VERSION,
    "system-version": MOCK_HOST_VERSION,
}

MOCK_DEVICE = {CONF_HOST: MOCK_HOST, CONF_NAME: MOCK_NAME, CONF_REGION: MOCK_REGION}

MOCK_ENTRY_ID = "SomeID"

MOCK_DEVICE_MODEL = "PlayStation 4"

MOCK_DATA = {CONF_TOKEN: MOCK_CREDS, "devices": [MOCK_DEVICE]}

MOCK_CONFIG = MockConfigEntry(domain=DOMAIN, data=MOCK_DATA, entry_id=MOCK_ENTRY_ID)

MOCK_LOAD = "homeassistant.components.ps4.media_player.load_games"


async def setup_mock_component(
    hass: HomeAssistant, entry: MockConfigEntry | None = None
) -> str:
    """Set up Mock Media Player."""
    if entry is None:
        mock_entry = MockConfigEntry(
            domain=ps4.DOMAIN, data=MOCK_DATA, version=VERSION, entry_id=MOCK_ENTRY_ID
        )
    else:
        mock_entry = entry

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)

    await hass.async_block_till_done()

    mock_entities = hass.states.async_entity_ids()

    return mock_entities[0]


async def mock_ddp_response(
    hass: HomeAssistant, mock_status_data: dict[str, Any]
) -> None:
    """Mock raw UDP response from device."""
    mock_protocol = hass.data[PS4_DATA].protocol
    assert mock_protocol.local_port == DEFAULT_UDP_PORT
    mock_code = mock_status_data.get("status_code")
    mock_status = mock_status_data.get("status")
    mock_status_header = f"{mock_code} {mock_status}"
    mock_response = get_ddp_message(mock_status_header, mock_status_data).encode()

    mock_protocol.datagram_received(mock_response, (MOCK_HOST, MOCK_RANDOM_PORT))
    await hass.async_block_till_done()


async def test_media_player_is_setup_correctly_with_entry(hass: HomeAssistant) -> None:
    """Test entity is setup correctly with entry correctly."""
    mock_entity_id = await setup_mock_component(hass)
    mock_state = hass.states.get(mock_entity_id).state

    # Assert status updated callback is added to protocol.
    assert len(hass.data[PS4_DATA].protocol.callbacks) == 1

    # Test that entity is added to hass.
    assert hass.data[PS4_DATA].protocol is not None
    assert mock_entity_id == f"media_player.{MOCK_NAME}"
    assert mock_state == STATE_UNKNOWN


async def test_state_standby_is_set(hass: HomeAssistant) -> None:
    """Test that state is set to standby."""
    mock_entity_id = await setup_mock_component(hass)

    await mock_ddp_response(hass, MOCK_STATUS_STANDBY)

    assert hass.states.get(mock_entity_id).state == STATE_OFF


async def test_state_playing_is_set(hass: HomeAssistant) -> None:
    """Test that state is set to playing."""
    mock_entity_id = await setup_mock_component(hass)
    mock_func = (
        "homeassistant.components.ps4.media_player"
        ".pyps4.Ps4Async.async_get_ps_store_data"
    )

    with patch(mock_func, return_value=None):
        await mock_ddp_response(hass, MOCK_STATUS_PLAYING)

    assert hass.states.get(mock_entity_id).state == STATE_PLAYING


async def test_state_idle_is_set(hass: HomeAssistant) -> None:
    """Test that state is set to idle."""
    mock_entity_id = await setup_mock_component(hass)

    await mock_ddp_response(hass, MOCK_STATUS_IDLE)

    assert hass.states.get(mock_entity_id).state == STATE_IDLE


async def test_state_none_is_set(hass: HomeAssistant) -> None:
    """Test that state is set to None."""
    mock_entity_id = await setup_mock_component(hass)

    assert hass.states.get(mock_entity_id).state == STATE_UNKNOWN


async def test_media_attributes_are_fetched(hass: HomeAssistant) -> None:
    """Test that media attributes are fetched."""
    mock_entity_id = await setup_mock_component(hass)
    mock_func = (
        "homeassistant.components.ps4.media_player"
        ".pyps4.Ps4Async.async_get_ps_store_data"
    )

    # Mock result from fetching data.
    mock_result = MagicMock()
    mock_result.name = MOCK_TITLE_NAME
    mock_result.cover_art = MOCK_TITLE_ART_URL
    mock_result.game_type = "not_an_app"

    with patch(mock_func, return_value=mock_result) as mock_fetch:
        await mock_ddp_response(hass, MOCK_STATUS_PLAYING)
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_state = hass.states.get(mock_entity_id)
    mock_attrs = dict(mock_state.attributes)

    assert len(mock_fetch.mock_calls) == 1

    assert mock_state.state == STATE_PLAYING
    assert (
        len(mock_attrs.get(MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST)) == 1
    )
    assert (
        mock_attrs.get(MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST)[0]
        == MOCK_TITLE_NAME
    )
    assert (
        mock_attrs.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID)
        == MOCK_TITLE_ID
    )
    assert (
        mock_attrs.get(MediaPlayerEntityStateAttribute.MEDIA_TITLE) == MOCK_TITLE_NAME
    )
    assert (
        mock_attrs.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE)
        == MOCK_TITLE_TYPE
    )

    # Change state so that the next fetch is called.
    await mock_ddp_response(hass, MOCK_STATUS_STANDBY)

    # Test that content type of app is set.
    mock_result.game_type = PS_TYPE_APP

    with patch(mock_func, return_value=mock_result) as mock_fetch_app:
        await mock_ddp_response(hass, MOCK_STATUS_PLAYING)
        await hass.async_block_till_done(wait_background_tasks=True)

    mock_state = hass.states.get(mock_entity_id)
    mock_attrs = dict(mock_state.attributes)

    assert len(mock_fetch_app.mock_calls) == 1
    assert (
        mock_attrs.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE)
        == MediaType.APP
    )


async def test_media_attributes_are_loaded(
    hass: HomeAssistant, patch_load_json_object: MagicMock
) -> None:
    """Test that media attributes are loaded."""
    mock_entity_id = await setup_mock_component(hass)
    patch_load_json_object.return_value = {MOCK_TITLE_ID: MOCK_GAMES_DATA_LOCKED}

    with patch(
        "homeassistant.components.ps4.media_player.pyps4.Ps4Async.async_get_ps_store_data",
        return_value=None,
    ) as mock_fetch:
        await mock_ddp_response(hass, MOCK_STATUS_PLAYING)

    mock_state = hass.states.get(mock_entity_id)
    mock_attrs = dict(mock_state.attributes)

    # Ensure that data is not fetched.
    assert not mock_fetch.mock_calls

    assert mock_state.state == STATE_PLAYING

    assert (
        len(mock_attrs.get(MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST)) == 1
    )
    assert (
        mock_attrs.get(MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST)[0]
        == MOCK_TITLE_NAME
    )
    assert (
        mock_attrs.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_ID)
        == MOCK_TITLE_ID
    )
    assert (
        mock_attrs.get(MediaPlayerEntityStateAttribute.MEDIA_TITLE) == MOCK_TITLE_NAME
    )
    assert (
        mock_attrs.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE)
        == MOCK_TITLE_TYPE
    )


async def test_device_info_is_set_from_status_correctly(
    hass: HomeAssistant, patch_get_status, device_registry: dr.DeviceRegistry
) -> None:
    """Test that device info is set correctly from status update."""
    patch_get_status.return_value = MOCK_STATUS_STANDBY
    mock_entity_id = await setup_mock_component(hass)

    await hass.async_block_till_done()

    # Reformat mock status-sw_version for assertion.
    mock_version = MOCK_STATUS_STANDBY["system-version"]
    mock_version = mock_version[1:4]
    mock_version = f"{mock_version[0]}.{mock_version[1:]}"

    mock_state = hass.states.get(mock_entity_id).state

    mock_d_entries = device_registry._devices
    mock_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_HOST_ID), MOCK_ENTRY_ID
    )
    assert mock_state == STATE_OFF

    assert len(mock_d_entries) == 1
    assert mock_entry.name == MOCK_HOST_NAME
    assert mock_entry.model == MOCK_DEVICE_MODEL
    assert mock_entry.sw_version == mock_version
    assert mock_entry.identifiers == {(DOMAIN, MOCK_HOST_ID)}


async def test_device_registry(
    hass: HomeAssistant,
    patch_get_status: MagicMock,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the device registry entry, including the network MAC connection."""
    patch_get_status.return_value = MOCK_STATUS_STANDBY
    await setup_mock_component(hass)

    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_HOST_ID), MOCK_ENTRY_ID
    )
    assert device_entry == snapshot


async def test_device_info_is_assummed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that device info is assumed if device is unavailable."""
    # Create a device registry entry with device info.
    MOCK_CONFIG.add_to_hass(hass)
    device_registry.async_get_or_create(
        config_entry_id=MOCK_ENTRY_ID,
        name=MOCK_HOST_NAME,
        model=MOCK_DEVICE_MODEL,
        identifiers={(DOMAIN, MOCK_HOST_ID)},
        sw_version=MOCK_HOST_VERSION,
    )
    mock_d_entries = device_registry._devices
    assert len(mock_d_entries) == 1

    # Create a entity_registry entry which is using identifiers from device.
    mock_unique_id = ps4.format_unique_id(MOCK_CREDS, MOCK_HOST_ID)
    entity_registry.async_get_or_create(
        "media_player", DOMAIN, mock_unique_id, config_entry=MOCK_CONFIG
    )
    mock_entity_id = entity_registry.async_get_entity_id(
        "media_player", DOMAIN, mock_unique_id
    )

    mock_entity_id = await setup_mock_component(hass)
    mock_state = hass.states.get(mock_entity_id).state

    # Ensure that state is not set.
    assert mock_state == STATE_UNKNOWN

    # Ensure that entity_id is the same as the existing.
    mock_entities = hass.states.async_entity_ids()
    assert len(mock_entities) == 1
    assert mock_entities[0] == mock_entity_id


async def test_device_info_assummed_works(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Reverse test that device info assumption works."""
    mock_entity_id = await setup_mock_component(hass)
    mock_state = hass.states.get(mock_entity_id).state
    mock_d_entries = device_registry._devices

    # Ensure that state is not set.
    assert mock_state == STATE_UNKNOWN

    # With no state/status and no existing entries, registry should be empty.
    assert not mock_d_entries


async def test_turn_on(hass: HomeAssistant) -> None:
    """Test that turn on service calls function."""
    mock_entity_id = await setup_mock_component(hass)
    mock_func = "homeassistant.components.ps4.media_player.pyps4.Ps4Async.wakeup"

    with patch(mock_func) as mock_call:
        await hass.services.async_call(
            "media_player", "turn_on", {TargetKey.ENTITY_ID: mock_entity_id}
        )
        await hass.async_block_till_done()

    assert len(mock_call.mock_calls) == 1


async def test_turn_off(hass: HomeAssistant) -> None:
    """Test that turn off service calls function."""
    mock_entity_id = await setup_mock_component(hass)
    mock_func = "homeassistant.components.ps4.media_player.pyps4.Ps4Async.standby"

    with patch(mock_func) as mock_call:
        await hass.services.async_call(
            "media_player", "turn_off", {TargetKey.ENTITY_ID: mock_entity_id}
        )
        await hass.async_block_till_done()

    assert len(mock_call.mock_calls) == 1


async def test_toggle(hass: HomeAssistant) -> None:
    """Test that toggle service calls function."""
    mock_entity_id = await setup_mock_component(hass)
    mock_func = "homeassistant.components.ps4.media_player.pyps4.Ps4Async.toggle"

    with patch(mock_func) as mock_call:
        await hass.services.async_call(
            "media_player", "toggle", {TargetKey.ENTITY_ID: mock_entity_id}
        )
        await hass.async_block_till_done()

    assert len(mock_call.mock_calls) == 1


async def test_media_pause(hass: HomeAssistant) -> None:
    """Test that media pause service calls function."""
    mock_entity_id = await setup_mock_component(hass)
    mock_func = (
        "homeassistant.components.ps4.media_player.pyps4.Ps4Async.remote_control"
    )

    with patch(mock_func) as mock_call:
        await hass.services.async_call(
            "media_player", "media_pause", {TargetKey.ENTITY_ID: mock_entity_id}
        )
        await hass.async_block_till_done()

    assert len(mock_call.mock_calls) == 1


async def test_media_stop(hass: HomeAssistant) -> None:
    """Test that media stop service calls function."""
    mock_entity_id = await setup_mock_component(hass)
    mock_func = (
        "homeassistant.components.ps4.media_player.pyps4.Ps4Async.remote_control"
    )

    with patch(mock_func) as mock_call:
        await hass.services.async_call(
            "media_player", "media_stop", {TargetKey.ENTITY_ID: mock_entity_id}
        )
        await hass.async_block_till_done()

    assert len(mock_call.mock_calls) == 1


async def test_select_source(
    hass: HomeAssistant, patch_load_json_object: MagicMock
) -> None:
    """Test that select source service calls function with title."""
    patch_load_json_object.return_value = {MOCK_TITLE_ID: MOCK_GAMES_DATA}
    with patch("pyps4_2ndscreen.ps4.get_status", return_value=MOCK_STATUS_IDLE):
        mock_entity_id = await setup_mock_component(hass)

    with (
        patch("pyps4_2ndscreen.ps4.Ps4Async.start_title") as mock_call,
        patch("homeassistant.components.ps4.media_player.PS4Device.async_update"),
    ):
        # Test with title name.
        await hass.services.async_call(
            "media_player",
            "select_source",
            {
                TargetKey.ENTITY_ID: mock_entity_id,
                MediaPlayerServiceArgument.SOURCE: MOCK_TITLE_NAME,
            },
            blocking=True,
        )

    assert len(mock_call.mock_calls) == 1


async def test_select_source_caps(
    hass: HomeAssistant, patch_load_json_object: MagicMock
) -> None:
    """Test that select source service calls function with upper case title."""
    patch_load_json_object.return_value = {MOCK_TITLE_ID: MOCK_GAMES_DATA}
    with patch("pyps4_2ndscreen.ps4.get_status", return_value=MOCK_STATUS_IDLE):
        mock_entity_id = await setup_mock_component(hass)

    with (
        patch("pyps4_2ndscreen.ps4.Ps4Async.start_title") as mock_call,
        patch("homeassistant.components.ps4.media_player.PS4Device.async_update"),
    ):
        # Test with title name in caps.
        await hass.services.async_call(
            "media_player",
            "select_source",
            {
                TargetKey.ENTITY_ID: mock_entity_id,
                MediaPlayerServiceArgument.SOURCE: MOCK_TITLE_NAME.upper(),
            },
            blocking=True,
        )

    assert len(mock_call.mock_calls) == 1


async def test_select_source_id(
    hass: HomeAssistant, patch_load_json_object: MagicMock
) -> None:
    """Test that select source service calls function with Title ID."""
    patch_load_json_object.return_value = {MOCK_TITLE_ID: MOCK_GAMES_DATA}
    with patch("pyps4_2ndscreen.ps4.get_status", return_value=MOCK_STATUS_IDLE):
        mock_entity_id = await setup_mock_component(hass)

    with (
        patch("pyps4_2ndscreen.ps4.Ps4Async.start_title") as mock_call,
        patch("homeassistant.components.ps4.media_player.PS4Device.async_update"),
    ):
        # Test with title ID.
        await hass.services.async_call(
            "media_player",
            "select_source",
            {
                TargetKey.ENTITY_ID: mock_entity_id,
                MediaPlayerServiceArgument.SOURCE: MOCK_TITLE_ID,
            },
            blocking=True,
        )

    assert len(mock_call.mock_calls) == 1


async def test_ps4_send_command(hass: HomeAssistant) -> None:
    """Test that ps4 send command service calls function."""
    mock_entity_id = await setup_mock_component(hass)

    with patch("pyps4_2ndscreen.ps4.Ps4Async.remote_control") as mock_call:
        await hass.services.async_call(
            DOMAIN,
            "send_command",
            {
                CommonServiceArgument.ENTITY_ID: mock_entity_id,
                PS4ServiceArgument.COMMAND: "ps",
            },
            blocking=True,
        )

    assert len(mock_call.mock_calls) == 1


async def test_entry_is_unloaded(hass: HomeAssistant) -> None:
    """Test that entry is unloaded."""
    mock_entry = MockConfigEntry(
        domain=ps4.DOMAIN, data=MOCK_DATA, version=VERSION, entry_id=MOCK_ENTRY_ID
    )
    mock_entity_id = await setup_mock_component(hass, mock_entry)
    mock_unload = await hass.config_entries.async_unload(mock_entry.entry_id)

    assert mock_unload is True
    assert not hass.data[PS4_DATA].devices

    # Test that callback listener for entity is removed from protocol.
    assert not hass.data[PS4_DATA].protocol.callbacks

    assert hass.states.get(mock_entity_id) is None


async def test_title_data_fetched_from_poll(
    hass: HomeAssistant, patch_get_status: MagicMock
) -> None:
    """Test title data is fetched when parsing status in an executor thread."""
    patch_get_status.return_value = MOCK_STATUS_PLAYING

    mock_result = MagicMock()
    mock_result.name = MOCK_TITLE_NAME
    mock_result.cover_art = MOCK_TITLE_ART_URL
    mock_result.game_type = "not_an_app"

    mock_func = (
        "homeassistant.components.ps4.media_player"
        ".pyps4.Ps4Async.async_get_ps_store_data"
    )
    with patch(mock_func, return_value=mock_result) as mock_fetch:
        mock_entity_id = await setup_mock_component(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert len(mock_fetch.mock_calls) == 1

    mock_state = hass.states.get(mock_entity_id)
    mock_attrs = dict(mock_state.attributes)

    assert mock_state.state == STATE_PLAYING
    assert (
        mock_attrs.get(MediaPlayerEntityStateAttribute.MEDIA_TITLE) == MOCK_TITLE_NAME
    )
    assert (
        mock_attrs.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE)
        == MOCK_TITLE_TYPE
    )


async def test_title_data_fetched_before_entity_added(
    hass: HomeAssistant, patch_get_status: MagicMock
) -> None:
    """Test fetching title data before the entity is added does not raise.

    Entities are added with update_before_add, so the first poll runs while the
    entity has no entity_id yet, and the fetch it starts can finish before the
    entity is added.
    """
    patch_get_status.return_value = MOCK_STATUS_PLAYING

    mock_result = MagicMock()
    mock_result.name = MOCK_TITLE_NAME
    mock_result.cover_art = MOCK_TITLE_ART_URL
    mock_result.game_type = "not_an_app"

    mock_entry = MockConfigEntry(
        domain=ps4.DOMAIN, data=MOCK_DATA, version=VERSION, entry_id=MOCK_ENTRY_ID
    )
    mock_entity = PS4Device(
        mock_entry,
        MOCK_NAME,
        MOCK_HOST,
        MOCK_REGION,
        MagicMock(async_get_ps_store_data=AsyncMock(return_value=mock_result)),
        MOCK_CREDS,
    )
    mock_entity.hass = hass
    assert mock_entity.entity_id is None

    await mock_entity.async_get_title_data(MOCK_TITLE_ID, MOCK_TITLE_NAME)

    # The data is kept, the platform writes it out when the entity is added
    assert mock_entity.media_title == MOCK_TITLE_NAME
    assert mock_entity.media_content_type == MediaType.GAME
