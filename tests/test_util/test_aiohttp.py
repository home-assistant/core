"""Tests for our aiohttp mocker."""

import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker


async def test_matching_url() -> None:
    """Test we can match urls."""
    mocker = AiohttpClientMocker()
    mocker.get("http://example.com")
    await mocker.match_request("get", "http://example.com/")

    mocker.clear_requests()

    with pytest.raises(AssertionError):
        await mocker.match_request("get", "http://example.com/")

    mocker.clear_requests()

    mocker.get("http://example.com?a=1")
    await mocker.match_request("get", "http://example.com/", params={"a": 1, "b": 2})


async def test_content_headers() -> None:
    """Test the properties that are parsed from the content headers."""
    mocker = AiohttpClientMocker()
    mocker.get(
        "http://example.com",
        headers={
            "Content-Length": "4",
            "Content-Disposition": 'attachment; filename="test.txt"',
        },
    )
    response = await mocker.match_request("get", "http://example.com")

    assert response.content_length == 4
    assert response.content_disposition is not None
    assert response.content_disposition.type == "attachment"
    assert response.content_disposition.filename == "test.txt"


async def test_no_content_headers() -> None:
    """Test the properties without content headers."""
    mocker = AiohttpClientMocker()
    mocker.get("http://example.com")
    response = await mocker.match_request("get", "http://example.com")

    assert response.content_length is None
    assert response.content_disposition is None
