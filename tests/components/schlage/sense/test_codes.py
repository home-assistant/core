"""Test Sense keypad actions."""

from unittest.mock import AsyncMock

import pytest
from schlage_ble.lock import KeypadUser

from homeassistant.components.schlage.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

pytestmark = pytest.mark.usefixtures("setup_lock")
ENTITY = "lock.schlage_sense_eeff"
TARGET = {"entity_id": ENTITY}
NAME = "Guest"


async def test_codes(hass: HomeAssistant, mock_lock: AsyncMock) -> None:
    """Test PIN masking and repeated deletion."""
    user = KeypadUser("abc", NAME, False, False)
    mock_lock.keypad_users.side_effect = [[user], [user], []]
    await hass.services.async_call(
        DOMAIN, "add_code", {**TARGET, "name": NAME, "code": "0012"}, blocking=True
    )
    mock_lock.change.assert_awaited_once_with("add", NAME, "0012")
    response = await hass.services.async_call(
        DOMAIN, "get_codes", TARGET, blocking=True, return_response=True
    )
    assert response == {
        ENTITY: {
            "abc": {
                "access_code_id": "abc",
                "name": NAME,
                "code": "****",
                "schedule": None,
                "disabled": False,
                "restricted": False,
            }
        }
    }
    for _ in range(2):
        await hass.services.async_call(
            DOMAIN, "delete_code", {**TARGET, "name": "guest"}, blocking=True
        )
    mock_lock.revoke_user.assert_awaited_once_with(user)


async def test_ambiguous_name(hass: HomeAssistant, mock_lock: AsyncMock) -> None:
    """Test ambiguous name rejection."""
    mock_lock.keypad_users.return_value = [
        KeypadUser("a", "Guest", False, False),
        KeypadUser("b", "guest", False, False),
    ]
    with pytest.raises(ServiceValidationError, match="Multiple Sense PINs"):
        await hass.services.async_call(
            DOMAIN, "delete_code", {**TARGET, "name": NAME}, blocking=True
        )
    mock_lock.revoke_user.assert_not_awaited()


@pytest.mark.parametrize(
    "fields",
    [
        {"name": "x" * 33},
        {"code": "12345"},
        {"notify_on_use": True},
        {"start_datetime": "2027-01-01T00:00:00+00:00"},
    ],
)
async def test_invalid(
    hass: HomeAssistant, mock_lock: AsyncMock, fields: dict[str, str | bool]
) -> None:
    """Test invalid keypad input."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "add_code",
            {**TARGET, "name": NAME, "code": "0001", **fields},
            blocking=True,
        )
    mock_lock.change.assert_not_awaited()


@pytest.mark.parametrize(
    ("action", "fields"),
    [
        ("get_codes", {}),
        ("add_code", {"name": NAME, "code": "0012"}),
        ("delete_code", {"name": NAME}),
    ],
)
async def test_offline(
    hass: HomeAssistant, mock_lock: AsyncMock, action: str, fields: dict[str, str]
) -> None:
    """Test keypad timeouts."""
    mock_lock.keypad_users.side_effect = TimeoutError
    mock_lock.change.side_effect = TimeoutError
    with pytest.raises(HomeAssistantError, match="Could not verify keypad"):
        await hass.services.async_call(
            DOMAIN,
            action,
            {**TARGET, **fields},
            blocking=True,
            return_response=action == "get_codes",
        )
