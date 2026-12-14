"""Test DoorBird cameras."""

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from doorbirdpy import DoorBird, DoorBirdScheduleEntry
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.camera import (
    CameraState,
    async_get_image,
    async_get_stream_source,
)
from homeassistant.components.doorbird.const import (
    CONF_EVENTS,
    DEFAULT_DOORBELL_EVENT,
    DEFAULT_MOTION_EVENT,
    DOMAIN,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from . import (
    VALID_CONFIG,
    get_mock_doorbird_api,
    mock_not_found_exception,
    mock_webhook_call,
)
from .conftest import DoorbirdMockerType

LIVE_CAMERA_ENTITY_ID = "camera.mydoorbird_live"
LIVE_1080P_CAMERA_ENTITY_ID = "camera.mydoorbird_live_1080p"
LAST_RING_CAMERA_ENTITY_ID = "camera.mydoorbird_last_ring"
LAST_MOTION_CAMERA_ENTITY_ID = "camera.mydoorbird_last_motion"
LAST_RING_ISSUE_ID = "deprecated_camera_1234ABCD_last_ring"


def create_stale_issue(hass: HomeAssistant, issue_id: str) -> None:
    """Create a repair issue left over from an earlier setup."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_camera_last_ring",
        translation_placeholders={
            "entity_id": LAST_RING_CAMERA_ENTITY_ID,
            "entity_name": "Last ring",
            "docs_url": "",
        },
    )


async def test_doorbird_live_camera(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the live camera, which has no image entity replacement."""
    doorbird_entry = await doorbird_mocker()
    assert hass.states.get(LIVE_CAMERA_ENTITY_ID).state == CameraState.IDLE
    assert await async_get_stream_source(hass, LIVE_CAMERA_ENTITY_ID) is not None
    api = doorbird_entry.api
    api.get_image.side_effect = mock_not_found_exception()
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, LIVE_CAMERA_ENTITY_ID)
    api.get_image.side_effect = TimeoutError()
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, LIVE_CAMERA_ENTITY_ID)
    api.get_image.side_effect = None
    assert (await async_get_image(hass, LIVE_CAMERA_ENTITY_ID)).content == b"image"
    api.get_image.return_value = b"notyet"
    # Ensure rate limit works
    assert (await async_get_image(hass, LIVE_CAMERA_ENTITY_ID)).content == b"image"

    freezer.tick(60)
    assert (await async_get_image(hass, LIVE_CAMERA_ENTITY_ID)).content == b"notyet"


async def test_live_1080p_camera_disabled_by_default(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the 1080p camera is disabled by default."""
    await doorbird_mocker()

    assert hass.states.get(LIVE_1080P_CAMERA_ENTITY_ID) is None
    entry = entity_registry.async_get(LIVE_1080P_CAMERA_ENTITY_ID)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_live_1080p_camera(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
) -> None:
    """Test the 1080p camera streams from the 1080p RTSP URL."""
    doorbird_entry = await doorbird_mocker()

    assert hass.states.get(LIVE_1080P_CAMERA_ENTITY_ID).state == CameraState.IDLE
    assert (
        await async_get_stream_source(hass, LIVE_1080P_CAMERA_ENTITY_ID)
        == doorbird_entry.api.rtsp_live_video_1080p_url
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "entity_id",
    [
        pytest.param(LIVE_CAMERA_ENTITY_ID, id="live"),
        pytest.param(LIVE_1080P_CAMERA_ENTITY_ID, id="live_1080p"),
    ],
)
@pytest.mark.parametrize(
    "event",
    [
        pytest.param("mydoorbird_doorbell", id="doorbell"),
        pytest.param("mydoorbird_motion", id="motion"),
    ],
)
async def test_live_camera_refreshes_on_event(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    doorbird_mocker: DoorbirdMockerType,
    entity_id: str,
    event: str,
) -> None:
    """Test a doorbell or motion event makes the live camera fetch a new image."""
    doorbird_entry = await doorbird_mocker()
    client = await hass_client()
    api = doorbird_entry.api
    assert (await async_get_image(hass, entity_id)).content == b"image"
    api.get_image.return_value = b"visitor"
    assert (await async_get_image(hass, entity_id)).content == b"image"

    await mock_webhook_call(doorbird_entry.entry, client, event)

    assert (await async_get_image(hass, entity_id)).content == b"visitor"


async def test_live_camera_event_during_fetch(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    doorbird_mocker: DoorbirdMockerType,
) -> None:
    """Test a fetch started before an event neither delays nor replaces a new one."""
    doorbird_entry = await doorbird_mocker()
    client = await hass_client()
    api = doorbird_entry.api
    before = hass.loop.create_future()
    visitor = hass.loop.create_future()
    visitor.set_result(b"visitor")
    fetches = [before, visitor]

    async def get_image(*args: object, **kwargs: object) -> bytes:
        return await fetches.pop(0)

    api.get_image.side_effect = get_image
    in_flight = hass.async_create_task(async_get_image(hass, LIVE_CAMERA_ENTITY_ID))
    await mock_webhook_call(doorbird_entry.entry, client, "mydoorbird_doorbell")

    async with asyncio.timeout(1):
        image = await async_get_image(hass, LIVE_CAMERA_ENTITY_ID)
    assert image.content == b"visitor"

    before.set_result(b"before")
    assert (await in_flight).content == b"before"
    assert (await async_get_image(hass, LIVE_CAMERA_ENTITY_ID)).content == b"visitor"
    assert api.get_image.call_count == 2


async def test_live_camera_snapshot_from_event_automation(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    doorbird_mocker: DoorbirdMockerType,
    tmp_path: Path,
) -> None:
    """Test an automation triggered by a ring snapshots the image taken after it."""
    snapshot = tmp_path / "snapshot.jpg"
    assert await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: {
                "triggers": {
                    "trigger": "event",
                    "event_type": "doorbird_mydoorbird_doorbell",
                },
                "actions": {
                    "action": "camera.snapshot",
                    "target": {"entity_id": LIVE_CAMERA_ENTITY_ID},
                    "data": {"filename": str(snapshot)},
                },
            }
        },
    )
    doorbird_entry = await doorbird_mocker()
    client = await hass_client()
    assert (await async_get_image(hass, LIVE_CAMERA_ENTITY_ID)).content == b"image"
    doorbird_entry.api.get_image.return_value = b"visitor"

    with patch.object(hass.config, "is_allowed_path", return_value=True):
        await mock_webhook_call(doorbird_entry.entry, client, "mydoorbird_doorbell")
        await hass.async_block_till_done()

    assert snapshot.read_bytes() == b"visitor"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("entity_id", "resolution"),
    [
        pytest.param(LIVE_CAMERA_ENTITY_ID, "1280x720", id="live"),
        pytest.param(LIVE_1080P_CAMERA_ENTITY_ID, "1920x1080", id="live_1080p"),
    ],
)
async def test_live_camera_image_url(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    doorbird_info: dict[str, Any],
    doorbird_schedule: list[DoorBirdScheduleEntry],
    doorbird_favorites: dict[str, dict[str, Any]],
    entity_id: str,
    resolution: str,
) -> None:
    """Test the live cameras fetch a still matching their stream resolution."""
    api = get_mock_doorbird_api(
        info=doorbird_info, schedule=doorbird_schedule, favorites=doorbird_favorites
    )
    api.live_image_url.side_effect = DoorBird(
        "1.2.3.4", "user", "pass", http_session=MagicMock()
    ).live_image_url
    await doorbird_mocker(api=api)

    await async_get_image(hass, entity_id)

    api.get_image.assert_awaited_once_with(
        f"http://user:pass@1.2.3.4:80/bha-api/image.cgi?resolution={resolution}",
        timeout=15,
    )


@pytest.mark.parametrize(
    ("camera_id", "entity_id"),
    [
        pytest.param("last_ring", LAST_RING_CAMERA_ENTITY_ID, id="last_ring"),
        pytest.param("last_motion", LAST_MOTION_CAMERA_ENTITY_ID, id="last_motion"),
    ],
)
async def test_deprecated_camera_not_created_for_new_installs(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    camera_id: str,
    entity_id: str,
) -> None:
    """Test the deprecated still cameras are not created on a fresh install."""
    create_stale_issue(hass, f"deprecated_camera_1234ABCD_{camera_id}")

    await doorbird_mocker()

    assert hass.states.get(entity_id) is None
    assert (
        entity_registry.async_get_entity_id(
            Platform.CAMERA, DOMAIN, f"1234ABCD_{camera_id}"
        )
        is None
    )
    assert (
        DOMAIN,
        f"deprecated_camera_1234ABCD_{camera_id}",
    ) not in issue_registry.issues


@pytest.mark.parametrize(
    ("camera_id", "entity_id"),
    [
        pytest.param("last_ring", LAST_RING_CAMERA_ENTITY_ID, id="last_ring"),
        pytest.param("last_motion", LAST_MOTION_CAMERA_ENTITY_ID, id="last_motion"),
    ],
)
async def test_deprecated_camera_kept_and_flagged(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    camera_id: str,
    entity_id: str,
) -> None:
    """Test an existing still camera is kept and raises a repair issue."""
    entity_registry.async_get_or_create(
        Platform.CAMERA,
        DOMAIN,
        f"1234ABCD_{camera_id}",
        suggested_object_id=f"mydoorbird_{camera_id}",
    )

    doorbird_entry = await doorbird_mocker()

    assert hass.states.get(entity_id).state == CameraState.IDLE
    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_camera_1234ABCD_{camera_id}"
    )
    assert issue is not None
    assert issue.translation_key == f"deprecated_camera_{camera_id}"
    assert issue.translation_placeholders["entity_id"] == entity_id
    assert issue.config_entry_id == doorbird_entry.entry.entry_id


async def test_deprecated_camera_issue_names_renamed_entity(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue names the entity id the user gave the camera."""
    entity_registry.async_get_or_create(
        Platform.CAMERA,
        DOMAIN,
        "1234ABCD_last_ring",
        suggested_object_id="front_door_ring_snapshot",
    )

    await doorbird_mocker()

    issue = issue_registry.async_get_issue(DOMAIN, LAST_RING_ISSUE_ID)
    assert issue is not None
    assert issue.translation_placeholders["entity_id"] == (
        "camera.front_door_ring_snapshot"
    )


@pytest.mark.parametrize(
    "camera_id",
    [
        pytest.param("last_ring", id="last_ring"),
        pytest.param("last_motion", id="last_motion"),
    ],
)
async def test_deprecated_camera_removed_when_disabled(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    camera_id: str,
) -> None:
    """Test a disabled still camera is removed and the repair issue cleared."""
    entity_registry.async_get_or_create(
        Platform.CAMERA,
        DOMAIN,
        f"1234ABCD_{camera_id}",
        suggested_object_id=f"mydoorbird_{camera_id}",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    create_stale_issue(hass, f"deprecated_camera_1234ABCD_{camera_id}")

    await doorbird_mocker()

    assert (
        entity_registry.async_get_entity_id(
            Platform.CAMERA, DOMAIN, f"1234ABCD_{camera_id}"
        )
        is None
    )
    assert (
        DOMAIN,
        f"deprecated_camera_1234ABCD_{camera_id}",
    ) not in issue_registry.issues


async def test_deprecated_camera_kept_when_disabled_by_device(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a camera disabled along with its device is neither removed nor flagged."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="1CCAE3AAAAAA",
        data=VALID_CONFIG,
        options={CONF_EVENTS: [DEFAULT_DOORBELL_EVENT, DEFAULT_MOTION_EVENT]},
    )
    entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "1234ABCD")},
        disabled_by=dr.DeviceEntryDisabler.USER,
    )
    entity_registry.async_get_or_create(
        Platform.CAMERA,
        DOMAIN,
        "1234ABCD_last_ring",
        config_entry=entry,
        device_id=device_entry.id,
        suggested_object_id="mydoorbird_last_ring",
    )
    create_stale_issue(hass, LAST_RING_ISSUE_ID)

    await doorbird_mocker(entry=entry)

    assert entity_registry.async_get(LAST_RING_CAMERA_ENTITY_ID) is not None
    assert (DOMAIN, LAST_RING_ISSUE_ID) not in issue_registry.issues


@pytest.mark.parametrize(
    ("automation_id", "expected_item"),
    [
        pytest.param(
            {"id": "test_automation"},
            "[test_automation](/config/automation/edit/test_automation)",
            id="registered",
        ),
        pytest.param({}, "`automation.test_automation`", id="yaml_without_id"),
    ],
)
async def test_deprecated_camera_issue_lists_automations(
    hass: HomeAssistant,
    doorbird_mocker: DoorbirdMockerType,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    automation_id: dict[str, str],
    expected_item: str,
) -> None:
    """Test the issue lists the automations still using the camera."""
    entity_registry.async_get_or_create(
        Platform.CAMERA,
        DOMAIN,
        "1234ABCD_last_ring",
        suggested_object_id="mydoorbird_last_ring",
    )
    assert await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: {
                **automation_id,
                "alias": "test_automation",
                "triggers": {
                    "trigger": "state",
                    "entity_id": LAST_RING_CAMERA_ENTITY_ID,
                },
                "actions": {"action": "notify.notify", "data": {}},
            }
        },
    )

    await doorbird_mocker()

    issue = issue_registry.async_get_issue(DOMAIN, LAST_RING_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "deprecated_camera_last_ring_scripts"
    assert issue.translation_placeholders["items"] == f"- {expected_item}"
