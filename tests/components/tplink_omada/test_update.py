"""Tests for TP-Link Omada update entities."""

from copy import deepcopy
from datetime import timedelta
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_array_fixture,
    snapshot_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion
from tplink_omada_client import OmadaControllerStatus, OmadaControllerUpdateInfo
from tplink_omada_client.devices import OmadaListDevice
from tplink_omada_client.exceptions import OmadaClientException, RequestFailed

from homeassistant.components.tplink_omada import (
    OmadaConfigEntry,
    async_remove_config_entry_device,
)
from homeassistant.components.tplink_omada.const import DOMAIN
from homeassistant.components.tplink_omada.coordinator import (
    POLL_CONTROLLER,
    POLL_DEVICES,
)
from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateEntityFeature,
    UpdateEntityStateAttribute,
    UpdateService,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.update_coordinator import REQUEST_REFRESH_DEFAULT_COOLDOWN
from homeassistant.util import dt as dt_util

POLL_INTERVAL = timedelta(seconds=POLL_DEVICES)
CONTROLLER_POLL_INTERVAL = timedelta(seconds=POLL_CONTROLLER)
REFRESH_COOLDOWN = timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN)


async def _rebuild_device_list_with_update(
    hass: HomeAssistant, mac: str, **overrides
) -> list[OmadaListDevice]:
    """Rebuild device list from fixture with specified overrides for a device."""
    devices_data = await async_load_json_array_fixture(
        hass, "devices.json", "tplink_omada"
    )

    for device_data in devices_data:
        if device_data["mac"] == mac:
            device_data.update(overrides)

    return [OmadaListDevice(d) for d in devices_data]


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
) -> MockConfigEntry:
    """Set up the TP-Link Omada integration for testing."""
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    return mock_config_entry


async def test_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the creation of the TP-Link Omada update entities."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


async def test_firmware_download_in_progress(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test update entity when firmware download is in progress."""
    entity_id = "update.test_poe_switch_firmware"

    # Rebuild device list with fwDownload set to True for the switch
    updated_devices = await _rebuild_device_list_with_update(
        hass, "54-AF-97-00-00-01", fwDownload=True
    )
    mock_omada_site_client.get_devices.return_value = updated_devices

    # Advance to the next device poll so the firmware coordinator's devices
    # listener requests a debounced refresh of the download state.
    freezer.tick(timedelta(seconds=POLL_DEVICES + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    # Advance past the debounce cooldown to run the requested refresh.
    freezer.tick(timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    # Verify update entity shows in progress
    entity = hass.states.get(entity_id)
    assert entity is not None
    assert entity.attributes.get(UpdateEntityStateAttribute.IN_PROGRESS) is True


async def test_device_update_unavailable_without_firmware_data(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a firmware entity whose device is no longer polled is unavailable."""
    entity_id = "update.test_poe_switch_firmware"
    assert hass.states.get(entity_id).state == STATE_ON

    switch_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "54-AF-97-00-00-01"), init_integration.entry_id
    )
    assert switch_device is not None

    # Drop the switch from the cached device list while keeping its registry
    # entry, so its firmware entity outlives the data it reads.
    assert await async_remove_config_entry_device(
        hass, cast(OmadaConfigEntry, init_integration), switch_device
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    # Run the firmware refresh requested by the device list update.
    freezer.tick(REFRESH_COOLDOWN + timedelta(seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "update/release_notes", "entity_id": entity_id}
    )
    result = await client.receive_json()
    assert not result["success"]
    assert result["error"]["code"] == "home_assistant_error"


async def test_install_firmware_success(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_omada_site_client: MagicMock,
) -> None:
    """Test successful firmware installation."""
    entity_id = "update.test_poe_switch_firmware"

    # Verify update is available
    entity = hass.states.get(entity_id)
    assert entity is not None
    assert entity.state == STATE_ON

    # Call install service
    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Verify start_firmware_upgrade was called with the correct device
    mock_omada_site_client.start_firmware_upgrade.assert_awaited_once()
    await_args = mock_omada_site_client.start_firmware_upgrade.await_args[0]
    assert await_args[0].mac == "54-AF-97-00-00-01"


@pytest.mark.parametrize(
    ("version_data", "expected_installed_version", "latest_version"),
    [
        pytest.param(
            {"currentVersion": "1.0.0"}, "1.0.0", "1.0.1", id="version_present"
        ),
        pytest.param({}, "6.2.10.17", "6.3.0.110", id="version_missing"),
        pytest.param(
            {"currentVersion": None}, "6.2.10.17", "6.3.0.110", id="version_null"
        ),
    ],
)
async def test_install_controller_firmware_success(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    version_data: dict[str, str | None],
    expected_installed_version: str,
    latest_version: str,
) -> None:
    """Test successful controller firmware installation."""
    entity_id = "update.oc200_test_omada_controller_firmware"
    mock_omada_client.check_firmware_updates.return_value = OmadaControllerUpdateInfo(
        {
            "hardware": {
                "upgrade": True,
                **version_data,
                "latestVersion": latest_version,
                "fwReleaseLog": "Fixed things.",
                "releaseUrl": "https://example.com/firmware-release-notes",
                "downloadLink": "https://example.com/firmware.bin",
            }
        }
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    entity = hass.states.get(entity_id)
    assert entity is not None
    assert entity.state == STATE_ON
    assert (
        entity.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION]
        == expected_installed_version
    )
    assert (
        entity.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == latest_version
    )
    assert entity.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == (
        UpdateEntityFeature.RELEASE_NOTES | UpdateEntityFeature.INSTALL
    )

    mock_omada_client.check_firmware_updates.reset_mock()

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    freezer.tick(REFRESH_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_omada_client.install_controller_firmware.assert_awaited_once_with(
        latest_version
    )
    mock_omada_client.check_firmware_updates.assert_awaited_once()


async def test_controller_update_check_failure_does_not_block_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
) -> None:
    """Test controller update check failures do not block setup."""
    entity_id = "update.oc200_test_omada_controller_firmware"
    mock_omada_client.check_firmware_updates.side_effect = OmadaClientException(
        "Connection error"
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    entity = hass.states.get(entity_id)
    assert entity is not None
    assert entity.state == STATE_UNAVAILABLE


@pytest.mark.parametrize("update_type", ["hardware", "software"])
@pytest.mark.parametrize(
    ("update_data", "expected_latest_version", "expected_state"),
    [
        pytest.param(
            {"upgrade": True, "latestVersion": "6.3.0.110"},
            "6.3.0.110",
            STATE_ON,
            id="update_available",
        ),
        pytest.param({"upgrade": False}, "6.2.10.17", STATE_OFF, id="no_update"),
        pytest.param({}, "6.2.10.17", STATE_OFF, id="empty_update"),
        pytest.param(
            {"currentVersion": None, "latestVersion": "6.3.0.110"},
            "6.3.0.110",
            STATE_ON,
            id="null_current_version",
        ),
        pytest.param(
            {
                "currentVersion": None,
                "latestVersion": None,
                "upgrade": None,
                "releaseLog": None,
                "fwReleaseLog": None,
                "downloadLink": None,
                "releaseUrl": None,
            },
            "6.2.10.17",
            STATE_OFF,
            id="null_fields",
        ),
    ],
)
async def test_controller_update_without_current_version(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
    update_type: str,
    update_data: dict[str, str | bool | None],
    expected_latest_version: str,
    expected_state: str,
) -> None:
    """Test missing controller update versions do not block update entity setup."""
    mock_omada_client.check_firmware_updates.return_value = OmadaControllerUpdateInfo(
        {update_type: update_data}
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    entity = hass.states.get("update.oc200_test_omada_controller_firmware")
    assert entity is not None
    assert entity.state == expected_state
    assert (
        entity.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "6.2.10.17"
    )
    assert (
        entity.attributes[UpdateEntityStateAttribute.LATEST_VERSION]
        == expected_latest_version
    )
    assert "download_url" not in entity.attributes

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "update/release_notes", "entity_id": entity.entity_id}
    )
    result = await client.receive_json()
    assert result["success"]
    assert result["result"]["release_notes"] is None

    device_entity = hass.states.get("update.test_poe_switch_firmware")
    assert device_entity is not None
    assert device_entity.state == STATE_ON


@pytest.mark.parametrize(
    "update_data",
    [
        pytest.param({}, id="missing_sections"),
        pytest.param({"hardware": None}, id="null_hardware"),
        pytest.param({"software": None}, id="null_software"),
        pytest.param({"hardware": None, "software": None}, id="null_sections"),
    ],
)
async def test_controller_update_without_update_sections(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
    update_data: dict[str, None],
) -> None:
    """Test absent controller update sections do not block device update entities."""
    mock_omada_client.check_firmware_updates.return_value = OmadaControllerUpdateInfo(
        update_data
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    entity = hass.states.get("update.oc200_test_omada_controller_firmware")
    assert entity is not None
    assert entity.state == STATE_OFF
    assert (
        entity.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "6.2.10.17"
    )
    assert entity.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "6.2.10.17"
    assert entity.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == 0
    assert "download_url" not in entity.attributes

    mock_omada_client.install_controller_firmware.assert_not_awaited()

    device_entity = hass.states.get("update.test_poe_switch_firmware")
    assert device_entity is not None
    assert device_entity.state == STATE_ON


@pytest.mark.parametrize(
    "version_data",
    [
        pytest.param({}, id="missing_latest_version"),
        pytest.param({"latestVersion": None}, id="null_latest_version"),
        pytest.param({"latestVersion": ""}, id="empty_latest_version"),
    ],
)
async def test_install_controller_firmware_without_latest_version(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
    version_data: dict[str, str | None],
) -> None:
    """Test installation is rejected when no target firmware version is known."""
    mock_omada_client.check_firmware_updates.return_value = OmadaControllerUpdateInfo(
        {"hardware": version_data}
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: "update.oc200_test_omada_controller_firmware"},
            blocking=True,
        )
    assert err.value.translation_key == "no_update_available"
    mock_omada_client.install_controller_firmware.assert_not_awaited()


@pytest.mark.parametrize(
    "hardware_data",
    [
        pytest.param({}, id="hardware_missing"),
        pytest.param({"hardware": None}, id="hardware_null"),
    ],
)
async def test_controller_software_update_installed_version_prefers_status_coordinator(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
    hardware_data: dict[str, None],
) -> None:
    """Test controller software update installed version prefers controller status."""
    entity_id = "update.oc200_test_omada_controller_firmware"
    mock_omada_client.get_controller_status.return_value = OmadaControllerStatus(
        {
            "name": "Test Omada Controller",
            "macAddress": "00-11-22-33-44-55",
            "upTime": 123456,
            "controllerVersion": "6.3.0.45",
            "model": "OC200",
        }
    )
    mock_omada_client.check_firmware_updates.return_value = OmadaControllerUpdateInfo(
        {
            **hardware_data,
            "software": {
                "upgrade": True,
                "currentVersion": "6.2.10.17",
                "latestVersion": "6.3.0.45",
            },
        }
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    entity = hass.states.get(entity_id)
    assert entity is not None
    assert entity.state == STATE_OFF
    assert entity.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "6.3.0.45"
    assert entity.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "6.3.0.45"


async def test_controller_device_sw_version_updates_with_status_coordinator(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test controller device software version updates with controller status."""
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "00-11-22-33-44-55"),
        mock_config_entry.entry_id,
    )
    assert device_entry is not None
    assert device_entry.sw_version == "6.2.10.17"

    mock_omada_client.get_controller_status.return_value = OmadaControllerStatus(
        {
            "name": "Test Omada Controller",
            "macAddress": "00-11-22-33-44-55",
            "upTime": 123456,
            "controllerVersion": "6.3.0.45",
            "model": "OC200",
        }
    )

    freezer.tick(CONTROLLER_POLL_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "00-11-22-33-44-55"),
        mock_config_entry.entry_id,
    )
    assert device_entry is not None
    assert device_entry.sw_version == "6.3.0.45"


@pytest.mark.parametrize(
    ("exception_type", "translation_key"),
    [
        (
            RequestFailed(500, "Update rejected"),
            "firmware_update_rejected",
        ),
        (
            OmadaClientException("Connection error"),
            "firmware_update_failed",
        ),
    ],
)
async def test_install_firmware_exceptions(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_omada_site_client: MagicMock,
    exception_type: Exception,
    translation_key: str,
) -> None:
    """Test firmware installation exception handling."""
    entity_id = "update.test_poe_switch_firmware"

    # Mock exception
    mock_omada_site_client.start_firmware_upgrade = AsyncMock(
        side_effect=exception_type
    )

    # Call install service and expect error
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert err.value.translation_key == translation_key
    assert err.value.translation_domain == DOMAIN


@pytest.mark.parametrize(
    ("exception_type", "translation_key"),
    [
        (
            RequestFailed(500, "Update rejected"),
            "firmware_update_rejected",
        ),
        (
            OmadaClientException("Connection error"),
            "firmware_update_failed",
        ),
    ],
)
async def test_install_controller_firmware_exceptions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    exception_type: Exception,
    translation_key: str,
) -> None:
    """Test controller firmware installation exception handling."""
    entity_id = "update.oc200_test_omada_controller_firmware"
    mock_omada_client.check_firmware_updates.return_value = OmadaControllerUpdateInfo(
        {
            "hardware": {
                "upgrade": True,
                "currentVersion": "1.0.0",
                "latestVersion": "1.0.1",
            }
        }
    )
    mock_omada_client.install_controller_firmware = AsyncMock(
        side_effect=exception_type
    )
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    mock_omada_client.check_firmware_updates.reset_mock()

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert err.value.translation_key == translation_key
    assert err.value.translation_domain == DOMAIN
    freezer.tick(REFRESH_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    mock_omada_client.check_firmware_updates.assert_awaited_once()


async def test_controller_update_without_hardware_does_not_support_install(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """Test software-only updates do not expose firmware installation."""
    entity = hass.states.get("update.oc200_test_omada_controller_firmware")
    assert entity is not None
    assert (
        not entity.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & UpdateEntityFeature.INSTALL
    )


@pytest.mark.parametrize(
    ("entity_name", "expected_notes"),
    [
        (
            "oc200_test_omada_controller",
            "Download controller software:  \n"
            "https://example.com/controller-update.tar.gz\n\n"
            "Release notes for Omada SDN Controller.",
        ),
        ("test_router", None),
        ("test_poe_switch", "Bug fixes and performance improvements"),
    ],
)
async def test_release_notes(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    entity_name: str,
    expected_notes: str | None,
) -> None:
    """Test that release notes are available via websocket."""
    entity_id = f"update.{entity_name}_firmware"

    # Get release notes via websocket
    client = await hass_ws_client(hass)
    await hass.async_block_till_done()

    await client.send_json(
        {
            "id": 1,
            "type": "update/release_notes",
            "entity_id": entity_id,
        }
    )
    result = await client.receive_json()

    assert expected_notes == result["result"]["release_notes"]


@pytest.mark.parametrize(
    ("update_sections", "notes_type"),
    [
        pytest.param(("software",), "software", id="software"),
        pytest.param(("hardware",), "hardware", id="hardware"),
        pytest.param(("hardware", "software"), "hardware", id="hardware_precedence"),
    ],
)
@pytest.mark.parametrize(
    ("content", "software_notes", "hardware_notes"),
    [
        pytest.param(
            {
                "downloadLink": "https://example.com/controller-update.tar.gz",
                "releaseLog": "Release notes.",
                "fwReleaseLog": "Release notes.",
            },
            "Download controller software:  \n"
            "https://example.com/controller-update.tar.gz\n\nRelease notes.",
            "Release notes.",
            id="link_and_notes",
        ),
        pytest.param(
            {"downloadLink": "https://example.com/controller-update.tar.gz"},
            "Download controller software:  \n"
            "https://example.com/controller-update.tar.gz",
            None,
            id="link_only",
        ),
        pytest.param(
            {"releaseLog": "Release notes.", "fwReleaseLog": "Release notes."},
            "Release notes.",
            "Release notes.",
            id="notes_only",
        ),
        pytest.param({}, None, None, id="missing_content"),
        pytest.param(
            {"downloadLink": None, "releaseLog": None, "fwReleaseLog": None},
            None,
            None,
            id="null_content",
        ),
        pytest.param(
            {"downloadLink": "", "releaseLog": "", "fwReleaseLog": ""},
            "",
            "",
            id="empty_content",
        ),
    ],
)
async def test_controller_release_notes_content(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
    update_sections: tuple[str, ...],
    notes_type: str,
    content: dict[str, str | None],
    software_notes: str | None,
    hardware_notes: str | None,
) -> None:
    """Test software download links without changing hardware release notes."""
    update = OmadaControllerUpdateInfo(
        {
            section: {
                "upgrade": True,
                "latestVersion": "6.3.0.111",
                "releaseUrl": "https://example.com/release-notes",
                **content,
            }
            for section in update_sections
        }
    )
    original_data = {section: data.copy() for section, data in update.raw_data.items()}
    original_notes = update.release_notes
    original_url = update.release_url
    mock_omada_client.check_firmware_updates.return_value = update
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "update/release_notes",
            "entity_id": "update.oc200_test_omada_controller_firmware",
        }
    )
    result = await client.receive_json()
    assert result["success"]
    assert (
        result["result"]["release_notes"]
        == {
            "software": software_notes,
            "hardware": hardware_notes,
        }[notes_type]
    )
    assert update.release_notes == original_notes
    assert update.release_url == original_url
    assert update.raw_data == original_data


@pytest.mark.parametrize(
    ("update_data", "latest_version", "expected_state"),
    [
        pytest.param(
            {"software": {"upgrade": False, "latestVersion": "6.2.10.17 Build 123"}},
            "6.2.10.17 Build 123",
            STATE_OFF,
            id="same_release_build_suffix",
        ),
        pytest.param(
            {"software": {"upgrade": True, "latestVersion": "6.2.10.18"}},
            "6.2.10.18",
            STATE_ON,
            id="explicit_upgrade",
        ),
        pytest.param(
            {"software": {"upgrade": False, "latestVersion": "6.2.10.18"}},
            "6.2.10.18",
            STATE_OFF,
            id="explicit_no_upgrade_preserves_versions",
        ),
        pytest.param(
            {"software": {"upgrade": True, "latestVersion": "6.2.10.17 Build 456"}},
            "6.2.10.17 Build 456",
            STATE_ON,
            id="new_build",
        ),
        pytest.param(
            {"software": {"latestVersion": "6.2.10.18"}},
            "6.2.10.18",
            STATE_ON,
            id="missing_flag_fallback",
        ),
        pytest.param(
            {"software": {"upgrade": None, "latestVersion": "6.2.10.18"}},
            "6.2.10.18",
            STATE_ON,
            id="null_flag_fallback",
        ),
        pytest.param(
            {"software": {"upgrade": "false", "latestVersion": "6.2.10.18"}},
            "6.2.10.18",
            STATE_ON,
            id="string_flag_fallback",
        ),
        pytest.param(
            {"software": {"upgrade": 0, "latestVersion": "6.2.10.18"}},
            "6.2.10.18",
            STATE_ON,
            id="numeric_flag_fallback",
        ),
        pytest.param(
            {"software": {"latestVersion": "6.2.10.9"}},
            "6.2.10.9",
            STATE_OFF,
            id="older_version_numeric_fallback",
        ),
        pytest.param(
            {
                "hardware": {
                    "upgrade": False,
                    "currentVersion": "6.2.10.17",
                    "latestVersion": "6.2.10.18",
                }
            },
            "6.2.10.18",
            STATE_ON,
            id="hardware_unchanged",
        ),
        pytest.param(
            {
                "hardware": {
                    "upgrade": True,
                    "currentVersion": "6.2.10.17",
                    "latestVersion": "6.2.10.18",
                },
                "software": {"upgrade": False, "latestVersion": "6.2.10.19"},
            },
            "6.2.10.18",
            STATE_ON,
            id="hardware_precedence",
        ),
    ],
)
async def test_controller_update_availability(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_omada_client: MagicMock,
    update_data: dict[str, dict[str, str | bool | int | None]],
    latest_version: str,
    expected_state: str,
) -> None:
    """Respect explicit software availability without changing displayed versions."""
    original_data = deepcopy(update_data)
    update_info = OmadaControllerUpdateInfo(update_data)
    mock_omada_client.check_firmware_updates.return_value = update_info
    mock_config_entry.add_to_hass(hass)
    with patch("homeassistant.components.tplink_omada.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    entity = hass.states.get("update.oc200_test_omada_controller_firmware")
    assert entity is not None
    assert entity.state == expected_state
    assert entity.attributes["installed_version"] == "6.2.10.17"
    assert entity.attributes["latest_version"] == latest_version
    assert update_info.raw_data == original_data
    device_entity = hass.states.get("update.test_poe_switch_firmware")
    assert device_entity is not None
    assert device_entity.state == STATE_ON
