"""Test the Bravia TV select."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from pybravia import BraviaConnectionError, BraviaError, BraviaNotFound
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.braviatv.coordinator import (
    POWER_SAVING_MODE_SETTLE_TIME,
    SCAN_INTERVAL,
)
from homeassistant.components.media_player import MediaPlayerEntityStateAttribute
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import init_integration

ENTITY_ID = "select.bravia_tv_model_power_saving_mode"


async def async_poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Run the next scheduled coordinator update."""
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_braviatv_client")
async def test_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test states of the select."""
    with patch("homeassistant.components.braviatv.PLATFORMS", [Platform.SELECT]):
        await init_integration(hass, mock_config_entry)
    await async_poll(hass, freezer)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_select_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the select is disabled by default and the mode is not polled."""
    await init_integration(hass, mock_config_entry)
    await async_poll(hass, freezer)

    entry = entity_registry.async_get(ENTITY_ID)
    assert entry
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    mock_braviatv_client.get_power_saving_mode.assert_not_called()


@pytest.mark.parametrize(
    "api_info",
    [
        pytest.param(BraviaNotFound(), id="no_guide_service"),
        pytest.param([], id="no_api_info"),
        pytest.param(
            [
                {
                    "service": "system",
                    "apis": [
                        {"name": "getPowerStatus", "versions": [{"version": "1.0"}]}
                    ],
                }
            ],
            id="no_power_saving_apis",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_select_not_supported(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    api_info: list[dict[str, Any]] | Exception,
) -> None:
    """Test the select is not created when the TV does not support it."""
    mock_braviatv_client.get_api_info.side_effect = [api_info]

    await init_integration(hass, mock_config_entry)

    assert entity_registry.async_get(ENTITY_ID) is None
    state = hass.states.get("media_player.bravia_tv_model")
    assert state
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "HDMI 1"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_select_added_when_tv_answers(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the select is added once a TV unreachable at setup answers."""
    mock_braviatv_client.get_power_status.side_effect = BraviaConnectionError

    await init_integration(hass, mock_config_entry)

    assert entity_registry.async_get(ENTITY_ID) is None

    mock_braviatv_client.get_power_status.side_effect = None
    await async_poll(hass, freezer)

    assert entity_registry.async_get(ENTITY_ID)

    await async_poll(hass, freezer)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "off"


@pytest.mark.parametrize(
    ("mode", "expected_state"),
    [
        ("low", "low"),
        ("high", "high"),
        ("pictureOff", "picture_off"),
        ("", STATE_UNKNOWN),
        ("unexpected", STATE_UNKNOWN),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_select_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    mode: str,
    expected_state: str,
) -> None:
    """Test the select maps the mode reported by the TV."""
    mock_braviatv_client.get_power_saving_mode.return_value = mode

    await init_integration(hass, mock_config_entry)
    await async_poll(hass, freezer)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == expected_state


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_select_unavailable_in_standby(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the select is unavailable while the TV is in standby."""
    mock_braviatv_client.get_power_status.return_value = "standby"

    await init_integration(hass, mock_config_entry)
    await async_poll(hass, freezer)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == STATE_UNAVAILABLE
    mock_braviatv_client.get_power_saving_mode.assert_not_called()


@pytest.mark.parametrize(
    ("option", "mode"),
    [
        ("off", "off"),
        ("low", "low"),
        ("high", "high"),
        ("picture_off", "pictureOff"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_select_option(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    option: str,
    mode: str,
) -> None:
    """Test selecting a power saving mode."""
    mock_braviatv_client.get_power_saving_mode.return_value = "unexpected"
    await init_integration(hass, mock_config_entry)
    await async_poll(hass, freezer)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: ENTITY_ID, SelectServiceArgument.OPTION: option},
        blocking=True,
    )

    mock_braviatv_client.set_power_saving_mode.assert_called_once_with(mode)
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == option

    # The debounced refresh after the selection still reads the previous mode
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_braviatv_client.get_power_saving_mode.call_count == 2
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == option

    mock_braviatv_client.get_power_saving_mode.return_value = mode
    await async_poll(hass, freezer)

    assert mock_braviatv_client.get_power_saving_mode.call_count == 3
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == option


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_braviatv_client")
async def test_select_option_not_applied(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the TV's mode wins when it still differs after the settle time."""
    await init_integration(hass, mock_config_entry)
    await async_poll(hass, freezer)

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            SelectServiceArgument.OPTION: "picture_off",
        },
        blocking=True,
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "picture_off"

    freezer.tick(POWER_SAVING_MODE_SETTLE_TIME)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "off"


@pytest.mark.parametrize(
    ("result", "translation_key", "translation_placeholders"),
    [
        pytest.param(
            False,
            "power_saving_mode_rejected",
            {"device": "BRAVIA TV-Model", "mode": "picture_off"},
            id="rejected",
        ),
        pytest.param(
            BraviaError(),
            "command_error",
            {"device": "BRAVIA TV-Model", "error": "BraviaError()"},
            id="error",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_select_option_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_braviatv_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    result: bool | Exception,
    translation_key: str,
    translation_placeholders: dict[str, str],
) -> None:
    """Test selecting a power saving mode the TV does not accept."""
    await init_integration(hass, mock_config_entry)
    await async_poll(hass, freezer)

    mock_braviatv_client.set_power_saving_mode.side_effect = [result]

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                SelectServiceArgument.OPTION: "picture_off",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == translation_placeholders
    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "off"
