"""Test Music Assistant select entities."""

from unittest.mock import AsyncMock, MagicMock, call

from music_assistant_models.dsp import DSPConfig, DSPConfigPreset
from music_assistant_models.enums import EventType
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.music_assistant.const import DOMAIN
from homeassistant.components.music_assistant.select import PLAYER_OPTIONS_SELECT
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import LOCALE_EN, async_get_translations

from .common import (
    setup_integration_from_fixtures,
    snapshot_music_assistant_entities,
    trigger_subscription_callback,
)


async def test_select_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    music_assistant_client: MagicMock,
) -> None:
    """Test select entities."""
    await setup_integration_from_fixtures(hass, music_assistant_client)
    snapshot_music_assistant_entities(hass, entity_registry, snapshot, Platform.SELECT)


async def test_select_action(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test select set action."""
    mass_player_id = "00:00:00:00:00:01"
    mass_option_key = "link_audio_delay"
    entity_id = "select.test_player_1_link_audio_delay"

    option_sub_translation_key = "balanced_translation"
    option_sub_key = "balanced"

    await setup_integration_from_fixtures(hass, music_assistant_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state != option_sub_translation_key

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: entity_id,
            SelectServiceArgument.OPTION: option_sub_translation_key,
        },
        blocking=True,
    )

    assert music_assistant_client.send_command.call_count == 1
    assert music_assistant_client.send_command.call_args == call(
        "players/cmd/set_option",
        player_id=mass_player_id,
        option_key=mass_option_key,
        option_value=option_sub_key,
    )

    # test invalid option
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: entity_id,
                SelectServiceArgument.OPTION: "non_existing_key",
            },
            blocking=True,
        )


async def test_external_update(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test external value update."""
    mass_player_id = "00:00:00:00:00:01"
    mass_option_key = "link_audio_delay"
    entity_id = "select.test_player_1_link_audio_delay"

    await setup_integration_from_fixtures(hass, music_assistant_client)

    # get current option and remove it
    select_option = next(
        option
        for option in music_assistant_client.players._players[mass_player_id].options
        if option.key == mass_option_key
    )
    music_assistant_client.players._players[mass_player_id].options.remove(
        select_option
    )

    # set new value different from previous one
    previous_value = select_option.value
    new_value = "audio_sync"
    new_value_translation = "audio_sync_translation"
    select_option.value = new_value
    assert previous_value != select_option.value
    music_assistant_client.players._players[mass_player_id].options.append(
        select_option
    )

    await trigger_subscription_callback(
        hass, music_assistant_client, EventType.PLAYER_OPTIONS_UPDATED, mass_player_id
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.state == new_value_translation


async def test_ignored(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that non-compatible player options are ignored."""
    config_entry = await setup_integration_from_fixtures(hass, music_assistant_client)
    registry_entries = er.async_entries_for_config_entry(
        entity_registry, config_entry_id=config_entry.entry_id
    )
    # we only have a single non read-only and non-boolean player option
    assert sum(1 for entry in registry_entries if entry.domain == SELECT_DOMAIN) == 1


async def test_name_translation_availability(
    hass: HomeAssistant,
) -> None:
    """Verify available translation keys are in strings.json."""
    # verify, that PLAYER_OPTIONS_SELECT matches strings.json
    translations = await async_get_translations(
        hass, language=LOCALE_EN, category="entity", integrations=[DOMAIN]
    )
    prefix = f"component.{DOMAIN}.entity.{Platform.SELECT.value}."
    for translation_key in PLAYER_OPTIONS_SELECT:
        assert translations.get(f"{prefix}{translation_key}.name") is not None, (
            f"{translation_key} is missing in strings.json for platform select"
        )


NIGHT = DSPConfigPreset(name="Night", config=DSPConfig(), preset_id="night")
PARTY = DSPConfigPreset(name="Party", config=DSPConfig(), preset_id="party")


def _mock_dsp_state(
    client: MagicMock,
    presets: list[DSPConfigPreset],
    player_configs: dict[str, DSPConfig],
) -> None:
    client.config.dsp_presets = presets
    client.config.player_dsp_config = MagicMock(side_effect=player_configs.get)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_dsp_preset_select(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test the DSP preset select shows and applies the preset of a player."""
    music_assistant_client.server_info.schema_version = 101
    player_configs = {"00:00:00:00:00:01": DSPConfig(enabled=True, preset_id="night")}
    _mock_dsp_state(music_assistant_client, [NIGHT, PARTY], player_configs)
    config = music_assistant_client.config
    config.apply_dsp_preset = AsyncMock()
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "select.test_player_1_dsp_preset"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Night"
    assert state.attributes["options"] == ["Night", "Party"]

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: entity_id,
            SelectServiceArgument.OPTION: "Party",
        },
        blocking=True,
    )
    assert config.apply_dsp_preset.call_args == call("00:00:00:00:00:01", "party")

    # the select follows the config the server reports, also while DSP is off,
    # and shows no preset when the config matches none of them
    for preset_id, expected_state in (("deleted", STATE_UNKNOWN), ("party", "Party")):
        player_configs["00:00:00:00:00:01"] = DSPConfig(
            enabled=False, preset_id=preset_id
        )
        await trigger_subscription_callback(
            hass,
            music_assistant_client,
            EventType.PLAYER_DSP_CONFIG_UPDATED,
            "00:00:00:00:00:01",
            player_configs["00:00:00:00:00:01"].to_dict(),
        )
        state = hass.states.get(entity_id)
        assert state
        assert state.state == expected_state

    # the presets follow the server, without any the select is unavailable
    for presets, expected_state in (([PARTY], "Party"), ([], STATE_UNAVAILABLE)):
        config.dsp_presets = presets
        await trigger_subscription_callback(
            hass,
            music_assistant_client,
            EventType.DSP_PRESETS_UPDATED,
            data=[preset.to_dict() for preset in presets],
        )
        state = hass.states.get(entity_id)
        assert state
        assert state.state == expected_state

    # a group applies the DSP of each member
    assert hass.states.get("select.test_group_player_1_dsp_preset") is None


@pytest.mark.parametrize(
    ("option", "expected_preset_id"),
    [
        pytest.param("Night (night_1)", "night_1", id="same_name"),
        pytest.param("Night (night_1) (copy)", "copy", id="name_matches_label"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_dsp_preset_select_same_names(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    option: str,
    expected_preset_id: str,
) -> None:
    """Test presets with the same name or label can each be shown and applied."""
    music_assistant_client.server_info.schema_version = 101
    _mock_dsp_state(
        music_assistant_client,
        [
            DSPConfigPreset(name="Night", config=DSPConfig(), preset_id="night_1"),
            DSPConfigPreset(name="Night", config=DSPConfig(), preset_id="night_2"),
            PARTY,
            DSPConfigPreset(
                name="Night (night_1)", config=DSPConfig(), preset_id="copy"
            ),
        ],
        {"00:00:00:00:00:01": DSPConfig(enabled=True, preset_id="night_2")},
    )
    config = music_assistant_client.config
    config.apply_dsp_preset = AsyncMock()
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "select.test_player_1_dsp_preset"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Night (night_2)"
    assert state.attributes["options"] == [
        "Night (night_1)",
        "Night (night_2)",
        "Party",
        "Night (night_1) (copy)",
    ]

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: entity_id,
            SelectServiceArgument.OPTION: option,
        },
        blocking=True,
    )
    assert config.apply_dsp_preset.call_args == call(
        "00:00:00:00:00:01", expected_preset_id
    )


@pytest.mark.parametrize(
    ("presets", "player_configs", "event", "object_id"),
    [
        pytest.param(
            [],
            {"00:00:00:00:00:01": DSPConfig(preset_id="night")},
            EventType.DSP_PRESETS_UPDATED,
            None,
            id="no_presets",
        ),
        pytest.param(
            [NIGHT],
            {},
            EventType.PLAYER_DSP_CONFIG_UPDATED,
            "00:00:00:00:00:01",
            id="no_player_config",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_dsp_preset_select_unavailable(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
    presets: list[DSPConfigPreset],
    player_configs: dict[str, DSPConfig],
    event: EventType,
    object_id: str | None,
) -> None:
    """Test the DSP preset select is unavailable until the DSP state arrives."""
    music_assistant_client.server_info.schema_version = 101
    _mock_dsp_state(music_assistant_client, presets, player_configs)
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entity_id = "select.test_player_1_dsp_preset"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE

    music_assistant_client.config.dsp_presets = [NIGHT]
    player_configs["00:00:00:00:00:01"] = DSPConfig(preset_id="night")
    await trigger_subscription_callback(hass, music_assistant_client, event, object_id)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Night"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_dsp_preset_select_dsp_state_not_loaded(
    hass: HomeAssistant,
    music_assistant_client: MagicMock,
) -> None:
    """Test the DSP preset select is unavailable while the client has no DSP state."""
    music_assistant_client.server_info.schema_version = 101
    await setup_integration_from_fixtures(hass, music_assistant_client)
    state = hass.states.get("select.test_player_1_dsp_preset")
    assert state
    assert state.state == STATE_UNAVAILABLE


async def test_dsp_preset_select_registry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    music_assistant_client: MagicMock,
) -> None:
    """Test the DSP preset select is a disabled config entity."""
    music_assistant_client.server_info.schema_version = 101
    await setup_integration_from_fixtures(hass, music_assistant_client)
    entry = entity_registry.async_get("select.test_player_1_dsp_preset")
    assert entry
    assert entry.unique_id == "00:00:00:00:00:01_dsp_preset"
    assert entry.entity_category is EntityCategory.CONFIG
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_dsp_preset_select_older_server(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    music_assistant_client: MagicMock,
) -> None:
    """Test a server below schema 101 gets no DSP preset select."""
    music_assistant_client.server_info.schema_version = 100
    await setup_integration_from_fixtures(hass, music_assistant_client)
    assert entity_registry.async_get("select.test_player_1_dsp_preset") is None
