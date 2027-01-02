"""Tests for Alexa Devices services."""

from unittest.mock import AsyncMock

from aioamazondevices.exceptions import NoOnlineDevicesError
import pytest
from pytest_homeassistant.common import MockConfigEntry, mock_device_registry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.alexa_devices.const import DOMAIN
from homeassistant.components.alexa_devices.services import (
    AlexaDevicesService,
    AlexaDevicesServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from . import setup_integration
from .const import TEST_DEVICE_1_ID, TEST_DEVICE_1_SN


async def test_setup_services(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup of Alexa Devices services."""
    await setup_integration(hass, mock_config_entry)

    assert (services := hass.services.async_services_for_domain(DOMAIN))
    assert AlexaDevicesService.SEND_TEXT_COMMAND in services
    assert AlexaDevicesService.SEND_SOUND in services
    assert AlexaDevicesService.SEND_INFO_SKILL in services


async def test_info_skill_service(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test info skill service."""

    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_1_SN), mock_config_entry.entry_id
    )
    assert device_entry

    await hass.services.async_call(
        DOMAIN,
        AlexaDevicesService.SEND_INFO_SKILL,
        {
            AlexaDevicesServiceArgument.INFO_SKILL: "tell_joke",
            ATTR_DEVICE_ID: device_entry.id,
        },
        blocking=True,
    )

    assert mock_amazon_devices_client.call_alexa_info_skill.call_count == 1
    assert mock_amazon_devices_client.call_alexa_info_skill.call_args == snapshot


async def test_send_sound_service(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test send sound service."""

    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_1_SN), mock_config_entry.entry_id
    )
    assert device_entry

    await hass.services.async_call(
        DOMAIN,
        AlexaDevicesService.SEND_SOUND,
        {
            AlexaDevicesServiceArgument.SOUND: "bell_02",
            ATTR_DEVICE_ID: device_entry.id,
        },
        blocking=True,
    )

    assert mock_amazon_devices_client.call_alexa_sound.call_count == 1
    assert mock_amazon_devices_client.call_alexa_sound.call_args == snapshot


async def test_send_text_service(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test send text service."""

    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_1_SN), mock_config_entry.entry_id
    )
    assert device_entry

    await hass.services.async_call(
        DOMAIN,
        AlexaDevicesService.SEND_TEXT_COMMAND,
        {
            AlexaDevicesServiceArgument.TEXT_COMMAND: "Play B.B.C. radio on TuneIn",
            ATTR_DEVICE_ID: device_entry.id,
        },
        blocking=True,
    )

    assert mock_amazon_devices_client.call_alexa_text_command.call_count == 1
    assert mock_amazon_devices_client.call_alexa_text_command.call_args == snapshot


@pytest.mark.parametrize(
    (
        "sound",
        "device_id",
        "translation_domain",
        "translation_key",
        "translation_placeholders",
    ),
    [
        (
            "bell_02",
            "fake_device_id",
            HOMEASSISTANT_DOMAIN,
            "service_device_not_found",
            {"device_id": "fake_device_id"},
        ),
        (
            "wrong_sound_name",
            TEST_DEVICE_1_ID,
            DOMAIN,
            "invalid_sound_value",
            {
                "sound": "wrong_sound_name",
            },
        ),
    ],
)
async def test_invalid_parameters(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    sound: str,
    device_id: str,
    translation_domain: str,
    translation_key: str,
    translation_placeholders: dict[str, str],
) -> None:
    """Test invalid service parameters."""

    device_entry = dr.DeviceEntry(
        config_entry_id=mock_config_entry.entry_id,
        id=TEST_DEVICE_1_ID,
        identifiers={(DOMAIN, TEST_DEVICE_1_SN)},
    )
    mock_device_registry(
        hass,
        {device_entry.id: device_entry},
    )
    await setup_integration(hass, mock_config_entry)

    # Call Service
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            AlexaDevicesService.SEND_SOUND,
            {
                AlexaDevicesServiceArgument.SOUND: sound,
                ATTR_DEVICE_ID: device_id,
            },
            blocking=True,
        )

    assert exc_info.value.translation_domain == translation_domain
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == translation_placeholders


@pytest.mark.parametrize(
    (
        "info_skill",
        "device_id",
        "translation_domain",
        "translation_key",
        "translation_placeholders",
    ),
    [
        (
            "tell_joke",
            "fake_device_id",
            HOMEASSISTANT_DOMAIN,
            "service_device_not_found",
            {"device_id": "fake_device_id"},
        ),
        (
            "wrong_info_skill_name",
            TEST_DEVICE_1_ID,
            DOMAIN,
            "invalid_info_skill_value",
            {
                "info_skill": "wrong_info_skill_name",
            },
        ),
    ],
)
async def test_invalid_info_skillparameters(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    info_skill: str,
    device_id: str,
    translation_domain: str,
    translation_key: str,
    translation_placeholders: dict[str, str],
) -> None:
    """Test invalid info skill service parameters."""

    device_entry = dr.DeviceEntry(
        config_entry_id=mock_config_entry.entry_id,
        id=TEST_DEVICE_1_ID,
        identifiers={(DOMAIN, TEST_DEVICE_1_SN)},
    )
    mock_device_registry(
        hass,
        {device_entry.id: device_entry},
    )
    await setup_integration(hass, mock_config_entry)

    # Call Service
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            AlexaDevicesService.SEND_INFO_SKILL,
            {
                AlexaDevicesServiceArgument.INFO_SKILL: info_skill,
                ATTR_DEVICE_ID: device_id,
            },
            blocking=True,
        )

    assert exc_info.value.translation_domain == translation_domain
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == translation_placeholders


async def test_config_entry_not_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test config entry not loaded."""

    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_1_SN), mock_config_entry.entry_id
    )
    assert device_entry

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED

    # Call Service
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            AlexaDevicesService.SEND_SOUND,
            {
                AlexaDevicesServiceArgument.SOUND: "bell_02",
                ATTR_DEVICE_ID: device_entry.id,
            },
            blocking=True,
        )

    assert exc_info.value.translation_domain == HOMEASSISTANT_DOMAIN
    assert exc_info.value.translation_key == "service_config_entry_not_loaded"
    assert exc_info.value.translation_placeholders == {
        "domain": DOMAIN,
        "entry_title": mock_config_entry.title,
    }


async def test_invalid_config_entry(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a device pointing to a non-existing config entry ID is skipped."""

    device_entry = dr.DeviceEntry(
        config_entry_id="non_existing_entry_id",
        id=TEST_DEVICE_1_ID,
        identifiers={(DOMAIN, TEST_DEVICE_1_SN)},
    )
    mock_device_registry(
        hass,
        {device_entry.id: device_entry},
    )
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            AlexaDevicesService.SEND_SOUND,
            {
                AlexaDevicesServiceArgument.SOUND: "bell_02",
                ATTR_DEVICE_ID: TEST_DEVICE_1_ID,
            },
            blocking=True,
        )

    assert exc_info.value.translation_domain == HOMEASSISTANT_DOMAIN
    assert exc_info.value.translation_key == "service_device_wrong_domain"
    assert exc_info.value.translation_placeholders == {
        "device_name": TEST_DEVICE_1_ID,
        "domain": DOMAIN,
    }


async def test_missing_config_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a device not owned by an Alexa config entry is rejected."""

    await setup_integration(hass, mock_config_entry)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_1_SN), mock_config_entry.entry_id
    )
    assert device_entry

    # Move the device to a config entry from a different integration
    other_entry = MockConfigEntry(domain="other_domain", data={})
    other_entry.add_to_hass(hass)
    device_registry.async_update_device(
        device_entry.id, new_config_entry_id=other_entry.entry_id
    )

    # Call Service
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            AlexaDevicesService.SEND_SOUND,
            {
                AlexaDevicesServiceArgument.SOUND: "bell_02",
                ATTR_DEVICE_ID: device_entry.id,
            },
            blocking=True,
        )

    assert exc_info.value.translation_domain == HOMEASSISTANT_DOMAIN
    assert exc_info.value.translation_key == "service_device_wrong_domain"
    assert exc_info.value.translation_placeholders == {
        "device_name": device_entry.name,
        "domain": DOMAIN,
    }


@pytest.mark.parametrize(
    ("service", "service_data", "api_call"),
    [
        pytest.param(
            AlexaDevicesService.SEND_SOUND,
            {AlexaDevicesServiceArgument.SOUND: "bell_02"},
            "call_alexa_sound",
            id="sound",
        ),
        pytest.param(
            AlexaDevicesService.SEND_TEXT_COMMAND,
            {AlexaDevicesServiceArgument.TEXT_COMMAND: "Play radio"},
            "call_alexa_text_command",
            id="text_command",
        ),
        pytest.param(
            AlexaDevicesService.SEND_INFO_SKILL,
            {AlexaDevicesServiceArgument.INFO_SKILL: "tell_joke"},
            "call_alexa_info_skill",
            id="info_skill",
        ),
    ],
)
async def test_device_not_online(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: AlexaDevicesService,
    service_data: dict[str, str],
    api_call: str,
) -> None:
    """Test actions on a registered device that is not online."""
    mock_config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_1_SN)},
        serial_number=TEST_DEVICE_1_SN,
    )
    mock_amazon_devices_client.get_devices_data.side_effect = NoOnlineDevicesError(1)
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            service,
            {**service_data, ATTR_DEVICE_ID: device_entry.id},
            blocking=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "device_unavailable"
    getattr(mock_amazon_devices_client, api_call).assert_not_called()
