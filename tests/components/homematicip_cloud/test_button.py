"""Tests for HomematicIP Cloud button."""

import json
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from homematicip.base.enums import UserRole
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.homematicip_cloud import DOMAIN
from homeassistant.components.homematicip_cloud.const import (
    HMIPC_AUTHTOKEN,
    HMIPC_CLIENT_ID,
    HMIPC_HAPID,
    HMIPC_NAME,
)
from homeassistant.const import STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .helper import AUTH_TOKEN, FIXTURE_DATA, HomeFactory, get_and_check_entity_basics


async def test_hmip_garage_door_controller_button(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    default_mock_hap_factory: HomeFactory,
) -> None:
    """Test HomematicipGarageDoorControllerButton."""
    entity_id = "button.garagentor"
    entity_name = "Garagentor"
    device_model = "HmIP-WGC"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    get_and_check_entity_basics(hass, mock_hap, entity_id, entity_name, device_model)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN

    now = dt_util.parse_datetime("2021-01-09 12:00:00+00:00")
    freezer.move_to(now)
    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == now.isoformat()


async def test_hmip_full_flush_lock_controller_button(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    default_mock_hap_factory: HomeFactory,
    full_flush_lock_controller_device_data: dict[str, Any],
) -> None:
    """Test HomematicIP full flush lock controller opener button.

    The button must pull the latch on the ACCESS_AUTHORIZATION_CHANNEL with
    role DOOR_OPENER_ACTUATOR (channel 9 in the fixture), not call
    send_start_impulse on the underlying DOOR_SWITCH_CHANNEL. The former is
    the only endpoint non-admin clients are allowed to invoke; the latter
    fails with CLIENT_ACCESS_DENIED for non-admin clients.
    """
    entity_id = "button.universal_motorschloss_controller_door_opener"
    entity_name = "Universal Motorschloss Controller Door opener"
    device_model = "HmIP-FLC"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Universal Motorschloss Controller"],
        extra_devices=[full_flush_lock_controller_device_data],
    )

    get_and_check_entity_basics(hass, mock_hap, entity_id, entity_name, device_model)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN

    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]
    auth_channel = next(
        ch
        for ch in hmip_device.functionalChannels
        if ch.functionalChannelType.name == "ACCESS_AUTHORIZATION_CHANNEL"
        and ch.channelRole == "DOOR_OPENER_ACTUATOR"
    )

    with (
        patch.object(
            auth_channel, "async_pull_latch", new_callable=AsyncMock
        ) as mock_pull_latch,
        patch.object(
            hmip_device, "send_start_impulse_async", new_callable=AsyncMock
        ) as mock_send_start_impulse,
    ):
        now = dt_util.parse_datetime("2021-01-09 12:00:00+00:00")
        freezer.move_to(now)
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    mock_pull_latch.assert_awaited_once_with()
    mock_send_start_impulse.assert_not_awaited()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == now.isoformat()


async def test_hmip_full_flush_lock_controller_button_missing_channel(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    full_flush_lock_controller_device_data: dict[str, Any],
) -> None:
    """Button is not created when the door-opener auth channel is missing."""
    # Strip the access-authorization channel for DOOR_OPENER_ACTUATOR so the
    # setup detection function rejects the device.
    full_flush_lock_controller_device_data["functionalChannels"].pop("9")
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Universal Motorschloss Controller"],
        extra_devices=[full_flush_lock_controller_device_data],
    )

    entity_id = "button.universal_motorschloss_controller_door_opener"
    assert hass.states.get(entity_id) is None
    assert entity_id not in mock_hap.hmip_device_by_entity_id


async def test_hmip_full_flush_door_controller_button(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    default_mock_hap_factory: HomeFactory,
    full_flush_door_controller_device_data: dict[str, Any],
) -> None:
    """Test the door opener button on an HmIP-FDC (auth channel 4, not 9)."""
    entity_id = "button.turoffner_haustuer_door_opener"
    entity_name = "Turoffner Haustuer Door opener"
    device_model = "HmIP-FDC"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Turoffner Haustuer"],
        extra_devices=[full_flush_door_controller_device_data],
    )

    get_and_check_entity_basics(hass, mock_hap, entity_id, entity_name, device_model)

    hmip_device = mock_hap.hmip_device_by_entity_id[entity_id]
    auth_channel = next(
        ch
        for ch in hmip_device.functionalChannels
        if ch.functionalChannelType.name == "ACCESS_AUTHORIZATION_CHANNEL"
        and ch.channelRole == "DOOR_OPENER_ACTUATOR"
    )
    assert auth_channel.index == 4

    with (
        patch.object(
            auth_channel, "async_pull_latch", new_callable=AsyncMock
        ) as mock_pull_latch,
        patch.object(
            hmip_device, "send_start_impulse_async", new_callable=AsyncMock
        ) as mock_send_start_impulse,
    ):
        now = dt_util.parse_datetime("2021-01-09 12:00:00+00:00")
        freezer.move_to(now)
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    mock_pull_latch.assert_awaited_once_with()
    mock_send_start_impulse.assert_not_awaited()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == now.isoformat()


async def test_hmip_identify_button(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the identify button of a device that supports identify."""
    entity_id = "button.bsl2_identify"
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS",
        [Platform.BUTTON],
    ):
        mock_hap = await default_mock_hap_factory.async_get_mock_hap(
            test_devices=["BSL2"], test_groups=[]
        )

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_hap.config_entry.entry_id
    )

    base_channel = mock_hap.hmip_device_by_entity_id[entity_id].functionalChannels[0]
    with patch.object(
        base_channel, "async_set_identify", new_callable=AsyncMock
    ) as mock_set_identify:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    mock_set_identify.assert_awaited_once_with()


async def test_hmip_identify_button_not_supported(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test that a device without identify support gets no identify button."""
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS",
        [Platform.BUTTON],
    ):
        await default_mock_hap_factory.async_get_mock_hap(
            test_devices=["Garagentor"], test_groups=[]
        )

    assert hass.states.get("button.garagentor_identify") is None
    assert hass.states.get("button.garagentor")


async def test_hmip_identify_button_restricted_client(
    hass: HomeAssistant, mock_connection
) -> None:
    """Test that a restricted client gets no identify buttons."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="3014F711A000000BAD0CAAAA",
        data={
            HMIPC_HAPID: "3014F711A000000BAD0CAAAA",
            HMIPC_AUTHTOKEN: AUTH_TOKEN,
            HMIPC_NAME: "",
            HMIPC_CLIENT_ID: "00000000-0000-0000-0000-000000000000",
        },
    )
    with patch(
        "homeassistant.components.homematicip_cloud.hap.PLATFORMS",
        [Platform.BUTTON],
    ):
        mock_hap = await HomeFactory(hass, mock_connection, entry).async_get_mock_hap(
            test_devices=["BSL2"], test_groups=[]
        )

        assert hass.states.get("button.bsl2_identify") is None

        home = mock_hap.home
        home.search_client_by_id(
            "00000000-0000-0000-0000-000000000000"
        ).userRole = UserRole.USER
        with patch(
            "homeassistant.components.homematicip_cloud.hap.HomematicipHAP.get_hap",
            return_value=home,
        ):
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()

    assert hass.states.get("button.bsl2_identify")


async def test_hmip_garage_door_controller_button_unknown_device_type(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test a device type the library does not know gets the impulse button."""
    device_data = json.loads(FIXTURE_DATA)["devices"]["3014F7110000000000000WGC"]
    device_data.update(id="3014F711000000000000UNKN", label="Unknown", type="NEW")
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Unknown"], extra_devices=[device_data]
    )
    _, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, "button.unknown", "Unknown", "HmIP-WGC"
    )

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.unknown"},
        blocking=True,
    )

    impulse_channel = next(
        channel for channel in hmip_device.functionalChannels if channel.index == 2
    )
    assert impulse_channel.mock_calls[-1][0] == "async_send_start_impulse"
