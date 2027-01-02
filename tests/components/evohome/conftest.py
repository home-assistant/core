"""Fixtures and helpers for the evohome tests."""

from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta, timezone
from http import HTTPMethod
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from evohomeasync2 import ControlSystem, EvohomeClient, HotWater, Zone
from evohomeasync2.auth import AbstractTokenManager, Auth
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_array_fixture,
    load_json_object_fixture,
)

from homeassistant.components.evohome.const import DOMAIN
from homeassistant.components.evohome.coordinator import EvoData
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonArrayType, JsonObjectType

from .const import ACCESS_TOKEN, REFRESH_TOKEN, SESSION_ID, USER_ID, USERNAME


def user_account_config_fixture(install: str) -> JsonObjectType:
    """Load JSON for the config of a user's account."""
    try:
        return load_json_object_fixture(f"{install}/user_account.json", DOMAIN)
    except FileNotFoundError:
        return load_json_object_fixture("default/user_account.json", DOMAIN)


def user_id_fixture(install: str) -> str:
    """Return the user id of a user's account (the config entry's unique id)."""
    return user_account_config_fixture(install)["userId"]  # type: ignore[return-value]


def user_locations_config_fixture(install: str) -> JsonArrayType:
    """Load JSON for the config of a user's installation (a list of locations)."""
    return load_json_array_fixture(f"{install}/user_locations.json", DOMAIN)


def location_status_fixture(install: str, loc_id: str | None = None) -> JsonObjectType:
    """Load JSON for the status of a specific location."""
    if loc_id is None:
        _install = load_json_array_fixture(f"{install}/user_locations.json", DOMAIN)
        loc_id = _install[0]["locationInfo"]["locationId"]  # type: ignore[assignment, call-overload, index]
    return load_json_object_fixture(f"{install}/status_{loc_id}.json", DOMAIN)


def dhw_schedule_fixture(install: str, dhw_id: str | None = None) -> JsonObjectType:
    """Load JSON for the schedule of a domesticHotWater zone."""
    try:
        return load_json_object_fixture(f"{install}/schedule_{dhw_id}.json", DOMAIN)
    except FileNotFoundError:
        return load_json_object_fixture("default/schedule_dhw.json", DOMAIN)


def zone_schedule_fixture(install: str, zon_id: str | None = None) -> JsonObjectType:
    """Load JSON for the schedule of a temperatureZone zone."""
    try:
        return load_json_object_fixture(f"{install}/schedule_{zon_id}.json", DOMAIN)
    except FileNotFoundError:
        return load_json_object_fixture("default/schedule_zone.json", DOMAIN)


def mock_post_request(install: str) -> Callable:
    """Obtain an access token via a POST to the vendor's web API."""

    async def post_request(
        self: AbstractTokenManager, url: str, /, **kwargs: Any
    ) -> JsonArrayType | JsonObjectType:
        """Obtain an access token via a POST to the vendor's web API."""

        if "Token" in url:
            return {
                "access_token": f"new_{ACCESS_TOKEN}",
                "token_type": "bearer",
                "expires_in": 1800,
                "refresh_token": f"new_{REFRESH_TOKEN}",
                # "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",  # optional
            }

        if "session" in url:
            return {
                "sessionId": f"new_{SESSION_ID}",
                "userInfo": {"userID": int(USER_ID), "username": USERNAME},
            }

        pytest.fail(f"Unexpected request: {HTTPMethod.POST} {url}")

    return post_request


def mock_make_request(install: str) -> Callable:
    """Return a get method for a specified installation."""

    async def make_request(
        self: Auth, method: HTTPMethod, url: str, **kwargs: Any
    ) -> JsonArrayType | JsonObjectType:
        """Return the JSON for an HTTP get of a given URL."""

        if method != HTTPMethod.GET:
            pytest.fail(f"Unmocked method: {method} {url}")

        await self._headers()

        # assume a valid GET, and return the JSON for that web API
        if url == "accountInfo":  # v1, accountInfo
            return {}  # will throw a KeyError -> BadApiResponseError

        if url.startswith("locations"):  # v1, locations?userId={id}&allData=True
            return []  # user has no locations

        if url == "userAccount":  # v2, userAccount
            return user_account_config_fixture(install)

        if url.startswith("location/"):
            if "installationInfo" in url:  # v2, location/installationInfo?userId={id}
                return user_locations_config_fixture(install)
            if "status" in url:  # v2, location/{id}/status
                return location_status_fixture(install, url.split("/")[1])

        elif "schedule" in url:
            if url.startswith("domesticHotWater"):  # v2, domesticHotWater/{id}/schedule
                return dhw_schedule_fixture(install, url[16:23])
            if url.startswith("temperatureZone"):  # v2, temperatureZone/{id}/schedule
                return zone_schedule_fixture(install, url[16:23])

        pytest.fail(f"Unexpected request: {HTTPMethod.GET} {url}")

    return make_request


@contextmanager
def mock_evohome_api(install: str) -> Iterator[None]:
    """Mock the vendor's web API (authentication and GETs) for an installation."""

    with (
        patch(
            "evohomeasync2.auth.CredentialsManagerBase._post_request",
            mock_post_request(install),
        ),
        patch("_evohome.auth.AbstractAuth._make_request", mock_make_request(install)),
    ):
        yield


@pytest.fixture
def config() -> ConfigType:
    "Return a default/minimal configuration (the config entry's data)."
    return {
        CONF_USERNAME: USERNAME,
        CONF_PASSWORD: "password",
    }


def create_config_entry(
    config: ConfigType, install: str = "default"
) -> MockConfigEntry:
    """Return a config entry of the evohome integration, for an installation."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=config[CONF_USERNAME],
        data=config,
        unique_id=user_id_fixture(install),
    )


@pytest.fixture
def mock_config_entry(config: ConfigType) -> MockConfigEntry:
    """Return a config entry of the evohome integration (not yet added to hass)."""
    return create_config_entry(config)


@pytest.fixture
def mock_token_request() -> Iterator[AsyncMock]:
    """Spy on the access token requests of the vendor's web API."""
    with patch.object(
        AbstractTokenManager,
        "_post_access_token_request",
        autospec=True,
        side_effect=AbstractTokenManager._post_access_token_request,
    ) as mock:
        yield mock


def get_evo_data(hass: HomeAssistant) -> EvoData:
    """Return the runtime data of the (single) evohome config entry."""
    return hass.config_entries.async_entries(DOMAIN)[0].runtime_data


async def setup_evohome(
    hass: HomeAssistant,
    config: ConfigType,
    install: str = "default",
) -> AsyncGenerator[MagicMock]:
    """Set up the evohome integration from a config entry, and return its client.

    The class is mocked here to check the client was instantiated with the correct args.
    """

    # set the time zone as for the (first) evohome location
    locn = user_locations_config_fixture(install)[0]

    utc_offset: int = locn["locationInfo"]["timeZone"]["currentOffsetMinutes"]  # type: ignore[assignment, call-overload, index]
    dt_util.set_default_time_zone(timezone(timedelta(minutes=utc_offset)))

    config_entry = create_config_entry(config, install)
    config_entry.add_to_hass(hass)

    with (
        patch("homeassistant.components.evohome.ec2.EvohomeClient") as mock_client,
        mock_evohome_api(install),
    ):
        evo: EvohomeClient | None = None

        def evohome_client(*args, **kwargs) -> EvohomeClient:
            nonlocal evo
            evo = EvohomeClient(*args, **kwargs)
            return evo

        mock_client.side_effect = evohome_client

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.LOADED
        mock_client.assert_called_once()

        assert isinstance(evo, EvohomeClient)
        assert evo._token_manager.client_id == config[CONF_USERNAME]
        assert evo._token_manager._secret == config[CONF_PASSWORD]

        assert evo.user_account

        mock_client.return_value = evo
        yield mock_client


@pytest.fixture
def setup_time() -> str:
    """Return the time evohome is set up, as its schedules are relative to it."""
    return "2024-07-10T12:00:00Z"


@pytest.fixture
async def evohome(
    hass: HomeAssistant,
    config: ConfigType,
    freezer: FrozenDateTimeFactory,
    install: str,
    setup_time: str,
) -> AsyncGenerator[MagicMock]:
    """Return the mocked evohome client for this install fixture."""

    freezer.move_to(setup_time)  # so schedules are as expected

    async for mock_client in setup_evohome(hass, config, install=install):
        yield mock_client


@pytest.fixture
def tcs(evohome: MagicMock) -> ControlSystem:
    """Return the TCS of the first location that has one."""

    evo: EvohomeClient = evohome.return_value
    tcs = next((loc.tcs for loc in evo.locations if loc.tcs), None)
    assert tcs is not None, "Fixture has no TCS"
    return tcs


@pytest.fixture
def ctl_id(tcs: ControlSystem, entity_id: Callable[[Platform, str], str]) -> str:
    """Return the entity_id of evohome's controller (a Climate entity)."""

    return entity_id(Platform.CLIMATE, tcs.id)


@pytest.fixture
def zone_id(tcs: ControlSystem, entity_id: Callable[[Platform, str], str]) -> str:
    """Return the entity_id of evohome's first zone (a Climate entity)."""

    zone: Zone = tcs.zones[0]

    return entity_id(Platform.CLIMATE, f"{zone.id}z" if zone.id == tcs.id else zone.id)


@pytest.fixture
def dhw_id(tcs: ControlSystem, entity_id: Callable[[Platform, str], str]) -> str:
    """Return the entity_id of Evohome's DHW controller (a WaterHeater entity)."""

    dhw: HotWater | None = tcs.hotwater

    assert dhw is not None, "Fixture has no DHW zone"

    return entity_id(Platform.WATER_HEATER, dhw.id)


@pytest.fixture
def entity_id(
    entity_registry: er.EntityRegistry,
) -> Callable[[Platform, str], str]:
    """Return a helper to lookup an entity_id from platform and unique_id."""

    def get_entity_id(platform: Platform, unique_id: str) -> str:
        """Return an entity_id from the entity registry."""

        entity = entity_registry.async_get_entity_id(platform, DOMAIN, unique_id)
        assert entity is not None, (
            f"Entity not found for platform={platform}: {unique_id}"
        )
        return entity

    return get_entity_id
