"""Test the AWS S3 storage integration."""

from unittest.mock import AsyncMock, patch

from botocore.exceptions import (
    ClientError,
    CredentialRetrievalError,
    EndpointConnectionError,
    NoCredentialsError,
    ParamValidationError,
    PartialCredentialsError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.aws_s3.const import (
    CONF_ACCESS_KEY_ID,
    CONF_SECRET_ACCESS_KEY,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from . import setup_integration
from .const import CONFIG_ENTRY_DATA, CONFIG_ENTRY_DATA_DEFAULT_CREDENTIALS


async def test_load_unload_config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """Test loading and unloading the integration."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_client.__aexit__.assert_not_awaited()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_client.__aexit__.assert_awaited_once()


@pytest.mark.parametrize(
    ("exception", "state"),
    [
        (
            ParamValidationError(report="Invalid bucket name"),
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            ParamValidationError(report="Unknown parameter in input"),
            ConfigEntryState.SETUP_ERROR,
        ),
        (ValueError(), ConfigEntryState.SETUP_ERROR),
        (NoCredentialsError(), ConfigEntryState.SETUP_ERROR),
        (
            PartialCredentialsError(provider="env", cred_var="AWS_SECRET_ACCESS_KEY"),
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            CredentialRetrievalError(provider="ECS", error_msg="Endpoint is down"),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            ClientError(
                error_response={"Error": {"Code": "TooManyRequestsException"}},
                operation_name="assume_role",
            ),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            ClientError(
                error_response={
                    "Error": {"Code": "Unknown"},
                    "ResponseMetadata": {"HTTPStatusCode": 429},
                },
                operation_name="head_bucket",
            ),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            EndpointConnectionError(endpoint_url="https://example.com"),
            ConfigEntryState.SETUP_RETRY,
        ),
    ],
)
async def test_setup_entry_create_client_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    state: ConfigEntryState,
) -> None:
    """Test various setup errors."""
    with patch(
        "aiobotocore.session.AioSession.create_client",
        side_effect=exception,
    ):
        await setup_integration(hass, mock_config_entry)
        assert mock_config_entry.state is state


@pytest.mark.parametrize(
    ("entry_data", "expected_credentials"),
    [
        (CONFIG_ENTRY_DATA_DEFAULT_CREDENTIALS, {}),
        (
            CONFIG_ENTRY_DATA,
            {
                "aws_access_key_id": CONFIG_ENTRY_DATA[CONF_ACCESS_KEY_ID],
                "aws_secret_access_key": CONFIG_ENTRY_DATA[CONF_SECRET_ACCESS_KEY],
            },
        ),
    ],
    ids=["default_credentials", "static_keys"],
)
async def test_setup_entry_passes_expected_credentials(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    entry_data: dict,
    expected_credentials: dict[str, str],
) -> None:
    """Test the keys are only forwarded when the entry stores them."""
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data)
    with patch(
        "homeassistant.components.aws_s3.AioSession.create_client"
    ) as create_client:
        client_ctx = AsyncMock()
        client_ctx.__aenter__.return_value = mock_client
        create_client.return_value = client_ctx

        await setup_integration(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    credentials = {
        key: value
        for key, value in create_client.call_args.kwargs.items()
        if key.startswith("aws_")
    }
    assert credentials == expected_credentials


@pytest.mark.parametrize(
    ("head_bucket_side_effect", "state"),
    [
        (None, ConfigEntryState.LOADED),
        (NoCredentialsError(), ConfigEntryState.SETUP_RETRY),
        (
            ClientError(
                error_response={"Error": {"Code": "SlowDown"}},
                operation_name="head_bucket",
            ),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            ClientError(
                error_response={
                    "Error": {"Code": "Unknown"},
                    "ResponseMetadata": {"HTTPStatusCode": 500},
                },
                operation_name="head_bucket",
            ),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            ClientError(
                error_response={
                    "Error": {"Code": "InvalidAccessKeyId"},
                    "ResponseMetadata": {"HTTPStatusCode": 403},
                },
                operation_name="head_bucket",
            ),
            ConfigEntryState.SETUP_ERROR,
        ),
    ],
    ids=["success", "no_credentials", "throttled", "server_error", "access_denied"],
)
async def test_setup_entry_with_default_credentials(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    head_bucket_side_effect: Exception | None,
    state: ConfigEntryState,
) -> None:
    """Test setting up an entry that has Boto3 resolve the credentials."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONFIG_ENTRY_DATA_DEFAULT_CREDENTIALS)
    mock_client.head_bucket.side_effect = head_bucket_side_effect
    await setup_integration(hass, entry)

    assert entry.state is state


async def test_setup_entry_retries_on_transient_refresh_error(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a transient S3 error during the first refresh retries setup."""
    mock_client.get_paginator.return_value.paginate.side_effect = ClientError(
        error_response={"Error": {"Code": "SlowDown"}},
        operation_name="list_objects_v2",
    )
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_entry_closes_client_when_validation_fails(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the client is released when setup fails and will be retried."""
    mock_client.head_bucket.side_effect = ClientError(
        error_response={"Error": {"Code": "SlowDown"}},
        operation_name="head_bucket",
    )
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_client.__aexit__.assert_awaited_once()


async def test_setup_entry_head_bucket_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """Test setup_entry error when calling head_bucket."""
    mock_client.head_bucket.side_effect = ClientError(
        error_response={"Error": {"Code": "InvalidAccessKeyId"}},
        operation_name="head_bucket",
    )
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_entry_warms_loader_caches(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that create_client passes warm_up_loader_caches config."""
    with patch(
        "homeassistant.components.aws_s3.AioSession.create_client"
    ) as create_client:
        client_ctx = AsyncMock()
        client = AsyncMock()
        client_ctx.__aenter__.return_value = client
        create_client.return_value = client_ctx

        await setup_integration(hass, mock_config_entry)

        create_client.assert_called_once()
        _, kwargs = create_client.call_args
        assert kwargs["config"].warm_up_loader_caches is True
