"""Test the Teslemetry button platform."""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

import pytest
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.exceptions import InsufficientCredits

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.components.teslemetry.const import CREDITS_URL, DOMAIN
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from . import assert_entities, setup_platform
from .const import COMMAND_OK, METADATA

VIN = "LRW3F7EK4NC700000"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_button(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Tests that the button entities are correct."""

    entry = await setup_platform(hass, [Platform.BUTTON])
    assert_entities(hass, entry.entry_id, entity_registry, snapshot)


@pytest.mark.parametrize(
    ("name", "func", "args", "kwargs"),
    [
        ("wake", "wake_up", (), {}),
        ("flash_lights", "flash_lights", (), {}),
        ("honk_horn", "honk_horn", (), {}),
        ("keyless_driving", "remote_start_drive", (), {}),
        ("play_fart", "remote_boombox", (0,), {}),
        (
            "homelink",
            "trigger_homelink",
            (),
            {"lat": 32.87336, "lon": -117.22743},
        ),
        (
            "enable_keep_accessory_power",
            "set_keep_accessory_power_mode",
            (True,),
            {},
        ),
        (
            "disable_keep_accessory_power",
            "set_keep_accessory_power_mode",
            (False,),
            {},
        ),
    ],
)
async def test_press(
    hass: HomeAssistant,
    name: str,
    func: str,
    args: tuple[bool | int, ...],
    kwargs: dict[str, float],
) -> None:
    """Test pressing the API buttons."""
    await setup_platform(hass, [Platform.BUTTON])

    with patch(
        f"tesla_fleet_api.teslemetry.Vehicle.{func}",
        return_value=COMMAND_OK,
    ) as command:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: [f"button.test_{name}"]},
            blocking=True,
        )
        command.assert_called_once_with(*args, **kwargs)


@pytest.mark.parametrize(
    ("firmware", "expected"),
    [
        pytest.param("2025.32", False, id="below_threshold"),
        pytest.param("2025.38", True, id="at_threshold"),
    ],
)
async def test_keep_accessory_power_firmware_gate(
    hass: HomeAssistant,
    mock_metadata: AsyncMock,
    firmware: str,
    expected: bool,
) -> None:
    """Tests that keep accessory power buttons require firmware >= 2025.38."""

    metadata = deepcopy(METADATA)
    metadata["vehicles"][VIN]["firmware"] = firmware
    mock_metadata.return_value = metadata

    await setup_platform(hass, [Platform.BUTTON])

    # An ungated button proves setup ran, so a missing gated button is the gate.
    assert hass.states.get("button.test_wake") is not None
    assert (
        hass.states.get("button.test_enable_keep_accessory_power") is not None
    ) == expected
    assert (
        hass.states.get("button.test_disable_keep_accessory_power") is not None
    ) == expected


@pytest.mark.parametrize(
    ("firmware", "expected"),
    [
        pytest.param("2026.40", False, id="below_threshold"),
        pytest.param("2026.44", True, id="at_threshold"),
    ],
)
async def test_battery_preconditioning_firmware_gate(
    hass: HomeAssistant,
    mock_metadata: AsyncMock,
    firmware: str,
    expected: bool,
) -> None:
    """Tests that battery preconditioning buttons require firmware >= 2026.44."""

    metadata = deepcopy(METADATA)
    metadata["vehicles"][VIN]["firmware"] = firmware
    mock_metadata.return_value = metadata

    await setup_platform(hass, [Platform.BUTTON])

    assert hass.states.get("button.test_wake") is not None
    assert (
        hass.states.get("button.test_start_battery_preconditioning") is not None
    ) == expected
    assert (
        hass.states.get("button.test_stop_battery_preconditioning") is not None
    ) == expected


@pytest.mark.parametrize(
    ("name", "func"),
    [
        ("start_battery_preconditioning", "manual_preconditioning_start"),
        ("stop_battery_preconditioning", "manual_preconditioning_stop"),
    ],
)
async def test_press_battery_preconditioning(
    hass: HomeAssistant,
    mock_metadata: AsyncMock,
    name: str,
    func: str,
) -> None:
    """Test pressing the battery preconditioning buttons."""
    metadata = deepcopy(METADATA)
    metadata["vehicles"][VIN]["firmware"] = "2026.44"
    mock_metadata.return_value = metadata

    await setup_platform(hass, [Platform.BUTTON])

    with patch(
        f"tesla_fleet_api.teslemetry.Vehicle.{func}",
        return_value=COMMAND_OK,
    ) as command:
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: [f"button.test_{name}"]},
            blocking=True,
        )
        command.assert_called_once_with()


async def test_press_insufficient_credits(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test a command rejected for credits explains why and raises a repair."""
    entry = await setup_platform(hass, [Platform.BUTTON])

    with (
        patch(
            "tesla_fleet_api.teslemetry.Vehicle.flash_lights",
            side_effect=InsufficientCredits,
        ),
        pytest.raises(
            HomeAssistantError,
            match="Your Teslemetry account does not have enough command credits",
        ),
    ):
        await hass.services.async_call(
            BUTTON_DOMAIN,
            ButtonService.PRESS,
            {TargetKey.ENTITY_ID: ["button.test_flash_lights"]},
            blocking=True,
        )

    issue = issue_registry.async_get_issue(
        DOMAIN, f"insufficient_credits_{entry.entry_id}"
    )
    assert issue
    # Kept across a restart, as setup does not check credits.
    assert issue.is_persistent
    assert issue.learn_more_url == CREDITS_URL
    assert issue.translation_placeholders == {
        "account": entry.title,
        "credits_url": CREDITS_URL,
    }
