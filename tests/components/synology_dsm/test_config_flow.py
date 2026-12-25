"""Tests for the Synology DSM config flow."""

from collections.abc import Generator
from contextlib import contextmanager
from ipaddress import ip_address
from operator import attrgetter
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from synology_dsm.api.file_station.models import SynoFileSharedFolder
from synology_dsm.exceptions import (
    SynologyDSMAPIErrorException,
    SynologyDSMAPIInsufficientPrivilegeException,
    SynologyDSMException,
    SynologyDSMLogin2SAFailedException,
    SynologyDSMLogin2SAForcedException,
    SynologyDSMLogin2SARequiredException,
    SynologyDSMLoginInvalidException,
    SynologyDSMRequestException,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.synology_dsm.config_flow import CONF_OTP_CODE
from homeassistant.components.synology_dsm.const import (
    CONF_BACKUP_PATH,
    CONF_BACKUP_SHARE,
    CONF_DEVICE_TOKEN,
    CONF_MONITOR_EXTERNAL_USB,
    CONF_SNAPSHOT_QUALITY,
    CONF_VOLUMES,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
)
from homeassistant.config_entries import (
    SOURCE_SSDP,
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_DISKS,
    CONF_HOST,
    CONF_MAC,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_FRIENDLY_NAME,
    ATTR_UPNP_SERIAL,
    SsdpServiceInfo,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .common import mock_dsm_hardware, mock_dsm_information
from .consts import (
    DEVICE_TOKEN,
    HOST,
    HOST_2,
    MACS,
    PASSWORD,
    PORT,
    SERIAL,
    SERIAL_2,
    USE_SSL,
    USERNAME,
    VERIFY_SSL,
)

USER_INPUT = {CONF_HOST: HOST, CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}


@contextmanager
def _patch_dsm(service: MagicMock) -> Generator[None]:
    """Patch the config flow to use a working service."""
    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service,
    ):
        yield


@pytest.fixture(name="service")
def mock_controller_service():
    """Mock a successful service."""
    with patch("homeassistant.components.synology_dsm.config_flow.SynologyDSM") as dsm:
        dsm.login = AsyncMock(return_value=True)
        dsm.update = AsyncMock(return_value=True)

        dsm.surveillance_station.update = AsyncMock(return_value=True)
        dsm.upgrade.update = AsyncMock(return_value=True)
        dsm.utilisation = Mock(cpu_user_load=1, update=AsyncMock(return_value=True))
        dsm.network = Mock(
            update=AsyncMock(return_value=True), macs=MACS, hostname=HOST
        )
        dsm.hardware = mock_dsm_hardware()
        dsm.storage = Mock(
            disks_ids=["sda", "sdb", "sdc"],
            volumes_ids=["volume_1"],
            update=AsyncMock(return_value=True),
        )
        dsm.information = mock_dsm_information()
        dsm.file = AsyncMock(get_shared_folders=AsyncMock(return_value=None))
        yield dsm


@pytest.fixture(name="service_2sa")
def mock_controller_service_2sa():
    """Mock a successful service with 2SA login."""
    with patch("homeassistant.components.synology_dsm.config_flow.SynologyDSM") as dsm:
        dsm.login = AsyncMock(
            side_effect=SynologyDSMLogin2SARequiredException(USERNAME)
        )
        dsm.update = AsyncMock(return_value=True)

        dsm.surveillance_station.update = AsyncMock(return_value=True)
        dsm.upgrade.update = AsyncMock(return_value=True)
        dsm.utilisation = Mock(cpu_user_load=1, update=AsyncMock(return_value=True))
        dsm.network = Mock(
            update=AsyncMock(return_value=True), macs=MACS, hostname=HOST
        )
        dsm.hardware = mock_dsm_hardware()
        dsm.storage = Mock(
            disks_ids=["sda", "sdb", "sdc"],
            volumes_ids=["volume_1"],
            update=AsyncMock(return_value=True),
        )
        dsm.information = mock_dsm_information()
        dsm.file = AsyncMock(get_shared_folders=AsyncMock(return_value=None))
        yield dsm


@pytest.fixture(name="service_vdsm")
def mock_controller_service_vdsm():
    """Mock a successful service."""
    with patch("homeassistant.components.synology_dsm.config_flow.SynologyDSM") as dsm:
        dsm.login = AsyncMock(return_value=True)
        dsm.update = AsyncMock(return_value=True)

        dsm.surveillance_station.update = AsyncMock(return_value=True)
        dsm.upgrade.update = AsyncMock(return_value=True)
        dsm.utilisation = Mock(cpu_user_load=1, update=AsyncMock(return_value=True))
        dsm.network = Mock(
            update=AsyncMock(return_value=True), macs=MACS, hostname=HOST
        )
        dsm.hardware = mock_dsm_hardware()
        dsm.storage = Mock(
            disks_ids=[],
            volumes_ids=["volume_1"],
            update=AsyncMock(return_value=True),
        )
        dsm.information = mock_dsm_information()
        dsm.file = AsyncMock(get_shared_folders=AsyncMock(return_value=None))
        yield dsm


@pytest.fixture(name="service_with_filestation")
def mock_controller_service_with_filestation():
    """Mock a successful service with filestation support."""
    with patch("homeassistant.components.synology_dsm.config_flow.SynologyDSM") as dsm:
        dsm.login = AsyncMock(return_value=True)
        dsm.update = AsyncMock(return_value=True)

        dsm.surveillance_station.update = AsyncMock(return_value=True)
        dsm.upgrade.update = AsyncMock(return_value=True)
        dsm.utilisation = Mock(cpu_user_load=1, update=AsyncMock(return_value=True))
        dsm.network = Mock(
            update=AsyncMock(return_value=True), macs=MACS, hostname=HOST
        )
        dsm.hardware = mock_dsm_hardware()
        dsm.storage = Mock(
            disks_ids=["sda", "sdb", "sdc"],
            volumes_ids=["volume_1"],
            update=AsyncMock(return_value=True),
        )
        dsm.information = mock_dsm_information()
        dsm.file = AsyncMock(
            get_shared_folders=AsyncMock(
                return_value=[
                    SynoFileSharedFolder(
                        additional=None,
                        is_dir=True,
                        name="HA Backup",
                        path="/ha_backup",
                    )
                ]
            )
        )

        yield dsm


@pytest.fixture(name="service_failed")
def mock_controller_service_failed():
    """Mock a failed service."""
    with patch("homeassistant.components.synology_dsm.config_flow.SynologyDSM") as dsm:
        dsm.login = AsyncMock(return_value=True)
        dsm.update = AsyncMock(return_value=True)

        dsm.surveillance_station.update = AsyncMock(return_value=True)
        dsm.upgrade.update = AsyncMock(return_value=True)
        dsm.utilisation = Mock(cpu_user_load=None, update=AsyncMock(return_value=True))
        dsm.network = Mock(update=AsyncMock(return_value=True), macs=[])
        dsm.hardware = mock_dsm_hardware()
        dsm.storage = Mock(
            disks_ids=[],
            volumes_ids=[],
            update=AsyncMock(return_value=True),
        )
        dsm.information = mock_dsm_information(serial=None)
        dsm.file = AsyncMock(get_shared_folders=AsyncMock(return_value=None))
        yield dsm


@pytest.mark.parametrize(
    "user_input",
    [
        pytest.param(
            {
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_SSL: USE_SSL,
                CONF_VERIFY_SSL: VERIFY_SSL,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
            id="all_provided",
        ),
        pytest.param(
            {
                CONF_HOST: HOST,
                CONF_SSL: False,
                CONF_VERIFY_SSL: VERIFY_SSL,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
            id="no_port_no_ssl",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user(
    hass: HomeAssistant,
    service: MagicMock,
    snapshot: SnapshotAssertion,
    user_input: dict[str, Any],
) -> None:
    """Test user config."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=user_input
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL
    assert result["title"] == HOST
    assert result["data"] == snapshot


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_2sa(
    hass: HomeAssistant, service_2sa: MagicMock, snapshot: SnapshotAssertion
) -> None:
    """Test user with 2sa authentication config."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_2sa,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "2sa"

    # Failed the first time because was too slow to enter the code
    service_2sa.login = AsyncMock(side_effect=SynologyDSMLogin2SAFailedException)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_OTP_CODE: "000000"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "2sa"
    assert result["errors"] == {CONF_OTP_CODE: "otp_failed"}

    # Successful login with 2SA code
    service_2sa.login = AsyncMock(return_value=True)
    service_2sa.device_token = DEVICE_TOKEN

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_2sa,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_OTP_CODE: "123456"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL
    assert result["title"] == HOST
    assert result["data"] == snapshot


@pytest.mark.usefixtures("mock_setup_entry")
async def test_2sa_form_reopened(hass: HomeAssistant, service_2sa: MagicMock) -> None:
    """Test the 2SA form can be shown again without losing the input."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with _patch_dsm(service_2sa):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "2sa"

        # The dialog is closed and reopened before the code is entered
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "2sa"

        service_2sa.login = AsyncMock(return_value=True)
        service_2sa.device_token = DEVICE_TOKEN
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_OTP_CODE: "123456"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL
    assert result["data"][CONF_HOST] == HOST


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_vdsm(
    hass: HomeAssistant, service_vdsm: MagicMock, snapshot: SnapshotAssertion
) -> None:
    """Test user config."""
    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_vdsm,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_vdsm,
    ):
        # test with all provided
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_SSL: USE_SSL,
                CONF_VERIFY_SSL: VERIFY_SSL,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL
    assert result["title"] == HOST
    assert result["data"] == snapshot


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_with_filestation(
    hass: HomeAssistant,
    service_with_filestation: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test user config."""
    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_with_filestation,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_with_filestation,
    ):
        # test with all provided
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_SSL: USE_SSL,
                CONF_VERIFY_SSL: VERIFY_SSL,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "backup_share"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_BACKUP_SHARE: "/ha_backup", CONF_BACKUP_PATH: "automatic_ha_backups"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL
    assert result["title"] == HOST
    assert result["data"] == snapshot


@pytest.mark.usefixtures("mock_setup_entry")
async def test_backup_share_form_reopened(
    hass: HomeAssistant,
    service_with_filestation: MagicMock,
) -> None:
    """Test the backup location form can be shown again without losing the input."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_with_filestation,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_SSL: USE_SSL,
                CONF_VERIFY_SSL: VERIFY_SSL,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "backup_share"

        # The dialog is closed and reopened before a location is picked
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "backup_share"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_BACKUP_SHARE: "/ha_backup", CONF_BACKUP_PATH: "automatic_ha_backups"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL


@pytest.mark.usefixtures("mock_setup_entry")
async def test_backup_share_requires_a_path(
    hass: HomeAssistant,
    service_with_filestation: MagicMock,
) -> None:
    """Test an empty backup path is rejected instead of looping the flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_with_filestation,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_SSL: USE_SSL,
                CONF_VERIFY_SSL: VERIFY_SSL,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "backup_share"

        with pytest.raises(InvalidData):
            await hass.config_entries.flow.async_configure(
                result["flow_id"],
                {CONF_BACKUP_SHARE: "/ha_backup", CONF_BACKUP_PATH: ""},
            )

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_BACKUP_SHARE: "/ha_backup", CONF_BACKUP_PATH: "automatic_ha_backups"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth(hass: HomeAssistant, service: MagicMock) -> None:
    """Test reauthentication."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: f"{PASSWORD}_invalid",
        },
        unique_id=SERIAL,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


@pytest.mark.parametrize(
    ("side_effect", "errors"),
    [
        pytest.param(
            SynologyDSMLoginInvalidException(USERNAME),
            {CONF_USERNAME: "invalid_auth"},
            id="invalid_auth",
        ),
        pytest.param(
            SynologyDSMRequestException(OSError("arg")),
            {CONF_HOST: "cannot_connect"},
            id="cannot_connect",
        ),
        pytest.param(
            SynologyDSMException(None, None),
            {"base": "unknown"},
            id="unknown",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_errors(
    hass: HomeAssistant,
    service: MagicMock,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test reauthentication recovers after an error."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: f"{PASSWORD}_invalid",
        },
        unique_id=SERIAL,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    service.login.side_effect = side_effect

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == errors

    service.login.side_effect = None

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == PASSWORD


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_with_filestation(
    hass: HomeAssistant, service_with_filestation: MagicMock
) -> None:
    """Test reauthentication skips the backup location and keeps the options."""
    options = {
        CONF_BACKUP_SHARE: "/ha_backup",
        CONF_BACKUP_PATH: "automatic_ha_backups",
        CONF_SNAPSHOT_QUALITY: 1,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: f"{PASSWORD}_invalid",
        },
        options=options,
        unique_id=SERIAL,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_with_filestation,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == PASSWORD
    assert entry.options == options
    service_with_filestation.file.get_shared_folders.assert_not_awaited()


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_wrong_nas(hass: HomeAssistant, service: MagicMock) -> None:
    """Test reauthentication aborts when the credentials reach a different NAS."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: f"{PASSWORD}_invalid",
        },
        unique_id=SERIAL_2,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_nas"
    assert entry.data[CONF_PASSWORD] == f"{PASSWORD}_invalid"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_without_unique_id(
    hass: HomeAssistant, service: MagicMock
) -> None:
    """Test reauthentication succeeds for an entry without a unique ID."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: f"{PASSWORD}_invalid",
        },
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == PASSWORD


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfig_user(hass: HomeAssistant, service: MagicMock) -> None:
    """Test re-configuration of already existing entry by user."""
    MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "wrong_host",
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
        },
        unique_id=SERIAL,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with (
        patch(
            "homeassistant.config_entries.ConfigEntries.async_reload",
            return_value=True,
        ),
        patch(
            "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
            return_value=service,
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"


def _reconfigure_entry() -> MockConfigEntry:
    """Return a config entry to reconfigure."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_PORT: 5001,
            CONF_SSL: True,
            CONF_VERIFY_SSL: False,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_MAC: MACS,
        },
        options={CONF_BACKUP_PATH: None, CONF_BACKUP_SHARE: None},
        unique_id=SERIAL,
    )


RECONFIGURE_INPUT = {
    CONF_HOST: HOST_2,
    CONF_PORT: PORT,
    CONF_SSL: False,
    CONF_VERIFY_SSL: True,
    CONF_USERNAME: f"{USERNAME}_2",
    CONF_PASSWORD: f"{PASSWORD}_2",
}

RECONFIGURED_DATA = {
    **RECONFIGURE_INPUT,
    CONF_MAC: MACS,
}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure(
    hass: HomeAssistant, service_with_filestation: MagicMock
) -> None:
    """Test reconfiguring the connection settings."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_PORT: 5001,
            CONF_SSL: True,
            CONF_VERIFY_SSL: False,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_MAC: MACS,
            CONF_DEVICE_TOKEN: DEVICE_TOKEN,
        },
        options={CONF_BACKUP_PATH: "ha_backup", CONF_BACKUP_SHARE: "/ha_backup"},
        unique_id=SERIAL,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {}

    with _patch_dsm(service_with_filestation):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_INPUT
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {**RECONFIGURED_DATA, CONF_DEVICE_TOKEN: DEVICE_TOKEN}
    assert entry.options == {
        CONF_BACKUP_PATH: "ha_backup",
        CONF_BACKUP_SHARE: "/ha_backup",
    }
    service_with_filestation.file.get_shared_folders.assert_not_called()


async def test_reconfigure_legacy_entry_without_verify_ssl(hass: HomeAssistant) -> None:
    """Test the form defaults verify SSL for entries that never migrated it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_PORT: 5001,
            CONF_SSL: True,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_MAC: MACS,
        },
        unique_id=SERIAL,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    descriptions = {key.schema: key.description for key in result["data_schema"].schema}
    assert descriptions[CONF_VERIFY_SSL] == {"suggested_value": DEFAULT_VERIFY_SSL}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_2sa(hass: HomeAssistant, service_2sa: MagicMock) -> None:
    """Test reconfiguring with 2SA authentication."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with _patch_dsm(service_2sa):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "2sa"

    service_2sa.login = AsyncMock(return_value=True)
    service_2sa.device_token = DEVICE_TOKEN

    with _patch_dsm(service_2sa):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_OTP_CODE: "123456"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {**RECONFIGURED_DATA, CONF_DEVICE_TOKEN: DEVICE_TOKEN}


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_keeps_disks_and_volumes(
    hass: HomeAssistant, service: MagicMock
) -> None:
    """Test reconfiguring keeps the legacy disk and volume selection."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            **_reconfigure_entry().data,
            CONF_DISKS: ["sda", "sdb"],
            CONF_VOLUMES: ["volume_1"],
        },
        unique_id=SERIAL,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_INPUT
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        **RECONFIGURED_DATA,
        CONF_DISKS: ["sda", "sdb"],
        CONF_VOLUMES: ["volume_1"],
    }


@pytest.mark.parametrize(
    ("failing_call", "side_effect", "errors"),
    [
        pytest.param(
            "login",
            SynologyDSMLoginInvalidException(USERNAME),
            {CONF_USERNAME: "invalid_auth"},
            id="invalid_auth",
        ),
        pytest.param(
            "login",
            SynologyDSMRequestException(OSError("arg")),
            {CONF_HOST: "cannot_connect"},
            id="cannot_connect",
        ),
        pytest.param(
            "login",
            SynologyDSMLogin2SAForcedException(USERNAME),
            {"base": "otp_enforced"},
            id="otp_enforced",
        ),
        pytest.param(
            "utilisation.update",
            SynologyDSMAPIInsufficientPrivilegeException(
                "SYNO.Core.System.Utilization", None
            ),
            {"base": "insufficient_privilege"},
            id="insufficient_privilege",
        ),
        pytest.param(
            "login",
            SynologyDSMException(None, None),
            {"base": "unknown"},
            id="unknown",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_errors(
    hass: HomeAssistant,
    service: MagicMock,
    failing_call: str,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test errors during reconfiguration and recovering from them."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    attrgetter(failing_call)(service).side_effect = side_effect

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == errors

    attrgetter(failing_call)(service).side_effect = None

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_INPUT
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == RECONFIGURED_DATA


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_missing_data(
    hass: HomeAssistant, service: MagicMock, service_failed: MagicMock
) -> None:
    """Test reconfiguring when the NAS returns incomplete data."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    with _patch_dsm(service_failed):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "missing_data"}

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_INPUT
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == RECONFIGURED_DATA


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_unique_id_mismatch(
    hass: HomeAssistant, service: MagicMock
) -> None:
    """Test reconfiguring to a different NAS aborts."""
    entry = _reconfigure_entry()
    entry.add_to_hass(hass)
    service.information.serial = SERIAL_2

    result = await entry.start_reconfigure_flow(hass)

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=RECONFIGURE_INPUT
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_HOST] == HOST


@pytest.mark.usefixtures("mock_setup_entry")
async def test_login_failed(hass: HomeAssistant, service: MagicMock) -> None:
    """Test when we have errors during login."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    service.return_value.login = Mock(
        side_effect=(SynologyDSMLoginInvalidException(USERNAME))
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST, CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_USERNAME: "invalid_auth"}

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_connection_failed(hass: HomeAssistant, service: MagicMock) -> None:
    """Test when we have errors during connection."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    service.return_value.login = Mock(
        side_effect=SynologyDSMRequestException(OSError("arg"))
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST, CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "cannot_connect"}

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_unknown_failed(hass: HomeAssistant, service: MagicMock) -> None:
    """Test when we have an unknown error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    service.return_value.login = Mock(side_effect=SynologyDSMException(None, None))

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_HOST: HOST, CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("failing_call", "side_effect", "errors"),
    [
        pytest.param(
            "login",
            SynologyDSMLogin2SAForcedException(USERNAME),
            {"base": "otp_enforced"},
            id="otp_enforced",
        ),
        pytest.param(
            "utilisation.update",
            SynologyDSMAPIInsufficientPrivilegeException(
                "SYNO.Core.System.Utilization", None
            ),
            {"base": "insufficient_privilege"},
            id="insufficient_privilege",
        ),
        pytest.param(
            "utilisation.update",
            SynologyDSMAPIErrorException("SYNO.Core.System.Utilization", 117, None),
            {"base": "unknown"},
            id="other_api_error",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_errors_after_connect(
    hass: HomeAssistant,
    service: MagicMock,
    failing_call: str,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test errors raised by the NAS during login and initial data fetch."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    attrgetter(failing_call)(service).side_effect = side_effect

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == errors

    attrgetter(failing_call)(service).side_effect = None

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_missing_data_after_login(
    hass: HomeAssistant, service: MagicMock, service_failed: MagicMock
) -> None:
    """Test when we have errors during connection."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service_failed,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={
                CONF_HOST: HOST,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
            },
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "missing_data"}

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_ssdp(
    hass: HomeAssistant, service: MagicMock, snapshot: SnapshotAssertion
) -> None:
    """Test we can setup from ssdp."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_SSDP},
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="mock_st",
            ssdp_location="http://192.168.1.5:5000",
            upnp={
                ATTR_UPNP_FRIENDLY_NAME: "mydsm",
                # MAC address, but SSDP does not have `-`
                ATTR_UPNP_SERIAL: "001132XXXX99",
            },
        ),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "link"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL
    assert result["title"] == "mydsm"
    assert result["data"] == snapshot


@pytest.mark.parametrize(
    ("source", "discovery_info"),
    [
        pytest.param(
            SOURCE_SSDP,
            SsdpServiceInfo(
                ssdp_usn="mock_usn",
                ssdp_st="mock_st",
                ssdp_location="http://192.168.1.5:5000",
                upnp={
                    ATTR_UPNP_FRIENDLY_NAME: "mydsm",
                    ATTR_UPNP_SERIAL: "001132XXXX99",
                },
            ),
            id="ssdp",
        ),
        pytest.param(
            SOURCE_ZEROCONF,
            ZeroconfServiceInfo(
                ip_address=ip_address("192.168.1.5"),
                ip_addresses=[ip_address("192.168.1.5")],
                port=5000,
                hostname="mydsm.local.",
                type="_http._tcp.local.",
                name="mydsm._http._tcp.local.",
                properties={"mac_address": "00:11:32:XX:XX:99"},
            ),
            id="zeroconf",
        ),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_discovery_link_errors(
    hass: HomeAssistant,
    service: MagicMock,
    source: str,
    discovery_info: SsdpServiceInfo | ZeroconfServiceInfo,
) -> None:
    """Test the discovery link step recovers after an error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery_info
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "link"

    service.login.side_effect = SynologyDSMLoginInvalidException(USERNAME)

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "link"
    assert result["errors"] == {CONF_USERNAME: "invalid_auth"}

    service.login.side_effect = None

    with _patch_dsm(service):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL
    assert result["title"] == "mydsm"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfig_ssdp(hass: HomeAssistant, service: MagicMock) -> None:
    """Test re-configuration of already existing entry by ssdp."""

    MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.3",
            CONF_VERIFY_SSL: VERIFY_SSL,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_MAC: MACS,
        },
        unique_id=SERIAL,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_SSDP},
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="mock_st",
            ssdp_location="http://192.168.1.5:5000",
            upnp={
                ATTR_UPNP_FRIENDLY_NAME: "mydsm",
                # Existing in MACS[0], but SSDP does not have `-`
                ATTR_UPNP_SERIAL: "001132XXXX59",
            },
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize(
    ("current_host", "new_host"),
    [
        ("some.fqdn", "192.168.1.5"),
        ("192.168.1.5", "abcd:1234::"),
        ("abcd:1234::", "192.168.1.5"),
    ],
)
async def test_skip_reconfig_ssdp(
    hass: HomeAssistant, current_host: str, new_host: str, service: MagicMock
) -> None:
    """Test re-configuration of already existing entry by ssdp."""

    MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: current_host,
            CONF_VERIFY_SSL: VERIFY_SSL,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_MAC: MACS,
        },
        unique_id=SERIAL,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_SSDP},
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="mock_st",
            ssdp_location=f"http://{new_host}:5000",
            upnp={
                ATTR_UPNP_FRIENDLY_NAME: "mydsm",
                # Existing in MACS[0], but SSDP does not have `-`
                ATTR_UPNP_SERIAL: "001132XXXX59",
            },
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_existing_ssdp(hass: HomeAssistant, service: MagicMock) -> None:
    """Test abort of already existing entry by ssdp."""

    MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.1.5",
            CONF_VERIFY_SSL: VERIFY_SSL,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_MAC: MACS,
        },
        unique_id=SERIAL,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_SSDP},
        data=SsdpServiceInfo(
            ssdp_usn="mock_usn",
            ssdp_st="mock_st",
            ssdp_location="http://192.168.1.5:5000",
            upnp={
                ATTR_UPNP_FRIENDLY_NAME: "mydsm",
                # Existing in MACS[0], but SSDP does not have `-`
                ATTR_UPNP_SERIAL: "001132XXXX59",
            },
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_flow(
    hass: HomeAssistant, service_with_filestation: MagicMock
) -> None:
    """Test config flow options."""
    with (
        patch(
            "homeassistant.components.synology_dsm.common.SynologyDSM",
            return_value=service_with_filestation,
        ),
        patch("homeassistant.components.synology_dsm.PLATFORMS", return_value=[]),
    ):
        config_entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_HOST: HOST,
                CONF_PORT: PORT,
                CONF_SSL: USE_SSL,
                CONF_USERNAME: USERNAME,
                CONF_PASSWORD: PASSWORD,
                CONF_MAC: MACS[0],
            },
            unique_id=SERIAL,
        )
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.options == {CONF_BACKUP_SHARE: None, CONF_BACKUP_PATH: None}

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={
                CONF_SNAPSHOT_QUALITY: 3,
                CONF_BACKUP_PATH: "my_nackup_path",
                CONF_BACKUP_SHARE: "/ha_backup",
            },
        )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_SNAPSHOT_QUALITY: 0,
            CONF_MONITOR_EXTERNAL_USB: False,
            CONF_BACKUP_PATH: "my_nackup_path",
            CONF_BACKUP_SHARE: "/ha_backup",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options[CONF_SNAPSHOT_QUALITY] == 0
    assert config_entry.options[CONF_MONITOR_EXTERNAL_USB] is False
    assert config_entry.options[CONF_BACKUP_PATH] == "my_nackup_path"
    assert config_entry.options[CONF_BACKUP_SHARE] == "/ha_backup"


async def test_options_flow_entry_not_loaded(
    hass: HomeAssistant, service_with_filestation: MagicMock
) -> None:
    """Test the options flow aborts when the integration is not loaded."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_SSL: USE_SSL,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_MAC: MACS[0],
        },
        unique_id=SERIAL,
    )
    config_entry.add_to_hass(hass)

    assert config_entry.state is ConfigEntryState.NOT_LOADED

    result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_not_loaded"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_discovered_via_zeroconf(
    hass: HomeAssistant, service: MagicMock, snapshot: SnapshotAssertion
) -> None:
    """Test we can setup from zeroconf."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("192.168.1.5"),
            ip_addresses=[ip_address("192.168.1.5")],
            port=5000,
            hostname="mydsm.local.",
            type="_http._tcp.local.",
            name="mydsm._http._tcp.local.",
            properties={
                # MAC address, but SSDP does not have `-`
                "mac_address": "00:11:32:XX:XX:99|00:11:22:33:44:55",
            },
        ),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "link"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.synology_dsm.config_flow.SynologyDSM",
        return_value=service,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == SERIAL
    assert result["title"] == "mydsm"
    assert result["data"] == snapshot


@pytest.mark.usefixtures("mock_setup_entry")
async def test_discovered_via_zeroconf_missing_mac(
    hass: HomeAssistant, service: MagicMock
) -> None:
    """Test we abort if the mac address is missing."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=ZeroconfServiceInfo(
            ip_address=ip_address("192.168.1.5"),
            ip_addresses=[ip_address("192.168.1.5")],
            port=5000,
            hostname="mydsm.local.",
            type="_http._tcp.local.",
            name="mydsm._http._tcp.local.",
            properties={},
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_mac_address"
