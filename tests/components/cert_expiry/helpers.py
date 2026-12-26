"""Helpers for Cert Expiry tests."""

import asyncio
from datetime import datetime, timedelta
import ssl
from unittest.mock import Mock

from homeassistant.util import dt as dt_util


def static_datetime():
    """Build a datetime object for testing in the correct timezone."""
    return dt_util.as_utc(datetime(2020, 6, 12, 8, 0, 0))


def future_timestamp(days):
    """Create timestamp object for requested days in future."""
    delta = timedelta(days=days, minutes=1)
    return static_datetime() + delta


def mock_tls_transport(certificate_der: bytes | None) -> Mock:
    """Mock a TLS transport that provides the peer certificate."""
    transport = Mock(spec=asyncio.Transport)
    ssl_object = Mock(spec=ssl.SSLObject)
    ssl_object.getpeercert.return_value = certificate_der
    transport.get_extra_info.return_value = ssl_object
    return transport
