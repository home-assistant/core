"""Test data redaction helpers."""

from typing import Any

import pytest
from pytest_homeassistant.common import load_json_array_fixture

from homeassistant.components.google_assistant.data_redaction import (
    async_redact_msg,
    partial_redact_ice_servers,
    partial_redact_signaling_url,
)
from homeassistant.helpers.redact import REDACTED


def test_redact_msg() -> None:
    """Test async_redact_msg."""
    messages = load_json_array_fixture("data_redaction.json", "google_assistant")
    agent_user_id = "333dee20-1234-1234-1234-2225a0d70d4c"
    for item in messages:
        assert async_redact_msg(item["raw"], agent_user_id) == item["redacted"]


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("not json", id="invalid_json"),
        pytest.param('{"urls": "stun:stun.example.com"}', id="object"),
        pytest.param('["stun:stun.example.com"]', id="list_of_strings"),
        pytest.param("1", id="number"),
        pytest.param(None, id="none"),
    ],
)
def test_redact_unexpected_ice_servers(value: Any) -> None:
    """Test unexpected ICE servers are fully redacted instead of failing."""
    assert partial_redact_ice_servers(value) == REDACTED


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("token", id="no_path"),
        pytest.param(None, id="none"),
    ],
)
def test_redact_unexpected_signaling_url(value: Any) -> None:
    """Test an unexpected signaling URL is fully redacted instead of failing."""
    assert partial_redact_signaling_url(value) == REDACTED
