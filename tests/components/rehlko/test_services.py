"""Tests for the Rehlko actions."""

from unittest.mock import AsyncMock

from aiokem import AuthenticationError, CommunicationError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.rehlko.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .conftest import TEST_SUBJECT

GENERATOR_IDENTIFIER = (DOMAIN, f"{TEST_SUBJECT}_12345")


@pytest.fixture
def generator_device_id(
    device_registry: dr.DeviceRegistry,
    rehlko_config_entry: MockConfigEntry,
    load_rehlko_config_entry: None,
) -> str:
    """Return the device ID of the generator."""
    device = device_registry.async_get_device_by_identifier(
        GENERATOR_IDENTIFIER, rehlko_config_entry.entry_id
    )
    assert device
    return device.id


@pytest.mark.parametrize("message_type", ["alerts", "events", "notifications"])
async def test_get_messages(
    hass: HomeAssistant,
    generator_device_id: str,
    snapshot: SnapshotAssertion,
    message_type: str,
) -> None:
    """Test getting all messages of a type, notifications only of the generator."""
    response = await hass.services.async_call(
        DOMAIN,
        "get_messages",
        {ATTR_DEVICE_ID: generator_device_id, "message_type": message_type},
        blocking=True,
        return_response=True,
    )
    assert response == snapshot


@pytest.mark.parametrize(
    ("extra_data", "expected_ids"),
    [
        pytest.param(
            {"last_message_id": -14932741},
            [711070538, -1203852031, 1437525542],
            id="newer_than_last",
        ),
        pytest.param({"last_message_id": 711070538}, [], id="none_newer"),
        pytest.param({"limit": 2}, [711070538, -1203852031], id="limit"),
        pytest.param(
            {"last_message_id": -14932741, "limit": 2},
            [711070538, -1203852031],
            id="newer_than_last_with_limit",
        ),
        pytest.param({"last_message_id": 1, "limit": 1}, [711070538], id="unknown_id"),
    ],
)
async def test_get_messages_filtered(
    hass: HomeAssistant,
    generator_device_id: str,
    extra_data: dict[str, int],
    expected_ids: list[int],
) -> None:
    """Test filtering by position, as event IDs are not in order."""
    response = await hass.services.async_call(
        DOMAIN,
        "get_messages",
        {
            ATTR_DEVICE_ID: generator_device_id,
            "message_type": "events",
            **extra_data,
        },
        blocking=True,
        return_response=True,
    )
    assert response
    assert [message["id"] for message in response["messages"]] == expected_ids


async def test_get_messages_connection_error(
    hass: HomeAssistant, mock_rehlko: AsyncMock, generator_device_id: str
) -> None:
    """Test a connection error raises a translated error."""
    mock_rehlko.get_events.side_effect = CommunicationError("boom")
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "get_messages",
            {ATTR_DEVICE_ID: generator_device_id, "message_type": "events"},
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "cannot_connect"
    assert not hass.config_entries.flow.async_progress()


async def test_get_messages_auth_error(
    hass: HomeAssistant,
    mock_rehlko: AsyncMock,
    rehlko_config_entry: MockConfigEntry,
    generator_device_id: str,
) -> None:
    """Test an authentication error raises a translated error and starts reauth."""
    mock_rehlko.get_events.side_effect = AuthenticationError("expired")
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "get_messages",
            {ATTR_DEVICE_ID: generator_device_id, "message_type": "events"},
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "invalid_auth"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == rehlko_config_entry.entry_id


@pytest.mark.usefixtures("load_rehlko_config_entry")
async def test_get_messages_device_not_generator(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    rehlko_config_entry: MockConfigEntry,
) -> None:
    """Test a Rehlko device without a generator is rejected."""
    device = device_registry.async_get_or_create(
        config_entry_id=rehlko_config_entry.entry_id,
        identifiers={(DOMAIN, "unknown")},
    )
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "get_messages",
            {ATTR_DEVICE_ID: device.id, "message_type": "events"},
            blocking=True,
            return_response=True,
        )
    assert exc_info.value.translation_key == "device_not_found"
