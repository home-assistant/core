"""Common fixtures for the Iperf3 tests."""

from collections.abc import AsyncGenerator, Generator
from unittest.mock import AsyncMock, patch

from iperf3 import TestResult
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_load_fixture

from homeassistant.components.iperf3.const import CONF_DURATION, DOMAIN
from homeassistant.const import CONF_HOST, CONF_PARALLEL, CONF_PORT, CONF_PROTOCOL
from homeassistant.core import HomeAssistant

from . import BlockingRun, make_result


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.iperf3.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture(name="config_entry")
def mock_config_entry() -> MockConfigEntry:
    """Mock configuration entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="speedtest.example.com",
        data={
            CONF_HOST: "speedtest.example.com",
            CONF_PORT: 5201,
        },
        options={
            CONF_DURATION: 10,
            CONF_PARALLEL: 1,
            CONF_PROTOCOL: "tcp",
        },
        entry_id="01M9JVXCE0DTW6TNVG748FZTEA",
    )


@pytest.fixture(name="iperf3")
async def mock_iperf3_client(hass: HomeAssistant) -> AsyncGenerator[AsyncMock]:
    """Mock iperf3 client."""
    with (
        patch(
            "homeassistant.components.iperf3.config_flow.Client", autospec=True
        ) as mock_client,
        patch("homeassistant.components.iperf3.iperf3.Client", new=mock_client),
    ):
        client = mock_client.return_value

        upload = TestResult(await async_load_fixture(hass, "upload.json", DOMAIN))
        download = TestResult(await async_load_fixture(hass, "download.json", DOMAIN))

        client.run.return_value = upload
        client.run.side_effect = [download, upload]

        yield client


@pytest.fixture
def mock_client(iperf3: AsyncMock) -> AsyncMock:
    """Return the iperf3 client mock, with the same result for every test."""
    iperf3.run.side_effect = None
    iperf3.run.return_value = make_result()
    return iperf3


@pytest.fixture
def blocking_run(mock_client: AsyncMock) -> Generator[BlockingRun]:
    """Make every iperf3 test block until released, also when a test fails."""
    run = mock_client.run.side_effect = BlockingRun()
    yield run
    run.release.set()
