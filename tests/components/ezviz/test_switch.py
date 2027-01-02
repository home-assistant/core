"""Tests for EZVIZ switch entities."""

from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ezviz.const import (
    ATTR_TYPE_CAMERA,
    CONF_FFMPEG_ARGUMENTS,
    DEFAULT_FFMPEG_ARGUMENTS,
    DEFAULT_TIMEOUT,
    DOMAIN,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_TIMEOUT,
    CONF_TYPE,
    CONF_USERNAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity

from . import setup_integration
from .conftest import (
    LAN_SERVICES as SERVICES,
    lan_services_state as _state,
    lan_write_response,
)
from .test_init import _mock_camera_data

SERIAL = "C123456789"
ENTITY_ID = "switch.camera_1_local_rtsp"


@pytest.fixture
def camera_entry() -> MockConfigEntry:
    """Return the camera config entry holding the local credentials."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=SERIAL,
        title=SERIAL,
        data={
            CONF_TYPE: ATTR_TYPE_CAMERA,
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "ABCDEF",
        },
        options={
            CONF_FFMPEG_ARGUMENTS: DEFAULT_FFMPEG_ARGUMENTS,
            CONF_TIMEOUT: DEFAULT_TIMEOUT,
        },
    )


@pytest.fixture(autouse=True)
def mock_ffmpeg_manager() -> Generator[MagicMock]:
    """Mock the ffmpeg manager needed by the camera entity of the camera entry."""
    with patch(
        "homeassistant.components.ezviz.camera.get_ffmpeg_manager"
    ) as get_manager:
        yield get_manager


async def _setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ezviz_client: AsyncMock,
    camera_entry: MockConfigEntry | None,
) -> None:
    mock_ezviz_client.load_cameras.return_value = {SERIAL: _mock_camera_data()}
    if camera_entry is not None:
        camera_entry.add_to_hass(hass)
    await setup_integration(hass, mock_config_entry)


async def test_local_rtsp_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ezviz_client: AsyncMock,
    camera_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the switch reflects the camera's RTSP service."""
    await _setup(hass, mock_config_entry, mock_ezviz_client, camera_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"{SERIAL}_local_rtsp"


@pytest.mark.parametrize(
    ("service", "initial", "expected_value", "expected_state"),
    [
        (SwitchService.TURN_ON, 0, 1, STATE_ON),
        (SwitchService.TURN_OFF, 1, 0, STATE_OFF),
    ],
)
async def test_local_rtsp_set(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ezviz_client: AsyncMock,
    camera_entry: MockConfigEntry,
    mock_lan_client: MagicMock,
    service: str,
    initial: int,
    expected_value: int,
    expected_state: str,
) -> None:
    """Test switching RTSP keeps the other local services unchanged."""
    current = _state({**SERVICES, "rtsp": initial})
    mock_lan_client.services_switch_state.return_value = current

    def _apply(*, current_payload: dict, rtsp: int) -> SimpleNamespace:
        # The entity re-reads the camera after the write.
        mock_lan_client.services_switch_state.return_value = _state(
            {**SERVICES, "rtsp": rtsp}
        )
        return lan_write_response(1)

    mock_lan_client.services_switch_set.side_effect = _apply
    await _setup(hass, mock_config_entry, mock_ezviz_client, camera_entry)

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )

    mock_lan_client.services_switch_set.assert_called_once_with(
        current_payload=current.raw, rtsp=expected_value
    )
    assert hass.states.get(ENTITY_ID).state == expected_state


@pytest.mark.parametrize(
    ("elapsed", "expected_state"),
    [
        pytest.param(40, STATE_OFF, id="camera_restarting"),
        pytest.param(61, STATE_UNAVAILABLE, id="camera_gone"),
    ],
)
async def test_local_rtsp_read_failure_after_write(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ezviz_client: AsyncMock,
    camera_entry: MockConfigEntry,
    mock_lan_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    elapsed: int,
    expected_state: str,
) -> None:
    """Test a failed read shortly after a write keeps the written state."""
    await _setup(hass, mock_config_entry, mock_ezviz_client, camera_entry)
    # The write itself reads the services once; the camera then restarts them.
    mock_lan_client.services_switch_state.side_effect = [
        _state(SERVICES),
        OSError("restarting"),
        OSError("restarting"),
    ]
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    freezer.tick(elapsed)
    await async_update_entity(hass, ENTITY_ID)

    assert hass.states.get(ENTITY_ID).state == expected_state


@pytest.mark.parametrize(
    "write",
    [
        pytest.param({"return_value": lan_write_response(4)}, id="rejected"),
        pytest.param(
            {"return_value": SimpleNamespace(succeeded=False, output=b"")},
            id="empty_reply",
        ),
        pytest.param(
            {"return_value": SimpleNamespace(succeeded=True, output=b"not json")},
            id="invalid_reply",
        ),
        pytest.param({"side_effect": OSError("No route to host")}, id="unreachable"),
    ],
)
async def test_local_rtsp_set_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ezviz_client: AsyncMock,
    camera_entry: MockConfigEntry,
    mock_lan_client: MagicMock,
    write: dict[str, Any],
) -> None:
    """Test a rejected or failed write raises an error and keeps the state."""
    await _setup(hass, mock_config_entry, mock_ezviz_client, camera_entry)

    mock_lan_client.services_switch_set.configure_mock(**write)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_local_rtsp_unreachable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ezviz_client: AsyncMock,
    camera_entry: MockConfigEntry,
    mock_lan_client: MagicMock,
) -> None:
    """Test the switch is unavailable while the command port does not answer."""
    mock_lan_client.services_switch_state.side_effect = OSError("refused")
    await _setup(hass, mock_config_entry, mock_ezviz_client, camera_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_lan_client.services_switch_state.side_effect = None
    await async_update_entity(hass, ENTITY_ID)

    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_local_rtsp_requires_camera_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ezviz_client: AsyncMock,
) -> None:
    """Test no switch is created without the camera's local credentials."""
    await _setup(hass, mock_config_entry, mock_ezviz_client, None)

    assert hass.states.get(ENTITY_ID) is None


@pytest.mark.parametrize("local_ip", [None, "", "0.0.0.0"])
async def test_local_rtsp_unknown_ip(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ezviz_client: AsyncMock,
    camera_entry: MockConfigEntry,
    mock_lan_client: MagicMock,
    local_ip: str | None,
) -> None:
    """Test the switch exists but is unavailable while the camera IP is unknown."""
    camera_entry.add_to_hass(hass)
    mock_ezviz_client.load_cameras.return_value = {
        SERIAL: {**_mock_camera_data(), "local_ip": local_ip}
    }
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    mock_lan_client.services_switch_state.assert_not_called()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_lan_client.services_switch_set.assert_not_called()
