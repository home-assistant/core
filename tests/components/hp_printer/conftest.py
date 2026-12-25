"""Common fixtures for the HP Printer tests."""

from collections.abc import Generator
from datetime import datetime
from unittest.mock import AsyncMock, patch

from aiohpprinter import (
    HpAdapter,
    HpConsumable,
    HpCopyUsage,
    HpEPrint,
    HpFaxUsage,
    HpJob,
    HpPrinterData,
    HpPrinterDevice,
    HpPrinterStatus,
    HpPrinterUsage,
    HpProductLogs,
    HpScannerUsage,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.hp_printer.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_SSL

HOST = "192.168.1.12"
SERIAL_NUMBER = "TH12A3B4CD"
TITLE = "HP OfficeJet Pro 9020 series"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.hp_printer.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_device() -> HpPrinterDevice:
    """Return the identity of a mocked HP OfficeJet Pro 9022e."""
    return HpPrinterDevice(
        make_and_model=TITLE,
        make_and_model_family=TITLE,
        sku_identifier="9022e",
        serial_number=SERIAL_NUMBER,
        product_number="226Y0B",
        manufacturer_name="HP",
        manufactured_at=datetime(2023, 3, 13),
        firmware_revision="MANHHIPP1N005.2623A.00",
        uuid="1c852a4d-b800-1f08-abcd-0123456789ab",
        friendly_name="Office printer",
    )


def _ink(
    consumable_id: str,
    marker_color: str,
    station: str,
    level: float,
    installed_at: datetime,
    manufactured_at: datetime,
    pages_remaining: int | None = None,
    pages_printed: int | None = None,
) -> HpConsumable:
    """Return an ink cartridge as reported by an HP OfficeJet Pro 9022e."""
    return HpConsumable(
        consumable_id=consumable_id,
        consumable_type="ink",
        marker_color=marker_color,
        state="used",
        brand="HP",
        station=station,
        percentage_level_remaining=level,
        estimated_pages_remaining=pages_remaining,
        manufactured_at=manufactured_at,
        installed_at=installed_at,
        warranty_expires_at=manufactured_at.replace(year=manufactured_at.year + 2),
        counterfeit_refilled_count=0,
        genuine_refilled_count=0,
        total_impressions=pages_printed,
    )


@pytest.fixture
def mock_data(mock_device: HpPrinterDevice) -> HpPrinterData:
    """Return data captured from a real HP OfficeJet Pro 9022e.

    That printer reports no pages-remaining estimates or per-cartridge page
    counts, so the black cartridge gets the ones an HP Color LaserJet M255dw
    reports for its black toner.
    """
    return HpPrinterData(
        online=True,
        device=mock_device,
        status=HpPrinterStatus(device_status="inpowersave"),
        consumables={
            consumable.consumable_id: consumable
            for consumable in (
                _ink(
                    "C", "Cyan", "1", 40.0, datetime(2024, 3, 18), datetime(2023, 2, 26)
                ),
                HpConsumable(
                    consumable_id="CMYK",
                    consumable_type="printhead",
                    state="ok",
                    brand="HP",
                    station="0",
                ),
                _ink(
                    "K",
                    "Black",
                    "4",
                    80.0,
                    datetime(2024, 11, 11),
                    datetime(2023, 4, 30),
                    pages_remaining=550,
                    pages_printed=2220,
                ),
                _ink(
                    "M",
                    "Magenta",
                    "2",
                    40.0,
                    datetime(2024, 3, 18),
                    datetime(2023, 3, 5),
                ),
                _ink(
                    "Y",
                    "Yellow",
                    "3",
                    40.0,
                    datetime(2024, 3, 18),
                    datetime(2023, 3, 5),
                ),
            )
        },
        printer_usage=HpPrinterUsage(
            total_impressions=875,
            monochrome_impressions=226,
            color_impressions=649,
            simplex_sheets=697,
            duplex_sheets=83,
            jam_events=2,
            mispick_events=24,
        ),
        scanner_usage=HpScannerUsage(
            scan_images=4279,
            adf_images=2947,
            duplex_sheets=589,
            flatbed_images=1310,
            jam_events=11,
            mispick_events=6,
        ),
        copy_usage=HpCopyUsage(
            total_impressions=20,
            adf_images=9,
            flatbed_images=5,
            monochrome_impressions=2,
            color_impressions=18,
        ),
        fax_usage=HpFaxUsage(
            total_impressions=0,
            adf_images=0,
            flatbed_images=0,
            images_received_from_pc=0,
        ),
        adapters=[
            HpAdapter(
                name="Eth0",
                connectivity_port_type="ethernet",
                is_connected=False,
                mac_address="7C4D8F000001",
            ),
            HpAdapter(
                name="Wifi0",
                connectivity_port_type="wifiEmbedded",
                is_connected=True,
                mac_address="7C4D8F000002",
                signal_strength=4,
                signal_dbm=-65,
            ),
            HpAdapter(
                name="Wifi1",
                connectivity_port_type="wifiEmbedded",
                is_connected=False,
                mac_address="7E4D8F000002",
            ),
            HpAdapter(name="Usb0", connectivity_port_type="usb", is_connected=False),
        ],
        eprint=HpEPrint(is_registered=True, cloud_services_enabled=True),
        logs=HpProductLogs(
            jobs=[
                HpJob(
                    application_id="Microsoft Word",
                    user_id="jane.doe",
                    name="Quarterly report.docx",
                    total_impressions=3,
                )
            ]
        ),
    )


@pytest.fixture
def mock_hp_printer(
    mock_device: HpPrinterDevice, mock_data: HpPrinterData
) -> Generator[AsyncMock]:
    """Mock the aiohpprinter client used by the coordinator and the config flow."""
    with (
        patch(
            "homeassistant.components.hp_printer.coordinator.HpPrinter", autospec=True
        ) as mock_client,
        patch(
            "homeassistant.components.hp_printer.config_flow.HpPrinter",
            new=mock_client,
        ),
    ):
        client = mock_client.return_value
        client.base_url = f"http://{HOST}:80"
        client.device.return_value = mock_device
        client.status.return_value = mock_data.status
        client.update.return_value = mock_data
        yield client


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        data={CONF_HOST: HOST, CONF_SSL: False},
        unique_id=SERIAL_NUMBER,
        minor_version=2,
    )
