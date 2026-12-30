"""Test the Home Assistant Hardware silabs multiprotocol addon manager."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from aiohasupervisor import SupervisorError
from aiohttp import ClientError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockPlatform,
    flush_store,
    mock_component,
    mock_config_flow,
    mock_platform,
)

from homeassistant.components.hassio import AddonError, AddonInfo, AddonState
from homeassistant.components.homeassistant_hardware import silabs_multiprotocol_addon
from homeassistant.components.homeassistant_hardware.util import FlasherType
from homeassistant.components.zha import DOMAIN as ZHA_DOMAIN
from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry, ConfigFlow
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult, FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import ATTR_COMPONENT

TEST_DOMAIN = "test"


@pytest.fixture(autouse=True)
def mock_supervisor_client(supervisor_client: AsyncMock) -> None:
    """Mock supervisor client."""


class FakeConfigFlow(ConfigFlow):
    """Handle a config flow for the silabs multiprotocol add-on."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> FakeOptionsFlow:
        """Return the options flow."""
        return FakeOptionsFlow(config_entry)

    async def async_step_system(self, data: dict[str, Any] | None = None) -> FlowResult:
        """Handle the initial step."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        return self.async_create_entry(title="Test HW", data={})


class FakeOptionsFlow(silabs_multiprotocol_addon.OptionsFlowHandler):
    """Handle an option flow for the silabs multiprotocol add-on."""

    async def _async_serial_port_settings(
        self,
    ) -> silabs_multiprotocol_addon.SerialPortSettings:
        """Return the radio serial port settings."""
        return silabs_multiprotocol_addon.SerialPortSettings(
            device="/dev/ttyTEST123",
            baudrate="115200",
            flow_control=True,
        )

    def _zha_name(self) -> str:
        """Return the ZHA name."""
        return "Test Multiprotocol"

    def _hardware_name(self) -> str:
        """Return the name of the hardware."""
        return "Test"

    def _firmware_update_url(self) -> str:
        """Return the firmware update manifest URL."""
        return "https://example.com/firmware"

    def _zigbee_firmware_type(self) -> str:
        """Return the zigbee firmware type identifier."""
        return "test_zigbee_ncp"

    @property
    def _flasher_type(self) -> FlasherType:
        """Return the hardware-specific flasher type."""
        return FlasherType.ZBT1


@pytest.fixture(autouse=True)
def config_flow_handler(
    hass: HomeAssistant, current_request_with_host: None
) -> Generator[None]:
    """Fixture for a test config flow."""
    mock_platform(hass, f"{TEST_DOMAIN}.config_flow")
    with mock_config_flow(TEST_DOMAIN, FakeConfigFlow):
        yield


@pytest.fixture
def options_flow_poll_addon_state() -> Generator[None]:
    """Fixture for patching options flow addon state polling."""
    with patch(
        "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.WaitingAddonManager.async_wait_until_addon_state"
    ):
        yield


@pytest.fixture
def mock_firmware_client() -> Generator[tuple[AsyncMock, AsyncMock]]:
    """Fixture to mock FirmwareUpdateClient and async_flash_silabs_firmware."""
    mock_fw_manifest = Mock()
    mock_fw_manifest.filename = "test_zigbee_ncp_7.4.4.0.gbl"
    mock_fw_client = AsyncMock()
    mock_fw_client.async_update_data.return_value = Mock(firmwares=[mock_fw_manifest])
    mock_fw_client.async_fetch_firmware.return_value = b"fake_firmware"

    with (
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.FirmwareUpdateClient",
            return_value=mock_fw_client,
        ),
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.async_firmware_flashing_context"
        ),
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.async_flash_silabs_firmware",
            new_callable=AsyncMock,
        ) as mock_flash,
    ):
        yield mock_fw_client, mock_flash


@pytest.fixture(autouse=True)
def hassio_integration(hass: HomeAssistant) -> Generator[None]:
    """Fixture to mock the `hassio` integration."""
    mock_component(hass, "hassio")


class MockMultiprotocolPlatform(MockPlatform):
    """A mock multiprotocol platform."""

    channel = 15
    using_multipan = True

    async def async_get_channel(self, hass: HomeAssistant) -> int | None:
        """Return the channel."""
        return self.channel

    async def async_using_multipan(self, hass: HomeAssistant) -> bool:
        """Return if the multiprotocol device is used."""
        return self.using_multipan


@pytest.fixture
def mock_multiprotocol_platform(
    hass: HomeAssistant,
) -> Generator[FakeConfigFlow]:
    """Fixture for a test silabs multiprotocol platform."""
    hass.config.components.add(TEST_DOMAIN)
    platform = MockMultiprotocolPlatform()
    mock_platform(hass, f"{TEST_DOMAIN}.silabs_multiprotocol", platform)
    return platform


@patch(
    "homeassistant.components.homeassistant_hardware.util.ADDON_STATE_POLL_INTERVAL",
    0,
)
@pytest.mark.usefixtures(
    "addon_store_info", "addon_info", "install_addon", "uninstall_addon"
)
async def test_uninstall_addon_waiting(hass: HomeAssistant) -> None:
    """Test the synchronous addon uninstall helper."""

    multipan_manager = await silabs_multiprotocol_addon.get_multiprotocol_addon_manager(
        hass
    )
    multipan_manager.async_get_addon_info = AsyncMock()
    multipan_manager.async_uninstall_addon = AsyncMock(
        wraps=multipan_manager.async_uninstall_addon
    )

    # First try uninstalling the addon when it is already uninstalled
    multipan_manager.async_get_addon_info.side_effect = [
        Mock(state=AddonState.NOT_INSTALLED)
    ]
    await multipan_manager.async_uninstall_addon_waiting()
    multipan_manager.async_uninstall_addon.assert_not_called()

    # Next, try uninstalling the addon but in a complex case where the API fails first
    multipan_manager.async_get_addon_info.side_effect = [
        # First the API fails
        AddonError(),
        AddonError(),
        # Then the addon is still running
        Mock(state=AddonState.RUNNING),
        # And finally it is uninstalled
        Mock(state=AddonState.NOT_INSTALLED),
    ]
    await multipan_manager.async_uninstall_addon_waiting()
    multipan_manager.async_uninstall_addon.assert_called_once()


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
async def test_option_flow_non_hassio(
    hass: HomeAssistant,
) -> None:
    """Test installing the multi pan addon on a Core installation, without hassio."""
    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.is_hassio",
        return_value=False,
    ):
        result = await hass.config_entries.options.async_init(config_entry.entry_id)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_hassio"


async def test_option_flow_addon_installed_other_device(
    hass: HomeAssistant,
    addon_store_info,
    addon_installed,
) -> None:
    """Test installing the multi pan addon."""

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "addon_installed_other_device"

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_option_flow_addon_installed_same_device_uninstall(
    hass: HomeAssistant,
    addon_info,
    addon_store_info,
    addon_installed,
    stop_addon,
    uninstall_addon,
    options_flow_poll_addon_state,
    mock_firmware_client: tuple[AsyncMock, AsyncMock],
) -> None:
    """Test uninstalling the multi pan addon."""

    addon_info.return_value.options["device"] = "/dev/ttyTEST123"

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    zha_config_entry = MockConfigEntry(
        data={
            "device": {"path": "socket://core-silabs-multiprotocol:9999"},
            "radio_type": "ezsp",
        },
        domain=ZHA_DOMAIN,
        options={},
        title="Test Multiprotocol",
    )
    zha_config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "uninstall_addon"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {silabs_multiprotocol_addon.CONF_DISABLE_MULTI_PAN: True}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "uninstall_multiprotocol_addon"
    assert result["progress_action"] == "uninstall_multiprotocol_addon"

    await hass.async_block_till_done()
    uninstall_addon.assert_called_once_with("core_silabs_multiprotocol")

    result = await hass.config_entries.options.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "install_zigbee_firmware"
    assert result["progress_action"] == "install_zigbee_firmware"

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY

    # Check the ZHA config entry data is updated
    assert zha_config_entry.data == {
        "device": {
            "path": "/dev/ttyTEST123",
            "baudrate": 115200,
            "flow_control": "hardware",
        },
        "radio_type": "ezsp",
    }
    assert zha_config_entry.title == "Test"


async def test_option_flow_addon_installed_same_device_do_not_uninstall_multi_pan(
    hass: HomeAssistant,
    addon_info,
    addon_store_info,
    addon_installed,
) -> None:
    """Test uninstalling the multi pan addon."""

    addon_info.return_value.options["device"] = "/dev/ttyTEST123"

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "uninstall_addon"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {silabs_multiprotocol_addon.CONF_DISABLE_MULTI_PAN: False}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "zha_entries",
    [
        pytest.param([], id="no_zha"),
        pytest.param(
            [MockConfigEntry(domain=ZHA_DOMAIN, source=SOURCE_IGNORE)],
            id="ignored_zha_discovery",
        ),
    ],
)
@pytest.mark.usefixtures(
    "addon_not_installed", "options_flow_poll_addon_state", "mock_firmware_client"
)
async def test_option_flow_addon_not_installed_revert_firmware(
    hass: HomeAssistant,
    uninstall_addon: AsyncMock,
    zha_entries: list[MockConfigEntry],
) -> None:
    """Test reverting the firmware when the multi pan addon is not installed."""
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    for zha_entry in zha_entries:
        zha_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "uninstall_addon"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {silabs_multiprotocol_addon.CONF_DISABLE_MULTI_PAN: True}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "uninstall_multiprotocol_addon"

    await hass.async_block_till_done()
    uninstall_addon.assert_not_called()

    result = await hass.config_entries.options.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "install_zigbee_firmware"

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures(
    "addon_not_installed", "options_flow_poll_addon_state", "mock_firmware_client"
)
async def test_option_flow_addon_not_installed_revert_firmware_zha(
    hass: HomeAssistant,
    uninstall_addon: AsyncMock,
) -> None:
    """Test reverting the firmware when the addon is gone but ZHA still uses it."""
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    zha_config_entry = MockConfigEntry(
        data={
            "device": {"path": "socket://core-silabs-multiprotocol:9999"},
            "radio_type": "ezsp",
        },
        domain=ZHA_DOMAIN,
        options={},
        title="Test Multiprotocol",
    )
    zha_config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "uninstall_addon"

    stored_backup = Mock()

    with (
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.async_load_network_settings",
            side_effect=OSError,
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager._async_read_backups_from_database",
            return_value=[stored_backup],
        ),
        patch(
            "homeassistant.components.zha.radio_manager.ZhaRadioManager.restore_backup",
            autospec=True,
        ) as mock_restore_backup,
        patch("homeassistant.components.zha.radio_manager.RETRY_DELAY_S", 0),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {silabs_multiprotocol_addon.CONF_DISABLE_MULTI_PAN: True},
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "uninstall_multiprotocol_addon"

        await hass.async_block_till_done()
        uninstall_addon.assert_not_called()

        result = await hass.config_entries.options.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "install_zigbee_firmware"

        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.CREATE_ENTRY

    mock_restore_backup.assert_called_once()
    assert mock_restore_backup.mock_calls[0].args[0].chosen_backup is stored_backup
    assert zha_config_entry.data == {
        "device": {
            "path": "/dev/ttyTEST123",
            "baudrate": 115200,
            "flow_control": "hardware",
        },
        "radio_type": "ezsp",
    }


@pytest.mark.parametrize(
    "ignored_data",
    [
        pytest.param({}, id="no_data"),
        pytest.param({"device": {"path": "/dev/ttyOTHER"}}, id="rediscovered"),
    ],
)
@pytest.mark.usefixtures(
    "addon_not_installed", "options_flow_poll_addon_state", "mock_firmware_client"
)
async def test_option_flow_ignored_zha_discovery(
    hass: HomeAssistant, ignored_data: dict[str, Any]
) -> None:
    """Test the ZHA entry is migrated when an older ignored discovery exists."""
    config_entry = MockConfigEntry(domain=TEST_DOMAIN, title="Test HW")
    config_entry.add_to_hass(hass)

    ignored_config_entry = MockConfigEntry(
        data=ignored_data, domain=ZHA_DOMAIN, source=SOURCE_IGNORE, unique_id="ignored"
    )
    ignored_config_entry.add_to_hass(hass)

    zha_config_entry = MockConfigEntry(
        data={
            "device": {"path": "socket://core-silabs-multiprotocol:9999"},
            "radio_type": "ezsp",
        },
        domain=ZHA_DOMAIN,
        title="Test Multiprotocol",
    )
    zha_config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {silabs_multiprotocol_addon.CONF_DISABLE_MULTI_PAN: True}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "uninstall_multiprotocol_addon"

    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "install_zigbee_firmware"

    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY

    assert zha_config_entry.data == {
        "device": {
            "path": "/dev/ttyTEST123",
            "baudrate": 115200,
            "flow_control": "hardware",
        },
        "radio_type": "ezsp",
    }
    assert ignored_config_entry.data == ignored_data


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
async def test_option_flow_firmware_flash_failure(
    hass: HomeAssistant,
    addon_info,
    addon_store_info,
    addon_installed,
    uninstall_addon,
    options_flow_poll_addon_state,
) -> None:
    """Test uninstalling the multi pan addon, case where firmware flash fails."""

    addon_info.return_value.options["device"] = "/dev/ttyTEST123"

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "uninstall_addon"

    mock_fw_manifest = Mock()
    mock_fw_manifest.filename = "test_zigbee_ncp_7.4.4.0.gbl"
    mock_fw_client = AsyncMock()
    mock_fw_client.async_update_data.return_value = Mock(firmwares=[mock_fw_manifest])
    mock_fw_client.async_fetch_firmware.return_value = b"fake_firmware"

    with (
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.FirmwareUpdateClient",
            return_value=mock_fw_client,
        ),
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.async_firmware_flashing_context"
        ),
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.async_flash_silabs_firmware",
            new_callable=AsyncMock,
            side_effect=HomeAssistantError("Flash failed"),
        ),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {silabs_multiprotocol_addon.CONF_DISABLE_MULTI_PAN: True},
        )

        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "uninstall_multiprotocol_addon"
        assert result["progress_action"] == "uninstall_multiprotocol_addon"

        await hass.async_block_till_done()
        uninstall_addon.assert_called_once_with("core_silabs_multiprotocol")

        result = await hass.config_entries.options.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "install_zigbee_firmware"
        assert result["progress_action"] == "install_zigbee_firmware"

        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "fw_install_failed"


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
async def test_option_flow_zigbee_firmware_fetch_failure(
    hass: HomeAssistant,
    addon_info,
    addon_store_info,
    addon_installed,
    uninstall_addon,
    options_flow_poll_addon_state,
) -> None:
    """Test where fetching Zigbee firmware fails."""

    addon_info.return_value.options["device"] = "/dev/ttyTEST123"

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "uninstall_addon"

    mock_fw_client = AsyncMock()
    mock_fw_client.async_update_data.side_effect = ClientError("Network error")

    with (
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.FirmwareUpdateClient",
            return_value=mock_fw_client,
        ),
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.async_firmware_flashing_context"
        ),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {silabs_multiprotocol_addon.CONF_DISABLE_MULTI_PAN: True},
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "uninstall_multiprotocol_addon"
        assert result["progress_action"] == "uninstall_multiprotocol_addon"

        await hass.async_block_till_done()
        uninstall_addon.assert_called_once_with("core_silabs_multiprotocol")

        result = await hass.config_entries.options.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "install_zigbee_firmware"
        assert result["progress_action"] == "install_zigbee_firmware"

        await hass.async_block_till_done()

        result = await hass.config_entries.options.async_configure(result["flow_id"])
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "fw_install_failed"


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
@patch(
    "homeassistant.components.zha.radio_manager.ZhaMultiPANMigrationHelper.async_initiate_migration",
    side_effect=Exception("Boom!"),
)
async def test_option_flow_uninstall_migration_initiate_failure(
    mock_initiate_migration,
    hass: HomeAssistant,
    addon_info,
    addon_store_info,
    addon_installed,
    options_flow_poll_addon_state,
) -> None:
    """Test uninstalling the multi pan addon, case where ZHA migration init fails."""

    addon_info.return_value.options["device"] = "/dev/ttyTEST123"

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    zha_config_entry = MockConfigEntry(
        data={
            "device": {"path": "socket://core-silabs-multiprotocol:9999"},
            "radio_type": "ezsp",
        },
        domain=ZHA_DOMAIN,
        options={},
        title="Test Multiprotocol",
    )
    zha_config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "uninstall_addon"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {silabs_multiprotocol_addon.CONF_DISABLE_MULTI_PAN: True}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "zha_migration_failed"
    mock_initiate_migration.assert_called_once()


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
@patch(
    "homeassistant.components.zha.radio_manager.ZhaMultiPANMigrationHelper.async_finish_migration",
    side_effect=Exception("Boom!"),
)
async def test_option_flow_uninstall_migration_finish_failure(
    mock_finish_migration,
    hass: HomeAssistant,
    addon_info,
    addon_store_info,
    addon_installed,
    uninstall_addon,
    options_flow_poll_addon_state,
    mock_firmware_client: tuple[AsyncMock, AsyncMock],
) -> None:
    """Test uninstalling the multi pan addon, case where ZHA migration finish fails."""

    addon_info.return_value.options["device"] = "/dev/ttyTEST123"

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    zha_config_entry = MockConfigEntry(
        data={
            "device": {"path": "socket://core-silabs-multiprotocol:9999"},
            "radio_type": "ezsp",
        },
        domain=ZHA_DOMAIN,
        options={},
        title="Test Multiprotocol",
    )
    zha_config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "uninstall_addon"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {silabs_multiprotocol_addon.CONF_DISABLE_MULTI_PAN: True}
    )

    await hass.async_block_till_done()
    uninstall_addon.assert_called_once_with("core_silabs_multiprotocol")

    result = await hass.config_entries.options.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "install_zigbee_firmware"
    assert result["progress_action"] == "install_zigbee_firmware"

    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "zha_migration_failed"


@pytest.mark.parametrize("ignore_translations_for_mock_domains", ["test"])
async def test_option_flow_addon_info_fails(
    hass: HomeAssistant,
    addon_store_info,
    addon_info,
) -> None:
    """Test installing the multi pan addon."""

    addon_store_info.side_effect = SupervisorError("Boom")

    # Setup the config entry
    config_entry = MockConfigEntry(
        data={},
        domain=TEST_DOMAIN,
        options={},
        title="Test HW",
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "addon_info_failed"


def test_is_multiprotocol_url() -> None:
    """Test is_multiprotocol_url."""
    assert silabs_multiprotocol_addon.is_multiprotocol_url(
        "socket://core-silabs-multiprotocol:9999"
    )
    assert silabs_multiprotocol_addon.is_multiprotocol_url(
        "http://core-silabs-multiprotocol:8081"
    )
    assert not silabs_multiprotocol_addon.is_multiprotocol_url("/dev/ttyAMA1")


@pytest.mark.parametrize(
    (
        "initial_multipan_channel",
        "platform_using_multipan",
        "platform_channel",
        "new_multipan_channel",
    ),
    [
        (None, True, 15, 15),
        (None, False, 15, None),
        (11, True, 15, 11),
        (None, True, None, None),
    ],
)
async def test_import_channel(
    hass: HomeAssistant,
    initial_multipan_channel: int | None,
    platform_using_multipan: bool,
    platform_channel: int | None,
    new_multipan_channel: int | None,
) -> None:
    """Test channel is initialized from first platform."""
    multipan_manager = await silabs_multiprotocol_addon.get_multiprotocol_addon_manager(
        hass
    )
    multipan_manager._channel = initial_multipan_channel

    mock_multiprotocol_platform = MockMultiprotocolPlatform()
    mock_multiprotocol_platform.channel = platform_channel
    mock_multiprotocol_platform.using_multipan = platform_using_multipan

    hass.config.components.add(TEST_DOMAIN)
    mock_platform(
        hass, f"{TEST_DOMAIN}.silabs_multiprotocol", mock_multiprotocol_platform
    )
    hass.bus.async_fire(EVENT_COMPONENT_LOADED, {ATTR_COMPONENT: TEST_DOMAIN})
    await hass.async_block_till_done()

    assert multipan_manager.async_get_channel() == new_multipan_channel


@pytest.mark.parametrize(
    ("initial_multipan_channel", "platform_using_multipan", "channel_read"),
    [
        (None, True, True),
        (None, False, False),
        (11, True, False),
        (11, False, False),
    ],
)
async def test_import_channel_only_read_when_needed(
    hass: HomeAssistant,
    initial_multipan_channel: int | None,
    platform_using_multipan: bool,
    channel_read: bool,
) -> None:
    """Test the platform channel is only read if it can be imported."""
    multipan_manager = await silabs_multiprotocol_addon.get_multiprotocol_addon_manager(
        hass
    )
    multipan_manager._channel = initial_multipan_channel

    mock_multiprotocol_platform = MockMultiprotocolPlatform()
    mock_multiprotocol_platform.using_multipan = platform_using_multipan

    hass.config.components.add(TEST_DOMAIN)
    mock_platform(
        hass, f"{TEST_DOMAIN}.silabs_multiprotocol", mock_multiprotocol_platform
    )

    with patch.object(
        mock_multiprotocol_platform,
        "async_get_channel",
        AsyncMock(return_value=15),
    ) as mock_get_channel:
        hass.bus.async_fire(EVENT_COMPONENT_LOADED, {ATTR_COMPONENT: TEST_DOMAIN})
        await hass.async_block_till_done()

    assert mock_get_channel.called is channel_read


async def test_import_channel_not_overwritten_while_reading(
    hass: HomeAssistant,
) -> None:
    """Test a channel imported while reading the platform channel is kept."""
    multipan_manager = await silabs_multiprotocol_addon.get_multiprotocol_addon_manager(
        hass
    )
    multipan_manager._channel = None

    mock_multiprotocol_platform = MockMultiprotocolPlatform()

    async def get_channel(hass: HomeAssistant) -> int:
        # Another platform imports its channel while this one is being read
        multipan_manager.async_set_channel(11)
        return 15

    hass.config.components.add(TEST_DOMAIN)
    mock_platform(
        hass, f"{TEST_DOMAIN}.silabs_multiprotocol", mock_multiprotocol_platform
    )

    with patch.object(mock_multiprotocol_platform, "async_get_channel", get_channel):
        hass.bus.async_fire(EVENT_COMPONENT_LOADED, {ATTR_COMPONENT: TEST_DOMAIN})
        await hass.async_block_till_done()

    assert multipan_manager.async_get_channel() == 11


async def test_load_preferences(hass: HomeAssistant) -> None:
    """Make sure that we can load/save data correctly."""
    multipan_manager = await silabs_multiprotocol_addon.get_multiprotocol_addon_manager(
        hass
    )
    assert multipan_manager._channel != 11
    multipan_manager.async_set_channel(11)

    await flush_store(multipan_manager._store)

    multipan_manager2 = silabs_multiprotocol_addon.MultiprotocolAddonManager(hass)
    await multipan_manager2.async_setup()

    assert multipan_manager._channel == multipan_manager2._channel


async def test_check_multi_pan_addon_no_hassio(hass: HomeAssistant) -> None:
    """Test `check_multi_pan_addon` without hassio."""

    with (
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.is_hassio",
            return_value=False,
        ),
        patch(
            "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.get_multiprotocol_addon_manager",
            autospec=True,
        ) as mock_get_addon_manager,
    ):
        await silabs_multiprotocol_addon.check_multi_pan_addon(hass)
        mock_get_addon_manager.assert_not_called()


async def test_check_multi_pan_addon_info_error(
    hass: HomeAssistant, addon_store_info
) -> None:
    """Test `check_multi_pan_addon` where the addon info cannot be read."""

    addon_store_info.side_effect = SupervisorError("Boom")

    with pytest.raises(HomeAssistantError):
        await silabs_multiprotocol_addon.check_multi_pan_addon(hass)


async def test_check_multi_pan_addon_bad_state(hass: HomeAssistant) -> None:
    """Test `check_multi_pan_addon` where the addon is in an unexpected state."""

    with patch(
        "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.get_multiprotocol_addon_manager",
        return_value=Mock(
            spec_set=silabs_multiprotocol_addon.MultiprotocolAddonManager
        ),
    ) as mock_get_addon_manager:
        manager = mock_get_addon_manager.return_value
        manager.async_get_addon_info.return_value = AddonInfo(
            available=True,
            hostname="core_silabs_multiprotocol",
            options={},
            state=AddonState.UPDATING,
            update_available=False,
            version="1.0.0",
        )

        with pytest.raises(HomeAssistantError):
            await silabs_multiprotocol_addon.check_multi_pan_addon(hass)

        manager.async_start_addon.assert_not_called()


async def test_check_multi_pan_addon_auto_start(
    hass: HomeAssistant, addon_info, addon_store_info, start_addon
) -> None:
    """Test `check_multi_pan_addon` auto starting the addon."""

    addon_info.return_value.state = "not_running"
    addon_store_info.return_value.installed = True
    addon_store_info.return_value.available = True

    # An error is raised even if we auto-start
    with pytest.raises(HomeAssistantError):
        await silabs_multiprotocol_addon.check_multi_pan_addon(hass)

    start_addon.assert_called_once_with("core_silabs_multiprotocol")


async def test_check_multi_pan_addon(
    hass: HomeAssistant, addon_info, addon_store_info, start_addon
) -> None:
    """Test `check_multi_pan_addon`."""

    addon_info.return_value.state = "started"
    addon_store_info.return_value.installed = True
    addon_store_info.return_value.available = True

    await silabs_multiprotocol_addon.check_multi_pan_addon(hass)
    start_addon.assert_not_called()


async def test_multi_pan_addon_using_device_no_hassio(hass: HomeAssistant) -> None:
    """Test `multi_pan_addon_using_device` without hassio."""

    with patch(
        "homeassistant.components.homeassistant_hardware.silabs_multiprotocol_addon.is_hassio",
        return_value=False,
    ):
        assert (
            await silabs_multiprotocol_addon.multi_pan_addon_using_device(
                hass, "/dev/ttyAMA1"
            )
            is False
        )


async def test_multi_pan_addon_using_device_not_running(
    hass: HomeAssistant, addon_info, addon_store_info
) -> None:
    """Test `multi_pan_addon_using_device` when the addon isn't running."""

    addon_info.return_value.state = "not_running"
    addon_store_info.return_value.installed = True
    addon_store_info.return_value.available = True

    assert (
        await silabs_multiprotocol_addon.multi_pan_addon_using_device(
            hass, "/dev/ttyAMA1"
        )
        is False
    )


@pytest.mark.parametrize(
    ("options_device", "expected_result"),
    [("/dev/ttyAMA2", False), ("/dev/ttyAMA1", True)],
)
async def test_multi_pan_addon_using_device(
    hass: HomeAssistant,
    addon_info,
    addon_store_info,
    options_device: str,
    expected_result: bool,
) -> None:
    """Test `multi_pan_addon_using_device` when the addon isn't running."""

    addon_info.return_value.state = "started"
    addon_info.return_value.options = {
        "autoflash_firmware": True,
        "device": options_device,
        "baudrate": "115200",
        "flow_control": True,
    }
    addon_store_info.return_value.installed = True
    addon_store_info.return_value.available = True

    assert (
        await silabs_multiprotocol_addon.multi_pan_addon_using_device(
            hass, "/dev/ttyAMA1"
        )
        is expected_result
    )
