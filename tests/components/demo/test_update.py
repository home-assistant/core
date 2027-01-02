"""The tests for the demo update platform."""

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.update import (
    DOMAIN as UPDATE_DOMAIN,
    UpdateDeviceClass,
    UpdateEntityStateAttribute,
    UpdateInstallPhase,
    UpdateService,
    UpdateServiceArgument,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.setup import async_setup_component

ENTITY_MANUAL_ACTION = "update.demo_update_with_manual_action"
CONFIRM_ON_DEVICE = {
    "translation_domain": "demo",
    "translation_key": "confirm_on_device",
    "translation_placeholders": {},
}


@pytest.fixture
async def update_only() -> None:
    """Enable only the update platform."""
    with patch(
        "homeassistant.components.demo.COMPONENTS_WITH_CONFIG_ENTRY_DEMO_PLATFORM",
        [Platform.UPDATE],
    ):
        yield


@pytest.fixture(autouse=True)
async def setup_demo_update(hass: HomeAssistant, update_only) -> None:
    """Initialize setup demo update entity."""
    assert await async_setup_component(
        hass, UPDATE_DOMAIN, {"update": {"platform": "demo"}}
    )
    await hass.async_block_till_done()


def test_setup_params(hass: HomeAssistant) -> None:
    """Test the initial parameters."""
    state = hass.states.get("update.demo_update_no_install")
    assert state
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.TITLE] == "Awesomesoft Inc."
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1.0.1"
    assert (
        state.attributes[UpdateEntityStateAttribute.RELEASE_SUMMARY]
        == "Awesome update, fixing everything!"
    )
    assert (
        state.attributes[UpdateEntityStateAttribute.RELEASE_URL]
        == "https://www.example.com/release/1.0.1"
    )
    assert (
        state.attributes[EntityStateAttribute.ENTITY_PICTURE]
        == "/api/brands/integration/demo/icon.png"
    )

    state = hass.states.get("update.demo_no_update")
    assert state
    assert state.state == STATE_OFF
    assert state.attributes[UpdateEntityStateAttribute.TITLE] == "AdGuard Home"
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_SUMMARY] is None
    assert state.attributes[UpdateEntityStateAttribute.RELEASE_URL] is None
    assert (
        state.attributes[EntityStateAttribute.ENTITY_PICTURE]
        == "/api/brands/integration/demo/icon.png"
    )

    state = hass.states.get("update.demo_add_on")
    assert state
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.TITLE] == "AdGuard Home"
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.0.0"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1.0.1"
    assert (
        state.attributes[UpdateEntityStateAttribute.RELEASE_SUMMARY]
        == "Awesome update, fixing everything!"
    )
    assert (
        state.attributes[UpdateEntityStateAttribute.RELEASE_URL]
        == "https://www.example.com/release/1.0.1"
    )
    assert (
        state.attributes[EntityStateAttribute.ENTITY_PICTURE]
        == "/api/brands/integration/demo/icon.png"
    )

    state = hass.states.get("update.demo_living_room_bulb_update")
    assert state
    assert state.state == STATE_ON
    assert (
        state.attributes[UpdateEntityStateAttribute.TITLE] == "Philips Lamps Firmware"
    )
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.93.3"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1.94.2"
    assert (
        state.attributes[UpdateEntityStateAttribute.RELEASE_SUMMARY]
        == "Added support for effects"
    )
    assert (
        state.attributes[UpdateEntityStateAttribute.RELEASE_URL]
        == "https://www.example.com/release/1.93.3"
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == UpdateDeviceClass.FIRMWARE
    )
    assert (
        state.attributes[EntityStateAttribute.ENTITY_PICTURE]
        == "/api/brands/integration/demo/icon.png"
    )

    state = hass.states.get("update.demo_update_with_progress")
    assert state
    assert state.state == STATE_ON
    assert (
        state.attributes[UpdateEntityStateAttribute.TITLE] == "Philips Lamps Firmware"
    )
    assert state.attributes[UpdateEntityStateAttribute.INSTALLED_VERSION] == "1.93.3"
    assert state.attributes[UpdateEntityStateAttribute.LATEST_VERSION] == "1.94.2"
    assert (
        state.attributes[UpdateEntityStateAttribute.RELEASE_SUMMARY]
        == "Added support for effects"
    )
    assert (
        state.attributes[UpdateEntityStateAttribute.RELEASE_URL]
        == "https://www.example.com/release/1.93.3"
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == UpdateDeviceClass.FIRMWARE
    )
    assert (
        state.attributes[EntityStateAttribute.ENTITY_PICTURE]
        == "/api/brands/integration/demo/icon.png"
    )


@pytest.mark.parametrize(
    ("entity_id", "steps"),
    [
        ("update.demo_update_with_progress", 10),
        ("update.demo_update_with_decimal_progress", 1000),
    ],
)
async def test_update_with_progress(
    hass: HomeAssistant, entity_id: str, steps: int
) -> None:
    """Test update with progress."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    events = []
    async_track_state_change_event(
        hass,
        entity_id,
        # pylint: disable-next=unnecessary-lambda
        callback(lambda event: events.append(event)),
    )

    with patch("homeassistant.components.demo.update.FAKE_INSTALL_SLEEP_TIME", new=0):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    assert len(events) == steps + 1
    for i, event in enumerate(events[:steps]):
        new_state = event.data["new_state"]
        assert new_state.state == STATE_ON
        assert new_state.attributes[
            UpdateEntityStateAttribute.UPDATE_PERCENTAGE
        ] == pytest.approx(100 / steps * i)
    new_state = events[steps].data["new_state"]
    assert new_state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert new_state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None
    assert new_state.state == STATE_OFF


@pytest.mark.parametrize(
    ("entity_id", "steps"),
    [
        ("update.demo_update_with_progress", 10),
        ("update.demo_update_with_decimal_progress", 1000),
    ],
)
async def test_update_with_progress_raising(
    hass: HomeAssistant, entity_id: str, steps: int
) -> None:
    """Test update with progress failing to install."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert state.attributes[UpdateEntityStateAttribute.IN_PROGRESS] is False
    assert state.attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE] is None

    events = []
    async_track_state_change_event(
        hass,
        entity_id,
        # pylint: disable-next=unnecessary-lambda
        callback(lambda event: events.append(event)),
    )

    with (
        patch(
            "homeassistant.components.demo.update._fake_install",
            side_effect=[None, None, None, None, RuntimeError],
        ) as fake_sleep,
        pytest.raises(RuntimeError),
    ):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert fake_sleep.call_count == 5
    assert len(events) == 6
    for i, event in enumerate(events[:5]):
        new_state = event.data["new_state"]
        assert new_state.state == STATE_ON
        assert new_state.attributes[
            UpdateEntityStateAttribute.UPDATE_PERCENTAGE
        ] == pytest.approx(100 / steps * i)
    assert (
        events[5].data["new_state"].attributes[UpdateEntityStateAttribute.IN_PROGRESS]
        is False
    )
    assert (
        events[5]
        .data["new_state"]
        .attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE]
        is None
    )
    assert events[5].data["new_state"].state == STATE_ON


@pytest.mark.parametrize(
    ("backup", "backup_phases"),
    [
        pytest.param(False, [], id="without_backup"),
        pytest.param(True, [UpdateInstallPhase.BACKING_UP], id="with_backup"),
    ],
)
async def test_update_with_manual_action(
    hass: HomeAssistant,
    backup: bool,
    backup_phases: list[UpdateInstallPhase],
) -> None:
    """Test an update that reports its install phases and a manual action."""
    state = hass.states.get(ENTITY_MANUAL_ACTION)
    assert state
    assert state.state == STATE_ON
    assert (
        state.attributes[UpdateEntityStateAttribute.MANUAL_ACTION] == CONFIRM_ON_DEVICE
    )

    progress: list[tuple[UpdateInstallPhase | None, int | None, Any]] = []

    @callback
    def _record_progress(event: Event[EventStateChangedData]) -> None:
        attributes = event.data["new_state"].attributes
        progress.append(
            (
                attributes[UpdateEntityStateAttribute.INSTALL_PHASE],
                attributes[UpdateEntityStateAttribute.UPDATE_PERCENTAGE],
                attributes[UpdateEntityStateAttribute.MANUAL_ACTION],
            )
        )

    async_track_state_change_event(hass, ENTITY_MANUAL_ACTION, _record_progress)

    with patch("homeassistant.components.demo.update.FAKE_INSTALL_SLEEP_TIME", new=0):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            UpdateService.INSTALL,
            {
                TargetKey.ENTITY_ID: ENTITY_MANUAL_ACTION,
                UpdateServiceArgument.BACKUP: backup,
            },
            blocking=True,
        )

    # The manual action is no longer reported once the update is installed
    assert progress == [
        (UpdateInstallPhase.PREPARING, None, CONFIRM_ON_DEVICE),
        *((phase, None, CONFIRM_ON_DEVICE) for phase in backup_phases),
        (UpdateInstallPhase.WAITING, None, CONFIRM_ON_DEVICE),
        *(
            (UpdateInstallPhase.DOWNLOADING, percentage, CONFIRM_ON_DEVICE)
            for percentage in range(0, 100, 10)
        ),
        (UpdateInstallPhase.WAITING_FOR_USER, None, CONFIRM_ON_DEVICE),
        (UpdateInstallPhase.INSTALLING, None, CONFIRM_ON_DEVICE),
        (UpdateInstallPhase.RESTARTING, None, CONFIRM_ON_DEVICE),
        (UpdateInstallPhase.FINISHING, None, CONFIRM_ON_DEVICE),
        (None, None, None),
    ]
    state = hass.states.get(ENTITY_MANUAL_ACTION)
    assert state
    assert state.state == STATE_OFF


async def test_manual_action_with_release_notes_message(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test the release notes message of the update with a manual action."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "update/release_notes", "entity_id": ENTITY_MANUAL_ACTION}
    )
    result = await client.receive_json()
    assert result["success"]
    assert result["result"]["messages"] == [
        {"severity": "info", "message": "The device restarts at the end of the update."}
    ]
