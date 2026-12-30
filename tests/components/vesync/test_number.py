"""Tests for the number platform."""

from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pyvesync.devices.vesynchumidifier import VeSyncHumid200300S
from pyvesync.utils.errors import ResponseInfo
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberEntityCapabilityAttribute,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.components.vesync.fryer import mode_settings
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .common import (
    ALL_DEVICE_NAMES,
    ENTITY_HUMIDIFIER_MIST_LEVEL,
    mock_devices_response,
)

NON_HUMIDIFIER_DEVICE_NAMES = [
    name
    for name in ALL_DEVICE_NAMES
    if not name.startswith("Humidifier") and "Air Fryer" not in name
]


async def test_set_mist_level_bad_range(
    hass: HomeAssistant, humidifier_config_entry: MockConfigEntry
) -> None:
    """Test set_mist_level invalid value."""
    with (
        pytest.raises(ServiceValidationError),
        patch(
            "pyvesync.devices.vesynchumidifier.VeSyncHumid200300S.set_mist_level",
            return_value=True,
        ) as method_mock,
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ENTITY_HUMIDIFIER_MIST_LEVEL,
                NumberServiceArgument.VALUE: "10",
            },
            blocking=True,
        )
    await hass.async_block_till_done()
    method_mock.assert_not_called()


async def test_set_mist_level(
    hass: HomeAssistant, humidifier_config_entry: MockConfigEntry
) -> None:
    """Test set_mist_level usage."""

    with patch(
        "pyvesync.devices.vesynchumidifier.VeSyncHumid200300S.set_mist_level",
        return_value=True,
    ) as method_mock:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ENTITY_HUMIDIFIER_MIST_LEVEL,
                NumberServiceArgument.VALUE: "3",
            },
            blocking=True,
        )
    await hass.async_block_till_done()
    method_mock.assert_called_once()


@pytest.mark.parametrize(
    ("last_response", "message"),
    [
        pytest.param(
            ResponseInfo(name="error", error_type="error", message="Device error"),
            "Device error",
            id="last_response",
        ),
        pytest.param(
            None,
            "Failed to send command to VeSync, no response received",
            id="no_last_response",
        ),
    ],
)
async def test_set_mist_level_failure(
    hass: HomeAssistant,
    humidifier_config_entry: MockConfigEntry,
    last_response: ResponseInfo | None,
    message: str,
) -> None:
    """Test a failed set_mist_level raises HomeAssistantError."""

    async def _set_mist_level(device: VeSyncHumid200300S, level: int) -> bool:
        device.last_response = last_response
        return False

    with (
        patch.object(
            VeSyncHumid200300S,
            "set_mist_level",
            autospec=True,
            side_effect=_set_mist_level,
        ),
        pytest.raises(HomeAssistantError, match=message),
    ):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            NumberService.SET_VALUE,
            {
                TargetKey.ENTITY_ID: ENTITY_HUMIDIFIER_MIST_LEVEL,
                NumberServiceArgument.VALUE: "3",
            },
            blocking=True,
        )


async def test_mist_level(
    hass: HomeAssistant, humidifier_config_entry: MockConfigEntry
) -> None:
    """Test the state of mist_level number entity."""

    assert hass.states.get(ENTITY_HUMIDIFIER_MIST_LEVEL).state == "6"


@pytest.mark.parametrize("device_name", NON_HUMIDIFIER_DEVICE_NAMES)
async def test_no_number_entities_for_other_devices(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    device_name: str,
) -> None:
    """Test devices that are not humidifiers or air fryers get no number entities."""
    mock_devices_response(aioclient_mock, device_name)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # A crashing platform setup would also leave no entities behind.
    assert "Error while setting up vesync platform for number" not in caplog.text
    assert not [
        entity
        for entity in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if entity.domain == NUMBER_DOMAIN
    ]


FRYER = "CS158-AF Air Fryer Standby"
FRYER_TEMP = "number.cs158_af_air_fryer_standby_cooking_temperature"
DUAL_FRYER_TEMP = "number.dual_air_fryer_basket_2_cooking_temperature"
DUAL_FRYER_TIME = "number.dual_air_fryer_basket_2_cooking_time"
FRYER_TIME = "number.cs158_af_air_fryer_standby_cooking_time"


@pytest.mark.parametrize("device_name", [FRYER, "Dual Air Fryer"])
async def test_fryer_number_state(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
    device_name: str,
) -> None:
    """Test air fryers get a temperature and time per basket."""
    mock_devices_response(aioclient_mock, device_name)

    with patch("homeassistant.components.vesync.PLATFORMS", [Platform.NUMBER]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.parametrize(
    ("entity_id", "value"),
    [(DUAL_FRYER_TEMP, "180"), (DUAL_FRYER_TIME, "25")],
)
async def test_set_fryer_number(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    entity_id: str,
    value: str,
) -> None:
    """Test the temperature and time are kept without a device command."""
    mock_devices_response(aioclient_mock, "Dual Air Fryer")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: value},
        blocking=True,
    )

    assert hass.states.get(entity_id).state == value


async def test_set_fryer_time_rounds_to_step(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a time between two steps of the cooking mode is rounded."""
    mock_devices_response(aioclient_mock, "Dual Air Fryer")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = config_entry.runtime_data
    fryer = coordinator.manager.devices.air_fryers[0]
    # Dry: 30 minute steps from 30 minutes
    coordinator.set_fryer_cook_settings(fryer, 1, mode_settings(fryer, "dry"))
    await hass.async_block_till_done()

    entity_id = "number.dual_air_fryer_basket_1_cooking_time"
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: entity_id, NumberServiceArgument.VALUE: "100"},
        blocking=True,
    )

    assert hass.states.get(entity_id).state == "90"


async def test_set_fryer_temp_rounds_to_step(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a temperature between two steps of the cooking mode is rounded."""
    mock_devices_response(aioclient_mock, "Dual Air Fryer")

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # Air fry uses 5 degree steps
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: DUAL_FRYER_TEMP, NumberServiceArgument.VALUE: "182"},
        blocking=True,
    )

    assert hass.states.get(DUAL_FRYER_TEMP).state == "180"


@pytest.mark.parametrize(
    ("celsius", "fahrenheit"),
    [
        # 356 °F, rounded to the CS158's 10 degree step
        ("180", 360),
        # 325.4 °F is closer to 330 than to 320
        ("163", 330),
    ],
)
async def test_set_fryer_temp_in_fahrenheit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    celsius: str,
    fahrenheit: int,
) -> None:
    """Test a fryer set to Fahrenheit gets the temperature in its own unit."""
    mock_devices_response(aioclient_mock, FRYER)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: FRYER_TEMP, NumberServiceArgument.VALUE: celsius},
        blocking=True,
    )

    coordinator = config_entry.runtime_data
    fryer = coordinator.manager.devices.air_fryers[0]
    assert coordinator.fryer_cook_settings(fryer, 1).temperature == fahrenheit


@pytest.mark.parametrize(
    ("device_name", "entity_id", "step"),
    [
        # Set to Fahrenheit: shown in Celsius, so one degree
        (FRYER, FRYER_TEMP, 1),
        # Set to Celsius: the mode's own step
        ("Dual Air Fryer", DUAL_FRYER_TEMP, 5),
    ],
)
async def test_fryer_temp_step(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    device_name: str,
    entity_id: str,
    step: int,
) -> None:
    """Test the temperature step is one degree when shown in another unit."""
    mock_devices_response(aioclient_mock, device_name)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.attributes[NumberEntityCapabilityAttribute.STEP] == step


async def test_set_fryer_temp_updates_only_the_fryer(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a changed setting doesn't update the entities of other devices."""
    mock_devices_response(aioclient_mock, FRYER)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    other_device = Mock()
    config_entry.async_on_unload(
        config_entry.runtime_data.async_add_listener(other_device, "other-device")
    )

    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {TargetKey.ENTITY_ID: FRYER_TEMP, NumberServiceArgument.VALUE: "180"},
        blocking=True,
    )

    assert float(hass.states.get(FRYER_TEMP).state) == pytest.approx(182, abs=0.5)
    other_device.assert_not_called()
