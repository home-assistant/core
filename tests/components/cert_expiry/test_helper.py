"""Tests for the Cert Expiry helper."""

from datetime import UTC, datetime
import ssl
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.components.cert_expiry.errors import ValidationFailure
from homeassistant.components.cert_expiry.helper import (
    async_get_cert,
    get_cert_expiry_timestamp,
)
from homeassistant.core import HomeAssistant

from .const import HOST, PORT

FETCH_CERT = "homeassistant.components.cert_expiry.helper._async_fetch_cert"
CERT = {"notAfter": "Jun 12 08:00:00 2021 GMT"}


async def test_async_get_cert_no_fallback_on_success(hass: HomeAssistant) -> None:
    """Test a normal handshake does not trigger the static-RSA fallback."""
    with patch(FETCH_CERT, new_callable=AsyncMock, return_value=CERT) as mock_fetch:
        assert await async_get_cert(hass, HOST, PORT) == CERT

    mock_fetch.assert_awaited_once()


async def test_async_get_cert_retries_with_static_rsa_ciphers(
    hass: HomeAssistant,
) -> None:
    """Test a failed handshake is retried with static-RSA ciphers allowed."""
    handshake_error = ssl.SSLError(1, "[SSL: SSLV3_ALERT_HANDSHAKE_FAILURE]")
    with patch(
        FETCH_CERT,
        new_callable=AsyncMock,
        side_effect=[handshake_error, CERT],
    ) as mock_fetch:
        assert await async_get_cert(hass, HOST, PORT) == CERT

    assert mock_fetch.await_count == 2
    first_context = mock_fetch.await_args_list[0].args[3]
    retry_context = mock_fetch.await_args_list[1].args[3]

    # The retry uses its own context; the shared default one is not modified.
    assert retry_context is not first_context
    ciphers = {cipher["name"] for cipher in retry_context.get_ciphers()}
    assert "AES256-GCM-SHA384" in ciphers
    assert "AES128-GCM-SHA256" in ciphers
    # Certificate verification must stay fully enabled on the retry.
    assert retry_context.verify_mode == ssl.CERT_REQUIRED
    assert retry_context.check_hostname is True


async def test_async_get_cert_reuses_static_rsa_context(hass: HomeAssistant) -> None:
    """Test the static-RSA context is created once and reused on later retries."""
    handshake_error = ssl.SSLError(1, "[SSL: SSLV3_ALERT_HANDSHAKE_FAILURE]")
    with patch(
        FETCH_CERT,
        new_callable=AsyncMock,
        side_effect=[handshake_error, CERT, handshake_error, CERT],
    ) as mock_fetch:
        await async_get_cert(hass, HOST, PORT)
        await async_get_cert(hass, HOST, PORT)

    first_retry_context = mock_fetch.await_args_list[1].args[3]
    second_retry_context = mock_fetch.await_args_list[3].args[3]
    assert first_retry_context is second_retry_context


async def test_async_get_cert_does_not_retry_verification_errors(
    hass: HomeAssistant,
) -> None:
    """Test certificate verification errors are not retried."""
    with (
        patch(
            FETCH_CERT,
            new_callable=AsyncMock,
            side_effect=ssl.SSLCertVerificationError(
                1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"
            ),
        ) as mock_fetch,
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        await async_get_cert(hass, HOST, PORT)

    mock_fetch.assert_awaited_once()


async def test_get_cert_expiry_timestamp_via_fallback(hass: HomeAssistant) -> None:
    """Test the expiry is returned when only the fallback handshake works."""
    with patch(
        FETCH_CERT,
        new_callable=AsyncMock,
        side_effect=[ssl.SSLError(1, "handshake failure"), CERT],
    ):
        timestamp = await get_cert_expiry_timestamp(hass, HOST, PORT)

    assert timestamp == datetime(2021, 6, 12, 8, 0, 0, tzinfo=UTC)


async def test_get_cert_expiry_timestamp_fallback_also_fails(
    hass: HomeAssistant,
) -> None:
    """Test a validation failure is raised when the fallback fails too."""
    with (
        patch(
            FETCH_CERT,
            new_callable=AsyncMock,
            side_effect=[
                ssl.SSLError(1, "handshake failure"),
                ssl.SSLError(1, "handshake failure"),
            ],
        ) as mock_fetch,
        pytest.raises(ValidationFailure),
    ):
        await get_cert_expiry_timestamp(hass, HOST, PORT)

    assert mock_fetch.await_count == 2
