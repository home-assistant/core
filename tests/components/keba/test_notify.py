"""Tests for the KEBA charging station display notifications."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.keba.const import DOMAIN
from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PLATFORM
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from .conftest import HOST, async_settle


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({NotifyServiceArgument.MESSAGE: "Charging"}, ("Charging", 2.0, 10.0)),
        ({NotifyServiceArgument.MESSAGE: "Hello World"}, ("Hello$World", 2.0, 10.0)),
        (
            {
                NotifyServiceArgument.MESSAGE: "Done",
                NotifyServiceArgument.DATA: {"min_time": 5, "max_time": 30},
            },
            ("Done", 5.0, 30.0),
        ),
    ],
)
async def test_notify(
    hass: HomeAssistant,
    setup_keba: MagicMock,
    data: dict[str, Any],
    expected: tuple[str, float, float],
) -> None:
    """Test notify.notify shows the text on the display, with spaces as '$'."""
    await hass.services.async_call(
        NOTIFY_DOMAIN, NotifyService.NOTIFY, data, blocking=True
    )

    setup_keba.set_text.assert_awaited_once_with(*expected)


async def test_notify_of_another_integration_is_left_alone(
    hass: HomeAssistant, mock_keba: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test a notify.notify another integration registered first stays theirs.

    The mobile app registers notify.notify to reach every phone. The charging
    station must not take the name over, or remove it, on setup, reload or removal.
    """
    calls: list[ServiceCall] = []

    async def other_notify(call: ServiceCall) -> None:
        calls.append(call)

    hass.services.async_register(NOTIFY_DOMAIN, NotifyService.NOTIFY, other_notify)
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await async_settle(hass)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await async_settle(hass)
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NotifyService.NOTIFY,
        {NotifyServiceArgument.MESSAGE: "To the phones"},
        blocking=True,
    )

    assert len(calls) == 1
    mock_keba.set_text.assert_not_awaited()

    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await async_settle(hass)
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NotifyService.NOTIFY,
        {NotifyServiceArgument.MESSAGE: "Still the phones"},
        blocking=True,
    )

    assert len(calls) == 2
    mock_keba.set_text.assert_not_awaited()


async def test_yaml_notifier(hass: HomeAssistant, mock_keba: MagicMock) -> None:
    """Test a notifier named in YAML, as the documentation describes, keeps working."""
    assert await async_setup_component(
        hass,
        NOTIFY_DOMAIN,
        {
            DOMAIN: {CONF_HOST: HOST},
            NOTIFY_DOMAIN: [{CONF_PLATFORM: DOMAIN, CONF_NAME: "wallbox"}],
        },
    )
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: {CONF_HOST: HOST}})
    await async_settle(hass)

    await hass.services.async_call(
        NOTIFY_DOMAIN, "wallbox", {NotifyServiceArgument.MESSAGE: "Hi"}, blocking=True
    )
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NotifyService.NOTIFY,
        {NotifyServiceArgument.MESSAGE: "Ho"},
        blocking=True,
    )

    assert [call.args for call in mock_keba.set_text.await_args_list] == [
        ("Hi", 2.0, 10.0),
        ("Ho", 2.0, 10.0),
    ]


async def test_yaml_notifier_survives_a_reload(
    hass: HomeAssistant, mock_keba: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test a notifier named in YAML follows the config entry through a reload."""
    mock_config_entry.add_to_hass(hass)
    assert await async_setup_component(
        hass,
        NOTIFY_DOMAIN,
        {NOTIFY_DOMAIN: [{CONF_PLATFORM: DOMAIN, CONF_NAME: "wallbox"}]},
    )
    await async_settle(hass)

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await async_settle(hass)

    # The notifier is set up once, so it stays, and says why it cannot send.
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            "wallbox",
            {NotifyServiceArgument.MESSAGE: "Hi"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "not_loaded"
    mock_keba.set_text.assert_not_awaited()

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await async_settle(hass)
    await hass.services.async_call(
        NOTIFY_DOMAIN, "wallbox", {NotifyServiceArgument.MESSAGE: "Hi"}, blocking=True
    )

    mock_keba.set_text.assert_awaited_once_with("Hi", 2.0, 10.0)
