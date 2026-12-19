"""Tests for the Slide Local button platform."""

from typing import Any
from unittest.mock import AsyncMock

from goslideapi.goslideapi import (
    AuthenticationFailed,
    ClientConnectionError,
    ClientTimeoutError,
    DigestAuthCalcError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import get_data, setup_platform


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await setup_platform(hass, mock_config_entry, [Platform.BUTTON])

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_pressing_button(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test pressing button."""
    await setup_platform(hass, mock_config_entry, [Platform.BUTTON])

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {
            TargetKey.ENTITY_ID: "button.slide_bedroom_calibrate",
        },
        blocking=True,
    )
    mock_slide_api.slide_calibrate.assert_called_once()


@pytest.mark.parametrize(
    ("info", "exception", "translation_key"),
    [
        pytest.param(None, ClientConnectionError, "calibration_error", id="offline"),
        pytest.param(None, None, "calibration_error", id="no-data"),
        pytest.param(None, AuthenticationFailed, "calibration_error", id="auth"),
        pytest.param(None, DigestAuthCalcError, "calibration_error", id="digest"),
        pytest.param(
            {**get_data(), "mac": "112233445566"},
            None,
            "update_error_mac_mismatch",
            id="wrong-device",
        ),
    ],
)
async def test_pressing_button_validation_error(
    hass: HomeAssistant,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    info: dict[str, Any] | None,
    exception: type[Exception] | None,
    translation_key: str,
) -> None:
    """Test validation preserves action and MAC mismatch errors."""
    await setup_platform(hass, mock_config_entry, [Platform.BUTTON])
    mock_slide_api.slide_info.return_value = info
    mock_slide_api.slide_info.side_effect = exception

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: "button.slide_bedroom_calibrate"},
            blocking=True,
        )

    assert err.value.translation_key == translation_key
    mock_slide_api.slide_calibrate.assert_not_called()


@pytest.mark.parametrize(
    ("exception"),
    [
        ClientConnectionError,
        ClientTimeoutError,
        AuthenticationFailed,
        DigestAuthCalcError,
    ],
)
async def test_pressing_button_exception(
    hass: HomeAssistant,
    exception: Exception,
    mock_slide_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test pressing button."""
    await setup_platform(hass, mock_config_entry, [Platform.BUTTON])

    mock_slide_api.slide_calibrate.side_effect = exception

    with pytest.raises(
        HomeAssistantError,
        match="Error while sending the calibration request to the device",
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {
                TargetKey.ENTITY_ID: "button.slide_bedroom_calibrate",
            },
            blocking=True,
        )
