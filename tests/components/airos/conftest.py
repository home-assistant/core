"""Common fixtures for the Ubiquiti airOS tests."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from airos.airos6 import AirOS6Data
from airos.airos8 import AirOS8Data
from airos.data import GigaBeamData, WaveData
from airos.gigabeam import is_gigabeam
from airos.helpers import DetectDeviceData
from airos.wave import WAVE_FAMILY
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture

from homeassistant.components.airos.const import DEFAULT_USERNAME, DOMAIN
from homeassistant.components.airos.coordinator import AirOSUpdateData
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME

from . import AirOSData


@pytest.fixture
def ap_firmware_fixture(request: pytest.FixtureRequest) -> AirOSUpdateData:
    """Return fixture for AP firmware data."""
    available = getattr(request, "param", False)
    if available:
        return load_json_object_fixture("firmware_update_available.json", DOMAIN)
    return load_json_object_fixture("firmware_update_latest.json", DOMAIN)


@pytest.fixture
def ap_status_fixture(request: pytest.FixtureRequest) -> AirOSData:
    """Load fixture data for airOS device."""
    json_data = load_json_object_fixture("airos_loco5ac_ap-ptp.json", DOMAIN)
    if hasattr(request, "param"):
        json_data = load_json_object_fixture(request.param, DOMAIN)

    fwversion = json_data.get("host", {}).get("fwversion", "v0.0.0")
    try:
        fw_major = int(fwversion.lstrip("v").split(".", 1)[0])
    except (ValueError, AttributeError) as err:
        raise RuntimeError(
            f"Could not parse firmware version from '{fwversion}'"
        ) from err

    if json_data.get("host", {}).get("family") == WAVE_FAMILY:
        return WaveData.from_dict(json_data)
    if is_gigabeam(json_data.get("host", {}).get("devmodel")):
        return GigaBeamData.from_dict(json_data)
    if fw_major == 6:
        return AirOS6Data.from_dict(json_data)
    return AirOS8Data.from_dict(json_data)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.airos.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_get_device_class() -> Generator[MagicMock]:
    """Fixture to mock the selection of the client class."""
    with patch("homeassistant.components.airos.get_device_class") as mock_method:
        yield mock_method


@pytest.fixture
def mock_airos_class(mock_get_device_class: MagicMock) -> Generator[MagicMock]:
    """Fixture to mock the AirOS class itself."""
    with (
        patch(
            "homeassistant.components.airos.config_flow.AirOS8", autospec=True
        ) as mock_class,
        patch("homeassistant.components.airos.config_flow.AirOS6", new=mock_class),
        patch("homeassistant.components.airos.coordinator.AirOS8", new=mock_class),
        patch("homeassistant.components.airos.coordinator.AirOS6", new=mock_class),
    ):
        mock_get_device_class.return_value = mock_class
        yield mock_class


@pytest.fixture
def mock_airos_client(
    mock_airos_class: MagicMock,
    ap_status_fixture: AirOSData,
    ap_firmware_fixture: dict[str, Any],
) -> Generator[AsyncMock]:
    """Fixture to mock the AirOS API client."""
    client = mock_airos_class.return_value
    client.status.return_value = ap_status_fixture
    client.update_check.return_value = ap_firmware_fixture
    client.login.return_value = True
    client.reboot.return_value = True
    return client


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the AirOS mocked config entry."""
    return MockConfigEntry(
        title="NanoStation",
        domain=DOMAIN,
        data={
            CONF_HOST: "1.1.1.1",
            CONF_PASSWORD: "test-password",
            CONF_USERNAME: DEFAULT_USERNAME,
        },
        unique_id="01:23:45:67:89:AB",
    )


@pytest.fixture
def mock_discovery_method() -> Generator[AsyncMock]:
    """Mock the internal discovery method of the config flow."""
    with patch(
        "homeassistant.components.airos.config_flow.airos_discover_devices",
        new_callable=AsyncMock,
    ) as mock_method:
        yield mock_method


@pytest.fixture
def mock_async_get_firmware_data(ap_status_fixture: AirOSData):
    """Fixture to mock async_get_firmware_data to not do a network call."""
    fw_major = int(ap_status_fixture.host.fwversion.lstrip("v").split(".", 1)[0])
    return_value = DetectDeviceData(
        fw_major=fw_major,
        devmodel=ap_status_fixture.host.devmodel,
        mac=ap_status_fixture.derived.mac,
        hostname=ap_status_fixture.host.hostname,
        family=getattr(ap_status_fixture.host, "family", None) or "airos",
    )

    mock = AsyncMock(return_value=return_value)

    with (
        patch(
            "homeassistant.components.airos.config_flow.async_get_firmware_data",
            new=mock,
        ),
        patch(
            "homeassistant.components.airos.async_get_firmware_data",
            new=mock,
        ),
    ):
        yield mock
