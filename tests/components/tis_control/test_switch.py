"""Tests for the TIS Control switch platform."""

from collections.abc import AsyncGenerator
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.components.tis_control.const import DOMAIN
from homeassistant.components.tis_control.switch import RECOVERY_PROBE_INTERVAL
from homeassistant.const import (
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

ENTITY_ID = f"{SWITCH_DOMAIN}.tis_device_1_2_3_test_switch"

MOCK_RAW_API_RESPONSE = [
    {
        "name": "Test Switch",
        "device_id": [1, 2, 3],
        "channels": [{"Output": 1}],
        "is_protected": False,
        "gateway": "mock_gateway",
    }
]


async def _async_call_expecting_error(
    hass: HomeAssistant, service: str
) -> HomeAssistantError:
    """Call a switch service that must fail because the command did not succeed.

    Returns the raised error so the caller can inspect its translation data.
    """
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {"entity_id": ENTITY_ID}, blocking=True
        )
    return exc_info.value


@pytest.fixture
async def tis_switch(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_tis_api: MagicMock
) -> AsyncGenerator[MagicMock]:
    """Set up the TIS integration with a single mock switch and return the mock API instance."""
    mock_tis_api.get_entities.return_value = MOCK_RAW_API_RESPONSE

    with patch(
        "homeassistant.components.tis_control.switch.TISAPISwitch"
    ) as mock_api_switch_cls:
        # Configure the Switch Device wrapper mock.
        mock_switch_wrapper = mock_api_switch_cls.return_value
        mock_switch_wrapper.name = "Test Switch"
        mock_switch_wrapper.unique_id = "tis_1_2_3_ch1"
        mock_switch_wrapper.device_id = [1, 2, 3]
        mock_switch_wrapper.gateway = "mock_gateway"
        mock_switch_wrapper.channel_number = 1
        mock_switch_wrapper.is_on = None  # Initial state
        mock_switch_wrapper.available = True
        mock_switch_wrapper.request_update = AsyncMock()
        mock_switch_wrapper.turn_switch_on = AsyncMock()
        mock_switch_wrapper.turn_switch_off = AsyncMock()
        mock_switch_wrapper.register_callback = MagicMock()

        # Add and initialize the integration
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        mock_api_switch_cls.assert_called_once_with(
            mock_tis_api,
            switch_name="Test Switch",
            channel_number=1,
            device_id=[1, 2, 3],
            is_protected=False,
            gateway="mock_gateway",
        )

        yield mock_switch_wrapper


async def test_setup_and_properties(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    tis_switch: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test switch setup, initial state, and properties."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.name == "TIS Device 1_2_3 Test Switch"

    tis_switch.register_callback.assert_called_once()
    tis_switch.request_update.assert_awaited_once()

    # Verify device-registry scoping
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_mock_gateway_1_2_3"),
        mock_config_entry.entry_id,
    )
    assert device is not None
    assert device.name == "TIS Device 1_2_3"

    # Verify entity-registry scoping
    entity_entry = entity_registry.async_get(ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.unique_id == f"{mock_config_entry.entry_id}_tis_1_2_3_ch1"


async def test_initial_status_request_error_adds_unavailable_switch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_tis_api: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failed initial status request leaves the switch available for recovery."""
    mock_tis_api.get_entities.return_value = MOCK_RAW_API_RESPONSE

    with patch(
        "homeassistant.components.tis_control.switch.TISAPISwitch"
    ) as mock_api_switch_cls:
        mock_switch_wrapper = mock_api_switch_cls.return_value
        mock_switch_wrapper.name = "Test Switch"
        mock_switch_wrapper.unique_id = "tis_1_2_3_ch1"
        mock_switch_wrapper.device_id = [1, 2, 3]
        mock_switch_wrapper.gateway = "mock_gateway"
        mock_switch_wrapper.channel_number = 1
        mock_switch_wrapper.is_on = False
        mock_switch_wrapper.available = True
        mock_switch_wrapper.request_update = AsyncMock(
            side_effect=OSError("Network unreachable")
        )
        mock_switch_wrapper.register_callback = MagicMock()

        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert mock_switch_wrapper.request_update.await_count == 1

    freezer.tick(RECOVERY_PROBE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_switch_wrapper.request_update.await_count == 2


async def test_setup_empty_gateway(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_tis_api: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test switch setup and device registry identifier when gateway is missing or empty."""
    mock_tis_api.get_entities.return_value = [
        {
            "name": "Test Switch No Gateway",
            "device_id": [1, 2, 3],
            "channels": [{"Output": 1}],
            "is_protected": False,
            "gateway": "",
        }
    ]

    with patch(
        "homeassistant.components.tis_control.switch.TISAPISwitch"
    ) as mock_api_switch_cls:
        # Configure the Switch Device wrapper mock.
        mock_switch_wrapper = mock_api_switch_cls.return_value
        mock_switch_wrapper.name = "Test Switch No Gateway"
        mock_switch_wrapper.unique_id = "tis_1_2_3_ch1"
        mock_switch_wrapper.device_id = [1, 2, 3]
        mock_switch_wrapper.gateway = ""
        mock_switch_wrapper.channel_number = 1
        mock_switch_wrapper.is_on = None
        mock_switch_wrapper.available = True
        mock_switch_wrapper.request_update = AsyncMock()
        mock_switch_wrapper.register_callback = MagicMock()

        # Add and initialize the integration
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        mock_api_switch_cls.assert_called_once_with(
            mock_tis_api,
            switch_name="Test Switch No Gateway",
            channel_number=1,
            device_id=[1, 2, 3],
            is_protected=False,
            gateway="",
        )

    # Verify device-registry scoping
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{mock_config_entry.entry_id}_1_2_3"), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "TIS Device 1_2_3"

    # Verify entity-registry scoping
    entity_entry = entity_registry.async_get(
        f"{SWITCH_DOMAIN}.tis_device_1_2_3_test_switch_no_gateway"
    )
    assert entity_entry is not None
    assert entity_entry.unique_id == f"{mock_config_entry.entry_id}_tis_1_2_3_ch1"


async def test_setup_no_switches(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_tis_api: MagicMock
) -> None:
    """Test setup when no switches are discovered."""
    mock_tis_api.get_entities.return_value = []

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_tis_api.get_entities.assert_awaited_with(platform=Platform.SWITCH)
    assert len(hass.states.async_entity_ids(SWITCH_DOMAIN)) == 0


async def test_turn_on_service(hass: HomeAssistant, tis_switch: MagicMock) -> None:
    """Test the turn_on service call."""
    # Successful turn_on
    tis_switch.turn_switch_on.return_value = True

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {"entity_id": ENTITY_ID}, blocking=True
    )

    tis_switch.turn_switch_on.assert_awaited_once()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    # Failed turn_on: the missing ack is reported to the caller as an error and
    # the entity is marked unavailable.
    tis_switch.turn_switch_on.reset_mock()
    tis_switch.turn_switch_on.return_value = False

    error = await _async_call_expecting_error(hass, SERVICE_TURN_ON)

    tis_switch.turn_switch_on.assert_awaited_once()
    assert error.translation_domain == DOMAIN
    assert error.translation_key == "command_not_acknowledged"
    assert error.translation_placeholders == {"entity": ENTITY_ID}
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_turn_off_service(hass: HomeAssistant, tis_switch: MagicMock) -> None:
    """Test the turn_off service call."""
    # Successful turn_off
    tis_switch.turn_switch_off.return_value = True

    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {"entity_id": ENTITY_ID}, blocking=True
    )

    tis_switch.turn_switch_off.assert_awaited_once()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    # Failed turn_off: the missing ack is reported to the caller as an error and
    # the entity is marked unavailable.
    tis_switch.turn_switch_off.reset_mock()
    tis_switch.turn_switch_off.return_value = False

    error = await _async_call_expecting_error(hass, SERVICE_TURN_OFF)

    tis_switch.turn_switch_off.assert_awaited_once()
    assert error.translation_domain == DOMAIN
    assert error.translation_key == "command_not_acknowledged"
    assert error.translation_placeholders == {"entity": ENTITY_ID}
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("service", "method"),
    [
        (SERVICE_TURN_ON, "turn_switch_on"),
        (SERVICE_TURN_OFF, "turn_switch_off"),
    ],
)
async def test_send_error_raises_translated_error(
    hass: HomeAssistant, tis_switch: MagicMock, service: str, method: str
) -> None:
    """Test a socket-level failure while sending is reported as a translated error."""
    getattr(tis_switch, method).side_effect = OSError("Network unreachable")

    error = await _async_call_expecting_error(hass, service)

    getattr(tis_switch, method).assert_awaited_once()
    assert error.translation_domain == DOMAIN
    assert error.translation_key == "command_send_failed"
    assert error.translation_placeholders == {
        "entity": ENTITY_ID,
        "error": "Network unreachable",
    }
    # Nothing reached the device, so the entity is marked unavailable.
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_turn_on_debounced_is_noop(
    hass: HomeAssistant, tis_switch: MagicMock
) -> None:
    """Test a debounced turn_on (None) leaves the state untouched and available."""
    # First put the switch into a known OFF state with a successful command.
    tis_switch.turn_switch_off.return_value = True
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {"entity_id": ENTITY_ID}, blocking=True
    )
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    # The sender returns None when the command was debounced or superseded.
    tis_switch.turn_switch_on.return_value = None

    # No error must be raised for a command that was never sent.
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {"entity_id": ENTITY_ID}, blocking=True
    )

    tis_switch.turn_switch_on.assert_awaited_once()
    # The state must be unchanged and the entity must NOT be marked unavailable.
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_turn_off_debounced_is_noop(
    hass: HomeAssistant, tis_switch: MagicMock
) -> None:
    """Test a debounced turn_off (None) leaves the state untouched and available."""
    # First put the switch into a known ON state with a successful command.
    tis_switch.turn_switch_on.return_value = True
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {"entity_id": ENTITY_ID}, blocking=True
    )
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    # The sender returns None when the command was debounced or superseded.
    tis_switch.turn_switch_off.return_value = None

    # No error must be raised for a command that was never sent.
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {"entity_id": ENTITY_ID}, blocking=True
    )

    tis_switch.turn_switch_off.assert_awaited_once()
    # The state must be unchanged and the entity must NOT be marked unavailable.
    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_state_updates_from_callback(
    hass: HomeAssistant, tis_switch: MagicMock
) -> None:
    """Test entity state updates when the device pushes a new state."""
    callback = tis_switch.register_callback.call_args[0][0]

    # Device updates to ON
    tis_switch.is_on = True
    tis_switch.available = True
    callback()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    # Device updates to OFF
    tis_switch.is_on = False
    tis_switch.available = True
    callback()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    # Device updates to Unavailable
    tis_switch.available = False
    callback()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_setup_switch_no_name(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_tis_api: MagicMock
) -> None:
    """Test switch setup when the device returns no name."""
    mock_raw_no_name = [
        {
            "name": None,
            "device_id": [1, 2, 3],
            "channels": [{"Output": 1}],
            "is_protected": False,
            "gateway": "mock_gateway",
        }
    ]
    mock_tis_api.get_entities.return_value = mock_raw_no_name

    with patch(
        "homeassistant.components.tis_control.switch.TISAPISwitch"
    ) as mock_api_switch_cls:
        mock_switch_wrapper = mock_api_switch_cls.return_value
        mock_switch_wrapper.name = None
        mock_switch_wrapper.unique_id = "tis_1_2_3_ch1"
        mock_switch_wrapper.device_id = [1, 2, 3]
        mock_switch_wrapper.gateway = "mock_gateway"
        mock_switch_wrapper.channel_number = 1
        mock_switch_wrapper.is_on = False
        mock_switch_wrapper.available = True
        mock_switch_wrapper.request_update = AsyncMock()
        mock_switch_wrapper.register_callback = MagicMock()

        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        mock_api_switch_cls.assert_called_once_with(
            mock_tis_api,
            switch_name=None,
            channel_number=1,
            device_id=[1, 2, 3],
            is_protected=False,
            gateway="mock_gateway",
        )

    entity_ids = hass.states.async_entity_ids(SWITCH_DOMAIN)

    assert len(entity_ids) == 1
    state = hass.states.get(entity_ids[0])
    assert state is not None
    assert state.state == STATE_OFF
    assert state.name == "TIS Device 1_2_3 Channel 1"


async def test_invalid_appliance_data(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_tis_api: MagicMock
) -> None:
    """Test switch setup ignores appliances with invalid channel or device_id data."""
    mock_tis_api.get_entities.return_value = [
        # Appliance is not a dict
        "not_a_dict",
        None,
        # Channels is not a list or is empty.
        {
            "name": "Invalid Channels Type",
            "device_id": [1, 2, 3],
            "channels": "not_a_list",
        },
        {
            "name": "No Channels",
            "device_id": [1, 2, 3],
            "channels": [],
        },
        # First channel is not a dict or is empty.
        {
            "name": "String Channel",
            "device_id": [1, 2, 3],
            "channels": ["not_a_dict"],
        },
        {
            "name": "Empty Dict Channel",
            "device_id": [1, 2, 3],
            "channels": [{}],
        },
        # First channel value is None.
        {
            "name": "None Value Channel",
            "device_id": [1, 2, 3],
            "channels": [{"Output": None}],
        },
        # ValueError (cannot cast string to int).
        {
            "name": "String Value Channel",
            "device_id": [1, 2, 3],
            "channels": [{"Output": "abc"}],
        },
        # TypeError (cannot cast list to int).
        {
            "name": "List Value Channel",
            "device_id": [1, 2, 3],
            "channels": [{"Output": [1]}],
        },
        # Invalid device_id tests
        {
            "name": "Device ID None",
            "device_id": None,
            "channels": [{"Output": 1}],
        },
        {
            "name": "Device ID not list",
            "device_id": "not_a_list",
            "channels": [{"Output": 1}],
        },
        {
            "name": "Device ID list of invalid strings",
            "device_id": ["not", "an", "int"],
            "channels": [{"Output": 1}],
        },
        {
            "name": "Device ID empty list",
            "device_id": [],
            "channels": [{"Output": 1}],
        },
        # Valid channel and device_id to ensure the loop processes correctly.
        {
            "name": "Valid Switch",
            "device_id": [1, 2, 3],
            "channels": [{"Output": 1}],
            "is_protected": False,
            "gateway": "mock_gateway",
        },
    ]

    with patch(
        "homeassistant.components.tis_control.switch.TISAPISwitch"
    ) as mock_api_switch_cls:
        # Mock the wrapper so it doesn't fail on initialization.
        mock_switch_wrapper = mock_api_switch_cls.return_value
        mock_switch_wrapper.name = "Valid Switch"
        mock_switch_wrapper.unique_id = "tis_1_2_3_ch1"
        mock_switch_wrapper.device_id = [1, 2, 3]
        mock_switch_wrapper.gateway = "mock_gateway"
        mock_switch_wrapper.channel_number = 1
        mock_switch_wrapper.is_on = False
        mock_switch_wrapper.available = True
        mock_switch_wrapper.request_update = AsyncMock()
        mock_switch_wrapper.register_callback = MagicMock()

        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        mock_api_switch_cls.assert_called_once_with(
            mock_tis_api,
            switch_name="Valid Switch",
            channel_number=1,
            device_id=[1, 2, 3],
            is_protected=False,
            gateway="mock_gateway",
        )

    # Verify that only the single valid entity was created.
    entity_ids = hass.states.async_entity_ids(SWITCH_DOMAIN)
    assert len(entity_ids) == 1
    assert hass.states.get(entity_ids[0]).name == "TIS Device 1_2_3 Valid Switch"


async def test_availability_restored_on_unchanged_feedback(
    hass: HomeAssistant, tis_switch: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test valid feedback restores availability even if the on/off state is unchanged."""
    signal = f"{DOMAIN}_{mock_config_entry.entry_id}_event"

    # Put the switch into a known OFF state with a successful command.
    tis_switch.is_on = False
    tis_switch.turn_switch_off.return_value = True
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_OFF, {"entity_id": ENTITY_ID}, blocking=True
    )
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    # A failed action marks only the entity unavailable; the wrapper still
    # reports available=True because it never saw an offline event.
    tis_switch.turn_switch_on.return_value = False
    await _async_call_expecting_error(hass, SERVICE_TURN_ON)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    # Valid feedback arrives with an unchanged on/off state, so the wrapper does
    # not invoke its callback. The entity must still become available again.
    async_dispatcher_send(
        hass,
        signal,
        {
            "device_id": [1, 2, 3],
            "gateway": "mock_gateway",
            "feedback_type": "update_response",
        },
    )
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_availability_not_restored_by_unrelated_feedback(
    hass: HomeAssistant, tis_switch: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test feedback types that don't prove the device is online don't restore availability."""
    signal = f"{DOMAIN}_{mock_config_entry.entry_id}_event"

    tis_switch.turn_switch_on.return_value = False
    await _async_call_expecting_error(hass, SERVICE_TURN_ON)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    async_dispatcher_send(
        hass,
        signal,
        {
            "device_id": [1, 2, 3],
            "gateway": "mock_gateway",
            "feedback_type": "something_else",
        },
    )
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_unavailable_switch_is_probed(
    hass: HomeAssistant, tis_switch: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test an unavailable switch periodically requests its status."""
    tis_switch.turn_switch_on.return_value = False
    await _async_call_expecting_error(hass, SERVICE_TURN_ON)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    # Ignore the refresh that happened during setup.
    tis_switch.request_update.reset_mock()

    # Nothing is sent before the interval elapsed.
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    tis_switch.request_update.assert_not_awaited()

    # Every interval the device is probed again.
    freezer.tick(RECOVERY_PROBE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert tis_switch.request_update.await_count == 1

    freezer.tick(RECOVERY_PROBE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert tis_switch.request_update.await_count == 2


async def test_probe_error_is_handled(
    hass: HomeAssistant,
    tis_switch: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing probe is logged and retried instead of raising."""
    tis_switch.turn_switch_on.return_value = False
    await _async_call_expecting_error(hass, SERVICE_TURN_ON)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    # Ignore the refresh that happened during setup, then make probes fail.
    tis_switch.request_update.reset_mock()
    tis_switch.request_update.side_effect = OSError("Network unreachable")

    with caplog.at_level(
        logging.DEBUG, logger="homeassistant.components.tis_control.switch"
    ):
        freezer.tick(RECOVERY_PROBE_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # The error is swallowed and logged, and the entity stays unavailable.
    assert tis_switch.request_update.await_count == 1
    assert "Recovery probe for" in caplog.text
    assert "Network unreachable" in caplog.text
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    # The probe keeps running and tries again on the next interval.
    freezer.tick(RECOVERY_PROBE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert tis_switch.request_update.await_count == 2


async def test_probe_stops_after_recovery(
    hass: HomeAssistant,
    tis_switch: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the probe stops once the device answers and the entity is available."""
    signal = f"{DOMAIN}_{mock_config_entry.entry_id}_event"

    tis_switch.turn_switch_on.return_value = False
    await _async_call_expecting_error(hass, SERVICE_TURN_ON)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    # The device comes back and answers the status request.
    async_dispatcher_send(
        hass,
        signal,
        {
            "device_id": [1, 2, 3],
            "gateway": "mock_gateway",
            "feedback_type": "update_response",
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE

    # No further probes are sent.
    tis_switch.request_update.reset_mock()
    freezer.tick(RECOVERY_PROBE_INTERVAL * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    tis_switch.request_update.assert_not_awaited()


async def test_available_switch_is_not_probed(
    hass: HomeAssistant, tis_switch: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test an available switch is never probed (push-based, no polling)."""
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE
    tis_switch.request_update.reset_mock()

    freezer.tick(RECOVERY_PROBE_INTERVAL * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    tis_switch.request_update.assert_not_awaited()


async def test_dispatcher_event_routing(
    hass: HomeAssistant, tis_switch: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test that the switch only processes events matching its gateway and device ID."""
    signal = f"{DOMAIN}_{mock_config_entry.entry_id}_event"

    # Emit an event for a DIFFERENT device on the SAME gateway.
    event_data_other_device = {
        "device_id": [9, 9, 9],
        "gateway": "mock_gateway",
        "feedback_type": "update_response",
    }
    async_dispatcher_send(hass, signal, event_data_other_device)
    await hass.async_block_till_done()

    # process_update should not be called since the device ID doesn't match
    tis_switch.process_update.assert_not_called()

    # Emit an event for the SAME device ID on a DIFFERENT gateway.
    event_data_other_gateway = {
        "device_id": [1, 2, 3],
        "gateway": "other_gateway",
        "feedback_type": "update_response",
    }
    async_dispatcher_send(hass, signal, event_data_other_gateway)
    await hass.async_block_till_done()

    # process_update should not be called since the gateway doesn't match
    tis_switch.process_update.assert_not_called()

    # Emit an event for THIS gateway and THIS device.
    event_data_match = {
        "device_id": [1, 2, 3],
        "gateway": "mock_gateway",
        "feedback_type": "update_response",
    }
    async_dispatcher_send(hass, signal, event_data_match)
    await hass.async_block_till_done()

    # process_update should be called with the matching event
    tis_switch.process_update.assert_called_once_with(event_data_match)
