"""The tests for RFXCOM RFXtrx device actions."""

from typing import Any, NamedTuple
from unittest.mock import Mock

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_get_device_automations
from pytest_unordered import unordered
import RFXtrx

from homeassistant.components import automation
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.components.rfxtrx import DOMAIN, device_action
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.template import Template
from homeassistant.setup import async_setup_component

from .conftest import create_rfx_test_entry, get_device_identifier


class DeviceTestData(NamedTuple):
    """Test data linked to a device."""

    code: str
    device_identifier: tuple[str, str]


DEVICE_LIGHTING_1 = DeviceTestData("0710002a45050170", ("rfxtrx", "10_0_E5"))

DEVICE_BLINDS_1 = DeviceTestData("09190000009ba8010100", ("rfxtrx", "19_0_009ba8:1"))

DEVICE_TEMPHUM_1 = DeviceTestData("0a52080705020095220269", ("rfxtrx", "52_8_05:02"))


@pytest.mark.parametrize("device", [DEVICE_LIGHTING_1, DEVICE_TEMPHUM_1])
async def test_device_test_data(rfxtrx, device: DeviceTestData) -> None:
    """Verify that our testing data remains correct."""
    pkt: RFXtrx.lowlevel.Packet = RFXtrx.lowlevel.parse(bytearray.fromhex(device.code))
    assert device.device_identifier == (
        "rfxtrx",
        f"{pkt.packettype:x}_{pkt.subtype:x}_{pkt.id_string}",
    )


async def setup_entry(hass: HomeAssistant, devices: dict[str, Any]) -> MockConfigEntry:
    """Construct a config setup."""
    mock_entry = create_rfx_test_entry(devices=devices)
    mock_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    await hass.async_start()

    return mock_entry


def _get_expected_actions(data):
    for value in data.values():
        yield {"type": "send_command", "subtype": value}


@pytest.mark.parametrize(
    ("device", "expected"),
    [
        (
            DEVICE_LIGHTING_1,
            list(_get_expected_actions(RFXtrx.lowlevel.Lighting1.COMMANDS)),
        ),
        (
            DEVICE_BLINDS_1,
            list(_get_expected_actions(RFXtrx.lowlevel.RollerTrol.COMMANDS)),
        ),
        (DEVICE_TEMPHUM_1, []),
    ],
)
async def test_get_actions(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    device: DeviceTestData,
    expected,
) -> None:
    """Test we get the expected actions from a rfxtrx."""
    mock_entry = await setup_entry(hass, {device.code: {}})

    device_entry = device_registry.async_get_device_by_identifier(
        get_device_identifier(mock_entry, device.device_identifier[1]),
        mock_entry.entry_id,
    )
    assert device_entry

    actions = await async_get_device_automations(
        hass, DeviceAutomationType.ACTION, device_entry.id
    )
    actions = [action for action in actions if action["domain"] == DOMAIN]

    expected_actions = [
        {"domain": DOMAIN, "device_id": device_entry.id, "metadata": {}, **action_type}
        for action_type in expected
    ]

    assert actions == unordered(expected_actions)


@pytest.mark.parametrize(
    ("device", "config", "expected"),
    [
        (
            DEVICE_LIGHTING_1,
            {"type": "send_command", "subtype": "On"},
            "0710000045050100",
        ),
        (
            DEVICE_LIGHTING_1,
            {"type": "send_command", "subtype": "Off"},
            "0710000045050000",
        ),
        (
            DEVICE_BLINDS_1,
            {"type": "send_command", "subtype": "Stop"},
            "09190000009ba8010200",
        ),
    ],
)
async def test_action(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    rfxtrx: RFXtrx.Connect,
    device: DeviceTestData,
    config,
    expected,
) -> None:
    """Test for actions."""

    mock_entry = await setup_entry(hass, {device.code: {}})

    device_entry = device_registry.async_get_device_by_identifier(
        get_device_identifier(mock_entry, device.device_identifier[1]),
        mock_entry.entry_id,
    )
    assert device_entry

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "event",
                        "event_type": "test_event",
                    },
                    "action": {
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        **config,
                    },
                },
            ]
        },
    )

    hass.bus.async_fire("test_event")
    await hass.async_block_till_done()

    rfxtrx.transport.send.assert_called_once_with(bytearray.fromhex(expected))


async def test_action_templated_enabled(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    rfxtrx: Mock,
) -> None:
    """Test calling a validated action which has a templated enabled option."""
    device = DEVICE_LIGHTING_1

    mock_entry = await setup_entry(hass, {device.code: {}})

    device_entry = device_registry.async_get_device_by_identifier(
        get_device_identifier(mock_entry, device.device_identifier[1]),
        mock_entry.entry_id,
    )
    assert device_entry

    # Validation turns a templated enabled option into a Template object
    await device_action.async_call_action_from_config(
        hass,
        {
            "domain": DOMAIN,
            "device_id": device_entry.id,
            "type": "send_command",
            "subtype": "On",
            "enabled": Template("{{ true }}", hass),
        },
        {},
        None,
    )

    rfxtrx.transport.send.assert_called_once_with(bytearray.fromhex("0710000045050100"))


async def test_get_actions_missing_identifier(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test we get no actions for a device without a rfxtrx identifier."""
    mock_entry = await setup_entry(hass, {})

    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={("dummy_only", "id")},
    )

    assert await device_action.async_get_actions(hass, device_entry.id) == []


async def test_get_actions_missing_subentry(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test we get no actions for a device pointing at a removed subentry."""
    mock_entry = await setup_entry(hass, {})

    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        identifiers={(DOMAIN, "not_a_real_subentry_id")},
    )

    assert await device_action.async_get_actions(hass, device_entry.id) == []


async def test_get_actions_invalid_event_code(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test we get no actions for a device whose subentry has an invalid event code."""
    mock_entry = await setup_entry(hass, {"invalid": {}})
    subentry = next(iter(mock_entry.subentries.values()))

    device_entry = device_registry.async_get_or_create(
        config_entry_id=mock_entry.entry_id,
        config_subentry_id=subentry.subentry_id,
        identifiers={(DOMAIN, subentry.subentry_id)},
    )

    assert await device_action.async_get_actions(hass, device_entry.id) == []


async def test_invalid_action(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for invalid actions."""
    device = DEVICE_LIGHTING_1

    mock_entry = await setup_entry(hass, {device.code: {}})

    device_entry = device_registry.async_get_device_by_identifier(
        get_device_identifier(mock_entry, device.device_identifier[1]),
        mock_entry.entry_id,
    )
    assert device_entry

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "event",
                        "event_type": "test_event",
                    },
                    "action": {
                        "domain": DOMAIN,
                        "device_id": device_entry.id,
                        "type": "send_command",
                        "subtype": "invalid",
                    },
                },
            ]
        },
    )
    await hass.async_block_till_done()

    assert "Subtype invalid not found in device commands" in caplog.text


async def test_action_not_connected(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test an action when RFXtrx is not connected."""
    device = DEVICE_LIGHTING_1

    mock_entry = await setup_entry(hass, {device.code: {}})

    device_entry = device_registry.async_get_device_by_identifier(
        get_device_identifier(mock_entry, device.device_identifier[1]),
        mock_entry.entry_id,
    )
    assert device_entry

    await hass.config_entries.async_unload(mock_entry.entry_id)

    with pytest.raises(HomeAssistantError, match="RFXtrx is not connected"):
        await device_action.async_call_action_from_config(
            hass,
            {
                "domain": DOMAIN,
                "device_id": device_entry.id,
                "type": "send_command",
                "subtype": "On",
            },
            {},
            None,
        )
