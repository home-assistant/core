"""Fixtures for the KEBA charging station tests."""

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from keba_kecontact.connection import KebaKeContact
from keba_kecontact.keba_protocol import KebaProtocol
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_object_fixture,
)

from homeassistant.components.keba.const import DOMAIN
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

HOST = "192.0.2.10"
SERIAL = "12345678"


@pytest.fixture
def keba_fixture() -> str:
    """Return the fixture file with the station's data, an idle P30 by default."""
    return "p30.json"


@pytest.fixture
def keba_data(keba_fixture: str) -> dict[str, Any]:
    """Return the data the library reports for the station."""
    return load_json_object_fixture(keba_fixture, DOMAIN)


@pytest.fixture
def mock_keba(
    keba_data: dict[str, Any], freezer: FrozenDateTimeFactory
) -> Generator[MagicMock]:
    """Mock the keba-kecontact methods the integration calls.

    Each connection the integration sets up gets a UDP transport of its own, in
    `transports`. `setup_error` makes the next connections fail the way the
    library does, after it has bound the UDP port. `open_transports_at_setup`
    and `stale_data_at_setup` record what each connection found when it was
    set up.
    """
    client = MagicMock()
    client.transports = []
    client.setup_error = None
    client.open_transports_at_setup = []
    client.stale_data_at_setup = []
    client.get_value = MagicMock(side_effect=keba_data.get)
    client.set_failsafe = AsyncMock()
    client.enable = AsyncMock()
    client.start = AsyncMock()
    client.stop = AsyncMock()
    client.set_text = AsyncMock()
    client.set_energy = AsyncMock()
    client.set_current = AsyncMock()

    def setup(keba: KebaKeContact, loop: Any = None) -> None:
        client.open_transports_at_setup.append(
            sum(not transport.close.called for transport in client.transports)
        )
        client.stale_data_at_setup.append(dict(KebaProtocol.data))
        transport = MagicMock()
        client.transports.append(transport)
        keba.keba_protocol = MagicMock(_transport=transport)
        if client.setup_error is not None:
            raise client.setup_error

    with (
        patch.multiple(
            KebaKeContact,
            get_value=client.get_value,
            set_failsafe=client.set_failsafe,
            enable=client.enable,
            start=client.start,
            stop=client.stop,
            set_text=client.set_text,
            set_energy=client.set_energy,
            set_current=client.set_current,
        ),
        # With autospec the mocks get the handler: setup gives it a transport,
        # and request_data reports the data to it.
        patch.object(
            KebaKeContact, "setup", autospec=True, side_effect=setup
        ) as mock_setup,
        patch.object(
            KebaKeContact,
            "request_data",
            autospec=True,
            side_effect=lambda keba: keba.hass_callback(keba_data),
        ) as request_data,
    ):
        client.setup = mock_setup.mock
        client.request_data = request_data.mock
        yield client
    KebaProtocol.data.clear()


@pytest.fixture
def keba_options() -> dict[str, Any]:
    """Return the options of the config entry."""
    return {}


@pytest.fixture
def mock_config_entry(keba_options: dict[str, Any]) -> MockConfigEntry:
    """Return the config entry of the station."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="KEBA P30",
        data={CONF_HOST: HOST},
        options=keba_options,
        unique_id=SERIAL,
    )


@pytest.fixture
async def setup_keba(
    hass: HomeAssistant, mock_keba: MagicMock, mock_config_entry: MockConfigEntry
) -> MagicMock:
    """Set up the integration against the mocked library."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await async_settle(hass)
    return mock_keba


async def async_settle(hass: HomeAssistant) -> None:
    """Wait until the polling loop has finished its current poll."""
    await hass.async_block_till_done()
    # The loop reschedules itself with loop.create_task, which is not tracked.
    await hass.async_block_till_done()


async def async_advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Move time forward and run the polls that fall due."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await async_settle(hass)


async def async_seconds_until_poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_keba: MagicMock,
    limit: int = 60,
) -> int:
    """Move time forward a second at a time and return when the next poll ran."""
    polls_before = mock_keba.request_data.await_count
    for seconds in range(1, limit + 1):
        await async_advance(hass, freezer, 1)
        if mock_keba.request_data.await_count > polls_before:
            return seconds
    pytest.fail(f"No poll within {limit} seconds")


async def async_polls_within(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_keba: MagicMock,
    seconds: int,
) -> int:
    """Move time forward a second at a time and return how many polls ran."""
    polls_before = mock_keba.request_data.await_count
    for _ in range(seconds):
        await async_advance(hass, freezer, 1)
    return mock_keba.request_data.await_count - polls_before
