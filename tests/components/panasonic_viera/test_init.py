"""Test the Panasonic Viera setup process."""

from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_mock_service,
    flush_store,
    mock_platform,
)

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerService,
)
from homeassistant.components.panasonic_viera.const import (
    ATTR_DEVICE_INFO,
    ATTR_UDN,
    CONF_ON_ACTION,
    DEFAULT_NAME,
    DOMAIN,
)
from homeassistant.components.remote import DOMAIN as REMOTE_DOMAIN, RemoteService
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_MAC, STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from .conftest import (
    MOCK_CONFIG_DATA,
    MOCK_DEVICE_INFO,
    MOCK_ENCRYPTION_DATA,
    MOCK_MAC,
    MOCK_UDN,
    get_mock_remote,
)


async def test_setup_entry_encrypted(hass: HomeAssistant, mock_remote) -> None:
    """Test setup with encrypted config entry."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_DEVICE_INFO[ATTR_UDN],
        data={**MOCK_CONFIG_DATA, **MOCK_ENCRYPTION_DATA, **MOCK_DEVICE_INFO},
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    state_remote = hass.states.get("remote.panasonic_viera_tv")

    assert state_tv
    assert state_tv.name == DEFAULT_NAME

    assert state_remote
    assert state_remote.name == DEFAULT_NAME


async def test_setup_entry_encrypted_missing_device_info(
    hass: HomeAssistant, mock_remote
) -> None:
    """Test setup with encrypted config entry and missing device info."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_CONFIG_DATA[CONF_HOST],
        data={**MOCK_CONFIG_DATA, **MOCK_ENCRYPTION_DATA},
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_entry.data[ATTR_DEVICE_INFO] == MOCK_DEVICE_INFO
    assert mock_entry.unique_id == MOCK_DEVICE_INFO[ATTR_UDN]

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    state_remote = hass.states.get("remote.panasonic_viera_tv")

    assert state_tv
    assert state_tv.name == DEFAULT_NAME

    assert state_remote
    assert state_remote.name == DEFAULT_NAME


async def test_setup_entry_encrypted_missing_device_info_none(
    hass: HomeAssistant,
) -> None:
    """Test setup with encrypted config entry and device info set to None."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_CONFIG_DATA[CONF_HOST],
        data={**MOCK_CONFIG_DATA, **MOCK_ENCRYPTION_DATA},
    )

    mock_entry.add_to_hass(hass)

    mock_remote = get_mock_remote(device_info=None)

    with patch(
        "homeassistant.components.panasonic_viera.RemoteControl",
        return_value=mock_remote,
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_entry.data[ATTR_DEVICE_INFO] is None
        assert mock_entry.unique_id == MOCK_CONFIG_DATA[CONF_HOST]

        state_tv = hass.states.get("media_player.panasonic_viera_tv")
        state_remote = hass.states.get("remote.panasonic_viera_tv")

        assert state_tv
        assert state_tv.name == DEFAULT_NAME

        assert state_remote
        assert state_remote.name == DEFAULT_NAME


async def test_setup_entry_unencrypted(hass: HomeAssistant, mock_remote) -> None:
    """Test setup with unencrypted config entry."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_DEVICE_INFO[ATTR_UDN],
        data={**MOCK_CONFIG_DATA, **MOCK_DEVICE_INFO},
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    state_remote = hass.states.get("remote.panasonic_viera_tv")

    assert state_tv
    assert state_tv.name == DEFAULT_NAME

    assert state_remote
    assert state_remote.name == DEFAULT_NAME


async def test_setup_entry_unencrypted_missing_device_info(
    hass: HomeAssistant, mock_remote
) -> None:
    """Test setup with unencrypted config entry and missing device info."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_CONFIG_DATA[CONF_HOST],
        data={**MOCK_CONFIG_DATA},
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_entry.data[ATTR_DEVICE_INFO] == MOCK_DEVICE_INFO
    assert mock_entry.unique_id == MOCK_DEVICE_INFO[ATTR_UDN]

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    state_remote = hass.states.get("remote.panasonic_viera_tv")

    assert state_tv
    assert state_tv.name == DEFAULT_NAME

    assert state_remote
    assert state_remote.name == DEFAULT_NAME


async def test_setup_entry_unencrypted_missing_device_info_none(
    hass: HomeAssistant,
) -> None:
    """Test setup with unencrypted config entry and device info set to None."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_CONFIG_DATA[CONF_HOST],
        data={**MOCK_CONFIG_DATA},
    )

    mock_entry.add_to_hass(hass)

    mock_remote = get_mock_remote(device_info=None)

    with patch(
        "homeassistant.components.panasonic_viera.RemoteControl",
        return_value=mock_remote,
    ):
        await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_entry.data[ATTR_DEVICE_INFO] is None
        assert mock_entry.unique_id == MOCK_CONFIG_DATA[CONF_HOST]

        state_tv = hass.states.get("media_player.panasonic_viera_tv")
        state_remote = hass.states.get("remote.panasonic_viera_tv")

        assert state_tv
        assert state_tv.name == DEFAULT_NAME

        assert state_remote
        assert state_remote.name == DEFAULT_NAME


async def test_setup_config_flow_initiated(
    hass: HomeAssistant, mock_remote: Mock
) -> None:
    """Test if config flow is initiated in setup."""
    with patch(
        "homeassistant.components.panasonic_viera.config_flow.RemoteControl",
        return_value=mock_remote,
    ):
        assert (
            await async_setup_component(
                hass,
                DOMAIN,
                {DOMAIN: {CONF_HOST: "0.0.0.0"}},
            )
            is True
        )
        await hass.async_block_till_done()

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_setup_config_flow_not_connected(hass: HomeAssistant) -> None:
    """Test no config flow is left behind when the TV cannot be reached."""
    with patch(
        "homeassistant.components.panasonic_viera.config_flow.RemoteControl",
        side_effect=OSError,
    ):
        assert (
            await async_setup_component(
                hass,
                DOMAIN,
                {DOMAIN: {CONF_HOST: "0.0.0.0"}},
            )
            is True
        )
        await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress() == []


async def test_setup_unload_entry(hass: HomeAssistant, mock_remote) -> None:
    """Test if config entry is unloaded."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_DEVICE_INFO[ATTR_UDN],
        data={**MOCK_CONFIG_DATA},
    )

    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_unload(mock_entry.entry_id)
    assert mock_entry.state is ConfigEntryState.NOT_LOADED

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    state_remote = hass.states.get("remote.panasonic_viera_tv")

    assert state_tv.state == STATE_UNAVAILABLE
    assert state_remote.state == STATE_UNAVAILABLE

    await hass.config_entries.async_remove(mock_entry.entry_id)
    await hass.async_block_till_done()

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    state_remote = hass.states.get("remote.panasonic_viera_tv")

    assert state_tv is None
    assert state_remote is None


@pytest.mark.parametrize(
    ("udn", "extra_data", "expected_mac", "expected_connections"),
    [
        pytest.param(
            MOCK_UDN,
            {},
            MOCK_MAC,
            {(dr.CONNECTION_NETWORK_MAC, MOCK_MAC)},
            id="mac_in_udn",
        ),
        pytest.param(
            MOCK_UDN,
            {CONF_MAC: "aa:bb:cc:dd:ee:ff"},
            "aa:bb:cc:dd:ee:ff",
            {(dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")},
            id="mac_already_known",
        ),
        pytest.param(
            "uuid:4D454930-0600-1000-8000-FFFFFFFFFFFF",
            {},
            None,
            set(),
            id="random_node",
        ),
        pytest.param(
            "uuid:12345678-1234-4234-8234-123456789abc",
            {},
            None,
            set(),
            id="not_time_based",
        ),
        pytest.param("mock-unique-id", {}, None, set(), id="not_a_uuid"),
    ],
)
@pytest.mark.usefixtures("mock_remote")
async def test_setup_entry_device_connections(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    udn: str,
    extra_data: dict[str, str],
    expected_mac: str | None,
    expected_connections: set[tuple[str, str]],
) -> None:
    """Test the MAC address embedded in the UDN becomes a device connection."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=udn,
        data={
            **MOCK_CONFIG_DATA,
            ATTR_DEVICE_INFO: {**MOCK_DEVICE_INFO, ATTR_UDN: udn},
            **extra_data,
        },
    )
    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_entry.data.get(CONF_MAC) == expected_mac
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, udn), mock_entry.entry_id
    )
    assert device is not None
    assert device.connections == expected_connections


REMOTE_ENTITY_ID = "remote.panasonic_viera_tv"
MEDIA_PLAYER_ENTITY_ID = "media_player.panasonic_viera_tv"
ISSUE_ID = "turn_on_action_removed_{}"
YAML_ON_ACTION = [
    {"action": "test.turn_on", "data": {"value": "{{ 1 + 1 }}"}},
    {"delay": "00:00:00"},
]
STORED_ON_ACTION = [{"action": "test.turn_on", "data": {"value": "stored"}}]


async def _setup_yaml(hass: HomeAssistant, on_action: list[dict[str, Any]]) -> None:
    """Set up the integration from YAML with a turn on action."""
    assert await async_setup_component(
        hass, DOMAIN, {DOMAIN: {CONF_HOST: "0.0.0.0", CONF_ON_ACTION: on_action}}
    )
    await hass.async_block_till_done()


def _add_entry(
    hass: HomeAssistant, minor_version: int = 2, **data: Any
) -> MockConfigEntry:
    """Add a config entry of the TV the YAML configuration refers to."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_DEVICE_INFO[ATTR_UDN],
        minor_version=minor_version,
        data={**MOCK_CONFIG_DATA, ATTR_DEVICE_INFO: MOCK_DEVICE_INFO, **data},
    )
    mock_entry.add_to_hass(hass)
    return mock_entry


async def _turn_on(hass: HomeAssistant) -> None:
    """Turn on the TV with its remote entity."""
    await hass.services.async_call(
        REMOTE_DOMAIN,
        RemoteService.TURN_ON,
        {TargetKey.ENTITY_ID: REMOTE_ENTITY_ID},
        blocking=True,
    )


@pytest.mark.parametrize(
    ("domain", "service", "entity_id"),
    [
        pytest.param(
            REMOTE_DOMAIN, RemoteService.TURN_ON, REMOTE_ENTITY_ID, id="remote"
        ),
        pytest.param(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.TURN_ON,
            MEDIA_PLAYER_ENTITY_ID,
            id="media_player",
        ),
    ],
)
async def test_import_turn_on_action_not_stored(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_remote: Mock,
    domain: str,
    service: str,
    entity_id: str,
) -> None:
    """Test a converted turn on action from YAML is run but not stored."""
    calls = async_mock_service(hass, "test", "turn_on")
    with patch(
        "homeassistant.components.panasonic_viera.config_flow.RemoteControl",
        return_value=mock_remote,
    ):
        await _setup_yaml(hass, YAML_ON_ACTION)

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_ON_ACTION] is None
    await flush_store(hass.config_entries._store)
    stored_entries = hass_storage["core.config_entries"]["data"]["entries"]
    assert [stored["data"] for stored in stored_entries] == [dict(entry.data)]

    await hass.services.async_call(
        domain, service, {TargetKey.ENTITY_ID: entity_id}, blocking=True
    )

    assert [call.data for call in calls] == [{"value": 2}]


@pytest.mark.usefixtures("mock_remote")
async def test_turn_on_action_from_yaml_existing_entry(hass: HomeAssistant) -> None:
    """Test the turn on action of an existing entry is taken from YAML."""
    calls = async_mock_service(hass, "test", "turn_on")
    entry = _add_entry(hass)

    await _setup_yaml(hass, YAML_ON_ACTION)

    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.state is ConfigEntryState.LOADED
    await _turn_on(hass)

    assert [call.data for call in calls] == [{"value": 2}]


@pytest.mark.parametrize(
    ("stored_action", "config", "expected_calls", "issue_expected"),
    [
        pytest.param(
            STORED_ON_ACTION,
            {DOMAIN: {CONF_HOST: "0.0.0.0", CONF_ON_ACTION: YAML_ON_ACTION}},
            [{"value": 2}],
            False,
            id="stored_action_with_yaml_action",
        ),
        pytest.param(
            STORED_ON_ACTION,
            {DOMAIN: {CONF_HOST: "0.0.0.0"}},
            [],
            True,
            id="stored_action_yaml_without_action",
        ),
        pytest.param(STORED_ON_ACTION, {}, [], True, id="stored_action_no_yaml"),
        pytest.param(None, {}, [], False, id="no_stored_action"),
    ],
)
@pytest.mark.usefixtures("mock_remote")
async def test_migrate_turn_on_action(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    stored_action: list[dict[str, Any]] | None,
    config: dict[str, Any],
    expected_calls: list[dict[str, Any]],
    issue_expected: bool,
) -> None:
    """Test the turn on action stored by older versions is removed."""
    calls = async_mock_service(hass, "test", "turn_on")
    entry = _add_entry(hass, minor_version=1, **{CONF_ON_ACTION: stored_action})

    assert await async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 1
    assert entry.minor_version == 2
    assert entry.data == {**MOCK_CONFIG_DATA, ATTR_DEVICE_INFO: MOCK_DEVICE_INFO}
    assert (
        issue_registry.async_get_issue(DOMAIN, ISSUE_ID.format(entry.entry_id))
        is not None
    ) is issue_expected

    await _turn_on(hass)

    assert [call.data for call in calls] == expected_calls


@pytest.mark.usefixtures("mock_remote")
async def test_migrate_turn_on_action_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test the issue raised when a stored turn on action is removed."""
    entry = _add_entry(hass, minor_version=1, **{CONF_ON_ACTION: STORED_ON_ACTION})

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, ISSUE_ID.format(entry.entry_id))
    assert issue is not None
    assert issue.config_entry_id == entry.entry_id
    assert issue.is_persistent
    assert not issue.is_fixable
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "turn_on_action_removed"
    assert issue.translation_placeholders == {
        "name": entry.title,
        "config": (
            "panasonic_viera:\n"
            "- host: 0.0.0.0\n"
            "  turn_on_action:\n"
            "  - action: test.turn_on\n"
            "    data:\n"
            "      value: stored\n"
        ),
    }
    assert (
        issue.learn_more_url
        == "https://www.home-assistant.io/integrations/panasonic_viera"
    )


@pytest.mark.usefixtures("mock_remote")
async def test_turn_on_action_issue_deleted_by_yaml(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test the issue is deleted once YAML provides the turn on action."""
    entry = _add_entry(hass)
    # The issue is persistent, so it is still there after the restart
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_ID.format(entry.entry_id),
        config_entry_id=entry.entry_id,
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="turn_on_action_removed",
        translation_placeholders={"name": entry.title, "config": ""},
    )

    await _setup_yaml(hass, YAML_ON_ACTION)

    assert entry.state is ConfigEntryState.LOADED
    assert (
        issue_registry.async_get_issue(DOMAIN, ISSUE_ID.format(entry.entry_id)) is None
    )


FAKE_DOMAIN = "fake_integration"


@pytest.fixture
def call_device_action(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> tuple[AsyncMock, str]:
    """Mock a device action platform whose schema converts the config."""
    hass.config.components.add(FAKE_DOMAIN)
    fake_entry = MockConfigEntry(domain=FAKE_DOMAIN)
    fake_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=fake_entry.entry_id, identifiers={(FAKE_DOMAIN, "power")}
    )
    call_action = AsyncMock()
    mock_platform(
        hass,
        f"{FAKE_DOMAIN}.device_action",
        Mock(
            ACTION_SCHEMA=cv.DEVICE_ACTION_BASE_SCHEMA.extend(
                {
                    probatio.Required("type"): "wake",
                    probatio.Required("level"): probatio.Coerce(int),
                }
            ),
            async_call_action_from_config=call_action,
            spec=["ACTION_SCHEMA", "async_call_action_from_config"],
        ),
    )
    return call_action, device.id


@pytest.mark.usefixtures("mock_remote")
async def test_turn_on_action_device_action_validated(
    hass: HomeAssistant, call_device_action: tuple[AsyncMock, str]
) -> None:
    """Test the turn on action runs the device action as validated by its platform."""
    call_action, device_id = call_device_action
    _add_entry(hass)
    await _setup_yaml(
        hass,
        [{"domain": FAKE_DOMAIN, "device_id": device_id, "type": "wake", "level": "5"}],
    )

    await _turn_on(hass)

    call_action.assert_awaited_once()
    assert call_action.call_args.args[1] == {
        "domain": FAKE_DOMAIN,
        "device_id": device_id,
        "type": "wake",
        "level": 5,
    }


@pytest.mark.parametrize(
    ("action", "error"),
    [
        pytest.param(
            {"device_id": "unknown", "type": "wake", "level": "5"},
            "Unknown device 'unknown'",
            id="unknown_device",
        ),
        pytest.param(
            {"type": "wake", "level": "high"},
            "expected int at '[0].level'. Got 'high'",
            id="invalid_platform_schema",
        ),
    ],
)
@pytest.mark.usefixtures("mock_remote")
async def test_turn_on_action_invalid(
    hass: HomeAssistant,
    call_device_action: tuple[AsyncMock, str],
    caplog: pytest.LogCaptureFixture,
    action: dict[str, str],
    error: str,
) -> None:
    """Test an invalid turn on action is reported at setup and not used."""
    call_action, device_id = call_device_action
    entry = _add_entry(hass)
    await _setup_yaml(hass, [{"domain": FAKE_DOMAIN, "device_id": device_id, **action}])

    assert entry.state is ConfigEntryState.LOADED
    assert "Invalid turn_on_action for 0.0.0.0" in caplog.text
    assert error in caplog.text

    await _turn_on(hass)

    call_action.assert_not_called()
