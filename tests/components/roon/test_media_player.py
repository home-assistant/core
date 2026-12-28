"""Test the roon media player."""

from collections.abc import AsyncGenerator
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.roon.const import DOMAIN
from homeassistant.components.roon.services import RoonService, RoonServiceArgument
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    EVENT_STATE_CHANGED,
    EVENT_STATE_REPORTED,
    TargetKey,
)
from homeassistant.core import Event, EventStateReportedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

KITCHEN_ENTITY_ID = "media_player.kitchen"
LOUNGE_ENTITY_ID = "media_player.lounge"
RENAMED_ENTITY_ID = "media_player.renamed"


async def test_group_members_follow_renamed_group_member(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test group members report the new entity_id of another renamed player."""
    source_controls = [
        {"display_name": "Speaker", "supports_standby": False, "status": "selected"}
    ]
    roonapi = MagicMock()
    roonapi.zones = {
        "zone_1": {
            "zone_id": "zone_1",
            "display_name": "Kitchen + Lounge",
            "state": "stopped",
            "settings": {"loop": "disabled", "shuffle": False},
            "outputs": [
                {
                    "output_id": "output_1",
                    "display_name": "Kitchen",
                    "source_controls": source_controls,
                },
                {
                    "output_id": "output_2",
                    "display_name": "Lounge",
                    "source_controls": source_controls,
                },
            ],
        }
    }
    roonapi.grouped_zone_names.return_value = ["Kitchen", "Lounge"]
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "1.1.1.1", CONF_API_KEY: "api_key"}
    )
    config_entry.add_to_hass(hass)
    with patch("homeassistant.components.roon.server.RoonApi", return_value=roonapi):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await config_entry.runtime_data.async_update_players()
        await hass.async_block_till_done()

    state = hass.states.get(LOUNGE_ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.GROUP_MEMBERS] == [
        KITCHEN_ENTITY_ID,
        LOUNGE_ENTITY_ID,
    ]
    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    state_reports: list[Event[EventStateReportedData]] = []

    @callback
    def _is_renamed(data: EventStateReportedData) -> bool:
        return data["entity_id"] == RENAMED_ENTITY_ID

    @callback
    def _capture_report(event: Event[EventStateReportedData]) -> None:
        state_reports.append(event)

    hass.bus.async_listen(
        EVENT_STATE_REPORTED, _capture_report, event_filter=_is_renamed
    )

    entity_registry.async_update_entity(
        KITCHEN_ENTITY_ID, new_entity_id=RENAMED_ENTITY_ID
    )
    await hass.async_block_till_done()

    for entity_id in (RENAMED_ENTITY_ID, LOUNGE_ENTITY_ID):
        state = hass.states.get(entity_id)
        assert state.attributes[MediaPlayerEntityStateAttribute.GROUP_MEMBERS] == [
            RENAMED_ENTITY_ID,
            LOUNGE_ENTITY_ID,
        ]
    # The renamed player's state is written once under the new entity_id; a
    # repeated identical write would be a state report
    assert [
        event.data["old_state"]
        for event in state_changes
        if event.data["entity_id"] == RENAMED_ENTITY_ID
    ] == [None]
    assert not state_reports

    assert await hass.config_entries.async_unload(config_entry.entry_id)


def _zone(zone_id: str, name: str, *players: str) -> dict:
    """Return a Roon zone with one output per player."""
    return {
        "zone_id": zone_id,
        "display_name": name,
        "state": "stopped",
        "settings": {"loop": "disabled", "shuffle": False},
        "outputs": [
            {
                "output_id": f"output_{player}",
                "zone_id": zone_id,
                "display_name": player,
                "can_group_with_output_ids": [
                    "output_Kitchen",
                    "output_Lounge",
                    "output_Study",
                ],
                "source_controls": [
                    {
                        "display_name": "Speaker",
                        "supports_standby": False,
                        "status": "selected",
                    }
                ],
            }
            for player in players
        ],
    }


@pytest.fixture
async def grouped_roonapi(hass: HomeAssistant) -> AsyncGenerator[MagicMock]:
    """Set up Roon with Kitchen and Lounge grouped, Study and Garden on their own."""
    roonapi = MagicMock()
    roonapi.zones = {
        zone["zone_id"]: zone
        for zone in (
            _zone("zone_1", "Kitchen + 1", "Kitchen", "Lounge"),
            _zone("zone_2", "Study", "Study"),
            _zone("zone_3", "Garden", "Garden"),
        )
    }
    roonapi.grouped_zone_names.side_effect = lambda output_id: (
        ["Kitchen", "Lounge"]
        if output_id in ("output_Kitchen", "output_Lounge")
        else []
    )
    config_entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "1.1.1.1", CONF_API_KEY: "api_key"}
    )
    config_entry.add_to_hass(hass)
    with patch("homeassistant.components.roon.server.RoonApi", return_value=roonapi):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        zones_callback = roonapi.register_state_callback.call_args.args[0]
        zones_callback("zones_changed", list(roonapi.zones))
        await hass.async_block_till_done()

    yield roonapi

    assert await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize(
    ("player", "group_members", "expected_outputs"),
    [
        pytest.param(
            "kitchen",
            ["lounge", "study"],
            ["output_Kitchen", "output_Lounge", "output_Study"],
            id="current_and_new_member",
        ),
        pytest.param(
            "lounge",
            ["kitchen", "study"],
            ["output_Lounge", "output_Kitchen", "output_Study"],
            id="from_second_member",
        ),
        pytest.param(
            "study",
            ["lounge"],
            ["output_Study", "output_Lounge"],
            id="grouped_player_to_ungrouped",
        ),
    ],
)
async def test_join_with_grouped_players(
    hass: HomeAssistant,
    grouped_roonapi: MagicMock,
    player: str,
    group_members: list[str],
    expected_outputs: list[str],
) -> None:
    """Test joining when some of the players are already in a group."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.JOIN,
        {
            TargetKey.ENTITY_ID: f"media_player.{player}",
            MediaPlayerServiceArgument.GROUP_MEMBERS: [
                f"media_player.{member}" for member in group_members
            ],
        },
        blocking=True,
    )

    grouped_roonapi.group_outputs.assert_called_once_with(expected_outputs)


async def test_join_incompatible_player(
    hass: HomeAssistant,
    grouped_roonapi: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a player that Roon can't group with the others is not joined."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.JOIN,
        {
            TargetKey.ENTITY_ID: KITCHEN_ENTITY_ID,
            MediaPlayerServiceArgument.GROUP_MEMBERS: ["media_player.garden"],
        },
        blocking=True,
    )

    grouped_roonapi.group_outputs.assert_not_called()
    assert "Can't join player Garden with Kitchen" in caplog.text


@pytest.mark.parametrize(
    ("player", "destination", "expected_outputs"),
    [
        pytest.param(
            "study", "kitchen", ("output_Study", "output_Kitchen"), id="to_first_member"
        ),
        pytest.param(
            "study", "lounge", ("output_Study", "output_Lounge"), id="to_second_member"
        ),
        pytest.param(
            "lounge", "study", ("output_Lounge", "output_Study"), id="from_group"
        ),
    ],
)
async def test_transfer_with_grouped_players(
    hass: HomeAssistant,
    grouped_roonapi: MagicMock,
    player: str,
    destination: str,
    expected_outputs: tuple[str, str],
) -> None:
    """Test transferring to and from a player that is in a group."""
    await hass.services.async_call(
        DOMAIN,
        RoonService.TRANSFER,
        {
            TargetKey.ENTITY_ID: f"media_player.{player}",
            RoonServiceArgument.TRANSFER_ID: f"media_player.{destination}",
        },
        blocking=True,
    )

    grouped_roonapi.transfer_zone.assert_called_once_with(*expected_outputs)


@pytest.mark.parametrize("destination", ["garden", "study"])
async def test_transfer_to_unavailable_destination(
    hass: HomeAssistant,
    grouped_roonapi: MagicMock,
    caplog: pytest.LogCaptureFixture,
    destination: str,
) -> None:
    """Test nothing is transferred to a missing player or to the player itself."""
    del grouped_roonapi.zones["zone_3"]

    await hass.services.async_call(
        DOMAIN,
        RoonService.TRANSFER,
        {
            TargetKey.ENTITY_ID: "media_player.study",
            RoonServiceArgument.TRANSFER_ID: f"media_player.{destination}",
        },
        blocking=True,
    )

    grouped_roonapi.transfer_zone.assert_not_called()
    assert f"Can't transfer from Study to {destination.title()}" in caplog.text
