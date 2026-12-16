"""Test local Schlage keypad management through platform actions."""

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
    """Mask PINs and revoke by identity, including after a repeated delete."""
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
            DOMAIN, "delete_code", {**TARGET, "name": NAME}, blocking=True
        )
    mock_lock.revoke_user.assert_awaited_once_with(user)


@pytest.mark.parametrize(
    "fields",
    [
        {"name": "x" * 33},
        {"code": "12345"},
        {"start_datetime": "2027-01-01T00:00:00+00:00"},
    ],
)
async def test_invalid(
    hass: HomeAssistant, mock_lock: AsyncMock, fields: dict[str, str]
) -> None:
    """Never turn a temporary request into permanent access."""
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
    """Failed reads must not look like empty slots."""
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
