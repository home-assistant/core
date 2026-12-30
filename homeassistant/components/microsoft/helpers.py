"""Helpers for the Microsoft Text-to-Speech integration."""

from http import HTTPStatus
from xml.sax.saxutils import escape

import defusedxml.ElementTree as ET
from requests.exceptions import HTTPError, RequestException


def is_unauthorized(err: RequestException) -> bool:
    """Return if the service rejected the API key for the region."""
    return (
        isinstance(err, HTTPError)
        and err.response is not None
        and err.response.status_code == HTTPStatus.UNAUTHORIZED
    )


def message_to_ssml(message: str) -> str:
    """Return the message as SSML content, escaped unless it is already valid."""
    try:
        ET.fromstring(f"<prosody>{message}</prosody>")
    except ET.ParseError:
        return escape(message)
    return message
