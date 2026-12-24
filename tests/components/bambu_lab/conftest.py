"""Common fixtures for the Bambu Lab tests."""

from collections.abc import Generator
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

from aiobambulab import (
    Ams,
    AmsFeature,
    AmsInfo,
    AmsModel,
    AmsTray,
    ExternalSpool,
    Extruder,
    ExtruderPosition,
    Filament,
    PrinterFeature,
    PrinterInfo,
    PrinterModel,
    PrinterState,
    PrintStage,
    PrintState,
    SpeedProfile,
    TrayState,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bambu_lab.const import (
    CONF_ACCESS_CODE,
    CONF_SERIAL_NUMBER,
    DOMAIN,
)
from homeassistant.const import CONF_HOST

from .const import ACCESS_CODE, AMS_HT_SERIAL, AMS_SERIAL, HOST, SERIAL_NUMBER


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.bambu_lab.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the config entry of a printer."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="X1 Carbon",
        unique_id=SERIAL_NUMBER,
        data={
            CONF_HOST: HOST,
            CONF_SERIAL_NUMBER: SERIAL_NUMBER,
            CONF_ACCESS_CODE: ACCESS_CODE,
        },
    )


@pytest.fixture
def mock_bambu_lab_client_class() -> Generator[MagicMock]:
    """Return the mocked client class, to check how a client is created."""
    with (
        patch(
            "homeassistant.components.bambu_lab.BambuLabClient", autospec=True
        ) as client_mock,
        patch(
            "homeassistant.components.bambu_lab.config_flow.BambuLabClient",
            new=client_mock,
        ),
    ):
        yield client_mock


@pytest.fixture
def mock_bambu_lab_client(mock_bambu_lab_client_class: MagicMock) -> MagicMock:
    """Return a mocked client of a printer that is printing."""
    client = mock_bambu_lab_client_class.return_value
    client.serial = SERIAL_NUMBER
    client.available = True
    client.camera_stream_url = None
    client.info = PrinterInfo(
        serial=SERIAL_NUMBER,
        model=PrinterModel.X1C,
        model_name="X1 Carbon",
        firmware_version="01.08.02.00",
        hardware_version="AP05",
    )
    client.features = (
        PrinterFeature.AUXILIARY_FAN
        | PrinterFeature.CHAMBER_FAN
        | PrinterFeature.CHAMBER_TEMPERATURE
        | PrinterFeature.CAMERA_STREAM
        | PrinterFeature.DOOR_SENSOR
    )
    client.state = PrinterState(
        print_state=PrintState.PRINTING,
        stage=PrintStage.PRINTING,
        job_name="Benchy",
        progress=42,
        remaining_minutes=73,
        current_layer=96,
        total_layers=240,
        extruders={
            ExtruderPosition.RIGHT: Extruder(
                position=ExtruderPosition.RIGHT,
                temperature=220,
                target_temperature=220,
                active=True,
            ),
        },
        bed_temperature=60,
        bed_target_temperature=60,
        chamber_temperature=38,
        speed_profile=SpeedProfile.STANDARD,
        chamber_light_on=True,
        wifi_signal=-58,
    )
    return client


@pytest.fixture
def mock_ams(mock_bambu_lab_client: MagicMock) -> MagicMock:
    """Return the client of a printer with an AMS 2 Pro, and an AMS HT that dries."""
    mock_bambu_lab_client.info = replace(
        mock_bambu_lab_client.info,
        ams={
            0: AmsInfo(
                id=0,
                model=AmsModel.AMS_2_PRO,
                serial=AMS_SERIAL,
                firmware_version="04.00.22.04",
                hardware_version="N3F05",
            ),
            128: AmsInfo(
                id=128,
                model=AmsModel.AMS_HT,
                serial=AMS_HT_SERIAL,
                firmware_version="04.00.21.94",
                hardware_version="N3S05",
            ),
        },
    )
    mock_bambu_lab_client.ams_features.return_value = (
        AmsFeature.HUMIDITY | AmsFeature.TEMPERATURE | AmsFeature.DRYING
    )
    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state,
        ams={
            0: Ams(
                id=0,
                model=AmsModel.AMS_2_PRO,
                humidity=17,
                temperature=20.6,
                drying_remaining_minutes=0,
                trays={
                    0: AmsTray(
                        id=0,
                        filament=Filament(
                            type="PLA",
                            name="PLA Basic",
                            color="00AE42FF",
                            remaining=80,
                        ),
                        state=TrayState.LOADED,
                    ),
                    1: AmsTray(
                        id=1,
                        filament=Filament(type="PETG", color="FFFFFFFF"),
                        state=TrayState.READY,
                    ),
                    2: AmsTray(id=2, filament=Filament(), state=TrayState.READY),
                    3: AmsTray(id=3),
                },
            ),
            128: Ams(
                id=128,
                model=AmsModel.AMS_HT,
                humidity=15,
                temperature=18.5,
                drying_remaining_minutes=90,
                trays={
                    0: AmsTray(
                        id=0,
                        filament=Filament(
                            type="TPU",
                            name="TPU for AMS",
                            color="000000FF",
                            remaining=45,
                        ),
                        state=TrayState.READY,
                    ),
                },
            ),
        },
    )
    return mock_bambu_lab_client


@pytest.fixture
def mock_external_spool(mock_bambu_lab_client: MagicMock) -> MagicMock:
    """Return the client of a printer with a tagged external spool."""
    mock_bambu_lab_client.state = replace(
        mock_bambu_lab_client.state,
        external_spools={
            ExtruderPosition.RIGHT: ExternalSpool(
                extruder=ExtruderPosition.RIGHT,
                filament=Filament(type="PETG", name="PETG HF", color="FF6A13FF"),
                state=TrayState.READY,
            )
        },
    )
    return mock_bambu_lab_client
