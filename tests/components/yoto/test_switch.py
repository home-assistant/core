"""Tests for the Yoto switch platform."""

import asyncio
from dataclasses import replace
from datetime import time
from typing import Any
from unittest.mock import MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion
from yoto_api import Alarm, YotoError

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.time import (
    DOMAIN as TIME_DOMAIN,
    TimeService,
    TimeServiceArgument,
)
from homeassistant.components.yoto.const import DOMAIN, SCAN_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import PLAYER_ID

pytestmark = pytest.mark.usefixtures("setup_credentials")


async def _setup(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """Set up the integration with only the switch platform."""
    with patch("homeassistant.components.yoto.PLATFORMS", [Platform.SWITCH]):
        await setup_integration(hass, mock_config_entry)


@pytest.mark.usefixtures("mock_yoto_client")
async def test_all_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot every Yoto switch entity."""
    await _setup(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_available_when_offline(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Config is written over REST, so entities stay available when offline."""
    player = next(iter(mock_yoto_client.players.values()))
    player.is_online = False

    await _setup(hass, mock_config_entry)

    state = hass.states.get("switch.nursery_yoto_bluetooth_pairing")
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


async def test_auto_brightness_requires_light_sensor(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Auto-brightness switches only exist on devices with a light sensor."""
    player = next(iter(mock_yoto_client.players.values()))
    player.device = replace(player.device, device_family="v2")

    await _setup(hass, mock_config_entry)

    assert hass.states.get("switch.nursery_yoto_bluetooth_pairing") is not None
    assert hass.states.get("switch.nursery_yoto_day_mode_automatic_brightness") is None
    assert (
        hass.states.get("switch.nursery_yoto_night_mode_automatic_brightness") is None
    )


@pytest.mark.parametrize(
    ("entity_id", "expected_fields"),
    [
        pytest.param(
            "switch.nursery_yoto_bluetooth_pairing",
            {"bluetooth_enabled": True},
            id="bluetooth-pairing",
        ),
        pytest.param(
            "switch.nursery_yoto_maximum_headphone_volume",
            {"headphones_volume_limited": True},
            id="max-headphone-volume",
        ),
        pytest.param(
            "switch.nursery_yoto_day_mode_automatic_brightness",
            {"day_display_brightness_auto": True},
            id="day-auto-brightness",
        ),
        pytest.param(
            "switch.nursery_yoto_night_mode_automatic_brightness",
            {"night_display_brightness_auto": True},
            id="night-auto-brightness",
        ),
    ],
)
async def test_turn_on(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    expected_fields: dict[str, bool],
) -> None:
    """Turning a switch on writes the matching player config field."""
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_yoto_client.set_player_config.assert_awaited_once_with(
        PLAYER_ID, **expected_fields
    )
    mock_yoto_client.update_player_info.assert_awaited_once_with(PLAYER_ID)


@pytest.mark.parametrize(
    ("entity_id", "expected_fields"),
    [
        pytest.param(
            "switch.nursery_yoto_bluetooth_pairing",
            {"bluetooth_enabled": False},
            id="bluetooth-pairing",
        ),
        pytest.param(
            "switch.nursery_yoto_maximum_headphone_volume",
            {"headphones_volume_limited": False},
            id="max-headphone-volume",
        ),
        pytest.param(
            "switch.nursery_yoto_day_mode_automatic_brightness",
            {"day_display_brightness_auto": False},
            id="day-auto-brightness",
        ),
        pytest.param(
            "switch.nursery_yoto_night_mode_automatic_brightness",
            {"night_display_brightness_auto": False},
            id="night-auto-brightness",
        ),
    ],
)
async def test_turn_off(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    expected_fields: dict[str, bool],
) -> None:
    """Turning a switch off writes the matching player config field."""
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_yoto_client.set_player_config.assert_awaited_once_with(
        PLAYER_ID, **expected_fields
    )
    mock_yoto_client.update_player_info.assert_awaited_once_with(PLAYER_ID)


async def test_turn_on_failure(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A failed config write raises a Home Assistant error."""
    await _setup(hass, mock_config_entry)
    mock_yoto_client.set_player_config.side_effect = YotoError("MQTT timeout")

    with pytest.raises(
        HomeAssistantError, match="Failed to update Yoto player settings"
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: "switch.nursery_yoto_bluetooth_pairing"},
            blocking=True,
        )


ALARM_1 = "switch.nursery_yoto_alarm_1"
ALARM_2 = "switch.nursery_yoto_alarm_2"


@pytest.mark.parametrize(
    ("service", "expected_enabled"),
    [
        pytest.param(SwitchService.TURN_ON, True, id="turn-on"),
        pytest.param(SwitchService.TURN_OFF, False, id="turn-off"),
    ],
)
async def test_alarm_toggle(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: SwitchService,
    expected_enabled: bool,
) -> None:
    """Toggling an alarm rewrites the full list with only that alarm changed."""
    alarms = mock_yoto_client.players[PLAYER_ID].info.config.alarms
    alarms[1] = replace(alarms[1], enabled=not expected_enabled)
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: ALARM_2}, blocking=True
    )

    # Fetched before the write to keep app-side changes, and after it to
    # pick up the order Yoto stored.
    assert mock_yoto_client.update_player_info.await_args_list == [call(PLAYER_ID)] * 2
    mock_yoto_client.set_alarms.assert_awaited_once_with(
        PLAYER_ID, [alarms[0], replace(alarms[1], enabled=expected_enabled)]
    )


async def test_concurrent_alarm_edits_across_platforms(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Concurrent switch and time edits of one player's alarms both persist."""
    with patch(
        "homeassistant.components.yoto.PLATFORMS", [Platform.SWITCH, Platform.TIME]
    ):
        await setup_integration(hass, mock_config_entry)
    config = mock_yoto_client.players[PLAYER_ID].info.config
    original = list(config.alarms)

    async def _fetch(player_id: str) -> None:
        await asyncio.sleep(0)

    async def _write(player_id: str, alarms: list[Alarm]) -> None:
        # Yield before storing so an unserialized edit would read the stale list.
        await asyncio.sleep(0)
        config.alarms = list(alarms)

    mock_yoto_client.update_player_info.side_effect = _fetch
    mock_yoto_client.set_alarms.side_effect = _write

    await asyncio.gather(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ALARM_2},
            blocking=True,
        ),
        hass.services.async_call(
            TIME_DOMAIN,
            TimeService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: "time.nursery_yoto_alarm_1_time",
                TimeServiceArgument.TIME: time(6, 0),
            },
            blocking=True,
        ),
    )

    assert config.alarms == [
        replace(original[0], time=time(6, 0)),
        replace(original[1], enabled=True),
    ]


async def test_concurrent_alarm_and_config_edits(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Concurrent alarm and day mode edits of one player both persist."""
    with patch(
        "homeassistant.components.yoto.PLATFORMS", [Platform.SWITCH, Platform.TIME]
    ):
        await setup_integration(hass, mock_config_entry)
    info = mock_yoto_client.players[PLAYER_ID].info
    original = info.config

    async def _write(player_id: str, **fields: Any) -> None:
        # Like the library, read the whole config, merge, and write it all back.
        config = info.config
        await asyncio.sleep(0)
        info.config = replace(config, **fields)

    async def _write_alarms(player_id: str, alarms: list[Alarm]) -> None:
        await _write(player_id, alarms=alarms)

    mock_yoto_client.set_player_config.side_effect = _write
    mock_yoto_client.set_alarms.side_effect = _write_alarms

    await asyncio.gather(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ALARM_2},
            blocking=True,
        ),
        hass.services.async_call(
            TIME_DOMAIN,
            TimeService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: "time.nursery_yoto_day_mode_start",
                TimeServiceArgument.TIME: time(8, 0),
            },
            blocking=True,
        ),
    )

    assert info.config == replace(
        original,
        day_time=time(8, 0),
        alarms=[original.alarms[0], replace(original.alarms[1], enabled=True)],
    )


async def test_alarm_write_failure(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A failed alarm write raises a Home Assistant error."""
    await _setup(hass, mock_config_entry)
    mock_yoto_client.set_alarms.side_effect = YotoError("boom")

    with pytest.raises(
        HomeAssistantError, match="Failed to update Yoto player settings"
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: ALARM_1},
            blocking=True,
        )


async def test_alarm_refresh_failure(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Nothing is written when the latest alarm list cannot be fetched."""
    await _setup(hass, mock_config_entry)
    mock_yoto_client.update_player_info.side_effect = YotoError("boom")

    with pytest.raises(
        HomeAssistantError, match="Failed to update Yoto player settings"
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: ALARM_1},
            blocking=True,
        )
    mock_yoto_client.set_alarms.assert_not_awaited()


async def test_alarm_removed_before_write(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Writing to an alarm deleted in the app since the last poll is refused."""
    await _setup(hass, mock_config_entry)
    config = mock_yoto_client.players[PLAYER_ID].info.config

    async def _fetch_trimmed(device_id: str) -> None:
        config.alarms = config.alarms[:1]

    mock_yoto_client.update_player_info.side_effect = _fetch_trimmed

    with pytest.raises(HomeAssistantError, match="Alarm 2 no longer exists"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: ALARM_2},
            blocking=True,
        )
    await hass.async_block_till_done()

    mock_yoto_client.set_alarms.assert_not_awaited()
    assert entity_registry.async_get(ALARM_2) is None


async def test_alarms_added_and_removed(
    hass: HomeAssistant,
    mock_yoto_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Alarm entities follow the alarms configured in the Yoto app."""
    await _setup(hass, mock_config_entry)
    config = mock_yoto_client.players[PLAYER_ID].info.config
    assert hass.states.get(ALARM_2) is not None

    config.alarms = [
        *config.alarms,
        Alarm(days_enabled="1111111", enabled=True, time=time(9, 0)),
    ]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("switch.nursery_yoto_alarm_3")
    assert state is not None
    assert state.state == "on"

    config.alarms = config.alarms[:1]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ALARM_1) is not None
    for entity_id in (ALARM_2, "switch.nursery_yoto_alarm_3"):
        assert hass.states.get(entity_id) is None
        assert entity_registry.async_get(entity_id) is None


async def test_stale_alarm_removed_on_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_yoto_client: MagicMock,
) -> None:
    """Alarm entities for slots deleted while Home Assistant was stopped are removed."""
    mock_config_entry.add_to_hass(hass)
    stale = entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{PLAYER_ID}_alarm_5_enabled",
        config_entry=mock_config_entry,
    )
    unrelated = entity_registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        f"{PLAYER_ID}_bluetooth_pairing",
        config_entry=mock_config_entry,
    )

    await _setup(hass, mock_config_entry)

    assert entity_registry.async_get(stale.entity_id) is None
    assert entity_registry.async_get(unrelated.entity_id) is not None
