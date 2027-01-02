"""Test for Portainer services."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

from probatio import MultipleInvalid
from pyportainer import (
    PortainerAuthenticationError,
    PortainerConnectionError,
    PortainerTimeoutError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser

from homeassistant.components.portainer.const import DOMAIN
from homeassistant.components.portainer.services import (
    PortainerService,
    PortainerServiceArgument,
    _async_get_device_and_entry,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CommonServiceArgument
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers.device_registry import DeviceRegistry

from . import mock_container_images, setup_integration
from .conftest import TEST_CONTAINER_ID, TEST_CONTAINER_NAME, TEST_ENTRY

TEST_ENDPOINT_ID = 1
TEST_DEVICE_IDENTIFIER = f"{TEST_ENTRY}_{TEST_ENDPOINT_ID}"

TEST_CONTAINER_DEVICE_IDENTIFIER = (
    f"{TEST_ENTRY}_{TEST_ENDPOINT_ID}_{TEST_CONTAINER_NAME}"
)


async def test_services(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Tests that the services are correct."""

    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert device is not None
    await hass.services.async_call(
        DOMAIN,
        PortainerService.PRUNE_IMAGES,
        {
            CommonServiceArgument.DEVICE_ID: device.id,
            PortainerServiceArgument.UNTIL: timedelta(hours=24),
        },
        blocking=True,
    )
    mock_portainer_client.images_prune.assert_called_once_with(
        endpoint_id=TEST_ENDPOINT_ID,
        until=timedelta(hours=24),
        dangling=False,
    )


@pytest.mark.parametrize(
    ("call_arguments", "expected_until", "expected_dangling"),
    [
        ({}, None, False),
        (
            {PortainerServiceArgument.UNTIL: timedelta(hours=12)},
            timedelta(hours=12),
            False,
        ),
        (
            {
                PortainerServiceArgument.UNTIL: timedelta(hours=12),
                PortainerServiceArgument.DANGLING: True,
            },
            timedelta(hours=12),
            True,
        ),
    ],
    ids=["no optional", "with duration", "with duration and dangling"],
)
async def test_service_prune_images(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    call_arguments: dict,
    expected_until: timedelta | None,
    expected_dangling: bool,
) -> None:
    """Test prune images service with the variants."""

    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert device is not None
    await hass.services.async_call(
        DOMAIN,
        PortainerService.PRUNE_IMAGES,
        {CommonServiceArgument.DEVICE_ID: device.id, **call_arguments},
        blocking=True,
    )
    mock_portainer_client.images_prune.assert_called_once_with(
        endpoint_id=TEST_ENDPOINT_ID,
        until=expected_until,
        dangling=expected_dangling,
    )


@pytest.mark.parametrize(
    ("call_arguments", "expected_all", "expected_until"),
    [
        ({}, True, None),
        ({PortainerServiceArgument.ALL: False}, False, None),
        (
            {PortainerServiceArgument.UNTIL: timedelta(hours=12)},
            True,
            timedelta(hours=12),
        ),
        (
            {
                PortainerServiceArgument.ALL: False,
                PortainerServiceArgument.UNTIL: timedelta(hours=12),
            },
            False,
            timedelta(hours=12),
        ),
    ],
    ids=["no optional", "dangling only", "with duration", "dangling with duration"],
)
async def test_service_prune_build_cache(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    call_arguments: dict,
    expected_all: bool,
    expected_until: timedelta | None,
) -> None:
    """Test prune build cache service with the variants."""
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert device is not None
    await hass.services.async_call(
        DOMAIN,
        PortainerService.PRUNE_BUILD_CACHE,
        {CommonServiceArgument.DEVICE_ID: device.id, **call_arguments},
        blocking=True,
    )
    mock_portainer_client.prune_build_cache.assert_called_once_with(
        TEST_ENDPOINT_ID,
        all_cache=expected_all,
        until=expected_until,
    )


@pytest.mark.parametrize(
    ("exception", "translation_key"),
    [
        (PortainerAuthenticationError("auth"), "invalid_auth"),
        (PortainerConnectionError("conn"), "cannot_connect"),
        (PortainerTimeoutError("timeout"), "timeout_connect"),
    ],
)
async def test_service_prune_build_cache_portainer_exceptions(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: PortainerAuthenticationError
    | PortainerConnectionError
    | PortainerTimeoutError,
    translation_key: str,
) -> None:
    """Test prune build cache service handles Portainer exceptions."""
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert device is not None

    mock_portainer_client.prune_build_cache.side_effect = exception
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            PortainerService.PRUNE_BUILD_CACHE,
            {CommonServiceArgument.DEVICE_ID: device.id},
            blocking=True,
        )

    assert err.value.translation_key == translation_key
    mock_portainer_client.prune_build_cache.assert_called_once()


@pytest.mark.parametrize(
    ("service", "client_method"),
    [
        pytest.param(PortainerService.PRUNE_IMAGES, "images_prune", id="prune_images"),
        pytest.param(
            PortainerService.PRUNE_BUILD_CACHE,
            "prune_build_cache",
            id="prune_build_cache",
        ),
    ],
)
async def test_service_requires_admin(
    hass: HomeAssistant,
    hass_read_only_user: MockUser,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    client_method: str,
) -> None:
    """Test the prune services are only available to admins."""
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert device is not None

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {CommonServiceArgument.DEVICE_ID: device.id},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    getattr(mock_portainer_client, client_method).assert_not_called()


@pytest.mark.parametrize(
    ("call_arguments", "extra_expected_kwargs"),
    [
        ({}, {"pull_image": False}),
        (
            {PortainerServiceArgument.TIMEOUT: timedelta(minutes=10)},
            {"pull_image": False, "timeout": timedelta(minutes=10)},
        ),
        (
            {
                PortainerServiceArgument.TIMEOUT: timedelta(minutes=12),
                PortainerServiceArgument.PULL_IMAGE: True,
            },
            {"pull_image": True, "timeout": timedelta(minutes=12)},
        ),
    ],
    ids=["no optional", "with duration", "with duration and pull_image"],
)
async def test_service_recreate_container(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    call_arguments: dict,
    extra_expected_kwargs: dict,
) -> None:
    """Test recreate container service with the variants."""

    await setup_integration(hass, mock_config_entry)
    container = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_CONTAINER_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert container is not None
    await hass.services.async_call(
        DOMAIN,
        PortainerService.RECREATE_CONTAINER,
        {
            PortainerServiceArgument.CONTAINER_DEVICE_ID: container.id,
            **call_arguments,
        },
        blocking=True,
    )
    mock_portainer_client.container_recreate.assert_called_once_with(
        endpoint_id=TEST_ENDPOINT_ID,
        container_id=TEST_CONTAINER_ID,
        **extra_expected_kwargs,
    )


@pytest.mark.parametrize(
    ("exception", "translation_key"),
    [
        (
            PortainerAuthenticationError("auth"),
            "invalid_auth",
        ),
        (
            PortainerConnectionError("conn"),
            "cannot_connect",
        ),
        (
            PortainerTimeoutError("timeout"),
            "timeout_connect",
        ),
    ],
)
async def test_service_recreate_container_portainer_exceptions(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: PortainerAuthenticationError
    | PortainerConnectionError
    | PortainerTimeoutError,
    translation_key: str,
) -> None:
    """Test recreate container service handles Portainer exceptions."""
    await setup_integration(hass, mock_config_entry)
    container = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_CONTAINER_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert container is not None

    mock_portainer_client.container_recreate.side_effect = exception
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            PortainerService.RECREATE_CONTAINER,
            {PortainerServiceArgument.CONTAINER_DEVICE_ID: container.id},
            blocking=True,
        )

    assert err.value.translation_key == translation_key
    mock_portainer_client.container_recreate.assert_called_once()


async def test_service_recreate_portainer_container(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the recreate container service refuses Portainer's agent."""
    mock_container_images(
        mock_portainer_client, "portainer/agent:2.21.0", "portainer/agent:2.21.0"
    )
    await setup_integration(hass, mock_config_entry)
    container = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_CONTAINER_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert container is not None

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            PortainerService.RECREATE_CONTAINER,
            {PortainerServiceArgument.CONTAINER_DEVICE_ID: container.id},
            blocking=True,
        )

    assert err.value.translation_key == "recreate_portainer_container"
    mock_portainer_client.container_recreate.assert_not_called()


async def test_service_validation_errors(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Tests that the Portainer services handle bad data."""

    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert device is not None
    container = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_CONTAINER_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert container is not None

    with pytest.raises(MultipleInvalid, match="required key not provided"):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.PRUNE_IMAGES,
            {},
            blocking=True,
        )
    mock_portainer_client.images_prune.assert_not_called()

    with pytest.raises(MultipleInvalid, match="value must be at least"):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.PRUNE_IMAGES,
            {
                CommonServiceArgument.DEVICE_ID: device.id,
                PortainerServiceArgument.UNTIL: timedelta(seconds=30),
            },
            blocking=True,
        )
    mock_portainer_client.images_prune.assert_not_called()

    with pytest.raises(MultipleInvalid, match="value must be at least"):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.PRUNE_BUILD_CACHE,
            {
                CommonServiceArgument.DEVICE_ID: device.id,
                PortainerServiceArgument.UNTIL: timedelta(seconds=30),
            },
            blocking=True,
        )
    mock_portainer_client.prune_build_cache.assert_not_called()

    with pytest.raises(ServiceValidationError, match="Invalid device targeted"):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.PRUNE_BUILD_CACHE,
            {CommonServiceArgument.DEVICE_ID: container.id},
            blocking=True,
        )
    mock_portainer_client.prune_build_cache.assert_not_called()

    with pytest.raises(ServiceValidationError, match="was not found"):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.PRUNE_IMAGES,
            {CommonServiceArgument.DEVICE_ID: "invalid_device_id"},
            blocking=True,
        )
    mock_portainer_client.images_prune.assert_not_called()

    with pytest.raises(ServiceValidationError, match="was not found"):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.RECREATE_CONTAINER,
            {PortainerServiceArgument.CONTAINER_DEVICE_ID: "invalid_device_id"},
            blocking=True,
        )
    mock_portainer_client.container_recreate.assert_not_called()

    other_entry = MockConfigEntry(domain="well_no_portainer_for_sure")
    other_entry.add_to_hass(hass)
    non_portainer_device = device_registry.async_get_or_create(
        config_entry_id=other_entry.entry_id,
        identifiers={("well_no_portainer_for_sure", "some_identifier")},
    )
    with pytest.raises(
        ServiceValidationError, match=f"does not belong to integration {DOMAIN}"
    ):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.RECREATE_CONTAINER,
            {PortainerServiceArgument.CONTAINER_DEVICE_ID: non_portainer_device.id},
            blocking=True,
        )
    mock_portainer_client.container_recreate.assert_not_called()

    with pytest.raises(ServiceValidationError, match="Invalid device targeted"):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.RECREATE_CONTAINER,
            {PortainerServiceArgument.CONTAINER_DEVICE_ID: device.id},
            blocking=True,
        )
    mock_portainer_client.container_recreate.assert_not_called()

    with pytest.raises(ServiceValidationError, match="Invalid device targeted"):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.PRUNE_IMAGES,
            {CommonServiceArgument.DEVICE_ID: container.id},
            blocking=True,
        )
    mock_portainer_client.images_prune.assert_not_called()


async def test_service_prune_images_device_gone(
    hass: HomeAssistant,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test resolution raises when the device ID no longer exists in the registry."""
    await setup_integration(hass, mock_config_entry)

    mock_call = MagicMock()
    mock_call.hass = hass

    with pytest.raises(ServiceValidationError):
        _async_get_device_and_entry(mock_call, "nonexistent_device_id")
    mock_portainer_client.images_prune.assert_not_called()


@pytest.mark.parametrize(
    ("exception", "message"),
    [
        (
            PortainerAuthenticationError("auth"),
            "An error occurred while trying to authenticate",
        ),
        (
            PortainerConnectionError("conn"),
            "An error occurred while trying to connect to the Portainer instance",
        ),
        (
            PortainerTimeoutError("timeout"),
            "A timeout occurred while trying to connect to the Portainer instance",
        ),
    ],
)
async def test_service_portainer_exceptions(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    exception: HomeAssistantError,
    message: str,
) -> None:
    """Test service handles Portainer exceptions."""
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )

    mock_portainer_client.images_prune.side_effect = exception
    with pytest.raises(HomeAssistantError, match=message):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.PRUNE_IMAGES,
            {CommonServiceArgument.DEVICE_ID: device.id},
            blocking=True,
        )
    mock_portainer_client.images_prune.assert_called_once()


async def test_service_invalid_auth_starts_reauth(
    hass: HomeAssistant,
    device_registry: DeviceRegistry,
    mock_portainer_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an invalid API key in an action starts a reauth flow."""
    await setup_integration(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_IDENTIFIER), mock_config_entry.entry_id
    )
    assert device is not None
    mock_portainer_client.images_prune.side_effect = PortainerAuthenticationError(
        "auth"
    )

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            PortainerService.PRUNE_IMAGES,
            {CommonServiceArgument.DEVICE_ID: device.id},
            blocking=True,
        )
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
