"""Test ZHA repairs."""

from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any
from unittest.mock import Mock, call, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator
from zigpy.application import ControllerApplication
import zigpy.backups
from zigpy.config import CONF_DEVICE_PATH
from zigpy.exceptions import NetworkSettingsInconsistent

from homeassistant.components.homeassistant_connect_zbt2.const import (  # pylint: disable=home-assistant-component-root-import
    DOMAIN as CONNECT_ZBT2_DOMAIN,
)
from homeassistant.components.homeassistant_hardware.util import ApplicationType
from homeassistant.components.homeassistant_sky_connect.const import (  # pylint: disable=home-assistant-component-root-import
    DOMAIN as SKYCONNECT_DOMAIN,
)
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN
from homeassistant.components.zha.const import DOMAIN
from homeassistant.components.zha.radio_manager import ProbeResult, ZhaRadioManager
from homeassistant.components.zha.repairs.network_settings_inconsistent import (
    ISSUE_INCONSISTENT_NETWORK_SETTINGS,
)
from homeassistant.components.zha.repairs.wrong_silabs_firmware import (
    ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
    HardwareType,
    _detect_radio_hardware,
    warn_on_wrong_silabs_firmware,
)
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

SKYCONNECT_DEVICE = (
    "/dev/serial/by-id/usb-Nabu_Casa_SkyConnect_v1.0"
    "_9e2adbd75b8beb119fe564a0f320645d-if00-port0"
)
CONNECT_ZBT1_DEVICE = (
    "/dev/serial/by-id/usb-Nabu_Casa_Home_Assistant_Connect_ZBT-1"
    "_3c0ed67c628beb11b1cd64a0f320645d-if00-port0"
)
CONNECT_ZBT2_DEVICE = "/dev/serial/by-id/usb-Nabu_Casa_ZBT-2_80B54EEFAE18-if01-port0"


async def test_detect_radio_hardware(hass: HomeAssistant) -> None:
    """Test logic to detect radio hardware."""
    skyconnect_config_entry = MockConfigEntry(
        data={
            "device": SKYCONNECT_DEVICE,
            "vid": "10C4",
            "pid": "EA60",
            "serial_number": "9e2adbd75b8beb119fe564a0f320645d",
            "manufacturer": "Nabu Casa",
            "product": "SkyConnect v1.0",
            "firmware": "ezsp",
        },
        version=1,
        minor_version=4,
        domain=SKYCONNECT_DOMAIN,
        options={},
        title="Home Assistant SkyConnect",
    )
    skyconnect_config_entry.add_to_hass(hass)

    connect_zbt1_config_entry = MockConfigEntry(
        data={
            "device": CONNECT_ZBT1_DEVICE,
            "vid": "10C4",
            "pid": "EA60",
            "serial_number": "3c0ed67c628beb11b1cd64a0f320645d",
            "manufacturer": "Nabu Casa",
            "product": "Home Assistant Connect ZBT-1",
            "firmware": "ezsp",
        },
        version=1,
        minor_version=4,
        domain=SKYCONNECT_DOMAIN,
        options={},
        title="Home Assistant Connect ZBT-1",
    )
    connect_zbt1_config_entry.add_to_hass(hass)

    connect_zbt2_config_entry = MockConfigEntry(
        data={
            "device": CONNECT_ZBT2_DEVICE,
            "vid": "303A",
            "pid": "4001",
            "serial_number": "80B54EEFAE18",
            "manufacturer": "Nabu Casa",
            "product": "ZBT-2",
            "firmware": "ezsp",
        },
        version=1,
        minor_version=2,
        domain=CONNECT_ZBT2_DOMAIN,
        options={},
        title="Home Assistant Connect ZBT-2",
    )
    connect_zbt2_config_entry.add_to_hass(hass)

    await async_setup_component(hass, SKYCONNECT_DOMAIN, {})
    await hass.async_block_till_done()

    assert _detect_radio_hardware(hass, CONNECT_ZBT1_DEVICE) == HardwareType.SKYCONNECT
    assert _detect_radio_hardware(hass, SKYCONNECT_DEVICE) == HardwareType.SKYCONNECT
    assert (
        _detect_radio_hardware(hass, CONNECT_ZBT2_DEVICE) == HardwareType.CONNECT_ZBT2
    )
    assert (
        _detect_radio_hardware(hass, SKYCONNECT_DEVICE + "_foo") == HardwareType.OTHER
    )
    assert (
        _detect_radio_hardware(hass, CONNECT_ZBT2_DEVICE + "_foo") == HardwareType.OTHER
    )
    assert _detect_radio_hardware(hass, "/dev/ttyAMA1") == HardwareType.OTHER

    with patch(
        "homeassistant.components.homeassistant_yellow.hardware.get_os_info",
        return_value={"board": "yellow"},
    ):
        assert _detect_radio_hardware(hass, "/dev/ttyAMA1") == HardwareType.YELLOW
        assert _detect_radio_hardware(hass, "/dev/ttyAMA2") == HardwareType.OTHER
        assert (
            _detect_radio_hardware(hass, SKYCONNECT_DEVICE) == HardwareType.SKYCONNECT
        )


def test_detect_radio_hardware_failure(hass: HomeAssistant) -> None:
    """Test radio hardware detection failure."""

    with (
        patch(
            "homeassistant.components.homeassistant_yellow.hardware.async_info",
            side_effect=HomeAssistantError(),
        ),
        patch(
            "homeassistant.components.homeassistant_sky_connect.hardware.async_info",
            side_effect=HomeAssistantError(),
        ),
        patch(
            "homeassistant.components.homeassistant_connect_zbt2.hardware.async_info",
            side_effect=HomeAssistantError(),
        ),
    ):
        assert _detect_radio_hardware(hass, SKYCONNECT_DEVICE) == HardwareType.OTHER
        assert _detect_radio_hardware(hass, CONNECT_ZBT2_DEVICE) == HardwareType.OTHER


@pytest.mark.parametrize(
    ("detected_hardware", "expected_translation_key"),
    [
        (HardwareType.SKYCONNECT, "wrong_silabs_firmware_installed_nabucasa"),
        (HardwareType.CONNECT_ZBT2, "wrong_silabs_firmware_installed_nabucasa"),
        (HardwareType.YELLOW, "wrong_silabs_firmware_installed_nabucasa"),
        (HardwareType.OTHER, "wrong_silabs_firmware_installed_other"),
    ],
)
@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_multipan_firmware_repair(
    hass: HomeAssistant,
    detected_hardware: HardwareType,
    expected_translation_key: str,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test creating a repair when multi-PAN firmware is installed and probed."""

    config_entry.add_to_hass(hass)

    # ZHA fails to set up
    with (
        patch(
            "homeassistant.components.zha.repairs.wrong_silabs_firmware.probe_silabs_firmware_type",
            return_value=ApplicationType.CPC,
        ),
        patch(
            "homeassistant.components.zha.Gateway.async_initialize",
            side_effect=RuntimeError(),
        ),
        patch(
            "homeassistant.components.zha.repairs.wrong_silabs_firmware._detect_radio_hardware",
            return_value=detected_hardware,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.SETUP_ERROR

    await hass.config_entries.async_unload(config_entry.entry_id)

    issue = issue_registry.async_get_issue(
        domain=DOMAIN,
        issue_id=ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
    )

    # The issue is created when we fail to probe
    assert issue is not None
    assert issue.translation_key == expected_translation_key
    assert issue.translation_placeholders["firmware_type"] == "CPC"
    assert issue.config_entry_id == config_entry.entry_id

    # If ZHA manages to start up normally after this, the issue will be deleted
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        domain=DOMAIN,
        issue_id=ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
    )
    assert issue is None


async def test_multipan_firmware_no_repair_on_probe_failure(
    hass: HomeAssistant, config_entry: MockConfigEntry, issue_registry: ir.IssueRegistry
) -> None:
    """Test that a repair is not created when multi-PAN firmware cannot be probed."""

    config_entry.add_to_hass(hass)

    # ZHA fails to set up
    with (
        patch(
            "homeassistant.components.zha.repairs.wrong_silabs_firmware.probe_silabs_firmware_type",
            return_value=None,
        ),
        patch(
            "homeassistant.components.zha.Gateway.async_initialize",
            side_effect=RuntimeError(),
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.SETUP_RETRY

    await hass.config_entries.async_unload(config_entry.entry_id)

    # No repair is created
    issue = issue_registry.async_get_issue(
        domain=DOMAIN,
        issue_id=ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
    )
    assert issue is None


@pytest.mark.usefixtures("mock_zigpy_connect")
async def test_multipan_firmware_retry_on_probe_ezsp(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that ZHA is reloaded when EZSP firmware is probed."""

    config_entry.add_to_hass(hass)

    # ZHA fails to set up
    with (
        patch(
            "homeassistant.components.zha.repairs.wrong_silabs_firmware.probe_silabs_firmware_type",
            return_value=ApplicationType.EZSP,
        ),
        patch(
            "homeassistant.components.zha.Gateway.async_initialize",
            side_effect=RuntimeError(),
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        # The config entry state is `SETUP_RETRY`, not `SETUP_ERROR`!
        assert config_entry.state is ConfigEntryState.SETUP_RETRY

    await hass.config_entries.async_unload(config_entry.entry_id)

    # No repair is created
    issue = issue_registry.async_get_issue(
        domain=DOMAIN,
        issue_id=ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
    )
    assert issue is None


async def _detect_wrong_firmware(
    hass: HomeAssistant,
    probe_side_effect: Callable[..., Awaitable[ApplicationType]] | None = None,
) -> None:
    """Run radio type detection as a flow would, probing multi-PAN firmware."""
    radio_manager = ZhaRadioManager()
    radio_manager.hass = hass
    radio_manager.device_path = SKYCONNECT_DEVICE

    with (
        patch("homeassistant.components.zha.radio_manager.AUTOPROBE_RADIOS", ()),
        patch(
            "homeassistant.components.zha.repairs.wrong_silabs_firmware.probe_silabs_firmware_type",
            return_value=ApplicationType.CPC,
            side_effect=probe_side_effect,
        ),
        patch(
            "homeassistant.components.zha.repairs.wrong_silabs_firmware._detect_radio_hardware",
            return_value=HardwareType.SKYCONNECT,
        ),
    ):
        assert (
            await radio_manager.detect_radio_type()
            == ProbeResult.WRONG_FIRMWARE_INSTALLED
        )


async def test_wrong_firmware_flow_issue_linked_to_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, issue_registry: ir.IssueRegistry
) -> None:
    """Test the flow's wrong firmware issue is linked to and removed with the entry."""
    config_entry.add_to_hass(hass)

    await _detect_wrong_firmware(hass)

    issue = issue_registry.async_get_issue(
        DOMAIN, ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED
    )
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id

    await hass.config_entries.async_remove(config_entry.entry_id)

    assert (
        issue_registry.async_get_issue(DOMAIN, ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED)
        is None
    )


@pytest.mark.parametrize(
    "change_entry",
    [
        pytest.param(
            lambda hass, entry: hass.config_entries.async_remove(entry.entry_id),
            id="removed",
        ),
        pytest.param(
            lambda hass, entry: hass.config_entries.async_set_disabled_by(
                entry.entry_id, ConfigEntryDisabler.USER
            ),
            id="disabled",
        ),
    ],
)
async def test_wrong_firmware_flow_entry_changed_while_probing(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    change_entry: Callable[[HomeAssistant, MockConfigEntry], Awaitable[Any]],
) -> None:
    """Test the flow's issue is unlinked if the entry is removed or disabled."""
    config_entry.add_to_hass(hass)

    async def change_entry_and_probe(*args: Any, **kwargs: Any) -> ApplicationType:
        await change_entry(hass, config_entry)
        return ApplicationType.CPC

    await _detect_wrong_firmware(hass, change_entry_and_probe)

    issue = issue_registry.async_get_issue(
        DOMAIN, ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED
    )
    assert issue is not None
    assert issue.config_entry_id is None
    assert not issue_registry.async_is_hidden(issue)


@pytest.mark.parametrize(
    "disabled_by",
    [
        pytest.param([], id="no_entry"),
        pytest.param([ConfigEntryDisabler.USER], id="disabled_entry"),
    ],
)
async def test_wrong_firmware_flow_issue_unlinked(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    disabled_by: list[ConfigEntryDisabler],
) -> None:
    """Test the flow's wrong firmware issue is unlinked without an enabled entry."""
    for disabler in disabled_by:
        MockConfigEntry(domain=DOMAIN, disabled_by=disabler).add_to_hass(hass)

    await _detect_wrong_firmware(hass)

    issue = issue_registry.async_get_issue(
        DOMAIN, ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED
    )
    assert issue is not None
    assert issue.config_entry_id is None


async def test_no_warn_on_ziggurat_firmware(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test that OpenThread RCP firmware with Ziggurat is not reported as wrong."""
    with patch(
        "homeassistant.components.zha.repairs.wrong_silabs_firmware.probe_silabs_firmware_type",
        return_value=ApplicationType.SPINEL_ZIGGURAT,
    ):
        assert not await warn_on_wrong_silabs_firmware(hass, device=SKYCONNECT_DEVICE)

    issue = issue_registry.async_get_issue(
        domain=DOMAIN,
        issue_id=ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
    )
    assert issue is None


async def test_no_warn_on_socket(hass: HomeAssistant) -> None:
    """Test that no warning is issued when the device is a socket."""
    with patch(
        "homeassistant.components.zha.repairs.wrong_silabs_firmware.probe_silabs_firmware_type",
    ) as mock_probe:
        await warn_on_wrong_silabs_firmware(hass, device="socket://1.2.3.4:5678")

    mock_probe.assert_not_called()


async def test_inconsistent_settings_keep_new(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_zigpy_connect: ControllerApplication,
    network_backup: zigpy.backups.NetworkBackup,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test inconsistent ZHA network settings: keep new settings."""

    assert await async_setup_component(hass, REPAIRS_DOMAIN, {REPAIRS_DOMAIN: {}})

    config_entry.add_to_hass(hass)

    new_state = network_backup.replace(
        network_info=network_backup.network_info.replace(pan_id=0xBBBB)
    )
    old_state = network_backup

    with patch(
        "homeassistant.components.zha.Gateway.async_initialize",
        side_effect=NetworkSettingsInconsistent(
            message="Network settings are inconsistent",
            new_state=new_state,
            old_state=old_state,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.SETUP_ERROR

    await hass.config_entries.async_unload(config_entry.entry_id)

    issue = issue_registry.async_get_issue(
        domain=DOMAIN,
        issue_id=ISSUE_INCONSISTENT_NETWORK_SETTINGS,
    )

    # The issue is created
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id

    client = await hass_client()
    resp = await client.post(
        "/api/repairs/issues/fix",
        json={"handler": DOMAIN, "issue_id": issue.issue_id},
    )

    assert resp.status == HTTPStatus.OK
    data = await resp.json()

    flow_id = data["flow_id"]
    assert data["description_placeholders"]["diff"] == "- PAN ID: `0x2DB4` → `0xBBBB`"

    mock_zigpy_connect.backups.add_backup = Mock()

    resp = await client.post(
        f"/api/repairs/issues/fix/{flow_id}",
        json={"next_step_id": "use_new_settings"},
    )
    await hass.async_block_till_done()

    assert resp.status == HTTPStatus.OK
    data = await resp.json()
    assert data["type"] == "create_entry"

    await hass.config_entries.async_unload(config_entry.entry_id)

    assert (
        issue_registry.async_get_issue(
            domain=DOMAIN,
            issue_id=ISSUE_INCONSISTENT_NETWORK_SETTINGS,
        )
        is None
    )

    assert mock_zigpy_connect.backups.add_backup.mock_calls == [call(new_state)]


async def test_inconsistent_settings_restore_old(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_zigpy_connect: ControllerApplication,
    network_backup: zigpy.backups.NetworkBackup,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test inconsistent ZHA network settings: restore last backup."""

    assert await async_setup_component(hass, REPAIRS_DOMAIN, {REPAIRS_DOMAIN: {}})

    config_entry.add_to_hass(hass)

    new_state = network_backup.replace(
        network_info=network_backup.network_info.replace(pan_id=0xBBBB)
    )
    old_state = network_backup

    with patch(
        "homeassistant.components.zha.Gateway.async_initialize",
        side_effect=NetworkSettingsInconsistent(
            message="Network settings are inconsistent",
            new_state=new_state,
            old_state=old_state,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert config_entry.state is ConfigEntryState.SETUP_ERROR

    await hass.config_entries.async_unload(config_entry.entry_id)

    issue = issue_registry.async_get_issue(
        domain=DOMAIN,
        issue_id=ISSUE_INCONSISTENT_NETWORK_SETTINGS,
    )

    # The issue is created
    assert issue is not None

    client = await hass_client()
    resp = await client.post(
        "/api/repairs/issues/fix",
        json={"handler": DOMAIN, "issue_id": issue.issue_id},
    )

    assert resp.status == HTTPStatus.OK
    data = await resp.json()

    flow_id = data["flow_id"]
    assert data["description_placeholders"]["diff"] == "- PAN ID: `0x2DB4` → `0xBBBB`"

    resp = await client.post(
        f"/api/repairs/issues/fix/{flow_id}",
        json={"next_step_id": "restore_old_settings"},
    )
    await hass.async_block_till_done()

    assert resp.status == HTTPStatus.OK
    data = await resp.json()
    assert data["type"] == "create_entry"

    await hass.config_entries.async_unload(config_entry.entry_id)

    assert (
        issue_registry.async_get_issue(
            domain=DOMAIN,
            issue_id=ISSUE_INCONSISTENT_NETWORK_SETTINGS,
        )
        is None
    )

    assert mock_zigpy_connect.backups.restore_backup.mock_calls == [call(old_state)]


async def test_inconsistent_settings_issue_kept_after_radio_probe(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    network_backup: zigpy.backups.NetworkBackup,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test that probing the radio in a config flow keeps the settings repair."""

    config_entry.add_to_hass(hass)

    new_state = network_backup.replace(
        network_info=network_backup.network_info.replace(pan_id=0xBBBB)
    )

    with patch(
        "homeassistant.components.zha.Gateway.async_initialize",
        side_effect=NetworkSettingsInconsistent(
            message="Network settings are inconsistent",
            new_state=new_state,
            old_state=network_backup,
        ),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(
        domain=DOMAIN, issue_id=ISSUE_INCONSISTENT_NETWORK_SETTINGS
    )

    # Left over from an earlier wrong firmware detection
    ir.async_create_issue(
        hass,
        domain=DOMAIN,
        issue_id=ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=f"{ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED}_other",
        translation_placeholders={"firmware_type": "CPC"},
    )

    # The user starts adding ZHA again, picks the adapter and then cancels the flow
    with patch(
        "bellows.zigbee.application.ControllerApplication.probe", return_value=True
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert result["step_id"] == "choose_serial_port"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_DEVICE_PATH: "/dev/ttyUSB0"},
        )

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "choose_migration_strategy"
    hass.config_entries.flow.async_abort(result["flow_id"])

    assert not issue_registry.async_get_issue(
        domain=DOMAIN, issue_id=ISSUE_WRONG_SILABS_FIRMWARE_INSTALLED
    )

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue_registry.async_get_issue(
        domain=DOMAIN, issue_id=ISSUE_INCONSISTENT_NETWORK_SETTINGS
    )
