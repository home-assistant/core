"""Test the Bosch Smart Camera light platform."""

from collections.abc import Generator
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, patch

from bosch_shc_camera_client.cameras import (
    BoschCameraAuthError,
    BoschCameraConnectionError,
    BoschCameraInvalidResponseError,
    Camera,
    CameraModel,
)
from bosch_shc_camera_client.cloud import CameraLightSetResult
from bosch_shc_camera_client.settings import (
    LightGroup,
    LightingSwitch,
    LightSwitchGroup,
    SettingWriteResult,
)
from bosch_shc_camera_client.states import LightState
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.bosch_smart_camera.coordinator import SCAN_INTERVAL
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityStateAttribute,
    LightService,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import CAMERA_ID, CAMERAS

pytestmark = pytest.mark.usefixtures("setup_credentials")

ENTITY_ID = "light.garden_camera_light"
GEN1 = Camera(CAMERA_ID, "Garden", "OUTDOOR", CameraModel.EYES_OUTDOOR, "7.91.56")
OFF = LightState(False, False, 0.5)
ON = LightState(True, True, 0.5)
OTHER_ID = "22222222-2222-2222-2222-222222222222"
MODULE = "homeassistant.components.bosch_smart_camera.coordinator"


async def turn_on(hass: HomeAssistant, entity_id: str = ENTITY_ID) -> None:
    """Turn the light on through the service."""
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )


@pytest.fixture(autouse=True)
def mock_gen1(mock_list_cameras: AsyncMock) -> None:
    """Make the account hold a Gen1 outdoor camera."""
    mock_list_cameras.return_value = [GEN1]


@pytest.fixture
def mock_get_light() -> Generator[AsyncMock]:
    """Mock the light state of the library."""
    with patch(f"{MODULE}.get_light_state", autospec=True, return_value=OFF) as mock:
        yield mock


@pytest.fixture
def mock_set_light() -> Generator[AsyncMock]:
    """Mock the light write of the library."""
    with patch(
        f"{MODULE}.cloud_set_camera_light",
        autospec=True,
        return_value=CameraLightSetResult(ok=True, status=204),
    ) as mock:
        yield mock


@pytest.mark.usefixtures("mock_get_light")
async def test_light_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the light is created for a Gen1 outdoor camera."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    assert entity_registry.async_get(ENTITY_ID).unique_id == CAMERA_ID


@pytest.mark.usefixtures("mock_get_light")
async def test_no_light_for_other_models(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_list_cameras: AsyncMock,
) -> None:
    """Test cameras without a light get no light entity."""
    mock_list_cameras.return_value = [
        Camera(CAMERA_ID, "Hall", "HOME_Eyes_Indoor", CameraModel.EYES_INDOOR_II, None)
    ]
    await setup_integration(hass, mock_config_entry)

    assert hass.states.async_entity_ids(LIGHT_DOMAIN) == []


@pytest.mark.usefixtures("mock_get_light")
async def test_turn_on_and_off(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_set_light: AsyncMock
) -> None:
    """Test the light writes to the camera and shows the new state."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    assert mock_set_light.await_args.args[1:4] == (
        "fake-access-token",
        CAMERA_ID,
        True,
    )
    assert mock_set_light.await_args.kwargs == {
        "gen2": False,
        "last_front_intensity": 0.5,
    }

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    assert mock_set_light.await_args.args[3] is False


@pytest.mark.usefixtures("mock_get_light")
async def test_intensity_defaults_to_full(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_light: AsyncMock,
    mock_set_light: AsyncMock,
) -> None:
    """Test an unknown intensity is sent as full intensity."""
    mock_get_light.return_value = LightState(False, False, None)
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert mock_set_light.await_args.kwargs["last_front_intensity"] == 1.0


@pytest.mark.usefixtures("mock_get_light")
@pytest.mark.parametrize(
    "side_effect",
    [
        BoschCameraConnectionError("offline"),
        CameraLightSetResult(ok=False, status=400),
    ],
)
async def test_write_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_set_light: AsyncMock,
    side_effect: Exception | CameraLightSetResult,
) -> None:
    """Test a failed toggle raises but the accepted brightness write is cached."""
    await setup_integration(hass, mock_config_entry)
    mock_set_light.side_effect = [side_effect]

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert err.value.translation_key == "light_failed"
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_unavailable_without_light_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_light: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the light is unavailable when a poll cannot read its state."""
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    mock_get_light.side_effect = BoschCameraConnectionError
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_light_auth_error(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_get_light: AsyncMock
) -> None:
    """Test a rejected token while reading the light starts reauthentication."""
    mock_get_light.side_effect = BoschCameraAuthError("rejected")
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize(
    "error",
    [BoschCameraConnectionError("offline"), BoschCameraInvalidResponseError("bad")],
)
async def test_light_read_error_only_affects_the_light(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_light: AsyncMock,
    error: Exception,
) -> None:
    """Test a failing light endpoint leaves the camera itself available."""
    mock_get_light.side_effect = error
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert hass.states.get("camera.garden").state != STATE_UNAVAILABLE


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.usefixtures("mock_get_light")
async def test_write_auth_status_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_set_light: AsyncMock,
    status: int,
) -> None:
    """Test a rejected write token starts reauthentication."""
    await setup_integration(hass, mock_config_entry)
    mock_set_light.return_value = CameraLightSetResult(ok=False, status=status)

    with (
        patch.object(
            mock_config_entry, "async_start_reauth_if_available"
        ) as start_reauth,
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert err.value.translation_key == "auth_failed"
    start_reauth.assert_called_once_with(hass)


@pytest.mark.usefixtures("mock_get_light")
async def test_write_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_set_light: AsyncMock,
) -> None:
    """Test an auth exception on the write starts reauthentication."""
    await setup_integration(hass, mock_config_entry)
    mock_set_light.side_effect = BoschCameraAuthError("rejected")

    with (
        patch.object(
            mock_config_entry, "async_start_reauth_if_available"
        ) as start_reauth,
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert err.value.translation_key == "auth_failed"
    start_reauth.assert_called_once_with(hass)


async def test_poll_started_before_a_write_does_not_overwrite_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_light: AsyncMock,
    mock_set_light: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an older poll result is dropped after a successful write."""
    await setup_integration(hass, mock_config_entry)

    async def stale_read(*args: Any, **kwargs: Any) -> LightState:
        await turn_on(hass)
        return OFF

    mock_get_light.side_effect = stale_read
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_write_during_poll_of_another_camera_is_kept(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_list_cameras: AsyncMock,
    mock_get_light: AsyncMock,
    mock_set_light: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a write to a camera polled earlier is not overwritten by the batch."""
    other = Camera(OTHER_ID, "Yard", "OUTDOOR", CameraModel.EYES_OUTDOOR, None)
    mock_list_cameras.return_value = [GEN1, other]
    await setup_integration(hass, mock_config_entry)

    async def read(session: Any, token: str, camera_id: str) -> LightState:
        if camera_id == OTHER_ID:
            await turn_on(hass)
        return OFF

    mock_get_light.side_effect = read
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_write_after_failed_poll_keeps_working(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_light: AsyncMock,
    mock_set_light: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll failing during a write does not break recording the write."""
    await setup_integration(hass, mock_config_entry)

    async def slow_write(*args: Any, **kwargs: Any) -> CameraLightSetResult:
        mock_get_light.side_effect = BoschCameraConnectionError("offline")
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        return CameraLightSetResult(ok=True, status=204)

    mock_set_light.side_effect = slow_write
    await turn_on(hass)

    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_light_unreachable_and_recovery_logged_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_light: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unreachable light is logged once, and again when it recovers."""
    good = mock_get_light.return_value
    mock_get_light.side_effect = BoschCameraConnectionError
    await setup_integration(hass, mock_config_entry)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert caplog.text.count("is unreachable") == 1
    assert "is reachable again" not in caplog.text

    mock_get_light.side_effect = None
    mock_get_light.return_value = good
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert caplog.text.count("is reachable again") == 1


@pytest.mark.usefixtures("mock_set_light")
async def test_removed_cameras_are_forgotten_by_the_light_tracking(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_list_cameras: AsyncMock,
    mock_get_light: AsyncMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a camera that left the account starts fresh when it returns."""
    other = Camera(OTHER_ID, "Yard", "OUTDOOR", CameraModel.EYES_OUTDOOR, None)
    mock_list_cameras.return_value = [GEN1, other]
    await setup_integration(hass, mock_config_entry)
    await turn_on(hass, "light.yard_camera_light")

    async def read(session: Any, token: str, camera_id: str) -> LightState:
        if camera_id == OTHER_ID:
            raise BoschCameraConnectionError
        return OFF

    mock_get_light.side_effect = read
    for cameras in ([GEN1, other], [GEN1], [GEN1, other]):
        mock_list_cameras.return_value = cameras
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert caplog.text.count("The light of Yard is unreachable") == 2


FRONT = "light.garden_front_light"
TOP = "light.garden_top_led"
BOTTOM = "light.garden_bottom_led"
WRITTEN = SettingWriteResult(204, None, None)


@pytest.fixture
def mock_gen2(mock_list_cameras: AsyncMock) -> None:
    """Make the account hold a Gen2 outdoor camera."""
    mock_list_cameras.return_value = list(CAMERAS)


@pytest.fixture
def mock_set_group() -> Generator[AsyncMock]:
    """Mock the light group write of the library."""
    with patch(
        "bosch_shc_camera_client.client.set_lighting_switch",
        autospec=True,
        return_value=WRITTEN,
    ) as mock:
        yield mock


@pytest.fixture
def mock_enable() -> Generator[AsyncMock]:
    """Mock the light group toggle of the library."""
    with patch(
        "bosch_shc_camera_client.client.set_light_switch_enabled",
        autospec=True,
        return_value=WRITTEN,
    ) as mock:
        yield mock


async def _call(hass: HomeAssistant, service: str, entity_id: str, **data: Any) -> None:
    """Call a light service and wait for it."""
    await hass.services.async_call(
        LIGHT_DOMAIN, service, {TargetKey.ENTITY_ID: entity_id, **data}, blocking=True
    )


def _written(mock: AsyncMock) -> dict[str, LightGroup]:
    """Return the groups passed to the last write."""
    kwargs = mock.await_args.kwargs
    return {k: v for k, v in kwargs.items() if k != "api_url" and v is not None}


@pytest.mark.usefixtures("mock_gen2")
async def test_gen2_light_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a Gen2 outdoor camera gets a light per group."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(FRONT).state == STATE_OFF
    assert hass.states.get(TOP).state == STATE_OFF
    bottom = hass.states.get(BOTTOM)
    assert bottom.state == STATE_ON
    assert bottom.attributes[LightEntityStateAttribute.BRIGHTNESS] == 153
    assert entity_registry.async_get(TOP).unique_id == f"{CAMERA_ID}_top_led"


@pytest.mark.usefixtures("mock_gen2")
async def test_gen2_front_light(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_set_group: AsyncMock,
    mock_enable: AsyncMock,
) -> None:
    """Test the front light sets its brightness first, then switches on."""
    await setup_integration(hass, mock_config_entry)

    await _call(hass, LightService.TURN_ON, FRONT)
    assert _written(mock_set_group) == {"front": LightGroup(100, white_balance=-1.0)}
    assert mock_enable.await_args.args[3:] == (LightSwitchGroup.FRONT, True)
    assert (
        hass.states.get(FRONT).attributes[LightEntityStateAttribute.BRIGHTNESS] == 255
    )

    await _call(hass, LightService.TURN_ON, FRONT, brightness=64)
    assert _written(mock_set_group) == {"front": LightGroup(25, white_balance=-1.0)}

    await _call(hass, LightService.TURN_OFF, FRONT)
    assert _written(mock_set_group) == {"front": LightGroup(0, white_balance=-1.0)}
    assert mock_enable.await_args.args[3:] == (LightSwitchGroup.FRONT, False)
    assert hass.states.get(FRONT).state == STATE_OFF

    await _call(hass, LightService.TURN_ON, FRONT)
    assert _written(mock_set_group) == {"front": LightGroup(25, white_balance=-1.0)}


@pytest.mark.usefixtures("mock_gen2")
async def test_gen2_top_and_bottom_leds(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_set_group: AsyncMock,
    mock_enable: AsyncMock,
) -> None:
    """Test the LEDs keep their color and share one toggle."""
    await setup_integration(hass, mock_config_entry)

    await _call(hass, LightService.TURN_ON, TOP, brightness=1)
    assert _written(mock_set_group) == {"top_led": LightGroup(1, "#FF0000")}
    assert mock_enable.await_args.args[3:] == (LightSwitchGroup.TOPDOWN, True)

    await _call(hass, LightService.TURN_OFF, TOP)
    assert mock_enable.await_args.args[3:] == (LightSwitchGroup.TOPDOWN, True)

    await _call(hass, LightService.TURN_OFF, BOTTOM)
    assert _written(mock_set_group) == {"bottom_led": LightGroup(0, white_balance=0.5)}
    assert mock_enable.await_args.args[3:] == (LightSwitchGroup.TOPDOWN, False)
    assert hass.states.get(BOTTOM).state == STATE_OFF

    await _call(hass, LightService.TURN_ON, BOTTOM)
    assert _written(mock_set_group) == {"bottom_led": LightGroup(60, white_balance=0.5)}
    assert hass.states.get(BOTTOM).state == STATE_ON


@pytest.mark.usefixtures("mock_gen2", "mock_enable")
@pytest.mark.parametrize(("white", "sent"), [(None, -1.0), (2.0, 1.0)])
async def test_gen2_white_balance_is_sendable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lighting_switch: AsyncMock,
    mock_set_group: AsyncMock,
    white: float | None,
    sent: float,
) -> None:
    """Test a missing or out of range white balance is written as a valid one."""
    group = LightGroup(0, white_balance=white)
    mock_lighting_switch.return_value = LightingSwitch(group, group, group, {})
    await setup_integration(hass, mock_config_entry)

    await _call(hass, LightService.TURN_ON, FRONT)
    assert _written(mock_set_group) == {"front": LightGroup(100, white_balance=sent)}


@pytest.mark.usefixtures("mock_gen2", "mock_set_group")
@pytest.mark.parametrize(
    ("error", "key", "reauth"),
    [
        (BoschCameraConnectionError("offline"), "light_failed", False),
        (BoschCameraInvalidResponseError("bad"), "light_failed", False),
        (BoschCameraAuthError("rejected"), "auth_failed", True),
    ],
)
async def test_gen2_write_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_enable: AsyncMock,
    error: Exception,
    key: str,
    reauth: bool,
) -> None:
    """Test a failed toggle raises but the accepted brightness write is cached."""
    await setup_integration(hass, mock_config_entry)
    mock_enable.side_effect = error

    with (
        patch.object(
            mock_config_entry, "async_start_reauth_if_available"
        ) as start_reauth,
        pytest.raises(HomeAssistantError) as err,
    ):
        await _call(hass, LightService.TURN_ON, FRONT)
    assert err.value.translation_key == key
    assert start_reauth.called is reauth
    assert hass.states.get(FRONT).state == STATE_ON


@pytest.mark.usefixtures("mock_gen2")
async def test_gen2_read_error_only_affects_the_lights(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lighting_switch: AsyncMock,
) -> None:
    """Test failing light groups leave the camera itself available."""
    mock_lighting_switch.side_effect = BoschCameraConnectionError("offline")
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(FRONT).state == STATE_UNAVAILABLE
    assert hass.states.get("camera.garden").state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_gen2", "mock_set_group", "mock_enable")
async def test_gen2_poll_started_before_a_write_does_not_overwrite_it(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lighting_switch: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an older poll result is dropped after a successful write."""
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    stale = mock_lighting_switch.return_value

    async def stale_read(*args: Any, **kwargs: Any) -> LightingSwitch:
        await coordinator.async_set_light_brightness(CAMERA_ID, "front", 40)
        return stale

    mock_lighting_switch.side_effect = stale_read
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        hass.states.get(FRONT).attributes[LightEntityStateAttribute.BRIGHTNESS] == 102
    )


@pytest.mark.usefixtures("mock_gen2", "mock_set_group", "mock_enable")
async def test_gen2_write_during_poll_keeps_polled_untouched_groups(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lighting_switch: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a write during a poll only keeps the group it wrote."""
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    polled = LightingSwitch(LightGroup(0), LightGroup(80), LightGroup(0), {})

    async def read_with_write(*args: Any, **kwargs: Any) -> LightingSwitch:
        await coordinator.async_set_light_brightness(CAMERA_ID, "front", 40)
        return polled

    mock_lighting_switch.side_effect = read_with_write
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        hass.states.get(FRONT).attributes[LightEntityStateAttribute.BRIGHTNESS] == 102
    )
    assert hass.states.get(TOP).state == STATE_ON


@pytest.mark.usefixtures("mock_gen2")
async def test_gen2_toggle_uses_peer_group_changed_during_the_write(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_set_group: AsyncMock,
    mock_enable: AsyncMock,
) -> None:
    """Test a poll finishing during the brightness write is not overwritten."""
    await setup_integration(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    await _call(hass, LightService.TURN_OFF, TOP)
    await _call(hass, LightService.TURN_ON, BOTTOM)

    async def poll_enables_top(*args: Any, **kwargs: Any) -> None:
        current = coordinator.lighting_switches[CAMERA_ID]
        coordinator.lighting_switches[CAMERA_ID] = replace(
            current, top_led=LightGroup(50, "#FF0000")
        )

    mock_set_group.side_effect = poll_enables_top
    await _call(hass, LightService.TURN_OFF, BOTTOM)

    assert mock_enable.await_args.args[3:] == (LightSwitchGroup.TOPDOWN, True)


@pytest.mark.usefixtures("mock_gen2", "mock_set_group")
async def test_gen2_brightness_kept_when_the_toggle_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_enable: AsyncMock,
) -> None:
    """Test the accepted brightness keeps the shared toggle on afterwards."""
    await setup_integration(hass, mock_config_entry)
    await _call(hass, LightService.TURN_ON, BOTTOM)
    mock_enable.side_effect = BoschCameraConnectionError("offline")
    with pytest.raises(HomeAssistantError):
        await _call(hass, LightService.TURN_ON, TOP, brightness=1)
    assert hass.states.get(TOP).state == STATE_ON

    mock_enable.side_effect = None
    await _call(hass, LightService.TURN_OFF, BOTTOM)
    assert mock_enable.await_args.args[3:] == (LightSwitchGroup.TOPDOWN, True)


@pytest.mark.usefixtures("mock_gen2", "mock_set_group")
async def test_gen2_failed_poll_during_the_toggle_keeps_the_lights(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lighting_switch: AsyncMock,
    mock_enable: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a poll failing while the toggle is sent keeps the written state."""
    await setup_integration(hass, mock_config_entry)

    async def failing_poll(*args: Any, **kwargs: Any) -> None:
        mock_lighting_switch.side_effect = BoschCameraConnectionError("offline")
        polls = mock_lighting_switch.await_count
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert mock_lighting_switch.await_count > polls

    mock_enable.side_effect = failing_poll
    await _call(hass, LightService.TURN_ON, FRONT, brightness=102)

    assert hass.states.get(FRONT).state == STATE_ON
    assert (
        hass.states.get(FRONT).attributes[LightEntityStateAttribute.BRIGHTNESS] == 102
    )
