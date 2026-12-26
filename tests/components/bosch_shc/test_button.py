"""Tests for the Bosch SHC button platform."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from boschshcpy.services_impl import DetectionTestService, WalkTestService
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bosch_shc.const import DOMAIN
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import (
    micromodule_dimmer_device,
    motion_detector2_device,
    outdoor_siren_device,
    setup_integration,
    smart_plug_compact_device,
    smart_plug_device,
    smoke_detector_device,
    water_alarm_system_device,
)

ENTITY_ID = "button.smoke_detector_start_self_test"


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Restrict bosch_shc setup to the button platform."""
    with patch("homeassistant.components.bosch_shc.PLATFORMS", [Platform.BUTTON]):
        yield


@pytest.mark.parametrize(
    "device_buckets",
    [{"smoke_detectors": [smoke_detector_device()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_smoke_test_button_press(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Pressing the button requests a smoke detector self-test."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.smoke_detectors[0]

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    device.smoketest_requested.assert_called_once_with()


@pytest.mark.parametrize(
    "device_buckets",
    [{"motion_detectors2": [motion_detector2_device()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_reset_tamper_button_press(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Pressing the button resets the tamper condition."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.motion_detectors2[0]

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.motion_detector_reset_tamper"},
        blocking=True,
    )

    device.reset_tampered_state.assert_called_once_with()


@pytest.mark.parametrize(
    "device_buckets",
    [{"motion_detectors2": [motion_detector2_device(supports_tamper_reset=False)]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_no_reset_tamper_button_without_support(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """No tamper reset button is created without the LatestTamper service."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("button.motion_detector_reset_tamper") is None


@pytest.mark.parametrize(
    "device_buckets",
    [{"outdoor_sirens": [outdoor_siren_device()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_siren_test_alarm_button_press(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Pressing the button fires a test alarm."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.outdoor_sirens[0]

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.outdoor_siren_test_alarm"},
        blocking=True,
    )

    device.trigger_test_alarm.assert_called_once_with()


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "smart_plugs": [smart_plug_device()],
            "smart_plugs_compact": [smart_plug_compact_device()],
        }
    ],
    indirect=True,
)
@pytest.mark.parametrize(
    ("entity_id", "bucket"),
    [
        ("button.smart_plug_reset_consumption_value", "smart_plugs"),
        ("button.smart_plug_compact_reset_consumption_value", "smart_plugs_compact"),
    ],
)
@pytest.mark.usefixtures("mock_session")
async def test_reset_energy_summation_button_press(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    bucket: str,
) -> None:
    """Pressing the button resets the accumulated energy counter."""
    await setup_integration(hass, mock_config_entry)
    device = getattr(mock_session.device_helper, bucket)[0]

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    device.reset_energy_summation.assert_called_once_with()


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "micromodule_dimmers": [
                micromodule_dimmer_device(supports_dimmer_configuration=True)
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session", "entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("entity_id", "method"),
    [
        ("button.dimmer_preview_max_brightness", "preview_max_brightness"),
        ("button.dimmer_preview_min_brightness", "preview_min_brightness"),
    ],
)
async def test_dimmer_preview_buttons(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    method: str,
) -> None:
    """Pressing a preview button flashes the dimmer load at that brightness."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.micromodule_dimmers[0]

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    getattr(device.dimmer_configuration, method).assert_called_once_with()


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "micromodule_dimmers": [
                micromodule_dimmer_device(supports_dimmer_configuration=False)
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_dimmer_without_configuration_has_no_preview_buttons(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A dimmer without a DimmerConfiguration service gets no preview buttons."""
    await setup_integration(hass, mock_config_entry)

    # The buttons are disabled by default, so only the registry can show them.
    assert entity_registry.async_get("button.dimmer_preview_max_brightness") is None
    assert entity_registry.async_get("button.dimmer_preview_min_brightness") is None


@pytest.mark.parametrize(
    "device_buckets",
    [
        {
            "micromodule_dimmers": [
                micromodule_dimmer_device(supports_dimmer_configuration=True)
            ]
        }
    ],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_dimmer_preview_buttons_disabled_by_default(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """The preview buttons are only used during setup, so they start disabled."""
    await setup_integration(hass, mock_config_entry)

    for entity_id in (
        "button.dimmer_preview_max_brightness",
        "button.dimmer_preview_min_brightness",
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.parametrize(
    ("entity_id", "request_value"),
    [
        (
            "button.motion_detector_start_function_test",
            WalkTestService.WalkStateRequest.WALK_STATE_START,
        ),
        (
            "button.motion_detector_stop_function_test",
            WalkTestService.WalkStateRequest.WALK_STATE_STOP,
        ),
    ],
)
@pytest.mark.parametrize(
    "device_buckets",
    [{"motion_detectors2": [motion_detector2_device(supports_walk_test=True)]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_walk_test_buttons(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    request_value: WalkTestService.WalkStateRequest,
) -> None:
    """The walk test buttons send a start or stop request."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.motion_detectors2[0]

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    device.set_walk_state_request.assert_called_with(request_value)


@pytest.mark.parametrize(
    ("entity_id", "request_value"),
    [
        (
            "button.motion_detector_start_function_test",
            DetectionTestService.DetectionStateRequest.DETECTION_STATE_START,
        ),
        (
            "button.motion_detector_stop_function_test",
            DetectionTestService.DetectionStateRequest.DETECTION_STATE_STOP,
        ),
    ],
)
@pytest.mark.parametrize(
    "device_buckets",
    [{"motion_detectors2": [motion_detector2_device(supports_detection_test=True)]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_detection_test_buttons(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    request_value: DetectionTestService.DetectionStateRequest,
) -> None:
    """Without a walk test service, the detection test buttons are created."""
    await setup_integration(hass, mock_config_entry)
    device = mock_session.device_helper.motion_detectors2[0]

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    device.set_detection_state_request.assert_called_with(request_value)


@pytest.mark.parametrize(
    "device_buckets",
    [{"motion_detectors2": [motion_detector2_device()]}],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_no_function_test_without_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A Motion Detector II without a test service gets no function test buttons."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("button.motion_detector_start_function_test") is None


@pytest.mark.parametrize(
    "device_buckets",
    [
        {"motion_detectors2": [motion_detector2_device(supports_walk_test=True)]},
        {"motion_detectors2": [motion_detector2_device(supports_detection_test=True)]},
    ],
    ids=["walk", "detection"],
    indirect=True,
)
@pytest.mark.usefixtures("mock_session")
async def test_function_test_unique_ids_independent_of_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Unique IDs do not depend on which test service the device exposes."""
    await setup_integration(hass, mock_config_entry)

    for entity_id, suffix in (
        ("button.motion_detector_start_function_test", "function_test_start"),
        ("button.motion_detector_stop_function_test", "function_test_stop"),
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert entry.unique_id.endswith(suffix)


@pytest.mark.usefixtures("mock_session")
async def test_intrusion_alarm_mute_button(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The mute button sits on the alarm system's device and mutes the alarm."""
    with patch(
        "homeassistant.components.bosch_shc.PLATFORMS",
        [Platform.ALARM_CONTROL_PANEL, Platform.BUTTON],
    ):
        await setup_integration(hass, mock_config_entry)

    entry = entity_registry.async_get("button.alarm_system_mute_alarm")
    assert entry is not None
    assert entry.unique_id == "test-mac_com.bosch.tt.intrusion.system_mute"
    device = device_registry.async_get(entry.device_id)
    assert device is not None
    assert device.identifiers == {(DOMAIN, "test-mac_com.bosch.tt.intrusion.system")}
    panel = entity_registry.async_get("alarm_control_panel.alarm_system")
    assert panel is not None
    assert panel.device_id == entry.device_id

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.alarm_system_mute_alarm"},
        blocking=True,
    )

    mock_session.intrusion_system.mute.assert_called_once_with()


@pytest.mark.usefixtures("mock_session")
async def test_intrusion_alarm_mute_button_follows_availability(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The mute button is unavailable while the alarm system is unavailable."""
    await setup_integration(hass, mock_config_entry)
    system = mock_session.intrusion_system
    entity_id = "button.alarm_system_mute_alarm"
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE

    callback = next(
        call.args[1]
        for call in system.subscribe_callback.call_args_list
        if call.args[0].endswith("_mute")
    )
    system.system_availability = False
    callback()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    system.system_availability = True
    callback()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_session")
async def test_no_water_alarm_mute_without_system(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Without a water alarm system there is no water alarm mute button."""
    await setup_integration(hass, mock_config_entry)

    assert entity_registry.async_get("button.water_alarm_system_mute_alarm") is None


async def test_water_alarm_mute_button(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The mute button sits on the water alarm system's device and mutes it."""
    api = MagicMock()
    mock_session.water_alarm_system = water_alarm_system_device(api)
    await setup_integration(hass, mock_config_entry)

    entry = entity_registry.async_get("button.water_alarm_system_mute_alarm")
    assert entry is not None
    assert entry.unique_id == "test-mac_/wateralarm_mute"
    device = device_registry.async_get(entry.device_id)
    assert isinstance(device, dr.DeviceEntry)
    assert device.identifiers == {(DOMAIN, "test-mac_/wateralarm")}
    hub = device_registry.async_get_device_by_identifier(
        (DOMAIN, "test-mac"), mock_config_entry.entry_id
    )
    assert hub is not None
    assert device.via_device_id == hub.id

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.water_alarm_system_mute_alarm"},
        blocking=True,
    )

    api.post_domain_action.assert_called_once_with("wateralarm/actions/mute")


async def test_water_alarm_mute_button_availability(
    hass: HomeAssistant,
    mock_session: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """The mute button is unavailable while the water alarm system is unavailable."""
    system = water_alarm_system_device()
    mock_session.water_alarm_system = system
    await setup_integration(hass, mock_config_entry)

    entity_id = "button.water_alarm_system_mute_alarm"
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE

    for available in (False, True):
        system.process_long_polling_poll_result(
            {"@type": "waterAlarmSystemState", "available": available}
        )
        await hass.async_block_till_done()
        state = hass.states.get(entity_id).state
        assert (state != STATE_UNAVAILABLE) is available

    with patch.object(
        system, "unsubscribe_callback", wraps=system.unsubscribe_callback
    ) as unsubscribe:
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    unsubscribe.assert_called_once()
