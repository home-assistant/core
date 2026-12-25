"""Tests for HomematicIP Cloud locks."""

import json
from unittest.mock import patch

from homematicip.base.enums import LockState as HomematicLockState, MotorState
from homematicip.connection.rest_connection import RestResult
import pytest

from homeassistant.components.lock import LockEntityFeature, LockState
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .helper import (
    FIXTURE_DATA,
    HomeFactory,
    async_manipulate_test_data,
    get_and_check_entity_basics,
)


async def test_hmip_doorlockdrive(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipDoorLockDrive."""
    entity_id = "lock.haustuer"
    entity_name = "Haustuer"
    device_model = "HmIP-DLD"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert (
        ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == LockEntityFeature.OPEN
    )
    lock_channel = hmip_device.functionalChannels[1]

    await hass.services.async_call(
        "lock",
        "open",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert lock_channel.mock_calls[-1][0] == "async_set_lock_state"
    assert lock_channel.mock_calls[-1][1] == (HomematicLockState.OPEN,)

    await hass.services.async_call(
        "lock",
        "lock",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert lock_channel.mock_calls[-1][0] == "async_set_lock_state"
    assert lock_channel.mock_calls[-1][1] == (HomematicLockState.LOCKED,)

    await hass.services.async_call(
        "lock",
        "unlock",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert lock_channel.mock_calls[-1][0] == "async_set_lock_state"
    assert lock_channel.mock_calls[-1][1] == (HomematicLockState.UNLOCKED,)

    await async_manipulate_test_data(
        hass, hmip_device, "motorState", MotorState.CLOSING
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == LockState.LOCKING

    await async_manipulate_test_data(
        hass, hmip_device, "motorState", MotorState.OPENING
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == LockState.UNLOCKING


async def test_hmip_doorlockdrive_handle_errors(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test HomematicipDoorLockDrive."""
    entity_id = "lock.haustuer"
    entity_name = "Haustuer"
    device_model = "HmIP-DLD"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )
    with patch(
        "homematicip.base.functionalChannels.DoorLockChannel.async_set_lock_state",
        return_value=RestResult(
            status=400, text='{"errorCode": "CLIENT_ACCESS_DENIED"}'
        ),
    ):
        get_and_check_entity_basics(
            hass, mock_hap, entity_id, entity_name, device_model
        )

        with pytest.raises(HomeAssistantError, match="CLIENT_ACCESS_DENIED"):
            await hass.services.async_call(
                "lock",
                "open",
                {"entity_id": entity_id},
                blocking=True,
            )

        with pytest.raises(HomeAssistantError, match="CLIENT_ACCESS_DENIED"):
            await hass.services.async_call(
                "lock",
                "lock",
                {"entity_id": entity_id},
                blocking=True,
            )

        with pytest.raises(HomeAssistantError, match="CLIENT_ACCESS_DENIED"):
            await hass.services.async_call(
                "lock",
                "unlock",
                {"entity_id": entity_id},
                blocking=True,
            )

    assert '{"errorCode": "CLIENT_ACCESS_DENIED"}' in caplog.text


async def test_hmip_doorlockdrive_unknown_device_type(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test a device type the library does not know gets the lock of its channel."""
    device_data = json.loads(FIXTURE_DATA)["devices"]["3014F7110000000000000DLD"]
    device_data.update(id="3014F711000000000000UNKN", label="Unknown", type="NEW")
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Unknown"], extra_devices=[device_data]
    )
    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, "lock.unknown", "Unknown", "HmIP-DLD"
    )
    assert ha_state.state == LockState.LOCKED

    await hass.services.async_call(
        "lock", "unlock", {"entity_id": "lock.unknown"}, blocking=True
    )
    lock_channel = hmip_device.functionalChannels[1]
    assert lock_channel.mock_calls[-1][0] == "async_set_lock_state"
    assert lock_channel.mock_calls[-1][1] == (HomematicLockState.UNLOCKED,)

    await async_manipulate_test_data(
        hass, hmip_device, "motorState", MotorState.OPENING
    )
    assert hass.states.get("lock.unknown").state == LockState.UNLOCKING
