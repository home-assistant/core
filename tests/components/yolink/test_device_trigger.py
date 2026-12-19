"""The tests for YoLink device triggers."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_get_device_automations,
)
from pytest_unordered import unordered
from yolink.const import (
    ATTR_DEVICE_DIMMER,
    ATTR_DEVICE_SMART_REMOTER,
    ATTR_DEVICE_SWITCH,
)
from yolink.device import YoLinkDeviceMode
from yolink.devices import create_device
from yolink.http_client import YoLinkHttpClient
from yolink.model import BRDP

from homeassistant.components import automation
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.yolink.const import DOMAIN, YOLINK_EVENT
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("device_type", "model_name", "app_eui", "button_count"),
    [
        pytest.param(ATTR_DEVICE_SMART_REMOTER, "YS3604-UC", None, 4, id="remote-uc"),
        pytest.param(ATTR_DEVICE_SMART_REMOTER, "YS3614-EC", None, 2, id="remote-ec"),
        pytest.param(ATTR_DEVICE_SMART_REMOTER, "YS3604", None, 4, id="remote-base"),
        pytest.param(
            ATTR_DEVICE_SMART_REMOTER,
            None,
            "0000003614000000",
            2,
            id="remote-app-eui",
        ),
        pytest.param(ATTR_DEVICE_SWITCH, "YS5708-UC", None, 2, id="switch-uc"),
        pytest.param(ATTR_DEVICE_SWITCH, "YS5708", None, 2, id="switch-base"),
        pytest.param(
            ATTR_DEVICE_SWITCH, "YS5709-XX", None, 2, id="switch-other-suffix"
        ),
        pytest.param(
            ATTR_DEVICE_SWITCH, None, "0000005709000000", 2, id="switch-app-eui"
        ),
        pytest.param(ATTR_DEVICE_SWITCH, None, None, 0, id="switch-missing-model"),
    ],
)
async def test_get_triggers(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_type: str,
    model_name: str | None,
    app_eui: str | None,
    button_count: int,
) -> None:
    """Test button triggers based on the registered device model."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(code="000000", data={"state": {}})
    device = create_device(
        YoLinkDeviceMode(
            deviceId="button-device",
            name="Button Device",
            token="token",
            type=device_type,
            modelName=model_name,
            appEui=app_eui,
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, device.id), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry.model_id == device.model_name

    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    yolink_triggers = [trigger for trigger in triggers if trigger["domain"] == DOMAIN]
    assert yolink_triggers == unordered(
        [
            {
                "platform": "device",
                "domain": DOMAIN,
                "type": f"button_{button}_{press}_press",
                "device_id": device_entry.id,
                "metadata": {},
            }
            for button in range(1, button_count + 1)
            for press in ("short", "long")
        ]
    )


async def test_get_triggers_exception(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test get triggers when device type not flexfob."""
    config_entry = MockConfigEntry(domain=DOMAIN, data={})
    config_entry.add_to_hass(hass)
    device_entity = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
        model=ATTR_DEVICE_DIMMER,
        model_id=None,
    )

    expected_triggers = []
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entity.id
    )
    assert triggers == unordered(expected_triggers)


async def test_if_fires_on_event(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test for event triggers firing."""
    mac_address = "12:34:56:AB:CD:EF"
    connection = (dr.CONNECTION_NETWORK_MAC, mac_address)
    config_entry = MockConfigEntry(domain=DOMAIN, data={})
    config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={connection},
        identifiers={(DOMAIN, mac_address)},
        model=ATTR_DEVICE_SMART_REMOTER,
        model_id="YS3604-UC",
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "button_1_long_press",
                    },
                    "action": {
                        "service": "yolink.automation",
                        "data": {"message": "service called"},
                    },
                },
            ]
        },
    )

    device = device_registry.async_get_device_by_connection(
        connection, config_entry.entry_id
    )
    assert device is not None
    # Fake remote button long press.
    hass.bus.async_fire(
        event_type=YOLINK_EVENT,
        event_data={
            "type": "button_1_long_press",
            "device_id": device.id,
        },
    )
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["message"] == "service called"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("event_type", "trigger_type"),
    [
        pytest.param("Press", "button_1_short_press", id="short-press"),
        pytest.param("Hold", "button_1_long_press", id="long-press"),
    ],
)
async def test_remote_report_triggers_automation(
    hass: HomeAssistant,
    service_calls: list[ServiceCall],
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    event_type: str,
    trigger_type: str,
) -> None:
    """Test a remote report triggers an automation after integration setup."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(code="000000", data={"state": {}})
    device = create_device(
        YoLinkDeviceMode(
            deviceId="remote",
            name="Remote",
            token="token",
            type=ATTR_DEVICE_SMART_REMOTER,
            modelName="YS3604-UC",
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, device.id), mock_config_entry.entry_id
    )
    assert device_entry is not None
    triggers = await async_get_device_automations(
        hass, DeviceAutomationType.TRIGGER, device_entry.id
    )
    assert any(trigger["type"] == trigger_type for trigger in triggers)

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "device",
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": trigger_type,
                    },
                    "action": {
                        "service": "yolink.automation",
                        "data": {"message": "service called"},
                    },
                }
            ]
        },
    )
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"event": {"type": event_type, "keyMask": 2}})
    await hass.async_block_till_done()
    assert not service_calls

    listener.on_message(device, {"event": {"type": event_type, "keyMask": 1}})
    await hass.async_block_till_done()
    assert len(service_calls) == 1
    assert service_calls[0].data["message"] == "service called"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_report_after_device_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Ignore button reports after the remote's device registry entry is removed."""
    client = MagicMock(spec=YoLinkHttpClient)
    client.execute.return_value = BRDP(
        code="000000", data={"state": {}, "reportAt": dt_util.utcnow().isoformat()}
    )
    device = create_device(
        YoLinkDeviceMode(
            deviceId="remote",
            name="Remote",
            token="token",
            type="SmartRemoter",
            modelName="YS3604-UC",
        ),
        client,
    )
    mock_yolink_home.return_value.get_devices.return_value = [device]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "remote"), mock_config_entry.entry_id
    )
    assert entry is not None
    device_registry.async_remove_device(entry.id)
    events = async_capture_events(hass, YOLINK_EVENT)
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"event": {"type": "Press", "keyMask": 1}})
    await hass.async_block_till_done()
    assert not events
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    listener.on_message(device, {"event": {"type": "Press", "keyMask": 1}})
    await hass.async_block_till_done()
    assert not events
