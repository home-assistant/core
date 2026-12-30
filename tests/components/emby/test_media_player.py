"""Test the Emby media player."""

from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pyemby import EmbyAuthError, EmbyConnectionError, EmbyError
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.emby.const import DOMAIN
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PLATFORM,
    CONF_PORT,
    CONF_SSL,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import setup_integration
from .conftest import TV_DEVICE_ID
from .const import ENTRY_ID, SERVER_ID

TV_ENTITY_ID = "media_player.living_room_tv"
YAML_CONFIG = {
    MEDIA_PLAYER_DOMAIN: {
        CONF_PLATFORM: DOMAIN,
        CONF_HOST: "192.168.1.10",
        CONF_API_KEY: "test-api-key",
    }
}

COMMANDS = [
    pytest.param(MediaPlayerService.MEDIA_PLAY, {}, "media_play", (), id="play"),
    pytest.param(MediaPlayerService.MEDIA_PAUSE, {}, "media_pause", (), id="pause"),
    pytest.param(MediaPlayerService.MEDIA_STOP, {}, "media_stop", (), id="stop"),
    pytest.param(MediaPlayerService.MEDIA_NEXT_TRACK, {}, "media_next", (), id="next"),
    pytest.param(
        MediaPlayerService.MEDIA_PREVIOUS_TRACK, {}, "media_previous", (), id="previous"
    ),
    pytest.param(
        MediaPlayerService.MEDIA_SEEK,
        {MediaPlayerServiceArgument.SEEK_POSITION: 42},
        "media_seek",
        (42,),
        id="seek",
    ),
]


@pytest.fixture
async def setup_emby(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
) -> None:
    """Set up the integration and report the server's client sessions."""
    await setup_integration(hass, mock_config_entry)
    mock_emby_server.add_new_devices_callback.call_args.args[0](0)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_emby")
async def test_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the media players created for the client sessions."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("setup_emby")
async def test_devices(
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the devices created for the server and its client sessions."""
    devices = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert len(devices) == 3
    for device in devices:
        assert device == snapshot(name=next(iter(device.identifiers))[1])


@pytest.mark.usefixtures("setup_emby")
@pytest.mark.parametrize(
    ("tv_name", "entity_id", "name"),
    [
        pytest.param("Living room TV", TV_ENTITY_ID, "Living room TV", id="named"),
        pytest.param(
            None, "media_player.unnamed_device", "Unnamed Device", id="unnamed"
        ),
        pytest.param("", "media_player.unnamed_device", "Unnamed Device", id="empty"),
    ],
)
async def test_name(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    entity_id: str,
    name: str,
) -> None:
    """Test the media player takes its device's name, with a fallback when unnamed."""
    assert (
        entity_registry.async_get_entity_id(
            MEDIA_PLAYER_DOMAIN, DOMAIN, f"{SERVER_ID}_{TV_DEVICE_ID}"
        )
        == entity_id
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == name
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{SERVER_ID}_{TV_DEVICE_ID}"), ENTRY_ID
    )
    assert device is not None
    assert device.name == name


@pytest.mark.usefixtures("setup_emby")
async def test_device_updated_with_session(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_devices: dict[str, MagicMock],
    mock_emby_server: MagicMock,
) -> None:
    """Test a client rename and app update are applied to the device."""
    update_callback = mock_emby_server.add_update_callback.call_args_list[0].args[0]

    mock_devices[TV_DEVICE_ID].name = "Bedroom TV"
    mock_devices[TV_DEVICE_ID].app_version = "3.0.21"
    update_callback(TV_DEVICE_ID)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{SERVER_ID}_{TV_DEVICE_ID}"), ENTRY_ID
    )
    assert device is not None
    assert device.name == "Bedroom TV"
    assert device.sw_version == "3.0.21"
    state = hass.states.get(TV_ENTITY_ID)
    assert state is not None
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Bedroom TV"


@pytest.mark.usefixtures("setup_emby")
async def test_availability_follows_session(
    hass: HomeAssistant,
    mock_devices: dict[str, MagicMock],
    mock_emby_server: MagicMock,
) -> None:
    """Test the entity is unavailable while its session is inactive."""
    update_callback = mock_emby_server.add_update_callback.call_args_list[0].args[0]
    new_devices_callback = mock_emby_server.add_new_devices_callback.call_args.args[0]

    # pyEmby marks the device inactive before calling its update callback
    mock_devices[TV_DEVICE_ID].is_active = False
    update_callback(TV_DEVICE_ID)
    assert hass.states.get(TV_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_devices[TV_DEVICE_ID].is_active = True
    new_devices_callback(0)
    update_callback(TV_DEVICE_ID)
    await hass.async_block_till_done()
    assert hass.states.get(TV_ENTITY_ID).state == MediaPlayerState.PLAYING
    assert len(hass.states.async_entity_ids(MEDIA_PLAYER_DOMAIN)) == 2


@pytest.mark.usefixtures("setup_emby")
async def test_availability_follows_connection(
    hass: HomeAssistant, mock_emby_server: MagicMock
) -> None:
    """Test the entity is unavailable while the server connection is down."""
    assert hass.states.get(TV_ENTITY_ID).state == MediaPlayerState.PLAYING
    connection_callback = mock_emby_server.add_connection_callback.call_args_list[
        0
    ].args[0]

    mock_emby_server.connected = False
    connection_callback(False)
    assert hass.states.get(TV_ENTITY_ID).state == STATE_UNAVAILABLE

    mock_emby_server.connected = True
    connection_callback(True)
    assert hass.states.get(TV_ENTITY_ID).state == MediaPlayerState.PLAYING


@pytest.mark.parametrize(
    "config_entry_id",
    [
        pytest.param(None, id="yaml_platform"),
        pytest.param(ENTRY_ID, id="config_entry"),
    ],
)
async def test_migrate_unique_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
    config_entry_id: str | None,
) -> None:
    """Test a media player with the client key as unique ID moves to the server's."""
    mock_config_entry.add_to_hass(hass)
    old_entity = entity_registry.async_get_or_create(
        MEDIA_PLAYER_DOMAIN, DOMAIN, TV_DEVICE_ID, suggested_object_id="emby_old_tv"
    )
    entity_registry.async_update_entity(
        old_entity.entity_id, config_entry_id=config_entry_id, name="My TV"
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_emby_server.add_new_devices_callback.call_args.args[0](0)
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get(old_entity.entity_id)
    assert entity_entry.unique_id == f"{SERVER_ID}_{TV_DEVICE_ID}"
    assert entity_entry.config_entry_id == mock_config_entry.entry_id
    assert entity_entry.name == "My TV"
    assert hass.states.get(old_entity.entity_id).state == MediaPlayerState.PLAYING
    assert not hass.states.get(TV_ENTITY_ID)


async def test_migration_skipped_when_unique_id_taken(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
) -> None:
    """Test media players are still added when the server's unique ID is taken."""
    mock_config_entry.add_to_hass(hass)
    migrated_entity = entity_registry.async_get_or_create(
        MEDIA_PLAYER_DOMAIN,
        DOMAIN,
        f"{SERVER_ID}_{TV_DEVICE_ID}",
        config_entry=mock_config_entry,
        suggested_object_id="emby_tv",
    )
    # Created by a version without the server ID after a downgrade
    old_entity = entity_registry.async_get_or_create(
        MEDIA_PLAYER_DOMAIN,
        DOMAIN,
        TV_DEVICE_ID,
        config_entry=mock_config_entry,
        suggested_object_id="emby_tv_2",
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_emby_server.add_new_devices_callback.call_args.args[0](0)
    await hass.async_block_till_done()

    assert entity_registry.async_get(old_entity.entity_id).unique_id == TV_DEVICE_ID
    assert hass.states.get(migrated_entity.entity_id).state == MediaPlayerState.PLAYING
    assert hass.states.get("media_player.phone").state == MediaPlayerState.IDLE


async def test_unique_id_of_other_server_not_migrated(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
) -> None:
    """Test a media player of another server keeps its unique ID."""
    other_entry = MockConfigEntry(domain=DOMAIN, unique_id="other-server-id")
    other_entry.add_to_hass(hass)
    other_entity = entity_registry.async_get_or_create(
        MEDIA_PLAYER_DOMAIN,
        DOMAIN,
        TV_DEVICE_ID,
        config_entry=other_entry,
        suggested_object_id="emby_other_tv",
    )

    await setup_integration(hass, mock_config_entry)
    mock_emby_server.add_new_devices_callback.call_args.args[0](0)
    await hass.async_block_till_done()

    assert entity_registry.async_get(other_entity.entity_id).unique_id == TV_DEVICE_ID
    entity_entry = entity_registry.async_get(TV_ENTITY_ID)
    assert entity_entry.unique_id == f"{SERVER_ID}_{TV_DEVICE_ID}"
    assert entity_entry.config_entry_id == mock_config_entry.entry_id


@pytest.mark.usefixtures("setup_emby")
async def test_media_position(
    hass: HomeAssistant,
    mock_emby_server: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the media position is reported in whole seconds after an update."""
    update_callback = mock_emby_server.add_update_callback.call_args_list[0].args[0]

    update_callback(TV_DEVICE_ID)

    state = hass.states.get(TV_ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 600
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        == dt_util.utcnow()
    )


@pytest.mark.usefixtures("setup_emby")
async def test_media_position_change_within_a_second(
    hass: HomeAssistant,
    mock_emby_server: MagicMock,
    mock_devices: dict[str, MagicMock],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a position change within the same whole second updates the timestamp."""
    update_callback = mock_emby_server.add_update_callback.call_args_list[0].args[0]
    update_callback(TV_DEVICE_ID)

    # Resumed after a pause, a fraction of a second further on
    freezer.tick(60)
    mock_devices[TV_DEVICE_ID].media_position = 600.9
    update_callback(TV_DEVICE_ID)

    state = hass.states.get(TV_ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 600
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        == dt_util.utcnow()
    )


async def test_unavailable_until_connected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
) -> None:
    """Test the entity is unavailable until the server connection is live."""
    mock_emby_server.connected = False
    await setup_integration(hass, mock_config_entry)
    mock_emby_server.add_new_devices_callback.call_args.args[0](0)
    await hass.async_block_till_done()

    assert hass.states.get(TV_ENTITY_ID).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_emby")
@pytest.mark.parametrize(("service", "service_data", "command", "args"), COMMANDS)
async def test_media_commands(
    hass: HomeAssistant,
    mock_devices: dict[str, MagicMock],
    service: str,
    service_data: dict[str, int],
    command: str,
    args: tuple[int, ...],
) -> None:
    """Test media player commands are sent to the session."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: TV_ENTITY_ID, **service_data},
        blocking=True,
    )

    getattr(mock_devices[TV_DEVICE_ID], command).assert_awaited_once_with(*args)


@pytest.mark.usefixtures("setup_emby")
@pytest.mark.parametrize(("service", "service_data", "command", "args"), COMMANDS)
@pytest.mark.parametrize(
    ("side_effect", "translation_key"),
    [
        pytest.param(EmbyAuthError("Unauthorized"), "invalid_auth", id="auth"),
        pytest.param(EmbyConnectionError("Timeout"), "cannot_connect", id="connection"),
        pytest.param(
            EmbyError("HTTP 404: Session not found."), "command_failed", id="refused"
        ),
    ],
)
async def test_media_command_errors(
    hass: HomeAssistant,
    mock_devices: dict[str, MagicMock],
    service: str,
    service_data: dict[str, int],
    command: str,
    args: tuple[int, ...],
    side_effect: EmbyError,
    translation_key: str,
) -> None:
    """Test a failed command raises a translated HomeAssistantError."""
    getattr(mock_devices[TV_DEVICE_ID], command).side_effect = side_effect

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: TV_ENTITY_ID, **service_data},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == translation_key


@pytest.mark.usefixtures("mock_emby_server")
async def test_yaml_import(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test the YAML platform is imported and a deprecation issue is created."""
    assert await async_setup_component(hass, MEDIA_PLAYER_DOMAIN, YAML_CONFIG)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )


@pytest.mark.parametrize(
    ("extra_config", "port"),
    [
        pytest.param({}, 8096, id="default_port"),
        pytest.param({CONF_SSL: True}, 8920, id="default_ssl_port"),
        pytest.param({CONF_SSL: True, CONF_PORT: 443}, 443, id="custom_port"),
    ],
)
async def test_yaml_import_failed(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_emby_server: MagicMock,
    snapshot: SnapshotAssertion,
    extra_config: dict[str, bool | int],
    port: int,
) -> None:
    """Test a failed YAML import creates an issue for the failed server."""
    mock_emby_server.get_server_info.side_effect = EmbyAuthError("rejected")

    assert await async_setup_component(
        hass,
        MEDIA_PLAYER_DOMAIN,
        {MEDIA_PLAYER_DOMAIN: {**YAML_CONFIG[MEDIA_PLAYER_DOMAIN], **extra_config}},
    )
    await hass.async_block_till_done()

    assert not hass.config_entries.async_entries(DOMAIN)
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_yaml_import_issue_invalid_auth_192.168.1.10_{port}"
    )
    assert issue
    assert issue.translation_placeholders == snapshot


async def test_yaml_reimport_unreachable(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    mock_emby_server: MagicMock,
) -> None:
    """Test re-importing a configured server that is offline asks to remove the YAML."""
    mock_config_entry.add_to_hass(hass)
    mock_emby_server.get_server_info.side_effect = EmbyConnectionError("boom")

    assert await async_setup_component(hass, MEDIA_PLAYER_DOMAIN, YAML_CONFIG)
    await hass.async_block_till_done()

    assert not issue_registry.async_get_issue(
        DOMAIN, "deprecated_yaml_import_issue_cannot_connect_192.168.1.10_8096"
    )
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )
