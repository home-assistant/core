"""Test Schlage select."""

from collections.abc import Awaitable, Callable
from unittest.mock import Mock, patch

import aiohttp
from botocore.exceptions import BotoCoreError
from pyschlage.exceptions import Error as SchlageError
from pyschlage.lock import AUTO_LOCK_TIMES
import pytest
from pytest_homeassistant.common import snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.schlage.const import DOMAIN
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import LOCALE_EN, async_get_translations

from . import MockSchlageConfigEntry


async def test_select_attributes(
    hass: HomeAssistant,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test select attributes."""
    with patch("homeassistant.components.schlage.PLATFORMS", [Platform.SELECT]):
        config_entry = await mock_add_config_entry()
        await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_select(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_lock: Mock,
    mock_lock_factory: Callable[[], Mock],
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
) -> None:
    """Test the auto-lock time select entity."""
    with patch("homeassistant.components.schlage.PLATFORMS", [Platform.SELECT]):
        await mock_add_config_entry()

    select = hass.states.get("select.vault_door_auto_lock_time")
    assert select is not None
    assert select.state == "15"

    updated_lock = mock_lock_factory()
    updated_lock.auto_lock_time = 30
    mock_schlage.set_auto_lock_time.return_value = updated_lock

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {
            TargetKey.ENTITY_ID: select.entity_id,
            SelectServiceArgument.OPTION: "30",
        },
        blocking=True,
    )
    mock_schlage.set_auto_lock_time.assert_called_once_with(mock_lock, 30)
    select = hass.states.get("select.vault_door_auto_lock_time")
    assert select is not None
    assert select.state == "30"


async def test_select_unsupported_option(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
) -> None:
    """Test a delay supported only by other lock models is rejected."""
    with patch("homeassistant.components.schlage.PLATFORMS", [Platform.SELECT]):
        await mock_add_config_entry()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: "select.vault_door_auto_lock_time",
                SelectServiceArgument.OPTION: "1800",
            },
            blocking=True,
        )
    mock_schlage.set_auto_lock_time.assert_not_called()


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(SchlageError("API error"), id="schlage_error"),
        pytest.param(aiohttp.ClientError, id="client_error"),
        pytest.param(TimeoutError, id="timeout"),
        pytest.param(BotoCoreError, id="botocore_error"),
    ],
)
async def test_select_api_error(
    hass: HomeAssistant,
    mock_schlage: Mock,
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
    exception: Exception | type[Exception],
) -> None:
    """Test selecting an option raises HomeAssistantError on API failure."""
    with patch("homeassistant.components.schlage.PLATFORMS", [Platform.SELECT]):
        await mock_add_config_entry()
    mock_schlage.set_auto_lock_time.side_effect = exception

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: "select.vault_door_auto_lock_time",
                SelectServiceArgument.OPTION: "30",
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "schlage_command_failed"


async def test_auto_lock_time_translations(hass: HomeAssistant) -> None:
    """Test all auto_lock_time select options are translated."""
    prefix = f"component.{DOMAIN}.entity.{Platform.SELECT.value}.auto_lock_time.state."
    translations = await async_get_translations(hass, LOCALE_EN, "entity", [DOMAIN])
    got_translation_states = {k for k in translations if k.startswith(prefix)}
    want_translation_states = {f"{prefix}{t}" for t in AUTO_LOCK_TIMES}
    assert want_translation_states == got_translation_states
