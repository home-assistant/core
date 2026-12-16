"""Tests for Shelly update platform."""

from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

from aioshelly.const import MODEL_BLU_GATEWAY_G3, MODEL_PLUS_2PM
from aioshelly.exceptions import DeviceConnectionError, InvalidAuthError, RpcCallError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, mock_restore_cache
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.shelly.const import (
    BLU_TRV_UPDATE_CHECK_INTERVAL,
    DOMAIN,
    GEN1_RELEASE_URL,
    GEN2_BETA_RELEASE_URL,
    GEN2_RELEASE_URL,
)
from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateEntityFeature,
    UpdateEntityStateAttribute,
    UpdateService,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceRegistry
from homeassistant.helpers.entity_registry import EntityRegistry

from . import (
    init_integration,
    inject_rpc_device_event,
    mock_rest_update,
    patch_platforms,
    register_device,
    register_entity,
)
from .conftest import MOCK_BLU_TRV_AVAILABLE_FIRMWARE


@pytest.fixture(autouse=True)
def fixture_platforms():
    """Limit platforms under test."""
    with patch_platforms([Platform.UPDATE]):
        yield


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_block_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block device update entity."""
    entity_id = "update.test_name_firmware"
    monkeypatch.setitem(mock_block_device.status["update"], "old_version", "1.0.0")
    monkeypatch.setitem(mock_block_device.status["update"], "new_version", "2.0.0")
    monkeypatch.setitem(mock_block_device.status, "cloud", {"connected": False})
    await init_integration(hass, 1)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2.0.0"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
    )

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert mock_block_device.trigger_ota_update.call_count == 1

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2.0.0"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] == GEN1_RELEASE_URL

    monkeypatch.setitem(mock_block_device.status["update"], "old_version", "2.0.0")
    await mock_rest_update(hass, freezer)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "2.0.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2.0.0"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-fwupdate"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_block_beta_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block device beta update entity."""
    entity_id = "update.test_name_beta_firmware"
    monkeypatch.setitem(mock_block_device.status["update"], "old_version", "1.0.0")
    monkeypatch.setitem(mock_block_device.status["update"], "new_version", "2.0.0")
    monkeypatch.setitem(mock_block_device.status["update"], "beta_version", "")
    monkeypatch.setitem(mock_block_device.status, "cloud", {"connected": False})
    await init_integration(hass, 1)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    monkeypatch.setitem(
        mock_block_device.status["update"], "beta_version", "2.0.0-beta"
    )
    await mock_rest_update(hass, freezer)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2.0.0-beta"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] is None

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert mock_block_device.trigger_ota_update.call_count == 1

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2.0.0-beta"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    monkeypatch.setitem(mock_block_device.status["update"], "old_version", "2.0.0-beta")
    await mock_rest_update(hass, freezer)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert (
        state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "2.0.0-beta"
    )
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2.0.0-beta"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-fwupdate_beta"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_block_update_connection_error(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test block device update connection error."""
    monkeypatch.setitem(mock_block_device.status["update"], "old_version", "1.0.0")
    monkeypatch.setitem(mock_block_device.status["update"], "new_version", "2.0.0")
    monkeypatch.setattr(
        mock_block_device,
        "trigger_ota_update",
        AsyncMock(side_effect=DeviceConnectionError),
    )
    await init_integration(hass, 1)

    with pytest.raises(
        HomeAssistantError,
        match="Device communication error occurred while triggering"
        " OTA update for Test name",
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: "update.test_name_firmware"},
            blocking=True,
        )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_block_update_auth_error(
    hass: HomeAssistant,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block device update authentication error."""
    monkeypatch.setitem(mock_block_device.status["update"], "old_version", "1.0.0")
    monkeypatch.setitem(mock_block_device.status["update"], "new_version", "2.0.0")
    monkeypatch.setattr(
        mock_block_device,
        "trigger_ota_update",
        AsyncMock(side_effect=InvalidAuthError),
    )
    entry = await init_integration(hass, 1)

    assert entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: "update.test_name_firmware"},
        blocking=True,
    )

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_block_version_compare(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_block_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test block device custom firmware version comparison."""

    STABLE = "20230913-111730/v1.14.0-gcb84623"
    BETA = "20231107-162609/v1.14.1-rc1-g0617c15"

    entity_id_beta = "update.test_name_beta_firmware"
    entity_id_latest = "update.test_name_firmware"
    monkeypatch.setitem(mock_block_device.status["update"], "old_version", STABLE)
    monkeypatch.setitem(mock_block_device.status["update"], "new_version", "")
    monkeypatch.setitem(mock_block_device.status["update"], "beta_version", BETA)
    monkeypatch.setitem(mock_block_device.status, "cloud", {"connected": False})
    await init_integration(hass, 1)

    assert (state := hass.states.get(entity_id_latest))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == STABLE
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == STABLE

    assert (state := hass.states.get(entity_id_beta))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == STABLE
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == BETA

    monkeypatch.setitem(mock_block_device.status["update"], "old_version", BETA)
    monkeypatch.setitem(mock_block_device.status["update"], "new_version", STABLE)
    monkeypatch.setitem(mock_block_device.status["update"], "beta_version", BETA)
    await mock_rest_update(hass, freezer)

    assert (state := hass.states.get(entity_id_latest))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == BETA
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == STABLE

    assert (state := hass.states.get(entity_id_beta))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == BETA
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == BETA


DO_NOT_INTERRUPT_MESSAGE = {
    "severity": "warning",
    "message": (
        "Do not restart, remove power from, or otherwise interrupt the device "
        "while the update is in progress."
    ),
}
MULTI_STEP_UPDATE_MESSAGE = {
    "severity": "warning",
    "message": (
        "This update reorganizes the device memory and can run in two steps. "
        "The device installs the update and restarts, and may come back still "
        "reporting the previous firmware version. About a minute and a half later, "
        "it downloads the update again and restarts once more on the new version. "
        "Do not restart, remove power from, or otherwise interrupt the device until "
        "it reports the new firmware version. If the device comes back on the "
        "previous version and the second step does not start within a few minutes, "
        "start the update again."
    ),
}


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_block_update_release_notes_messages(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_block_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test the release notes messages shown before a block device update."""
    monkeypatch.setitem(mock_block_device.status["update"], "old_version", "1.0.0")
    monkeypatch.setitem(mock_block_device.status["update"], "new_version", "2.0.0")
    await init_integration(hass, 1)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": "update.test_name_firmware"}
    )
    result = await client.receive_json()

    assert result["success"]
    assert result["result"] == {
        "release_notes": None,
        "messages": [DO_NOT_INTERRUPT_MESSAGE],
    }


@pytest.mark.parametrize(
    ("entity_id", "available_updates", "expected_message"),
    [
        pytest.param(
            "update.test_name_firmware",
            {"stable": {"version": "2.2.0"}},
            DO_NOT_INTERRUPT_MESSAGE,
            id="stable",
        ),
        pytest.param(
            "update.test_name_firmware",
            {"stable": {"version": "2.2.0", "nsteps": 1}},
            MULTI_STEP_UPDATE_MESSAGE,
            id="stable_multi_step_first",
        ),
        pytest.param(
            "update.test_name_firmware",
            {"stable": {"version": "2.2.0", "nsteps": 0}},
            MULTI_STEP_UPDATE_MESSAGE,
            id="stable_multi_step_last",
        ),
        pytest.param(
            "update.test_name_firmware",
            {
                "stable": {"version": "2.2.0"},
                "beta": {"version": "2.3.0-beta1", "nsteps": 1},
            },
            DO_NOT_INTERRUPT_MESSAGE,
            id="stable_beta_multi_step",
        ),
        pytest.param(
            "update.test_name_beta_firmware",
            {"beta": {"version": "2.3.0-beta1", "nsteps": 1}},
            MULTI_STEP_UPDATE_MESSAGE,
            id="beta_multi_step",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rpc_update_release_notes_messages(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    entity_id: str,
    available_updates: dict[str, dict[str, str | int]],
    expected_message: dict[str, str],
) -> None:
    """Test the release notes messages shown before a RPC device update."""
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "2.1.1")
    monkeypatch.setitem(
        mock_rpc_device.status["sys"], "available_updates", available_updates
    )
    await init_integration(hass, 2)

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": entity_id}
    )
    result = await client.receive_json()

    assert result["success"]
    assert result["result"] == {
        "release_notes": None,
        "messages": [expected_message],
    }


async def test_rpc_update(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device update entity."""
    entity_id = "update.test_name_firmware"
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "1")
    monkeypatch.setitem(
        mock_rpc_device.status["sys"],
        "available_updates",
        {
            "stable": {"version": "2"},
        },
    )
    await init_integration(hass, 2)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    supported_feat = state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
    assert supported_feat == (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
    )

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert mock_rpc_device.trigger_ota_update.call_count == 1

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] == GEN2_RELEASE_URL

    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "event": "ota_begin",
                    "id": 1,
                    "ts": 1668522399.2,
                }
            ],
            "ts": 1668522399.2,
        },
    )

    assert (state := hass.states.get(entity_id))
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 0

    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "event": "ota_progress",
                    "id": 1,
                    "ts": 1668522399.2,
                    "progress_percent": 50,
                }
            ],
            "ts": 1668522399.2,
        },
    )

    assert (state := hass.states.get(entity_id))
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 50

    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "event": "ota_success",
                    "id": 1,
                    "ts": 1668522399.2,
                }
            ],
            "ts": 1668522399.2,
        },
    )
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "2")
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-sys-fwupdate"


async def test_rpc_update_device_reconnect_without_final_ota_event(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC update progress is cleared when the device reconnects."""
    entity_id = "update.test_name_firmware"
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "1")
    monkeypatch.setitem(
        mock_rpc_device.status["sys"],
        "available_updates",
        {
            "stable": {"version": "2"},
        },
    )
    await init_integration(hass, 2)

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "event": "ota_progress",
                    "id": 1,
                    "ts": 1668522399.2,
                    "progress_percent": 96,
                }
            ],
            "ts": 1668522399.2,
        },
    )

    assert (state := hass.states.get(entity_id))
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 96

    # Device reboots and rolls back without sending ota_success or ota_error
    mock_rpc_device.mock_disconnected()
    await hass.async_block_till_done()
    mock_rpc_device.mock_initialized()
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None


async def test_rpc_lora_update(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device LoRa update entity, idle state."""
    entity_id = "update.test_name_lora_add_on_firmware"
    monkeypatch.setitem(
        mock_rpc_device.status,
        "lora",
        {
            "fw_version": "1",
            "available_updates": {
                "stable": {"version": "2"},
            },
        },
    )
    await init_integration(hass, 2)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] is None
    supported_feat = state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
    assert supported_feat == UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-lora-loraupdate"


async def test_rpc_lora_update_no_update_available(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device LoRa update entity when no update is available."""
    entity_id = "update.test_name_lora_add_on_firmware"
    monkeypatch.setitem(
        mock_rpc_device.status,
        "lora",
        {
            "fw_version": "1",
            "available_updates": {},
        },
    )
    await init_integration(hass, 2)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1"


async def test_rpc_lora_update_in_progress(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device LoRa update entity, install and updating state."""
    entity_id = "update.test_name_lora_add_on_firmware"
    monkeypatch.setitem(
        mock_rpc_device.status,
        "lora",
        {
            "fw_version": "1",
            "available_updates": {
                "stable": {"version": "2"},
            },
        },
    )
    await init_integration(hass, 2)

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert mock_rpc_device.trigger_add_on_ota_update.call_count == 1

    monkeypatch.setitem(
        mock_rpc_device.status["lora"],
        "update",
        {"state": "updating", "progress": 50},
    )
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 50


async def test_rpc_lora_update_success(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device LoRa update entity, update completed."""
    entity_id = "update.test_name_lora_add_on_firmware"
    monkeypatch.setitem(
        mock_rpc_device.status,
        "lora",
        {
            "fw_version": "1",
            "update": {"state": "updating", "progress": 90},
            "available_updates": {
                "stable": {"version": "2"},
            },
        },
    )
    await init_integration(hass, 2)

    assert (state := hass.states.get(entity_id))
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 90

    monkeypatch.setitem(
        mock_rpc_device.status,
        "lora",
        {
            "fw_version": "2",
            "update": {"state": "idle"},
            "available_updates": {
                "stable": {"version": "2"},
            },
        },
    )
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (
            DeviceConnectionError,
            "Device communication error occurred while triggering"
            " OTA update for Test name",
        ),
        (
            RpcCallError(-1, "error"),
            "RPC call error occurred while triggering OTA update for Test name",
        ),
    ],
)
async def test_rpc_lora_update_errors(
    hass: HomeAssistant,
    exc: Exception,
    error: str,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device LoRa update connection/call errors."""
    monkeypatch.setitem(
        mock_rpc_device.status,
        "lora",
        {
            "fw_version": "1",
            "available_updates": {
                "stable": {"version": "2"},
            },
        },
    )
    monkeypatch.setattr(
        mock_rpc_device, "trigger_add_on_ota_update", AsyncMock(side_effect=exc)
    )
    await init_integration(hass, 2)

    with pytest.raises(HomeAssistantError, match=error):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: "update.test_name_lora_add_on_firmware"},
            blocking=True,
        )


async def test_rpc_lora_update_auth_error(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device LoRa update authentication error."""
    monkeypatch.setitem(
        mock_rpc_device.status,
        "lora",
        {
            "fw_version": "1",
            "available_updates": {
                "stable": {"version": "2"},
            },
        },
    )
    monkeypatch.setattr(
        mock_rpc_device,
        "trigger_add_on_ota_update",
        AsyncMock(side_effect=InvalidAuthError),
    )
    entry = await init_integration(hass, 2)

    assert entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: "update.test_name_lora_add_on_firmware"},
        blocking=True,
    )

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH


async def test_rpc_sleeping_update(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC sleeping device update entity."""
    monkeypatch.setattr(mock_rpc_device, "connected", False)
    monkeypatch.setitem(mock_rpc_device.status["sys"], "wakeup_period", 1000)
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "1")
    monkeypatch.setitem(
        mock_rpc_device.status["sys"],
        "available_updates",
        {
            "stable": {"version": "2"},
        },
    )
    entity_id = f"{UPDATE_DOMAIN}.test_name_firmware"
    with patch.object(
        mock_rpc_device,
        "initialize",
        new_callable=AsyncMock,
        side_effect=DeviceConnectionError,
    ):
        await init_integration(hass, 2, sleep_period=1000)

    # Entity should be created when device is online
    assert hass.states.get(entity_id) is None

    # Make device online
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[
        EntityStateAttribute.SUPPORTED_FEATURES
    ] == UpdateEntityFeature(0)
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] == GEN2_RELEASE_URL

    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "2")
    mock_rpc_device.mock_update()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[
        EntityStateAttribute.SUPPORTED_FEATURES
    ] == UpdateEntityFeature(0)

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-sys-fwupdate"


async def test_rpc_restored_sleeping_update(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC restored update entity."""
    entry = await init_integration(hass, 2, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        UPDATE_DOMAIN,
        "test_name_firmware",
        "sys-fwupdate",
        entry,
        device_id=device.id,
    )

    attr = {
        UpdateEntityStateAttribute.INSTALLED_VERSION: "1",
        UpdateEntityStateAttribute.LATEST_VERSION: "2",
    }
    mock_restore_cache(hass, [State(entity_id, STATE_ON, attributes=attr)])
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "2")
    monkeypatch.setitem(mock_rpc_device.status["sys"], "available_updates", {})
    monkeypatch.setattr(mock_rpc_device, "initialized", False)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[
        EntityStateAttribute.SUPPORTED_FEATURES
    ] == UpdateEntityFeature(0)

    # Make device online
    monkeypatch.setattr(mock_rpc_device, "initialized", True)
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    # Mock update
    mock_rpc_device.mock_update()
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[
        EntityStateAttribute.SUPPORTED_FEATURES
    ] == UpdateEntityFeature(0)


async def test_rpc_restored_sleeping_update_no_last_state(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    device_registry: DeviceRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC restored update entity missing last state."""
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "1")
    monkeypatch.setitem(
        mock_rpc_device.status["sys"],
        "available_updates",
        {
            "stable": {"version": "2"},
        },
    )
    entry = await init_integration(hass, 2, sleep_period=1000, skip_setup=True)
    device = register_device(device_registry, entry)
    entity_id = register_entity(
        hass,
        UPDATE_DOMAIN,
        "test_name_firmware",
        "sys-fwupdate",
        entry,
        device_id=device.id,
    )

    monkeypatch.setattr(mock_rpc_device, "initialized", False)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN

    # Make device online
    monkeypatch.setattr(mock_rpc_device, "initialized", True)
    mock_rpc_device.mock_online()
    await hass.async_block_till_done(wait_background_tasks=True)

    # Mock update
    mock_rpc_device.mock_update()
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert state.attributes[
        EntityStateAttribute.SUPPORTED_FEATURES
    ] == UpdateEntityFeature(0)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rpc_beta_update(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device beta update entity."""
    entity_id = "update.test_name_beta_firmware"
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "1")
    monkeypatch.setitem(
        mock_rpc_device.status["sys"],
        "available_updates",
        {
            "stable": {"version": "2"},
            "beta": {"version": ""},
        },
    )
    await init_integration(hass, 2)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    monkeypatch.setitem(
        mock_rpc_device.status["sys"],
        "available_updates",
        {
            "stable": {"version": "2"},
            "beta": {"version": "2b"},
        },
    )
    await mock_rest_update(hass, freezer)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2b"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert (
        state.attributes[UpdateEntityStateAttribute.RELEASE_URL]
        == GEN2_BETA_RELEASE_URL
    )

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "event": "ota_begin",
                    "id": 1,
                    "ts": 1668522399.2,
                }
            ],
            "ts": 1668522399.2,
        },
    )

    assert mock_rpc_device.trigger_ota_update.call_count == 1

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2b"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 0

    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "event": "ota_progress",
                    "id": 1,
                    "ts": 1668522399.2,
                    "progress_percent": 40,
                }
            ],
            "ts": 1668522399.2,
        },
    )

    assert (state := hass.states.get(entity_id))
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is True
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] == 40

    inject_rpc_device_event(
        monkeypatch,
        mock_rpc_device,
        {
            "events": [
                {
                    "event": "ota_success",
                    "id": 1,
                    "ts": 1668522399.2,
                }
            ],
            "ts": 1668522399.2,
        },
    )
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "2b")
    await mock_rest_update(hass, freezer)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "2b"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "2b"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-sys-fwupdate_beta"


@pytest.mark.parametrize(
    ("exc", "error"),
    [
        (
            DeviceConnectionError,
            "Device communication error occurred while triggering"
            " OTA update for Test name",
        ),
        (
            RpcCallError(-1, "error"),
            "RPC call error occurred while triggering OTA update for Test name",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rpc_update_errors(
    hass: HomeAssistant,
    exc: Exception,
    error: str,
    mock_rpc_device: Mock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test RPC device update connection/call errors."""
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "1")
    monkeypatch.setitem(
        mock_rpc_device.status["sys"],
        "available_updates",
        {
            "stable": {"version": "2"},
            "beta": {"version": ""},
        },
    )
    monkeypatch.setattr(
        mock_rpc_device, "trigger_ota_update", AsyncMock(side_effect=exc)
    )
    await init_integration(hass, 2)

    with pytest.raises(HomeAssistantError, match=error):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: "update.test_name_firmware"},
            blocking=True,
        )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_rpc_update_auth_error(
    hass: HomeAssistant,
    mock_rpc_device: Mock,
    entity_registry: EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test RPC device update authentication error."""
    monkeypatch.setitem(mock_rpc_device.shelly, "ver", "1")
    monkeypatch.setitem(
        mock_rpc_device.status["sys"],
        "available_updates",
        {
            "stable": {"version": "2"},
            "beta": {"version": ""},
        },
    )
    monkeypatch.setattr(
        mock_rpc_device,
        "trigger_ota_update",
        AsyncMock(side_effect=InvalidAuthError),
    )
    entry = await init_integration(hass, 2)

    assert entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: "update.test_name_firmware"},
        blocking=True,
    )

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


@pytest.mark.parametrize("model", [MODEL_BLU_GATEWAY_G3, MODEL_PLUS_2PM])
async def test_blu_trv_update(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    entity_registry: EntityRegistry,
    model: str,
) -> None:
    """Test BLU TRV update entity on any device hosting a BLU TRV."""
    entity_id = "update.trv_name_firmware"

    await init_integration(hass, 3, model=model)

    mock_blu_trv.blu_trv_check_for_updates.assert_called_once_with()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v1.2.10"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.3.0"
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
    )

    assert (entry := entity_registry.async_get(entity_id))
    assert entry.unique_id == "123456789ABC-blutrv:200-blutrv_fwupdate"

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_blu_trv.blu_trv_update_firmware.assert_called_once_with(200)
    mock_blu_trv.get_dynamic_components.assert_awaited_once_with()


async def test_blu_trv_update_progress(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test BLU TRV update entity progress reporting."""
    entity_id = "update.trv_name_firmware"
    ota_events = [
        {"component": "bthomedevice:200", "event": "ota_begin", "msg": "Downloading"},
        {
            "component": "bthomedevice:200",
            "event": "ota_progress",
            "msg": "Downloading",
            "progress_percent": 39,
        },
        {
            "component": "bthomedevice:200",
            "event": "ota_progress",
            "msg": "Downloading",
            "progress_percent": 80,
        },
        {
            "component": "bthomedevice:200",
            "event": "ota_progress",
            "msg": "Updating",
            "progress_percent": 0,
        },
        # Event from other BTHome device
        {
            "component": "bthomedevice:201",
            "event": "ota_progress",
            "msg": "Updating",
            "progress_percent": 99,
        },
        {
            "component": "bthomedevice:200",
            "event": "ota_progress",
            "msg": "Updating",
            "progress_percent": 100,
        },
        {"component": "bthomedevice:200", "event": "ota_success", "msg": "Success"},
    ]

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    assert (state := hass.states.get(entity_id))
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    progress: list[tuple[bool, int | None]] = []

    async def _update_firmware(trv_id: int) -> None:
        """Report OTA progress while the call is pending."""
        # The state is published before the first OTA event arrives
        assert (state := hass.states.get(entity_id))
        progress.append(
            (
                state.attributes[UpdateEntityStateAttribute.IN_PROGRESS],
                state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE],
            )
        )
        for event in ota_events:
            inject_rpc_device_event(
                monkeypatch, mock_blu_trv, {"events": [event], "ts": 1789992654.77}
            )
            assert (state := hass.states.get(entity_id))
            progress.append(
                (
                    state.attributes[UpdateEntityStateAttribute.IN_PROGRESS],
                    state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE],
                )
            )

    mock_blu_trv.blu_trv_update_firmware.side_effect = _update_firmware

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert progress == [
        (True, None),
        (True, 0),
        (True, 19),
        (True, 40),
        (True, 50),
        (True, 50),  # Event from other BTHome device should not affect progress
        (True, 100),
        (False, None),
    ]

    assert (state := hass.states.get(entity_id))
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None


async def test_blu_trv_update_refreshes_installed_version(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test BLU TRV update entity re-reads the installed version after OTA."""
    entity_id = "update.trv_name_firmware"

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v1.2.10"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.3.0"

    async def _get_dynamic_components() -> None:
        """Report the new firmware version like the gateway does."""
        monkeypatch.setitem(mock_blu_trv.status["blutrv:200"], "fw_ver", "v1.3.0")

    mock_blu_trv.get_dynamic_components.side_effect = _get_dynamic_components

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_blu_trv.get_dynamic_components.assert_awaited_once_with()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v1.3.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.3.0"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False


@pytest.mark.parametrize("exc", [DeviceConnectionError, RpcCallError(-1, "error")])
async def test_blu_trv_update_refresh_errors(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    exc: Exception,
) -> None:
    """Test a failed status refresh after OTA does not fail the install."""
    entity_id = "update.trv_name_firmware"

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.get_dynamic_components.side_effect = exc

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    mock_blu_trv.blu_trv_update_firmware.assert_called_once_with(200)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v1.2.10"
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False


async def test_blu_trv_update_shared_firmware_check(
    hass: HomeAssistant, mock_blu_trv: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that one firmware check serves every BLU TRV paired with the host."""
    monkeypatch.setitem(mock_blu_trv.status["blutrv:201"], "fw_ver", "v1.2.10")

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.blu_trv_check_for_updates.assert_called_once_with()

    for entity_id in ("update.trv_name_firmware", "update.trv_201_firmware"):
        assert (state := hass.states.get(entity_id))
        assert state.state == STATE_ON
        assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.3.0"


@pytest.mark.parametrize("fw_id", ["20241224-101010/v1.2.10@aabbccdd", "1.11.0"])
async def test_blu_trv_update_no_update_available(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_blu_trv: Mock,
    fw_id: str,
) -> None:
    """Test BLU TRV update entity when no newer firmware is available."""
    entity_id = "update.trv_name_firmware"

    mock_blu_trv.blu_trv_check_for_updates.return_value = fw_id

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v1.2.10"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.2.10"

    mock_blu_trv.blu_trv_check_for_updates.return_value = (
        MOCK_BLU_TRV_AVAILABLE_FIRMWARE
    )

    freezer.tick(timedelta(seconds=BLU_TRV_UPDATE_CHECK_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.3.0"


@pytest.mark.parametrize("exc", [DeviceConnectionError, RpcCallError(-1, "error")])
async def test_blu_trv_update_check_errors(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_blu_trv: Mock,
    exc: Exception,
) -> None:
    """Test BLU TRV update entity when checking for updates fails."""
    entity_id = "update.trv_name_firmware"

    mock_blu_trv.blu_trv_check_for_updates.side_effect = exc

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    # No firmware check has succeeded yet, so the installed version is reported
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.2.10"

    mock_blu_trv.blu_trv_check_for_updates.side_effect = None

    freezer.tick(timedelta(seconds=BLU_TRV_UPDATE_CHECK_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.3.0"

    mock_blu_trv.blu_trv_check_for_updates.side_effect = exc

    freezer.tick(timedelta(seconds=BLU_TRV_UPDATE_CHECK_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "v1.2.10"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.3.0"


async def test_blu_trv_update_check_device_disconnected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_blu_trv: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that a disconnected host device is not asked for updates."""
    entity_id = "update.trv_name_firmware"

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.blu_trv_check_for_updates.reset_mock()
    monkeypatch.setattr(mock_blu_trv, "connected", False)

    freezer.tick(timedelta(seconds=BLU_TRV_UPDATE_CHECK_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_blu_trv.blu_trv_check_for_updates.assert_not_called()

    assert (state := hass.states.get(entity_id))
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "v1.3.0"


async def test_blu_trv_update_check_auth_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_blu_trv: Mock,
) -> None:
    """Test BLU TRV update check authentication error."""
    entry = await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.blu_trv_check_for_updates.side_effect = InvalidAuthError

    freezer.tick(timedelta(seconds=BLU_TRV_UPDATE_CHECK_INTERVAL))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


@pytest.mark.parametrize(
    ("exc", "translation_key"),
    [
        (DeviceConnectionError, "ota_update_connection_error"),
        (RpcCallError(-1, "error"), "ota_update_rpc_error"),
    ],
)
async def test_blu_trv_update_install_errors(
    hass: HomeAssistant,
    mock_blu_trv: Mock,
    exc: Exception,
    translation_key: str,
) -> None:
    """Test BLU TRV update install errors do not make the host unavailable."""
    entity_id = "update.trv_name_firmware"

    await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.blu_trv_update_firmware.side_effect = exc

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert exc_info.value.translation_key == translation_key
    mock_blu_trv.get_dynamic_components.assert_not_called()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False


async def test_blu_trv_update_install_auth_error(
    hass: HomeAssistant, mock_blu_trv: Mock
) -> None:
    """Test BLU TRV update entity install authentication error."""
    entry = await init_integration(hass, 3, model=MODEL_BLU_GATEWAY_G3)

    mock_blu_trv.blu_trv_update_firmware.side_effect = InvalidAuthError

    await hass.services.async_call(
        UPDATE_DOMAIN,
        UpdateService.INSTALL,
        {TargetKey.ENTITY_ID: "update.trv_name_firmware"},
        blocking=True,
    )

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id
