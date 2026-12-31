"""Test optional input names for Panasonic Viera TVs without input discovery."""

from datetime import timedelta
from unittest.mock import Mock
from urllib.error import HTTPError

from panasonic_viera import Keys, SOAPError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    get_schema_suggested_value,
)
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.diagnostics import REDACTED
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.panasonic_viera.const import CONF_INPUT_SOURCES
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util.dt import utcnow

from .conftest import MOCK_INPUTS

ENTITY_ID = "media_player.panasonic_viera_tv"
SOURCES = MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
SOURCE = MediaPlayerEntityStateAttribute.INPUT_SOURCE


async def _configure(
    hass: HomeAssistant, entry: MockConfigEntry, names: dict[str, str]
) -> None:
    """Configure inputs through the options flow and wait for the reload."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=names
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def _select(hass: HomeAssistant, source: str) -> None:
    """Select a source through the media player."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: source},
        blocking=True,
    )


@pytest.mark.parametrize(
    ("field", "key"),
    [
        ("tv", Keys.TV),
        ("hdmi1", Keys.HMDI_1),
        ("hdmi2", Keys.HMDI_2),
        ("hdmi3", Keys.HMDI_3),
        ("hdmi4", Keys.HMDI_4),
    ],
)
async def test_named_input(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_remote: Mock,
    field: str,
    key: Keys,
) -> None:
    """Expose only configured names and send only a fixed input key."""
    mock_remote.list_inputs.side_effect = HTTPError(None, 404, None, None, None)
    mock_remote.get_input.reset_mock()
    await _configure(hass, init_integration, {field: "  Player  "})
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[SOURCES] == ["Player"]
    assert SOURCE not in state.attributes
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & MediaPlayerEntityFeature.SELECT_SOURCE
    )
    await _select(hass, "Player")
    mock_remote.send_key.assert_called_once_with(key.value)
    mock_remote.set_input.assert_not_called()
    mock_remote.get_input.assert_not_called()
    assert hass.states.get(ENTITY_ID).attributes[SOURCE] == "Player"


async def test_input_options(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_remote: Mock
) -> None:
    """Names are distinct, editable and removable."""
    mock_remote.list_inputs.side_effect = SOAPError()
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"hdmi1": "Games", "hdmi2": " games "}
    )
    assert result["errors"] == {"base": "duplicate_name"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"hdmi1": "Games", "hdmi2": "Player", "hdmi3": "   "},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).attributes[SOURCES] == ["Games", "Player"]
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert get_schema_suggested_value(result["data_schema"].schema, "hdmi2") == "Player"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert SOURCES not in state.attributes
    assert (
        not state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & MediaPlayerEntityFeature.SELECT_SOURCE
    )
    mock_remote.send_key.assert_not_called()


async def test_discovery_takes_priority(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_remote: Mock
) -> None:
    """Keep PAC feedback even with names configured."""
    await _configure(hass, init_integration, {"hdmi2": "Games"})
    assert hass.states.get(ENTITY_ID).attributes[SOURCES] == MOCK_INPUTS
    await _select(hass, "HDMI2")
    mock_remote.set_input.assert_called_once_with("HDMI2")
    mock_remote.send_key.assert_not_called()
    assert hass.states.get(ENTITY_ID).attributes[SOURCE] == "HDMI2"


@pytest.mark.parametrize("poll_before_off", [False, True])
async def test_input_failure(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_remote: Mock,
    poll_before_off: bool,
) -> None:
    """Reject unknown names and retain the last successful selection on failure."""
    mock_remote.list_inputs.side_effect = SOAPError()
    await _configure(hass, init_integration, {"hdmi1": "Player", "hdmi2": "Games"})
    with pytest.raises(ServiceValidationError):
        await _select(hass, "NRC_POWER-ONOFF")
    mock_remote.send_key.assert_not_called()
    await _select(hass, "Player")
    mock_remote.send_key.reset_mock()
    mock_remote.send_key.side_effect = SOAPError()
    with pytest.raises(HomeAssistantError, match="command"):
        await _select(hass, "Games")
    mock_remote.send_key.assert_called_once_with(Keys.HMDI_2.value)
    mock_remote.send_key.reset_mock(side_effect=True)
    if poll_before_off:
        async_fire_time_changed(hass, utcnow() + timedelta(minutes=2))
        await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[SOURCE] == "Player"
    mock_remote.get_mute.side_effect = SOAPError()
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_remote.send_key.assert_called_once_with(Keys.POWER.value)


async def test_standby(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_remote: Mock
) -> None:
    """Do not wake the TV to select a named input."""
    mock_remote.get_mute.side_effect = SOAPError()
    await _configure(hass, init_integration, {"hdmi1": "Player"})
    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    with pytest.raises(HomeAssistantError, match="Turn on") as err:
        await _select(hass, "Player")
    assert err.value.translation_key == "tv_off"
    mock_remote.send_key.assert_not_called()
    mock_remote.set_input.assert_not_called()


@pytest.mark.parametrize(
    ("probe_error", "selection", "expected_sources", "expected_source"),
    [
        pytest.param(SOAPError(), "Games", ["Games"], None, id="manual"),
        pytest.param(None, "HDMI2", MOCK_INPUTS, "HDMI1", id="discovered"),
    ],
)
async def test_input_after_reload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_remote: Mock,
    probe_error: SOAPError | None,
    selection: str,
    expected_sources: list[str],
    expected_source: str | None,
) -> None:
    """Keep the input list but only restore a selection reported by the TV."""
    mock_remote.list_inputs.side_effect = probe_error
    await _configure(hass, init_integration, {"hdmi2": "Games"})
    await _select(hass, selection)
    assert hass.states.get(ENTITY_ID).attributes[SOURCE] == selection

    mock_remote.get_input.return_value = "HDMI1"
    mock_remote.reset_mock()
    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[SOURCES] == expected_sources
    assert state.attributes.get(SOURCE) == expected_source
    mock_remote.send_key.assert_not_called()
    mock_remote.set_input.assert_not_called()


async def test_discovery_after_standby(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_remote: Mock
) -> None:
    """A TV first seen in standby can still supply its own inputs when awake."""
    mock_remote.get_mute.side_effect = SOAPError()
    await _configure(hass, init_integration, {"hdmi1": "Player"})
    assert hass.states.get(ENTITY_ID).attributes[SOURCES] == ["Player"]

    mock_remote.get_mute.side_effect = None
    async_fire_time_changed(hass, utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[SOURCES] == MOCK_INPUTS
    assert state.attributes[SOURCE] == MOCK_INPUTS[0]
    await _select(hass, "HDMI2")
    mock_remote.set_input.assert_called_once_with("HDMI2")
    mock_remote.send_key.assert_not_called()


async def test_names_redacted(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_remote: Mock,
    hass_client: ClientSessionGenerator,
) -> None:
    """Keep private labels out of shared TV diagnostics."""
    mock_remote.list_inputs.side_effect = SOAPError()
    await _configure(hass, init_integration, {"hdmi1": "Private label"})
    await _select(hass, "Private label")
    data = await get_diagnostics_for_config_entry(hass, hass_client, init_integration)
    assert data["entry"]["options"][CONF_INPUT_SOURCES] == REDACTED
    assert "Private label" not in str(data)


async def test_renamed_source(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_remote: Mock
) -> None:
    """A reload must not claim or accept an old source after a rename."""
    mock_remote.list_inputs.side_effect = SOAPError()
    await _configure(hass, init_integration, {"hdmi1": "Player"})
    await _select(hass, "Player")
    await _configure(hass, init_integration, {"hdmi1": "Console"})
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[SOURCES] == ["Console"]
    assert SOURCE not in state.attributes
    with pytest.raises(ServiceValidationError) as err:
        await _select(hass, "Player")
    assert err.value.translation_key == "unknown_input"
    assert err.value.translation_placeholders == {"source": "Player"}
    mock_remote.send_key.assert_called_once_with(Keys.HMDI_1.value)
