"""Tests for the LaMetric notify platform."""

from typing import Any
from unittest.mock import MagicMock, patch

from demetriek import (
    LaMetricConnectionError,
    LaMetricError,
    Model,
    Notification,
    NotificationIconType,
    NotificationPriority,
    NotificationSound,
    NotificationSoundCategory,
    Simple,
    Sound,
    SoundURL,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lametric.const import DOMAIN
from homeassistant.components.lametric.services import (
    LaMetricService,
    LaMetricServiceArgument,
)
from homeassistant.components.media_source import PlayMedia
from homeassistant.components.notify import (
    DOMAIN as NOTIFY_DOMAIN,
    NotifyService,
    NotifyServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir

NOTIFY_SERVICE = "frenck_s_lametric"
ENTITY_ID = "notify.frenck_s_lametric_message"

pytestmark = [
    pytest.mark.parametrize("init_integration", [Platform.NOTIFY], indirect=True),
    pytest.mark.usefixtures("init_integration"),
]


async def test_notification_defaults(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test the LaMetric notification defaults."""
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NOTIFY_SERVICE,
        {
            NotifyServiceArgument.MESSAGE: (
                "Try not to become a man of success. Rather become a man of value"
            ),
        },
        blocking=True,
    )

    assert len(mock_lametric.notify.mock_calls) == 1

    notification: Notification = mock_lametric.notify.mock_calls[0][2]["notification"]
    assert notification.icon_type is NotificationIconType.NONE
    assert notification.life_time is None
    assert notification.model.cycles == 1
    assert notification.model.sound is None
    assert notification.notification_id is None
    assert notification.notification_type is None
    assert notification.priority is NotificationPriority.INFO

    assert len(notification.model.frames) == 1
    frame = notification.model.frames[0]
    assert type(frame) is Simple
    assert frame.icon == "a7956"
    assert (
        frame.text == "Try not to become a man of success. Rather become a man of value"
    )


@pytest.mark.usefixtures("mock_lametric")
async def test_notification_deprecated_action(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the legacy notify action creates a deprecation issue."""
    assert not issue_registry.issues

    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NOTIFY_SERVICE,
        {NotifyServiceArgument.MESSAGE: "Hello"},
        blocking=True,
    )

    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_notify_action_{NOTIFY_SERVICE}"
    )
    assert issue is not None
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.config_entry_id == mock_config_entry.entry_id
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "deprecated_notify_action"
    assert issue.translation_placeholders == {
        "action": f"{NOTIFY_DOMAIN}.{NOTIFY_SERVICE}",
        "entity_id": ENTITY_ID,
        "title": "Frenck's LaMetric",
    }

    # Removing the integration removes the issue, as its action is gone too
    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    assert not issue_registry.async_get_issue(
        DOMAIN, f"deprecated_notify_action_{NOTIFY_SERVICE}"
    )


async def test_notification_options(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test the LaMetric notification options."""
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NOTIFY_SERVICE,
        {
            NotifyServiceArgument.MESSAGE: "The secret of getting ahead is getting started",
            NotifyServiceArgument.DATA: {
                "icon": "1234",
                "sound": "positive1",
                "cycles": 3,
                "icon_type": "alert",
                "priority": "critical",
            },
        },
        blocking=True,
    )

    assert len(mock_lametric.notify.mock_calls) == 1

    notification: Notification = mock_lametric.notify.mock_calls[0][2]["notification"]
    assert notification.icon_type is NotificationIconType.ALERT
    assert notification.life_time is None
    assert notification.model.cycles == 3
    assert notification.model.sound is not None
    assert notification.model.sound.category is NotificationSoundCategory.NOTIFICATIONS
    assert notification.model.sound.sound is NotificationSound.POSITIVE1
    assert notification.model.sound.repeat == 1
    assert notification.notification_id is None
    assert notification.notification_type is None
    assert notification.priority is NotificationPriority.CRITICAL

    assert len(notification.model.frames) == 1
    frame = notification.model.frames[0]
    assert type(frame) is Simple
    assert frame.icon == "1234"
    assert frame.text == "The secret of getting ahead is getting started"


@pytest.mark.parametrize("repeat", [0, 3])
async def test_notification_sound_repeat(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    repeat: int,
) -> None:
    """Test the sound repeat count is passed to the device."""
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NOTIFY_SERVICE,
        {
            NotifyServiceArgument.MESSAGE: "Meow!",
            NotifyServiceArgument.DATA: {"sound": "positive1", "repeat": repeat},
        },
        blocking=True,
    )

    assert len(mock_lametric.notify.mock_calls) == 1

    notification: Notification = mock_lametric.notify.mock_calls[0][2]["notification"]
    assert notification.model.sound is not None
    assert notification.model.sound.sound is NotificationSound.POSITIVE1
    assert notification.model.sound.repeat == repeat


@pytest.mark.parametrize(
    "sound_data",
    [
        pytest.param({"sound": "positive1"}, id="sound"),
        # The count is refused even when it cannot apply to the sound at all,
        # like a URL that has no fallback.
        pytest.param({"sound_url": "https://example.com/doorbell.mp3"}, id="sound_url"),
    ],
)
@pytest.mark.parametrize(
    "repeat",
    [
        pytest.param(None, id="none"),
        pytest.param("abc", id="string"),
        pytest.param(-1, id="negative"),
    ],
)
async def test_notification_invalid_repeat(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    sound_data: dict[str, str],
    repeat: int | str | None,
) -> None:
    """Test an invalid sound repeat count is refused without calling the device."""
    with pytest.raises(ServiceValidationError, match="Invalid repeat value"):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NOTIFY_SERVICE,
            {
                NotifyServiceArgument.MESSAGE: "Meow!",
                NotifyServiceArgument.DATA: {**sound_data, "repeat": repeat},
            },
            blocking=True,
        )

    mock_lametric.notify.assert_not_called()


async def test_notification_unknown_sound(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test an unknown sound is refused, naming the sound."""
    with pytest.raises(ServiceValidationError, match="Unknown sound: nope"):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NOTIFY_SERVICE,
            {
                NotifyServiceArgument.MESSAGE: "Silence is golden",
                NotifyServiceArgument.DATA: {"sound": "nope"},
            },
            blocking=True,
        )

    mock_lametric.notify.assert_not_called()


async def test_notification_error(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test the LaMetric notification error."""
    mock_lametric.notify.side_effect = LaMetricError("Fail to validate")

    with pytest.raises(
        HomeAssistantError,
        match="Could not send the notification to the LaMetric device: Fail to validate",
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NOTIFY_SERVICE,
            {
                NotifyServiceArgument.MESSAGE: "It's failure that gives you the proper perspective",
            },
            blocking=True,
        )


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.freeze_time("2022-09-19 12:07:30")
async def test_send_message(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test sending a message through the LaMetric notify entity."""
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NotifyService.SEND_MESSAGE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            NotifyServiceArgument.MESSAGE: "The way to get started is to quit talking and begin doing",
        },
        blocking=True,
    )

    mock_lametric.notify.assert_called_once_with(
        notification=Notification(
            icon_type=NotificationIconType.NONE,
            priority=NotificationPriority.INFO,
            model=Model(
                frames=[
                    Simple(
                        text="The way to get started is to quit talking and begin doing"
                    )
                ]
            ),
        )
    )

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "2022-09-19T12:07:30+00:00"


@pytest.mark.parametrize(
    ("side_effect", "translation_key", "expected_state"),
    [
        pytest.param(
            LaMetricError,
            "invalid_response",
            STATE_UNKNOWN,
            id="error",
        ),
        pytest.param(
            LaMetricConnectionError,
            "communication_error",
            STATE_UNAVAILABLE,
            id="connection_error",
        ),
    ],
)
async def test_send_message_error(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    side_effect: type[LaMetricError],
    translation_key: str,
    expected_state: str,
) -> None:
    """Test error handling of the LaMetric notify entity."""
    mock_lametric.notify.side_effect = side_effect

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NotifyService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                NotifyServiceArgument.MESSAGE: "It's failure that gives you the proper perspective",
            },
            blocking=True,
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == expected_state


@pytest.mark.freeze_time("2022-09-19 12:07:30")
@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param(
            {},
            Notification(
                icon_type=NotificationIconType.NONE,
                priority=NotificationPriority.INFO,
                model=Model(frames=[Simple(icon="a7956", text="Hello")], cycles=1),
            ),
            id="defaults",
        ),
        pytest.param(
            {
                LaMetricServiceArgument.ICON: "6916",
                LaMetricServiceArgument.ICON_TYPE: "info",
                LaMetricServiceArgument.PRIORITY: "critical",
                LaMetricServiceArgument.CYCLES: 3,
                LaMetricServiceArgument.SOUND: "cat",
                LaMetricServiceArgument.REPEAT: 2,
            },
            Notification(
                icon_type=NotificationIconType.INFO,
                priority=NotificationPriority.CRITICAL,
                model=Model(
                    frames=[Simple(icon="6916", text="Hello")],
                    cycles=3,
                    sound=Sound(sound=NotificationSound.CAT, category=None, repeat=2),
                ),
            ),
            id="all_options",
        ),
    ],
)
async def test_send_lametric_message(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    options: dict[str, Any],
    expected: Notification,
) -> None:
    """Test sending a message with the lametric.send_message action."""
    await hass.services.async_call(
        DOMAIN,
        LaMetricService.SEND_MESSAGE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LaMetricServiceArgument.MESSAGE: "Hello",
            **options,
        },
        blocking=True,
    )

    mock_lametric.notify.assert_called_once_with(notification=expected)

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == "2022-09-19T12:07:30+00:00"


@pytest.mark.parametrize(
    ("side_effect", "translation_key", "expected_state"),
    [
        pytest.param(
            LaMetricError,
            "invalid_response",
            STATE_UNKNOWN,
            id="error",
        ),
        pytest.param(
            LaMetricConnectionError,
            "communication_error",
            STATE_UNAVAILABLE,
            id="connection_error",
        ),
    ],
)
async def test_send_lametric_message_error(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    side_effect: type[LaMetricError],
    translation_key: str,
    expected_state: str,
) -> None:
    """Test a failing lametric.send_message action."""
    mock_lametric.notify.side_effect = side_effect

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            LaMetricService.SEND_MESSAGE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                LaMetricServiceArgument.MESSAGE: "Hello",
            },
            blocking=True,
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == translation_key

    state = hass.states.get(ENTITY_ID)
    assert state
    assert state.state == expected_state


@pytest.mark.parametrize("device_fixture", ["device_sa5_bluetooth_unavailable"])
async def test_notification_without_audio(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test the sound is left out for a device that cannot play it."""
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        "sky",
        {
            NotifyServiceArgument.MESSAGE: "Meow!",
            NotifyServiceArgument.DATA: {"sound": "cat"},
        },
        blocking=True,
    )

    notification: Notification = mock_lametric.notify.mock_calls[0][2]["notification"]
    assert notification.model.sound is None


@pytest.mark.parametrize("device_fixture", ["device_sa5_bluetooth_unavailable"])
async def test_notification_unknown_sound_without_audio(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test an unknown sound is still refused for a device without audio."""
    with pytest.raises(ServiceValidationError, match="Unknown sound: nope"):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            "sky",
            {
                NotifyServiceArgument.MESSAGE: "Silence is golden",
                NotifyServiceArgument.DATA: {"sound": "nope"},
            },
            blocking=True,
        )

    mock_lametric.notify.assert_not_called()


@pytest.mark.parametrize("repeat", [1, 3])
async def test_notification_sound_url(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
    repeat: int,
) -> None:
    """Test sending a notification with a sound from a URL, and a fallback.

    The device API cannot repeat a sound fetched from a URL, so the count
    applies to the fallback only.
    """
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        NOTIFY_SERVICE,
        {
            NotifyServiceArgument.MESSAGE: "Ding dong!",
            NotifyServiceArgument.DATA: {
                "sound_url": "https://example.com/doorbell.mp3",
                "sound": "cat",
                "repeat": repeat,
            },
        },
        blocking=True,
    )

    notification: Notification = mock_lametric.notify.mock_calls[0][2]["notification"]
    assert notification.model.sound == SoundURL(
        url="https://example.com/doorbell.mp3",
        fallback=Sound(sound=NotificationSound.CAT, repeat=repeat),
    )


async def test_notification_invalid_sound_url(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test a sound URL that is no URL is refused, naming it."""
    with pytest.raises(ServiceValidationError, match="Invalid sound URL: doorbell"):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NOTIFY_SERVICE,
            {
                NotifyServiceArgument.MESSAGE: "Ding dong!",
                NotifyServiceArgument.DATA: {"sound_url": "doorbell"},
            },
            blocking=True,
        )

    mock_lametric.notify.assert_not_called()


@pytest.mark.parametrize("device_fixture", ["device_sa5_bluetooth_unavailable"])
async def test_notification_sound_url_without_audio(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test a sound URL is left out for a device that cannot play it."""
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        "sky",
        {
            NotifyServiceArgument.MESSAGE: "Ding dong!",
            NotifyServiceArgument.DATA: {
                "sound_url": "https://example.com/doorbell.mp3"
            },
        },
        blocking=True,
    )

    notification: Notification = mock_lametric.notify.mock_calls[0][2]["notification"]
    assert notification.model.sound is None


async def test_notification_sound_from_media(
    hass: HomeAssistant,
    mock_lametric: MagicMock,
) -> None:
    """Test a sound picked from the media in Home Assistant, in the notify data."""
    await async_process_ha_core_config(hass, {"internal_url": "http://10.0.0.2:8123"})

    with patch(
        "homeassistant.components.media_source.async_resolve_media",
        return_value=PlayMedia(url="/media/local/doorbell.mp3", mime_type="audio/mpeg"),
    ):
        await hass.services.async_call(
            NOTIFY_DOMAIN,
            NOTIFY_SERVICE,
            {
                NotifyServiceArgument.MESSAGE: "Ding dong!",
                NotifyServiceArgument.DATA: {
                    "sound_url": {
                        "media_content_id": "media-source://media_source/local/doorbell.mp3",
                        "media_content_type": "audio/mpeg",
                    }
                },
            },
            blocking=True,
        )

    notification: Notification = mock_lametric.notify.mock_calls[0][2]["notification"]
    assert isinstance(notification.model.sound, SoundURL)
    assert notification.model.sound.url.startswith(
        "http://10.0.0.2:8123/media/local/doorbell.mp3?authSig="
    )
