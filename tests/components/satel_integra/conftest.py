"""Satel Integra tests configuration."""

from collections.abc import Generator
from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from satel_integra import (
    SatelFirmwareVersion,
    SatelPanelInfo,
    SatelPanelModel,
    SatelRtcAndStatus,
    SatelState,
    SatelSystemTroubles,
)

from homeassistant.components.satel_integra.config_flow import SatelConfigFlow
from homeassistant.components.satel_integra.const import DOMAIN

from . import (
    MOCK_CONFIG_DATA,
    MOCK_CONFIG_OPTIONS,
    MOCK_ENTRY_ID,
    MOCK_OUTPUT_SUBENTRY,
    MOCK_PARTITION_SUBENTRY,
    MOCK_SWITCHABLE_OUTPUT_SUBENTRY,
    MOCK_ZONE_SUBENTRY,
    MOCK_ZONE_TEMPERATURE_SUBENTRY,
    get_alarm_status_callback,
    get_output_changed_callback,
    get_system_status_callback,
    get_zone_changed_callback,
)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override integration setup."""
    with patch(
        "homeassistant.components.satel_integra.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def patch_debounce() -> Generator[None]:
    """Override coordinator debounce time."""
    with patch(
        "homeassistant.components.satel_integra.coordinator.PARTITION_UPDATE_DEBOUNCE_DELAY",
        0,
    ):
        yield


@pytest.fixture
def mock_satel() -> Generator[AsyncMock]:
    """Override the satel test."""
    with (
        patch(
            "homeassistant.components.satel_integra.client.AsyncSatel",
            autospec=True,
        ) as mock_client,
        patch(
            "homeassistant.components.satel_integra.config_flow.AsyncSatel",
            new=mock_client,
        ),
    ):
        client = mock_client.return_value
        client.scan_partitions.return_value = []
        client.scan_zones.return_value = []
        client.scan_outputs.return_value = []
        client.add_connection_status_callback.return_value = MagicMock(
            return_value=None
        )

        client.state = SatelState()
        client.state.zones[1].violated = False
        client.state.outputs[1].active = False
        client.state.system_status = SatelRtcAndStatus(
            service_mode=False,
            troubles=False,
            acu_100_present=False,
            int_rx_present=False,
            troubles_memory=False,
            grade_2_or_3=False,
        )
        client.state.system_troubles = SatelSystemTroubles(troubles=frozenset())

        for callback_method in (
            client.add_alarm_status_callback,
            client.add_zone_changed_callback,
            client.add_output_changed_callback,
            client.add_system_status_callback,
        ):
            callback_method.return_value = MagicMock(return_value=None)

        client.connect = AsyncMock(return_value=True)
        client.read_panel_info = AsyncMock(
            return_value=SatelPanelInfo(
                type_code=2,
                model=SatelPanelModel(
                    name="INTEGRA 64",
                    max_zones=64,
                    max_outputs=64,
                    max_partitions=32,
                ),
                firmware=SatelFirmwareVersion(
                    version="1.24", release_date="2025-03-12"
                ),
                language_code=0,
                settings_stored_in_flash=True,
            )
        )
        client.read_temperature = AsyncMock(return_value=21.5)
        client.read_temperatures = AsyncMock(return_value={1: 21.5})
        client.read_panel_time = AsyncMock(return_value=None)
        client.set_output = AsyncMock()

        # Immediately push baseline values so entities have stable states for snapshots
        async def _start(enable_monitoring: bool = True) -> None:
            if not enable_monitoring:
                return
            get_alarm_status_callback(client)()
            get_zone_changed_callback(client)()
            get_output_changed_callback(client)()
            get_system_status_callback(client)()

        client.start = AsyncMock(side_effect=_start)

        yield client


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock satel configuration entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="192.168.0.2",
        data=MOCK_CONFIG_DATA,
        options=MOCK_CONFIG_OPTIONS,
        entry_id=MOCK_ENTRY_ID,
        version=SatelConfigFlow.VERSION,
        minor_version=SatelConfigFlow.MINOR_VERSION,
    )


@pytest.fixture
def mock_config_entry_with_subentries(
    mock_config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Mock satel configuration entry with the default subentries."""
    mock_config_entry.subentries = deepcopy(
        {
            MOCK_PARTITION_SUBENTRY.subentry_id: MOCK_PARTITION_SUBENTRY,
            MOCK_ZONE_SUBENTRY.subentry_id: MOCK_ZONE_SUBENTRY,
            MOCK_OUTPUT_SUBENTRY.subentry_id: MOCK_OUTPUT_SUBENTRY,
            MOCK_SWITCHABLE_OUTPUT_SUBENTRY.subentry_id: (
                MOCK_SWITCHABLE_OUTPUT_SUBENTRY
            ),
        }
    )
    return mock_config_entry


@pytest.fixture
def mock_config_entry_with_temperature_zone(
    mock_config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Mock satel configuration entry with only a temperature-enabled zone."""
    mock_config_entry.subentries = deepcopy(
        {
            MOCK_ZONE_TEMPERATURE_SUBENTRY.subentry_id: MOCK_ZONE_TEMPERATURE_SUBENTRY,
        }
    )
    return mock_config_entry


@pytest.fixture
def mock_reload_after_entry_update() -> Generator[MagicMock]:
    """Mock out the reload after updating the entry."""
    with patch("homeassistant.components.satel_integra.update_listener") as mock_reload:
        yield mock_reload
