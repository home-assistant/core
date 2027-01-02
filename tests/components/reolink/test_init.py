"""Test the Reolink init."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from reolink_aio.exceptions import (
    ApiError,
    CredentialsInvalidError,
    LoginAccountDeviceError,
    LoginPrivacyModeError,
    ReolinkConnectionError,
    ReolinkError,
    ReolinkTimeoutError,
)

from homeassistant.components.reolink import FIRMWARE_UPDATE_INTERVAL
from homeassistant.components.reolink.const import (
    BATTERY_ALL_WAKE_UPDATE_INTERVAL,
    BATTERY_PASSIVE_WAKE_UPDATE_INTERVAL,
    CONF_BC_PORT,
    CONF_FIRMWARE_CHECK_TIME,
    DOMAIN,
)
from homeassistant.components.reolink.coordinator import (
    DEVICE_UPDATE_INTERVAL_MIN,
    NUM_CRED_ERRORS,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_USERNAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
)
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, format_mac
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    CONF_BC_CONNECT,
    CONF_BC_ONLY,
    CONF_SUPPORTS_PRIVACY_MODE,
    CONF_UID,
    CONF_USE_HTTPS,
    DEFAULT_PROTOCOL,
    TEST_BC_CON,
    TEST_BC_PORT,
    TEST_CAM_MODEL,
    TEST_CAM_NAME,
    TEST_HOST,
    TEST_HOST2,
    TEST_HOST_MODEL,
    TEST_MAC,
    TEST_MAC2,
    TEST_MAC_CAM,
    TEST_NVR_NAME,
    TEST_PASSWORD,
    TEST_PORT,
    TEST_PRIVACY,
    TEST_UID,
    TEST_UID2,
    TEST_UID_CAM,
    TEST_USE_HTTPS,
    TEST_USERNAME,
    _init_host_mock,
)

pytestmark = pytest.mark.usefixtures("reolink_host", "reolink_platforms")

CHIME_MODEL = "Reolink Chime"


async def test_wait(*args, **key_args) -> None:
    """Ensure a mocked function takes a bit of time to be able to timeout in test."""
    await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("attr", "value", "expected"),
    [
        (
            "is_admin",
            False,
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            "get_host_data",
            AsyncMock(side_effect=ReolinkError("Test error")),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            "get_host_data",
            AsyncMock(side_effect=ValueError("Test error")),
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            "get_states",
            AsyncMock(side_effect=ReolinkError("Test error")),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            "get_host_data",
            AsyncMock(side_effect=CredentialsInvalidError("Test error")),
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            "get_host_data",
            AsyncMock(side_effect=LoginAccountDeviceError("Test error")),
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            "supported",
            Mock(return_value=False),
            ConfigEntryState.LOADED,
        ),
    ],
)
async def test_failures_parametrized(
    hass: HomeAssistant,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
    attr: str,
    value: Any,
    expected: ConfigEntryState,
) -> None:
    """Test outcomes when changing errors."""
    setattr(reolink_host, attr, value)
    assert await hass.config_entries.async_setup(config_entry.entry_id) is (
        expected is ConfigEntryState.LOADED
    )
    await hass.async_block_till_done()

    assert config_entry.state is expected


@pytest.mark.parametrize(
    ("attr", "value", "translation_key"),
    [
        pytest.param("is_admin", False, "user_not_admin", id="user_not_admin"),
        pytest.param(
            "valid_password",
            MagicMock(return_value=False),
            "password_incompatible",
            id="password_incompatible",
        ),
        pytest.param(
            "get_host_data",
            AsyncMock(side_effect=CredentialsInvalidError("Test error")),
            "authentication_failed",
            id="credentials_invalid",
        ),
    ],
)
async def test_setup_auth_failed_reason(
    hass: HomeAssistant,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
    attr: str,
    value: Any,
    translation_key: str,
) -> None:
    """Test the setup error keeps the reason of the authentication failure."""
    setattr(reolink_host, attr, value)
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.error_reason_translation_key == translation_key
    assert any(config_entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def test_setup_no_mac_address(
    hass: HomeAssistant,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test the setup retry keeps the reason when the MAC address is missing."""
    reolink_host.mac_address = None
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "no_mac_address"


@pytest.mark.parametrize(
    ("side_effect", "translation_key"),
    [
        pytest.param(ApiError("Test error"), "update_api_error", id="api_error"),
        pytest.param(
            ReolinkConnectionError("Test error"),
            "update_connection_error",
            id="connection_error",
        ),
        pytest.param(ReolinkTimeoutError("Test error"), "update_timeout", id="timeout"),
        pytest.param(ReolinkError("Test error"), "update_failed", id="other"),
        pytest.param(
            CredentialsInvalidError("Test error"),
            "authentication_failed",
            id="credentials_invalid",
        ),
    ],
)
async def test_update_failed_translation_key(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
    side_effect: ReolinkError,
    translation_key: str,
) -> None:
    """Test the device update failure uses a key per error type."""
    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    reolink_host.get_states.side_effect = side_effect
    freezer.tick(DEVICE_UPDATE_INTERVAL_MIN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    coordinator = config_entry.runtime_data.device_coordinator
    assert not coordinator.last_update_success
    assert coordinator.last_exception.translation_key == translation_key
    assert coordinator.last_exception.translation_placeholders == {
        "host": reolink_host.host
    }


async def test_firmware_error_twice(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test when the firmware update fails 2 times."""
    reolink_host.check_new_firmware.side_effect = ReolinkError("Test error")
    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.UPDATE]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED

    freezer.tick(FIRMWARE_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity_id = f"{Platform.UPDATE}.{TEST_NVR_NAME}_firmware"
    assert hass.states.get(entity_id).state == STATE_OFF

    freezer.tick(2 * FIRMWARE_UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


async def test_credential_error_three(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test when the update gives credential error 3 times."""
    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    reolink_host.get_states.side_effect = CredentialsInvalidError("Test error")

    issue_id = f"config_entry_reauth_{DOMAIN}_{config_entry.entry_id}"
    for _ in range(NUM_CRED_ERRORS):
        assert (HOMEASSISTANT_DOMAIN, issue_id) not in issue_registry.issues
        freezer.tick(DEVICE_UPDATE_INTERVAL_MIN)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert (HOMEASSISTANT_DOMAIN, issue_id) in issue_registry.issues


@pytest.mark.parametrize(
    ("attr", "value", "expected_models"),
    [
        (
            None,
            None,
            [TEST_HOST_MODEL, TEST_CAM_MODEL],
        ),
        (
            "is_nvr",
            False,
            [TEST_HOST_MODEL, TEST_CAM_MODEL],
        ),
        ("channels", [], [TEST_HOST_MODEL]),
        (
            "camera_online",
            Mock(return_value=False),
            [TEST_HOST_MODEL],
        ),
        (
            "channel_for_uid",
            Mock(return_value=-1),
            [TEST_HOST_MODEL],
        ),
    ],
)
async def test_removing_disconnected_cams(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    attr: str | None,
    value: Any,
    expected_models: list[str],
) -> None:
    """Test device and entity registry are cleaned up when camera is removed."""
    reolink_host.channels = [0]
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    # setup CH 0 and NVR switch entities/device
    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    device_entries = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )
    device_models = [device.model for device in device_entries]
    assert sorted(device_models) == sorted([TEST_HOST_MODEL, TEST_CAM_MODEL])

    # Try to remove the device after 'disconnecting' a camera.
    if attr is not None:
        setattr(reolink_host, attr, value)
    expected_success = TEST_CAM_MODEL not in expected_models
    for device in device_entries:
        if device.model == TEST_CAM_MODEL:
            response = await client.remove_device(device.id)
            assert response["success"] == expected_success

    device_entries = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )
    device_models = [device.model for device in device_entries]
    assert sorted(device_models) == sorted(expected_models)


@pytest.mark.parametrize(
    ("attr", "value", "expected_models", "expected_remove_call_count"),
    [
        (
            None,
            None,
            [TEST_HOST_MODEL, TEST_CAM_MODEL, CHIME_MODEL],
            1,
        ),
        (
            "connect_state",
            -1,
            [TEST_HOST_MODEL, TEST_CAM_MODEL],
            0,
        ),
        (
            "remove",
            -1,
            [TEST_HOST_MODEL, TEST_CAM_MODEL],
            1,
        ),
    ],
)
async def test_removing_chime(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    reolink_chime: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    attr: str | None,
    value: Any,
    expected_models: list[str],
    expected_remove_call_count: int,
) -> None:
    """Test removing a chime."""
    reolink_host.channels = [0]
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    # setup CH 0 and NVR switch entities/device
    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    device_entries = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )
    device_models = [device.model for device in device_entries]
    assert sorted(device_models) == sorted(
        [TEST_HOST_MODEL, TEST_CAM_MODEL, CHIME_MODEL]
    )

    if attr == "remove":

        async def test_remove_chime(*args, **key_args):
            """Remove chime."""
            reolink_chime.connect_state = -1

        reolink_chime.remove = AsyncMock(side_effect=test_remove_chime)
    elif attr is not None:
        setattr(reolink_chime, attr, value)

    # Try to remove the device after 'disconnecting' a chime.
    expected_success = CHIME_MODEL not in expected_models
    for device in device_entries:
        if device.model == CHIME_MODEL:
            response = await client.remove_device(device.id)
            assert response["success"] == expected_success
            assert reolink_chime.remove.call_count == expected_remove_call_count

    device_entries = dr.async_entries_for_config_entry(
        device_registry, config_entry.entry_id
    )
    device_models = [device.model for device in device_entries]
    assert sorted(device_models) == sorted(expected_models)


async def test_remove_config_entry_device_rejects_child_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test removing an unexpected child device is rejected."""
    reolink_host.channels = [0]
    assert await async_setup_component(hass, "config", {})
    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    parent_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "test_parent_device")},
    )
    child_device = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "test_child_device")},
        parent_device_id=parent_device.id,
    )

    client = await hass_ws_client(hass)
    response = await client.remove_device(child_device.id)
    assert not response["success"]
    assert (
        response["error"]["message"]
        == "Failed to remove device entry, rejected by integration"
    )
    assert device_registry.async_get(child_device.id)


@pytest.mark.parametrize(
    (
        "support_uid",
        "id_prefix",
        "cam_id",
    ),
    [
        (
            True,
            TEST_UID,
            TEST_UID_CAM,
        ),
        (
            False,
            TEST_MAC,
            "ch0",
        ),
    ],
)
async def test_via_device_id_chain(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    reolink_chime: MagicMock,
    device_registry: dr.DeviceRegistry,
    support_uid: bool,
    id_prefix: str,
    cam_id: str,
) -> None:
    """Test the host -> camera -> chime devices are linked via via_device_id."""

    def mock_supported(ch, capability, sub_channel=None):
        if capability == "UID":
            return support_uid
        return True

    reolink_host.supported = mock_supported

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    host_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, id_prefix), config_entry.entry_id
    )
    assert host_device is not None

    camera_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{id_prefix}_{cam_id}"), config_entry.entry_id
    )
    assert camera_device is not None
    assert camera_device.via_device_id == host_device.id

    chime_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{id_prefix}_chime{reolink_chime.dev_id}"), config_entry.entry_id
    )
    assert chime_device is not None
    assert chime_device.via_device_id == camera_device.id


@pytest.mark.parametrize(
    (
        "original_id",
        "new_id",
        "original_dev_id",
        "new_dev_id",
        "domain",
        "support_uid",
        "support_ch_uid",
    ),
    [
        (
            f"{TEST_MAC}_firmware",
            f"{TEST_UID}_firmware",
            f"{TEST_MAC}",
            f"{TEST_UID}",
            Platform.UPDATE,
            True,
            False,
        ),
        (
            f"{TEST_MAC}_0_record_audio",
            f"{TEST_UID}_0_record_audio",
            f"{TEST_MAC}_ch0",
            f"{TEST_UID}_ch0",
            Platform.SWITCH,
            True,
            False,
        ),
        (
            f"{TEST_MAC}_chime123456789_play_ringtone",
            f"{TEST_UID}_chime123456789_play_ringtone",
            f"{TEST_MAC}_chime123456789",
            f"{TEST_UID}_chime123456789",
            Platform.SELECT,
            True,
            False,
        ),
        (
            f"{TEST_MAC}_0_record_audio",
            f"{TEST_MAC}_{TEST_UID_CAM}_record_audio",
            f"{TEST_MAC}_ch0",
            f"{TEST_MAC}_{TEST_UID_CAM}",
            Platform.SWITCH,
            False,
            True,
        ),
        (
            f"{TEST_MAC}_0_record_audio",
            f"{TEST_UID}_{TEST_UID_CAM}_record_audio",
            f"{TEST_MAC}_ch0",
            f"{TEST_UID}_{TEST_UID_CAM}",
            Platform.SWITCH,
            True,
            True,
        ),
        (
            f"{TEST_UID}_0_record_audio",
            f"{TEST_UID}_{TEST_UID_CAM}_record_audio",
            f"{TEST_UID}_ch0",
            f"{TEST_UID}_{TEST_UID_CAM}",
            Platform.SWITCH,
            True,
            True,
        ),
        (
            f"{TEST_UID}_unexpected",
            f"{TEST_UID}_unexpected",
            f"{TEST_UID}_{TEST_UID_CAM}",
            f"{TEST_UID}_{TEST_UID_CAM}",
            Platform.SWITCH,
            True,
            True,
        ),
    ],
)
async def test_migrate_entity_ids(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    original_id: str,
    new_id: str,
    original_dev_id: str,
    new_dev_id: str,
    domain: Platform,
    support_uid: bool,
    support_ch_uid: bool,
) -> None:
    """Test entity ids that need to be migrated."""

    def mock_supported(ch, capability, sub_channel=None):
        if capability == "UID" and ch is None:
            return support_uid
        if capability == "UID":
            return support_ch_uid
        return True

    reolink_host.channels = [0]
    reolink_host.supported = mock_supported

    dev_entry = device_registry.async_get_or_create(
        identifiers={(DOMAIN, original_dev_id)},
        config_entry_id=config_entry.entry_id,
        disabled_by=None,
    )

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=original_id,
        config_entry=config_entry,
        suggested_object_id=original_id,
        disabled_by=None,
        device_id=dev_entry.id,
    )

    assert entity_registry.async_get_entity_id(domain, DOMAIN, original_id)
    if original_id != new_id:
        assert entity_registry.async_get_entity_id(domain, DOMAIN, new_id) is None

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, original_dev_id), config_entry.entry_id
    )
    if new_dev_id != original_dev_id:
        assert (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, new_dev_id), config_entry.entry_id
            )
            is None
        )

    # setup CH 0 and host entities/device
    with patch("homeassistant.components.reolink.PLATFORMS", [domain]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    if original_id != new_id:
        assert entity_registry.async_get_entity_id(domain, DOMAIN, original_id) is None
    assert entity_registry.async_get_entity_id(domain, DOMAIN, new_id)

    if new_dev_id != original_dev_id:
        assert (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, original_dev_id), config_entry.entry_id
            )
            is None
        )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, new_dev_id), config_entry.entry_id
    )


async def test_migrate_entity_id_zoom(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entity ids that need to be migrated."""
    domain = Platform.NUMBER
    original_id = f"{TEST_UID}_0_zoom"
    new_id = f"{TEST_UID}_1_zoom"

    def mock_supported(ch, capability, sub_channel=None, any_sub=False):
        if capability == "UID" and ch is None:
            return True
        if capability == "UID":
            return False
        if capability in ["zoom_basic", "zoom"] and ch == 0:
            return False
        return True

    reolink_host.channels = [0]
    reolink_host.stream_channels = [0, 1]
    reolink_host.is_dual_lens = True
    reolink_host.supported = mock_supported

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=new_id,
        config_entry=config_entry,
        suggested_object_id=new_id,
        disabled_by=None,
        original_name="NEEDS_REMOVAL",
    )

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=f"{TEST_UID}_0_zoom",
        config_entry=config_entry,
        suggested_object_id=original_id,
        disabled_by=None,
        original_name="Zoom",
    )

    entity_registry.async_get_or_create(
        domain=Platform.UPDATE,
        platform=DOMAIN,
        unique_id=f"{TEST_UID}_firmware",
        config_entry=config_entry,
        suggested_object_id=f"{TEST_UID}_firmware",
        disabled_by=None,
    )

    assert entity_registry.async_get_entity_id(domain, DOMAIN, original_id)
    entity_id = entity_registry.async_get_entity_id(domain, DOMAIN, new_id)
    assert entity_registry.async_get(entity_id).original_name == "NEEDS_REMOVAL"

    # setup CH 0 and host entities/device
    with patch("homeassistant.components.reolink.PLATFORMS", [domain]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(domain, DOMAIN, original_id) is None
    entity_id = entity_registry.async_get_entity_id(domain, DOMAIN, new_id)
    assert entity_registry.async_get(entity_id).original_name == "Zoom"


@pytest.mark.parametrize(
    ("host_id", "ch_id", "is_nvr"),
    [
        (TEST_UID, "0", False),
        (TEST_UID, TEST_UID_CAM, True),
        (TEST_MAC, "0", False),
    ],
)
@pytest.mark.parametrize(
    ("domain", "key", "migrated_capability", "sub_ch"),
    [
        (Platform.BINARY_SENSOR, "motion", "motion_detection", 1),
        (Platform.BINARY_SENSOR, "crossline_person_1", "ai_crossline", 0),
        (Platform.NUMBER, "crossline_sensitivity_1", "ai_crossline", 0),
        (Platform.CAMERA, "sub", "stream", 0),
        (Platform.CAMERA, "snapshots", "snapshot", 0),
    ],
)
async def test_migrate_entity_id_sub_channel(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    entity_registry: er.EntityRegistry,
    host_id: str,
    ch_id: str,
    is_nvr: bool,
    domain: Platform,
    key: str,
    migrated_capability: str,
    sub_ch: int,
) -> None:
    """Test entity ids that need to be migrated to a sub channel."""
    original_id = f"{host_id}_{ch_id}_{key}"
    duplicate_id = f"{host_id}_{ch_id}_sub{sub_ch:02d}_{key}"
    new_id = f"{TEST_UID}_{ch_id}_sub{sub_ch:02d}_{key}"
    original_unchanged_id = f"{host_id}_{ch_id}_person"
    unchanged_id = f"{TEST_UID}_{ch_id}_person"

    def mock_supported(ch, capability, sub_channel=None, any_sub=False):
        if capability == "UID" and ch is not None:
            return is_nvr
        if any_sub:
            return True
        if capability == migrated_capability:
            return sub_channel == sub_ch
        if capability in ("main", "sub"):
            return True
        return sub_channel is None

    reolink_host.is_nvr = is_nvr
    reolink_host.sub_channels.return_value = {None, sub_ch}
    reolink_host.supported = mock_supported

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=duplicate_id,
        config_entry=config_entry,
        suggested_object_id=duplicate_id,
        disabled_by=None,
        original_name="NEEDS_REMOVAL",
    )

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=original_id,
        config_entry=config_entry,
        suggested_object_id=original_id,
        disabled_by=None,
        original_name="Motion",
    )

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=original_unchanged_id,
        config_entry=config_entry,
        suggested_object_id=original_unchanged_id,
        disabled_by=None,
    )

    original_entity_id = entity_registry.async_get_entity_id(
        domain, DOMAIN, original_id
    )
    assert original_entity_id
    entity_id = entity_registry.async_get_entity_id(domain, DOMAIN, duplicate_id)
    assert entity_registry.async_get(entity_id).original_name == "NEEDS_REMOVAL"

    with patch("homeassistant.components.reolink.PLATFORMS", [domain]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(domain, DOMAIN, original_id) is None
    entity_id = entity_registry.async_get_entity_id(domain, DOMAIN, new_id)
    assert entity_id == original_entity_id
    assert hass.states.get(entity_id) is not None
    assert entity_registry.async_get_entity_id(domain, DOMAIN, unchanged_id)


@pytest.mark.parametrize("removed_key", ["autotrack_snapshots_sub", "ext"])
async def test_migrate_remove_sub_channel_camera_entity(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    entity_registry: er.EntityRegistry,
    removed_key: str,
) -> None:
    """Test no longer supported camera entities are removed for sub channel cameras."""
    domain = Platform.CAMERA
    removed_id = f"{TEST_UID}_{TEST_UID_CAM}_{removed_key}"
    unchanged_id = f"{TEST_UID}_{TEST_UID_CAM}_autotrack_sub"

    def mock_supported(ch, capability, sub_channel=None, any_sub=False):
        if capability in ("stream", "snapshot"):
            return sub_channel == 0
        if capability.startswith("autotrack") or capability == "ext_stream":
            return False
        return sub_channel is None

    reolink_host.sub_channels.return_value = {None, 0}
    reolink_host.supported = mock_supported

    for unique_id in (removed_id, unchanged_id):
        entity_registry.async_get_or_create(
            domain=domain,
            platform=DOMAIN,
            unique_id=unique_id,
            config_entry=config_entry,
            suggested_object_id=unique_id,
            disabled_by=None,
        )

    with patch("homeassistant.components.reolink.PLATFORMS", [domain]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(domain, DOMAIN, removed_id) is None
    assert entity_registry.async_get_entity_id(domain, DOMAIN, unchanged_id)


async def test_migrate_with_already_existing_device(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device ids that need to be migrated while the new ids already exist."""
    original_dev_id = f"{TEST_MAC}_ch0"
    new_dev_id = f"{TEST_UID}_{TEST_UID_CAM}"
    domain = Platform.SWITCH

    def mock_supported(ch, capability, sub_channel=None):
        if capability == "UID" and ch is None:
            return True
        if capability == "UID":
            return True
        return True

    reolink_host.channels = [0]
    reolink_host.supported = mock_supported

    device_registry.async_get_or_create(
        identifiers={(DOMAIN, new_dev_id)},
        config_entry_id=config_entry.entry_id,
        disabled_by=None,
    )

    device_registry.async_get_or_create(
        identifiers={(DOMAIN, original_dev_id)},
        config_entry_id=config_entry.entry_id,
        disabled_by=None,
    )

    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, original_dev_id), config_entry.entry_id
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, new_dev_id), config_entry.entry_id
    )

    # setup CH 0 and host entities/device
    with patch("homeassistant.components.reolink.PLATFORMS", [domain]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, original_dev_id), config_entry.entry_id
        )
        is None
    )
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, new_dev_id), config_entry.entry_id
    )


@pytest.mark.parametrize(
    "original_id",
    [
        f"{TEST_MAC}_{TEST_UID_CAM}_record_audio",
        f"{TEST_UID}_0_record_audio",
    ],
)
async def test_migrate_with_already_existing_entity(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    original_id: str,
) -> None:
    """Test entity ids that need to be migrated while the new ids already exist."""
    new_id = f"{TEST_UID}_{TEST_UID_CAM}_record_audio"
    dev_id = f"{TEST_UID}_{TEST_UID_CAM}"
    domain = Platform.SWITCH

    def mock_supported(ch, capability, sub_channel=None):
        if capability == "UID" and ch is None:
            return True
        if capability == "UID":
            return True
        return True

    reolink_host.channels = [0]
    reolink_host.supported = mock_supported

    dev_entry = device_registry.async_get_or_create(
        identifiers={(DOMAIN, dev_id)},
        config_entry_id=config_entry.entry_id,
        disabled_by=None,
    )

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=new_id,
        config_entry=config_entry,
        suggested_object_id=new_id,
        disabled_by=None,
        device_id=dev_entry.id,
    )

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=original_id,
        config_entry=config_entry,
        suggested_object_id=original_id,
        disabled_by=None,
        device_id=dev_entry.id,
    )

    assert entity_registry.async_get_entity_id(domain, DOMAIN, original_id)
    assert entity_registry.async_get_entity_id(domain, DOMAIN, new_id)

    # setup CH 0 and host entities/device
    with patch("homeassistant.components.reolink.PLATFORMS", [domain]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(domain, DOMAIN, original_id) is None
    assert entity_registry.async_get_entity_id(domain, DOMAIN, new_id)


async def test_cleanup_mac_connection(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test cleanup of the MAC of a IPC which was set to the MAC of the host."""
    reolink_host.channels = [0]
    reolink_host.baichuan.mac_address.return_value = None
    entity_id = f"{TEST_UID}_{TEST_UID_CAM}_record_audio"
    dev_id = f"{TEST_UID}_{TEST_UID_CAM}"
    domain = Platform.SWITCH

    dev_entry = device_registry.async_get_or_create(
        identifiers={(DOMAIN, dev_id), ("OTHER_INTEGRATION", "SOME_ID")},
        connections={(CONNECTION_NETWORK_MAC, TEST_MAC)},
        config_entry_id=config_entry.entry_id,
        disabled_by=None,
    )

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=entity_id,
        config_entry=config_entry,
        suggested_object_id=entity_id,
        disabled_by=None,
        device_id=dev_entry.id,
    )

    assert entity_registry.async_get_entity_id(domain, DOMAIN, entity_id)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, dev_id), config_entry.entry_id
    )
    assert device
    assert device.connections == {(CONNECTION_NETWORK_MAC, TEST_MAC)}

    # setup CH 0 and host entities/device
    with patch("homeassistant.components.reolink.PLATFORMS", [domain]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(domain, DOMAIN, entity_id)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, dev_id), config_entry.entry_id
    )
    assert device
    assert device.connections == set()


async def test_cleanup_combined_with_NVR(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test cleanup when IPC camera was combined with NVR device."""
    reolink_host.channels = [0]
    reolink_host.baichuan.mac_address.return_value = None
    entity_id = f"{TEST_UID}_{TEST_UID_CAM}_record_audio"
    dev_id = f"{TEST_UID}_{TEST_UID_CAM}"
    domain = Platform.SWITCH
    start_identifiers = {
        (DOMAIN, dev_id),
        (DOMAIN, TEST_UID),
        ("OTHER_INTEGRATION", "SOME_ID"),
    }

    dev_entry = device_registry.async_get_or_create(
        identifiers=start_identifiers,
        connections={(CONNECTION_NETWORK_MAC, TEST_MAC)},
        config_entry_id=config_entry.entry_id,
        disabled_by=None,
    )

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=entity_id,
        config_entry=config_entry,
        suggested_object_id=entity_id,
        disabled_by=None,
        device_id=dev_entry.id,
    )

    assert entity_registry.async_get_entity_id(domain, DOMAIN, entity_id)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, dev_id), config_entry.entry_id
    )
    assert device
    assert device.identifiers == start_identifiers

    # setup CH 0 and host entities/device
    with patch("homeassistant.components.reolink.PLATFORMS", [domain]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(domain, DOMAIN, entity_id)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, dev_id), config_entry.entry_id
    )
    assert device
    assert device.identifiers == {(DOMAIN, dev_id)}
    host_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_UID), config_entry.entry_id
    )
    assert host_device
    assert host_device.identifiers == {
        (DOMAIN, TEST_UID),
        ("OTHER_INTEGRATION", "SOME_ID"),
    }


async def test_cleanup_hub_and_direct_connection(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test cleanup when IPC was connected directly and via NVR."""
    reolink_host.channels = [0]
    entity_id = f"{TEST_UID}_{TEST_UID_CAM}_record_audio"
    dev_id = f"{TEST_UID}_{TEST_UID_CAM}"
    domain = Platform.SWITCH
    start_identifiers = {
        (DOMAIN, dev_id),  # IPC camera through hub
        (DOMAIN, TEST_UID_CAM),  # directly connected IPC camera
        ("OTHER_INTEGRATION", "SOME_ID"),
    }

    dev_entry = device_registry.async_get_or_create(
        identifiers=start_identifiers,
        connections={(CONNECTION_NETWORK_MAC, TEST_MAC_CAM)},
        config_entry_id=config_entry.entry_id,
        disabled_by=None,
    )

    entity_registry.async_get_or_create(
        domain=domain,
        platform=DOMAIN,
        unique_id=entity_id,
        config_entry=config_entry,
        suggested_object_id=entity_id,
        disabled_by=None,
        device_id=dev_entry.id,
    )

    assert entity_registry.async_get_entity_id(domain, DOMAIN, entity_id)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, dev_id), config_entry.entry_id
    )
    assert device
    assert device.identifiers == start_identifiers

    # setup CH 0 and host entities/device
    with patch("homeassistant.components.reolink.PLATFORMS", [domain]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(domain, DOMAIN, entity_id)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, dev_id), config_entry.entry_id
    )
    assert device
    assert device.identifiers == start_identifiers


async def test_no_repair_issue(
    hass: HomeAssistant, config_entry: MockConfigEntry, issue_registry: ir.IssueRegistry
) -> None:
    """Test no repairs issue is raised when http local url is used."""
    await async_process_ha_core_config(
        hass, {"country": "GB", "internal_url": "http://test_homeassistant_address"}
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    for issue_id in (
        "https_webhook",
        "webhook_url",
        "enable_port",
        "firmware_update_host",
        "ssl",
    ):
        assert (DOMAIN, f"{issue_id}_{config_entry.entry_id}") not in (
            issue_registry.issues
        )


async def test_https_repair_issue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repairs issue is raised when https local url is used."""
    reolink_host.get_states = test_wait
    await async_process_ha_core_config(
        hass, {"country": "GB", "internal_url": "https://test_homeassistant_address"}
    )

    with (
        patch("homeassistant.components.reolink.host.FIRST_ONVIF_TIMEOUT", new=0),
        patch(
            "homeassistant.components.reolink.host.FIRST_ONVIF_LONG_POLL_TIMEOUT", new=0
        ),
        patch(
            "homeassistant.components.reolink.host.ReolinkHost._async_long_polling",
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"https_webhook_{config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id
    assert issue.translation_placeholders["name"] == TEST_NVR_NAME


async def test_ssl_repair_issue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repairs issue is raised when global ssl certificate is used."""
    reolink_host.get_states = test_wait
    assert await async_setup_component(hass, "webhook", {})
    hass.config.api.use_ssl = True

    await async_process_ha_core_config(
        hass, {"country": "GB", "internal_url": "http://test_homeassistant_address"}
    )

    with (
        patch("homeassistant.components.reolink.host.FIRST_ONVIF_TIMEOUT", new=0),
        patch(
            "homeassistant.components.reolink.host.FIRST_ONVIF_LONG_POLL_TIMEOUT", new=0
        ),
        patch(
            "homeassistant.components.reolink.host.ReolinkHost._async_long_polling",
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, f"ssl_{config_entry.entry_id}")
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id
    assert issue.translation_placeholders["name"] == TEST_NVR_NAME


@pytest.mark.parametrize("protocol", ["rtsp", "rtmp"])
async def test_port_repair_issue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    protocol: str,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repairs issue is raised when auto enable of ports fails."""
    reolink_host.set_net_port.side_effect = ReolinkError("Test error")
    reolink_host.onvif_enabled = False
    reolink_host.rtsp_enabled = False
    reolink_host.rtmp_enabled = False
    reolink_host.protocol = protocol
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"enable_port_{config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id


async def test_webhook_repair_issue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test repairs issue is raised when the webhook url is unreachable."""
    reolink_host.get_states = test_wait
    with (
        patch("homeassistant.components.reolink.host.FIRST_ONVIF_TIMEOUT", new=0),
        patch(
            "homeassistant.components.reolink.host.FIRST_ONVIF_LONG_POLL_TIMEOUT", new=0
        ),
        patch(
            "homeassistant.components.reolink.host.ReolinkHost._async_long_polling",
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"webhook_url_{config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id


async def test_firmware_repair_issue(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test firmware issue is raised when too old firmware is used."""
    reolink_host.camera_sw_version_update_required.return_value = True
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"firmware_update_host_{config_entry.entry_id}"
    )
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id


async def test_firmware_repair_issue_per_entry(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reolink_host_class: MagicMock,
    reolink_host: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test each host gets its own firmware issue, removed with its entry."""
    reolink_host.camera_sw_version_update_required.return_value = True
    reolink_host_2 = MagicMock()
    _init_host_mock(reolink_host_2)
    reolink_host_2.mac_address = TEST_MAC2
    reolink_host_2.uid = TEST_UID2
    reolink_host_2.camera_sw_version_update_required.return_value = True
    reolink_host_class.side_effect = lambda host, *args, **kwargs: (
        reolink_host_2 if host == TEST_HOST2 else reolink_host
    )
    config_entry_2 = MockConfigEntry(
        domain=DOMAIN,
        unique_id=format_mac(TEST_MAC2),
        data={**config_entry.data, CONF_HOST: TEST_HOST2, CONF_UID: TEST_UID2},
        options=config_entry.options,
        title="Second NVR",
    )
    config_entry_2.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry_2.state is ConfigEntryState.LOADED

    issue_id_1 = f"firmware_update_host_{config_entry.entry_id}"
    issue_id_2 = f"firmware_update_host_{config_entry_2.entry_id}"
    issue_1 = issue_registry.async_get_issue(DOMAIN, issue_id_1)
    issue_2 = issue_registry.async_get_issue(DOMAIN, issue_id_2)
    assert issue_1 is not None
    assert issue_1.config_entry_id == config_entry.entry_id
    assert issue_2 is not None
    assert issue_2.config_entry_id == config_entry_2.entry_id

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id_1) is None
    assert issue_registry.async_get_issue(DOMAIN, issue_id_2) is not None


async def test_password_too_long_repair_issue(
    hass: HomeAssistant,
    reolink_host: MagicMock,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test password too long issue is raised."""
    reolink_host.valid_password.return_value = False
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=format_mac(TEST_MAC),
        data={
            CONF_HOST: TEST_HOST,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: "too_longgggggggggggggggggggggggggggggggggggggggggggggggggg",
            CONF_PORT: TEST_PORT,
            CONF_USE_HTTPS: TEST_USE_HTTPS,
            CONF_SUPPORTS_PRIVACY_MODE: TEST_PRIVACY,
        },
        options={
            CONF_PROTOCOL: DEFAULT_PROTOCOL,
        },
        title=TEST_NVR_NAME,
    )
    config_entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue_id = f"password_too_long_{config_entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.config_entry_id == config_entry.entry_id

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_new_device_discovered(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test the entry is reloaded when a new camera or chime is detected."""
    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert reolink_host.logout.call_count == 0
    reolink_host.new_devices = True

    freezer.tick(DEVICE_UPDATE_INTERVAL_MIN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert reolink_host.logout.call_count == 1


async def test_port_changed(
    hass: HomeAssistant,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test config_entry port update when it has changed during initial login."""
    assert config_entry.data[CONF_PORT] == TEST_PORT
    reolink_host.port = 4567

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.data[CONF_PORT] == 4567


async def test_baichuan_port_changed(
    hass: HomeAssistant,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test baichuan port update when changed during initial login."""
    assert config_entry.data[CONF_BC_PORT] == TEST_BC_PORT
    reolink_host.baichuan.port = 8901

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.data[CONF_BC_PORT] == 8901


async def test_uid_changed(
    hass: HomeAssistant,
    reolink_host: MagicMock,
) -> None:
    """Test the addition of the UID to the config entry when not initially present."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=format_mac(TEST_MAC),
        data={
            CONF_HOST: TEST_HOST,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_PORT: TEST_PORT,
            CONF_USE_HTTPS: TEST_USE_HTTPS,
            CONF_BC_PORT: TEST_BC_PORT,
            CONF_BC_CONNECT: TEST_BC_CON,
            CONF_BC_ONLY: False,
        },
        options={
            CONF_PROTOCOL: DEFAULT_PROTOCOL,
        },
        title=TEST_NVR_NAME,
    )
    config_entry.add_to_hass(hass)

    assert CONF_UID not in config_entry.data

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.data[CONF_UID] == TEST_UID


async def test_uid_changed_error(
    hass: HomeAssistant,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test a change of the UID is not accepted and results in an error during init."""
    assert config_entry.data[CONF_UID] == TEST_UID
    reolink_host.uid = "SOME2OTHER89UID4"

    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.data[CONF_UID] == TEST_UID


async def test_privacy_mode_on(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test successful setup even when privacy mode is turned on."""
    reolink_host.baichuan.privacy_mode.return_value = True
    reolink_host.get_states = AsyncMock(side_effect=LoginPrivacyModeError("Test error"))

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED


async def test_LoginPrivacyModeError(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test normal update when get_states returns a LoginPrivacyModeError."""
    reolink_host.baichuan.privacy_mode.return_value = False
    reolink_host.get_states = AsyncMock(side_effect=LoginPrivacyModeError("Test error"))

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    reolink_host.baichuan.check_subscribe_events.reset_mock()
    assert reolink_host.baichuan.check_subscribe_events.call_count == 0

    freezer.tick(DEVICE_UPDATE_INTERVAL_MIN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert reolink_host.baichuan.check_subscribe_events.call_count >= 1


async def test_privacy_mode_change_callback(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
) -> None:
    """Test privacy mode changed callback."""

    class callback_mock_class:
        callback_func = None

        def register_callback(
            self, callback_id: str, callback: Callable[[], None], *args, **key_args
        ) -> None:
            if callback_id == "privacy_mode_change_623":
                self.callback_func = callback

    callback_mock = callback_mock_class()

    reolink_host.model = TEST_HOST_MODEL
    reolink_host.baichuan.events_active = True
    reolink_host.baichuan.subscribe_events.reset_mock(side_effect=True)
    reolink_host.baichuan.register_callback = callback_mock.register_callback
    reolink_host.baichuan.privacy_mode.return_value = True
    reolink_host.audio_record.return_value = True

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = f"{Platform.SWITCH}.{TEST_CAM_NAME}_record_audio"
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # simulate a TCP push callback signaling a privacy mode change
    reolink_host.baichuan.privacy_mode.return_value = False
    assert callback_mock.callback_func is not None
    callback_mock.callback_func()

    # check that a coordinator update was scheduled.
    reolink_host.get_states.reset_mock()
    assert reolink_host.get_states.call_count == 0

    freezer.tick(5)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert reolink_host.get_states.call_count >= 1
    assert hass.states.get(entity_id).state == STATE_ON

    # test cleanup during unloading, first reset to privacy mode ON
    reolink_host.baichuan.privacy_mode.return_value = True
    callback_mock.callback_func()
    freezer.tick(5)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    # now fire the callback again, but unload before refresh took place
    reolink_host.baichuan.privacy_mode.return_value = False
    callback_mock.callback_func()
    await hass.async_block_till_done()

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_camera_wake_callback(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    reolink_host: MagicMock,
) -> None:
    """Test camera wake callback."""

    class callback_mock_class:
        callback_func = None

        def register_callback(
            self, callback_id: str, callback: Callable[[], None], *args, **key_args
        ) -> None:
            if callback_id == "camera_0_wake":
                self.callback_func = callback

    callback_mock = callback_mock_class()

    reolink_host.model = TEST_HOST_MODEL
    reolink_host.baichuan.events_active = True
    reolink_host.baichuan.subscribe_events.reset_mock(side_effect=True)
    reolink_host.baichuan.register_callback = callback_mock.register_callback
    reolink_host.sleeping.return_value = True
    reolink_host.audio_record.return_value = True

    with (
        patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]),
        patch(
            "homeassistant.components.reolink.host.time_now",
            return_value=BATTERY_ALL_WAKE_UPDATE_INTERVAL,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = f"{Platform.SWITCH}.{TEST_CAM_NAME}_record_audio"
    assert hass.states.get(entity_id).state == STATE_ON

    reolink_host.sleeping.return_value = False
    reolink_host.get_states.reset_mock()
    assert reolink_host.get_states.call_count == 0

    # simulate a TCP push callback signaling the battery camera woke up
    reolink_host.audio_record.return_value = False
    assert callback_mock.callback_func is not None
    with (
        patch(
            "homeassistant.components.reolink.host.time_now",
            return_value=BATTERY_ALL_WAKE_UPDATE_INTERVAL
            + BATTERY_PASSIVE_WAKE_UPDATE_INTERVAL
            + 5,
        ),
        patch(
            "homeassistant.components.reolink.time_now",
            return_value=BATTERY_ALL_WAKE_UPDATE_INTERVAL
            + BATTERY_PASSIVE_WAKE_UPDATE_INTERVAL
            + 5,
        ),
    ):
        callback_mock.callback_func()
        await hass.async_block_till_done()

    # check that a coordinator update was scheduled.
    assert reolink_host.get_states.call_count >= 1
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.parametrize(("seconds", "call_count"), [(10, 1), (3600, 0)])
async def test_firmware_update_delay(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    reolink_host: MagicMock,
    seconds: int,
    call_count: int,
) -> None:
    """Test delay of firmware update check."""
    now = dt_util.utcnow()
    check_delay = (
        now
        + timedelta(seconds=seconds)
        - now.replace(hour=0, minute=0, second=0, microsecond=0)
    ).total_seconds()

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=format_mac(TEST_MAC),
        data={
            CONF_HOST: TEST_HOST,
            CONF_USERNAME: TEST_USERNAME,
            CONF_PASSWORD: TEST_PASSWORD,
            CONF_PORT: TEST_PORT,
            CONF_USE_HTTPS: TEST_USE_HTTPS,
            CONF_SUPPORTS_PRIVACY_MODE: TEST_PRIVACY,
            CONF_BC_PORT: TEST_BC_PORT,
            CONF_BC_ONLY: False,
            CONF_FIRMWARE_CHECK_TIME: check_delay,
        },
        options={
            CONF_PROTOCOL: DEFAULT_PROTOCOL,
        },
        title=TEST_NVR_NAME,
    )
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert reolink_host.check_new_firmware.call_count == call_count


async def test_baichaun_only(
    hass: HomeAssistant,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test initializing a baichuan only device."""
    reolink_host.baichuan_only = True

    with patch("homeassistant.components.reolink.PLATFORMS", [Platform.SWITCH]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_remove(
    hass: HomeAssistant,
    reolink_host: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Test removing of the reolink integration."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_remove(config_entry.entry_id)
