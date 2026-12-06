"""The tests for the Netatmo api."""

from pyatmo.const import ALL_SCOPES
import pytest

from homeassistant.components import cloud
from homeassistant.components.netatmo import api
from homeassistant.components.netatmo.const import API_SCOPES_EXCLUDED_FROM_CLOUD


async def test_get_api_scopes_cloud() -> None:
    """Test method to get API scopes when using cloud auth implementation."""
    result = api.get_api_scopes(cloud.DOMAIN)

    for scope in API_SCOPES_EXCLUDED_FROM_CLOUD:
        assert scope not in result


async def test_get_api_scopes_other() -> None:
    """Test method to get API scopes when using cloud auth implementation."""
    result = api.get_api_scopes("netatmo_239846i2f0j2")

    assert sorted(ALL_SCOPES) == result


@pytest.mark.parametrize(
    "scope",
    [
        "access_cameraextnoc2",
        "read_boreal",
        "read_cameraextnoc2",
        "write_cameraextnoc2",
    ],
)
async def test_get_api_scopes_new_scopes_not_required_from_cloud(scope: str) -> None:
    """Test scopes the shared cloud application may not grant are not required."""
    assert scope in ALL_SCOPES
    assert scope not in api.get_api_scopes(cloud.DOMAIN)
    assert scope in api.get_api_scopes("netatmo_239846i2f0j2")
