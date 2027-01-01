"""The test for ZHA device automation actions."""

from collections.abc import Callable, Coroutine
from unittest.mock import AsyncMock, patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_get_device_automations,
    async_mock_service,
)
from pytest_unordered import unordered
from zhaquirks.inovelli.types import AllLEDEffectType, SingleLEDEffectType
from zigpy.device import GreenPowerDevice as ZigpyGreenPowerDevice, ZigbeeDevice
from zigpy.profiles import zha
from zigpy.zcl.clusters import general, security
import zigpy.zcl.foundation as zcl_f
from zigpy.zgp.types import ApplicationID, SrcID

from homeassistant.components import automation
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.zha import DOMAIN, device_action
from homeassistant.components.zha.helpers import get_zha_gateway, get_zha_gateway_proxy
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    FIXTURE_GRP_WITH_ENTITIES_ID,
    SIG_EP_INPUT,
    SIG_EP_OUTPUT,
    SIG_EP_PROFILE,
    SIG_EP_TYPE,
)

SHORT_PRESS = "remote_button_short_press"
COMMAND = "command"
COMMAND_SINGLE = "single"


@pytest.fixture(autouse=True)
def required_platforms_only():
    """Only set up required platforms and base platforms."""
    with patch(
        "homeassistant.components.zha.PLATFORMS",
        (
            Platform.BINARY_SENSOR,
            Platform.BUTTON,
            Platform.DEVICE_TRACKER,
            Platform.LIGHT,
            Platform.NUMBER,
            Platform.SELECT,
            Platform.SENSOR,
            Platform.SWITCH,
            Platform.SIREN,
        ),
    ):
        yield


@pytest.mark.usefixtures("zigpy_app_controller_with_group")
async def test_get_actions_group_device(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[None]],
) -> None:
    """Test that ZHA group devices expose no ZHA device actions."""
    await setup_zha()

    gateway_proxy = get_zha_gateway_proxy(hass)
    group_proxy = gateway_proxy.group_proxies[FIXTURE_GRP_WITH_ENTITIES_ID]
    assert group_proxy.device_id is not None

    actions = await async_get_device_automations(
        hass, DeviceAutomationType.ACTION, group_proxy.device_id
    )
    # Entity based actions (e.g. from the switch domain) are fine, but the
    # group device must not offer ZHA device actions (squawk/warn)
    assert actions
    assert not [action for action in actions if action["domain"] == DOMAIN]


async def test_get_actions_green_power_device(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[None]],
) -> None:
    """Test that Green Power devices expose no ZHA device actions."""
    await setup_zha()
    gateway = get_zha_gateway(hass)

    zigpy_gpd = ZigpyGreenPowerDevice(
        gateway.application_controller,
        application_id=ApplicationID.SrcID,
        src_id=SrcID(0x12345678),
    )
    gateway.application_controller.devices[zigpy_gpd.ieee] = zigpy_gpd
    gateway.get_or_create_device(zigpy_gpd)
    await gateway.async_device_initialized(zigpy_gpd)
    await hass.async_block_till_done(wait_background_tasks=True)

    device_proxy = get_zha_gateway_proxy(hass).device_proxies[zigpy_gpd.ieee]
    assert device_proxy.device_id is not None

    assert await device_action.async_get_actions(hass, device_proxy.device_id) == []


async def test_get_actions(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
) -> None:
    """Test we get the expected actions from a ZHA device."""

    await setup_zha()
    gateway = get_zha_gateway(hass)

    zigpy_device = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [
                    general.Basic.cluster_id,
                    security.IasZone.cluster_id,
                    security.IasWd.cluster_id,
                ],
                SIG_EP_OUTPUT: [general.OnOff.cluster_id],
                SIG_EP_TYPE: zha.DeviceType.IAS_WARNING_DEVICE,
                SIG_EP_PROFILE: zha.PROFILE_ID,
            }
        }
    )

    gateway.get_or_create_device(zigpy_device)
    await gateway.async_device_initialized(zigpy_device)
    await hass.async_block_till_done(wait_background_tasks=True)
    ieee_address = str(zigpy_device.ieee)

    reg_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, ieee_address), config_entry.entry_id
    )
    siren_level_select = entity_registry.async_get(
        "select.fakemanufacturer_fakemodel_default_siren_level"
    )
    siren_tone_select = entity_registry.async_get(
        "select.fakemanufacturer_fakemodel_default_siren_tone"
    )
    strobe_level_select = entity_registry.async_get(
        "select.fakemanufacturer_fakemodel_default_strobe_level"
    )
    strobe_select = entity_registry.async_get(
        "select.fakemanufacturer_fakemodel_default_strobe"
    )

    actions = await async_get_device_automations(
        hass, DeviceAutomationType.ACTION, reg_device.id
    )

    expected_actions = [
        {
            "domain": DOMAIN,
            "type": "squawk",
            "device_id": reg_device.id,
            "metadata": {},
        },
        {"domain": DOMAIN, "type": "warn", "device_id": reg_device.id, "metadata": {}},
    ]
    expected_actions.extend(
        [
            {
                "domain": Platform.SELECT,
                "type": action,
                "device_id": reg_device.id,
                "entity_id": entity_id,
                "metadata": {"secondary": True},
            }
            for action in (
                "select_first",
                "select_last",
                "select_next",
                "select_option",
                "select_previous",
            )
            for entity_id in (
                siren_level_select.id,
                siren_tone_select.id,
                strobe_level_select.id,
                strobe_select.id,
            )
        ]
    )

    assert actions == unordered(expected_actions)


async def test_action(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
) -> None:
    """Test for executing a ZHA device action."""
    await setup_zha()
    gateway = get_zha_gateway(hass)

    zigpy_device = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [
                    general.Basic.cluster_id,
                    security.IasZone.cluster_id,
                    security.IasWd.cluster_id,
                ],
                SIG_EP_OUTPUT: [general.OnOff.cluster_id],
                SIG_EP_TYPE: zha.DeviceType.ON_OFF_SWITCH,
                SIG_EP_PROFILE: zha.PROFILE_ID,
            }
        }
    )
    zigpy_device.device_automation_triggers = {
        (SHORT_PRESS, SHORT_PRESS): {COMMAND: COMMAND_SINGLE}
    }

    gateway.get_or_create_device(zigpy_device)
    await gateway.async_device_initialized(zigpy_device)
    await hass.async_block_till_done(wait_background_tasks=True)
    ieee_address = str(zigpy_device.ieee)

    reg_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, ieee_address), config_entry.entry_id
    )

    with patch(
        "zigpy.zcl.Cluster.request",
        return_value=[0x00, zcl_f.Status.SUCCESS],
    ):
        assert await async_setup_component(
            hass,
            automation.DOMAIN,
            {
                automation.DOMAIN: [
                    {
                        "trigger": {
                            "device_id": reg_device.id,
                            "domain": "zha",
                            "platform": "device",
                            "type": SHORT_PRESS,
                            "subtype": SHORT_PRESS,
                        },
                        "action": [
                            {
                                "domain": DOMAIN,
                                "device_id": reg_device.id,
                                "type": "warn",
                            },
                        ],
                    }
                ]
            },
        )

        await hass.async_block_till_done()
        calls = async_mock_service(hass, DOMAIN, "warning_device_warn")

        zigpy_device.endpoints[1].out_clusters[general.OnOff.cluster_id].listener_event(
            "zha_send_event", COMMAND_SINGLE, []
        )
        await hass.async_block_till_done()

        assert len(calls) == 1
        assert calls[0].domain == DOMAIN
        assert calls[0].service == "warning_device_warn"
        assert calls[0].data["ieee"] == ieee_address


@pytest.mark.parametrize(
    ("action_type", "extra_config", "cluster_method", "expected_effect"),
    [
        pytest.param(
            "issue_all_led_effect",
            {},
            "led_effect",
            AllLEDEffectType.Clear,
            id="all_leds",
        ),
        pytest.param(
            "issue_individual_led_effect",
            {"led_number": 1},
            "individual_led_effect",
            SingleLEDEffectType.Clear,
            id="individual_led",
        ),
    ],
)
async def test_inovelli_led_effect_from_unvalidated_config(
    hass: HomeAssistant,
    action_type: str,
    extra_config: dict[str, int],
    cluster_method: str,
    expected_effect: AllLEDEffectType | SingleLEDEffectType,
) -> None:
    """Test the LED effect is sent as an effect type, even if ZHA didn't validate it.

    ZHA only validates the action when it is loaded, so the action can receive
    the effect type as it was configured.
    """
    cluster = AsyncMock()
    config = {
        "device_id": "device_id",
        "domain": DOMAIN,
        "type": action_type,
        "effect_type": "Clear",
        "color": 200,
        "level": 100,
        "duration": 255,
        **extra_config,
    }

    with patch(
        "homeassistant.components.zha.device_action._find_inovelli_cluster",
        return_value=cluster,
    ):
        await device_action.async_call_action_from_config(hass, config, {}, None)

    assert getattr(cluster, cluster_method).call_args.kwargs["led_effect"] is (
        expected_effect
    )


@pytest.mark.parametrize(
    ("action_type", "extra_config"),
    [
        pytest.param("issue_all_led_effect", {}, id="all_leds"),
        pytest.param(
            "issue_individual_led_effect", {"led_number": 1}, id="individual_led"
        ),
    ],
)
@pytest.mark.parametrize("effect_type", [77, "77", "Unknown"])
async def test_inovelli_led_effect_rejects_unknown_effect(
    hass: HomeAssistant,
    action_type: str,
    extra_config: dict[str, int],
    effect_type: int | str,
) -> None:
    """Test only known effect names pass validation, not raw effect codes."""
    config = {
        "device_id": "device_id",
        "domain": DOMAIN,
        "type": action_type,
        "effect_type": effect_type,
        "color": 200,
        "level": 100,
        "duration": 255,
        **extra_config,
    }

    with pytest.raises(probatio.Invalid):
        await device_action.async_validate_action_config(hass, config)


INOVELLI_ACTIONS = [
    pytest.param("issue_all_led_effect", {}, id="all_leds"),
    pytest.param("issue_individual_led_effect", {"led_number": 1}, id="individual_led"),
]


@pytest.mark.parametrize(("action_type", "extra_config"), INOVELLI_ACTIONS)
async def test_inovelli_led_effect_device_not_found(
    hass: HomeAssistant, action_type: str, extra_config: dict[str, int]
) -> None:
    """Test the LED effect actions fail for a device which is not a ZHA device."""
    config = {
        "device_id": "unknown",
        "domain": DOMAIN,
        "type": action_type,
        "effect_type": "Clear",
        "color": 200,
        "level": 100,
        "duration": 255,
        **extra_config,
    }

    with pytest.raises(
        HomeAssistantError, match="ZHA device unknown not found"
    ) as exc_info:
        await device_action.async_call_action_from_config(hass, config, {}, None)

    assert type(exc_info.value) is HomeAssistantError


@pytest.mark.parametrize(("action_type", "extra_config"), INOVELLI_ACTIONS)
async def test_inovelli_led_effect_cluster_not_found(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
    action_type: str,
    extra_config: dict[str, int],
) -> None:
    """Test the LED effect actions fail for a device without the Inovelli cluster."""
    await setup_zha()
    gateway = get_zha_gateway(hass)

    zigpy_device = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [general.Basic.cluster_id],
                SIG_EP_OUTPUT: [general.OnOff.cluster_id],
                SIG_EP_TYPE: zha.DeviceType.ON_OFF_SWITCH,
                SIG_EP_PROFILE: zha.PROFILE_ID,
            }
        }
    )
    gateway.get_or_create_device(zigpy_device)
    await gateway.async_device_initialized(zigpy_device)
    await hass.async_block_till_done(wait_background_tasks=True)

    reg_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(zigpy_device.ieee)), config_entry.entry_id
    )
    config = {
        "device_id": reg_device.id,
        "domain": DOMAIN,
        "type": action_type,
        "effect_type": "Clear",
        "color": 200,
        "level": 100,
        "duration": 255,
        **extra_config,
    }

    with pytest.raises(
        HomeAssistantError, match="Device does not expose Inovelli cluster 0xfc31"
    ) as exc_info:
        await device_action.async_call_action_from_config(hass, config, {}, None)

    assert type(exc_info.value) is HomeAssistantError


async def test_action_without_type_is_invalid(hass: HomeAssistant) -> None:
    """Test an action without a type fails validation."""
    config = {"device_id": "device_id", "domain": DOMAIN}

    with pytest.raises(probatio.Invalid):
        await device_action.async_validate_action_config(hass, config)


async def test_client_unique_id_suffix_stripped(
    hass: HomeAssistant,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
) -> None:
    """Test that the `_CLIENT_` unique ID suffix is stripped."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {
                    "platform": "event",
                    "event_type": "zha_event",
                    "event_data": {
                        # no `_CLIENT` suffix
                        "unique_id": "38:5b:44:ff:fe:a7:cc:69:1:0x0006",
                        "endpoint_id": 1,
                        "cluster_id": 6,
                        "command": "on",
                        "args": [],
                        "params": {},
                    },
                },
                "action": {"service": "zha.test"},
            }
        },
    )

    service_calls = async_mock_service(hass, DOMAIN, "test")

    await setup_zha()
    gateway = get_zha_gateway(hass)

    zigpy_device = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [
                    general.Basic.cluster_id,
                    security.IasZone.cluster_id,
                    security.IasWd.cluster_id,
                ],
                SIG_EP_OUTPUT: [general.OnOff.cluster_id],
                SIG_EP_TYPE: zha.DeviceType.ON_OFF_SWITCH,
                SIG_EP_PROFILE: zha.PROFILE_ID,
            }
        }
    )

    zha_device = gateway.get_or_create_device(zigpy_device)
    await gateway.async_device_initialized(zha_device.device)

    zha_device.emit_zha_event(
        {
            "unique_id": "38:5b:44:ff:fe:a7:cc:69:1:0x0006_CLIENT",
            "endpoint_id": 1,
            "cluster_id": 6,
            "command": "on",
            "args": [],
            "params": {},
        }
    )

    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(service_calls) == 1


@pytest.fixture
async def unloaded_siren_device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    config_entry: MockConfigEntry,
    setup_zha: Callable[..., Coroutine[None]],
    zigpy_device_mock: Callable[..., ZigbeeDevice],
) -> str:
    """Return the device registry id of a siren whose ZHA config entry is unloaded."""
    await setup_zha()
    gateway = get_zha_gateway(hass)

    zigpy_device = zigpy_device_mock(
        {
            1: {
                SIG_EP_INPUT: [general.Basic.cluster_id, security.IasWd.cluster_id],
                SIG_EP_OUTPUT: [],
                SIG_EP_TYPE: zha.DeviceType.IAS_WARNING_DEVICE,
                SIG_EP_PROFILE: zha.PROFILE_ID,
            }
        }
    )
    gateway.get_or_create_device(zigpy_device)
    await gateway.async_device_initialized(zigpy_device)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert await hass.config_entries.async_unload(config_entry.entry_id)

    reg_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, str(zigpy_device.ieee)), config_entry.entry_id
    )
    assert reg_device is not None
    return reg_device.id


async def test_get_actions_zha_not_loaded(
    hass: HomeAssistant, unloaded_siren_device_id: str
) -> None:
    """Test the entity actions are still listed while ZHA is not loaded."""
    actions = await async_get_device_automations(
        hass, DeviceAutomationType.ACTION, unloaded_siren_device_id
    )
    assert {action["domain"] for action in actions} == {Platform.SELECT}


@pytest.mark.parametrize(
    ("action_type", "extra_config"),
    [
        pytest.param("squawk", {}, id="squawk"),
        pytest.param("warn", {}, id="warn"),
        pytest.param(
            "issue_all_led_effect",
            {"effect_type": "Clear", "color": 200, "level": 100, "duration": 255},
            id="all_leds",
        ),
        pytest.param(
            "issue_individual_led_effect",
            {
                "effect_type": "Clear",
                "color": 200,
                "level": 100,
                "duration": 255,
                "led_number": 1,
            },
            id="individual_led",
        ),
    ],
)
async def test_action_zha_not_loaded(
    hass: HomeAssistant,
    unloaded_siren_device_id: str,
    action_type: str,
    extra_config: dict[str, int | str],
) -> None:
    """Test the actions fail with a Home Assistant error while ZHA is not loaded."""
    config = {
        "device_id": unloaded_siren_device_id,
        "domain": DOMAIN,
        "type": action_type,
        **extra_config,
    }

    with pytest.raises(HomeAssistantError) as exc_info:
        await device_action.async_call_action_from_config(hass, config, {}, None)

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "no_gateway"
