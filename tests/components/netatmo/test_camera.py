"""The tests for Netatmo camera."""

# Webhook push_types MUST follow exactly Netatmo's naming on products!
# See https://dev.netatmo.com/apidocumentation
# e.g. cameras: NACamera, NOC, etc.
from datetime import timedelta
from functools import partial
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pyatmo
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import camera
from homeassistant.components.camera import CameraState
from homeassistant.components.netatmo.const import NETATMO_EVENT, NetatmoService
from homeassistant.components.stream import Stream
from homeassistant.const import CONF_WEBHOOK_ID, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .common import (
    POLLING_INTERVAL,
    advance_time,
    fake_post_request,
    payload_modifier,
    selected_platforms,
    simulate_webhook,
    snapshot_platform_entities,
)

IMAGE_BYTES_FROM_STREAM = b"\xff\xd8\xff\xdb" + b"0" * 100 + b"\xff\xd9"


async def test_entity(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test entities."""
    with patch("random.SystemRandom.getrandbits", return_value=123123123123):
        await snapshot_platform_entities(
            hass,
            config_entry,
            Platform.CAMERA,
            entity_registry,
            snapshot,
        )


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity"),
    [
        ("NACamera", "12:34:56:00:f1:62", "camera.hall"),
        ("NOC", "12:34:56:10:b9:0e", "camera.front"),
        # NDB (Netatmo Doorbell) does not support monitoring on/off, so it is not tested here
    ],
)
async def test_monitoring_component(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    netatmo_auth: AsyncMock,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
) -> None:
    """Test monitoring on/off component with webhook and action."""
    # Mock data for payload_modifier to simulate camera status change
    mock_state = {
        "module_id": "aa:bb:cc:dd:ee:ff",
        "timestamp": None,
        "attributes": {"monitoring": "on", "alim_status": 2},
    }

    async def fake_camera_post(*args: Any, **kwargs: Any):
        """Fake camera status during requesting backend data."""
        callback = partial(
            payload_modifier,
            target_id=mock_state["module_id"],
            new_attributes=dict(mock_state["attributes"]),
            timestamp=mock_state["timestamp"],
        )
        return await fake_post_request(hass, *args, msg_callback=callback, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
            return_value=AsyncMock(),
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ) as mock_webhook,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_camera_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_webhook.return_value = "https://example.com"
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    webhook_id = config_entry.data[CONF_WEBHOOK_ID]
    await hass.async_block_till_done()

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True

    # Test off camera event
    response = {
        "event_type": "off",
        "device_id": camera_id,
        "camera_id": camera_id,
        "event_id": "601dce1560abca1ebad9b723",
        "push_type": f"{camera_type}-off",
    }
    await simulate_webhook(hass, webhook_id, response)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is False

    # Change mocked status (sync optimistic off) to simulate camera status change after the webhook
    mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
    mock_state["module_id"] = camera_id
    mock_state["attributes"] = {
        "monitoring": "off",
    }

    # Trigger some polling cycle to let status change be picked up
    await advance_time(hass, freezer, **POLLING_INTERVAL)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is False

    # Test on camera event
    response = {
        "event_type": "on",
        "device_id": camera_id,
        "camera_id": camera_id,
        "event_id": "646227f1dc0dfa000ec5f350",
        "push_type": f"{camera_type}-on",
    }
    await simulate_webhook(hass, webhook_id, response)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True

    # Change mocked status (sync optimistic on) to simulate camera status change after the webhook
    mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
    mock_state["module_id"] = camera_id
    mock_state["attributes"] = {
        "monitoring": "on",
    }

    # Trigger some polling cycle to let status change be picked up
    await advance_time(hass, freezer, **POLLING_INTERVAL)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True

    # Test turn_off services while camera was on
    with patch("pyatmo.home.Home.async_set_state") as mock_set_state:
        await hass.services.async_call(
            "camera", "turn_off", service_data={"entity_id": camera_entity}
        )
        await hass.async_block_till_done()
        mock_set_state.assert_called_once_with(
            {
                "modules": [
                    {
                        "id": camera_id,
                        "monitoring": "off",
                    }
                ]
            }
        )
    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is False

    # Change mocked status (sync optimistic off) to simulate camera status change after the service call
    mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
    mock_state["module_id"] = camera_id
    mock_state["attributes"] = {
        "monitoring": "off",
    }

    # Trigger some polling cycle to let status change be picked up
    await advance_time(hass, freezer, **POLLING_INTERVAL)
    assert hass.states.get(camera_entity).attributes.get("monitoring") is False

    # Test turn_off services while camera was off (call to pyatmo)
    with patch("pyatmo.home.Home.async_set_state") as mock_set_state:
        await hass.services.async_call(
            "camera", "turn_off", service_data={"entity_id": camera_entity}
        )
        await hass.async_block_till_done()
        mock_set_state.assert_called()
    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is False

    # Test turn_on services while camera was off
    with patch("pyatmo.home.Home.async_set_state") as mock_set_state:
        await hass.services.async_call(
            "camera", "turn_on", service_data={"entity_id": camera_entity}
        )
        await hass.async_block_till_done()
        mock_set_state.assert_called_once_with(
            {
                "modules": [
                    {
                        "id": camera_id,
                        "monitoring": "on",
                    }
                ]
            }
        )
    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True

    # Change mocked status (sync optimistic on) to simulate camera status change after the service call
    mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
    mock_state["module_id"] = camera_id
    mock_state["attributes"] = {
        "monitoring": "on",
    }

    # Trigger some polling cycle to let status change be picked up
    await advance_time(hass, freezer, **POLLING_INTERVAL)
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True

    # Test turn_on services while camera was on (early return, no call to pyatmo)
    with patch("pyatmo.home.Home.async_set_state") as mock_set_state:
        await hass.services.async_call(
            "camera", "turn_on", service_data={"entity_id": camera_entity}
        )
        await hass.async_block_till_done()
        mock_set_state.assert_not_called()
    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity"),
    [
        ("NACamera", "12:34:56:00:f1:62", "camera.hall"),
        ("NOC", "12:34:56:10:b9:0e", "camera.front"),
        # NDB (Netatmo Doorbell) does not support monitoring on/off, so it is not tested here
    ],
)
async def test_camera_override(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    netatmo_auth: AsyncMock,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
) -> None:
    """Test polling override monitoring component with webhook and action."""

    fake_post_hits = 0

    async def fake_post(*args: Any, **kwargs: Any):
        """Fake error during requesting backend data."""
        nonlocal fake_post_hits
        fake_post_hits += 1
        return await fake_post_request(hass, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
            return_value=AsyncMock(),
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ) as mock_webhook,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_webhook.return_value = "https://example.com"
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    webhook_id = config_entry.data[CONF_WEBHOOK_ID]
    await hass.async_block_till_done()

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True

    # Test off camera event
    response = {
        "event_type": "off",
        "device_id": camera_id,
        "camera_id": camera_id,
        "event_id": "601dce1560abca1ebad9b723",
        "push_type": f"{camera_type}-off",
    }
    await simulate_webhook(hass, webhook_id, response)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is False

    # Trigger some polling cycle to let polling restores the monitoring state to True
    await advance_time(hass, freezer, **POLLING_INTERVAL)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True

    # Test disconnection camera event
    response = {
        "event_type": "disconnection",
        "device_id": camera_id,
        "camera_id": camera_id,
        "event_id": "601dce1560abca1ebad9b723",
        "push_type": f"{camera_type}-disconnection",
    }
    await simulate_webhook(hass, webhook_id, response)

    assert hass.states.get(camera_entity).state == "unavailable"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is None

    # Trigger some polling cycle to let polling restores the monitoring state to True
    await advance_time(hass, freezer, **POLLING_INTERVAL)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True

    # Test turn_off services while camera was on
    with patch("pyatmo.home.Home.async_set_state") as mock_set_state:
        await hass.services.async_call(
            "camera", "turn_off", service_data={"entity_id": camera_entity}
        )
        await hass.async_block_till_done()
        mock_set_state.assert_called_once_with(
            {
                "modules": [
                    {
                        "id": camera_id,
                        "monitoring": "off",
                    }
                ]
            }
        )
    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is False

    # Trigger some polling cycle to let polling restores the monitoring state to True
    await advance_time(hass, freezer, **POLLING_INTERVAL)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes.get("monitoring") is True


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity"),
    [
        ("NACamera", "12:34:56:00:f1:62", "camera.hall"),
        ("NOC", "12:34:56:10:b9:0e", "camera.front"),
        # NDB (Netatmo Doorbell) does not support monitoring on/off, so it is not tested here
    ],
)
async def test_monitoring_component_failure(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    netatmo_auth: AsyncMock,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
) -> None:
    """Test monitoring on/off component failure with action."""
    # Mock data for payload_modifier to simulate camera status change
    mock_state = {
        "module_id": "aa:bb:cc:dd:ee:ff",
        "timestamp": None,
        "attributes": {"monitoring": "on", "alim_status": 2},
    }

    async def fake_camera_post(*args: Any, **kwargs: Any):
        """Fake camera status during requesting backend data."""
        callback = partial(
            payload_modifier,
            target_id=mock_state["module_id"],
            new_attributes=dict(mock_state["attributes"]),
            timestamp=mock_state["timestamp"],
        )
        return await fake_post_request(hass, *args, msg_callback=callback, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
            return_value=AsyncMock(),
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ) as mock_webhook,
        patch(
            "pyatmo.home.Home.async_set_state",
            side_effect=pyatmo.ApiError("API failure"),
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_camera_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_webhook.return_value = "https://example.com"
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True

        # Verify that calling async_turn_off raises HomeAssistantError
        with pytest.raises(HomeAssistantError, match="API failure"):
            await hass.services.async_call(
                "camera",
                "turn_off",
                service_data={"entity_id": camera_entity},
                blocking=True,
            )

        assert hass.states.get(camera_entity).attributes.get("monitoring") is True

        # Change mocked status to off to simulate camera status change after the service call
        mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
        mock_state["module_id"] = camera_id
        mock_state["attributes"] = {
            "monitoring": "off",
        }

        # Trigger some polling cycle to let status change be picked up
        await advance_time(hass, freezer, **POLLING_INTERVAL)

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is False

        # Verify that calling async_turn_on raises HomeAssistantError
        with pytest.raises(HomeAssistantError, match="API failure"):
            await hass.services.async_call(
                "camera",
                "turn_on",
                service_data={"entity_id": camera_entity},
                blocking=True,
            )

        assert hass.states.get(camera_entity).attributes.get("monitoring") is False


async def test_camera_image_local(
    hass: HomeAssistant, config_entry: MockConfigEntry, netatmo_auth: AsyncMock
) -> None:
    """Test retrieval or local camera image."""
    with selected_platforms([Platform.CAMERA]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    await hass.async_block_till_done()

    uri = "http://192.168.0.123/678460a0d47e5618699fb31169e2b47d"
    stream_uri = uri + "/live/files/high/index.m3u8"
    camera_entity_indoor = "camera.hall"
    cam = hass.states.get(camera_entity_indoor)

    assert cam is not None
    assert cam.state == CameraState.IDLE
    assert cam.name == "Hall"

    stream_source = await camera.async_get_stream_source(hass, camera_entity_indoor)
    assert stream_source == stream_uri

    result = await camera.async_get_image(hass, camera_entity_indoor)
    assert result is not None
    assert result.content_type == "image/jpeg"
    assert result.content == IMAGE_BYTES_FROM_STREAM


async def test_camera_image_vpn(
    hass: HomeAssistant, config_entry: MockConfigEntry, netatmo_auth: AsyncMock
) -> None:
    """Test retrieval of remote camera image."""
    with selected_platforms([Platform.CAMERA]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    await hass.async_block_till_done()

    uri = "https://prodvpn-eu-6.netatmo.net/10.20.30.41/333333333333/444444444444,,"
    stream_uri = uri + "/live/files/high/index.m3u8"
    camera_entity_indoor = "camera.front"
    cam = hass.states.get(camera_entity_indoor)

    assert cam is not None
    assert cam.state == CameraState.IDLE

    stream_source = await camera.async_get_stream_source(hass, camera_entity_indoor)
    assert stream_source == stream_uri

    result = await camera.async_get_image(hass, camera_entity_indoor)
    assert result is not None
    assert result.content_type == "image/jpeg"
    assert result.content == IMAGE_BYTES_FROM_STREAM


async def test_camera_stream_moves_to_new_vpn_url(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a running stream is moved to the new vpn_url when the old one expires."""
    old_url = "https://prodvpn-eu-6.netatmo.net/10.20.30.41/333333333333/444444444444,,"
    new_url = "https://prodvpn-eu-11.netatmo.net/10.20.30.42/555555555555/666666,,"
    vpn_url = old_url

    def set_vpn_url(payload: dict[str, Any]) -> None:
        """Set the vpn_url of the outdoor camera in the backend response."""
        if not isinstance(payload.get("body"), dict):
            return

        for module in payload["body"].get("home", {}).get("modules", []):
            if module["id"] == "12:34:56:10:b9:0e":
                module["vpn_url"] = vpn_url

    async def fake_post(*args: Any, **kwargs: Any):
        """Return backend data with the outdoor camera's vpn_url."""
        kwargs["msg_callback"] = set_vpn_url
        return await fake_post_request(hass, *args, **kwargs)

    with (
        selected_platforms([Platform.CAMERA]),
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
    ):
        mock_auth.return_value.async_post_request.side_effect = fake_post
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    stream = MagicMock(spec=Stream)
    stream.source = f"{old_url}/live/files/high/index.m3u8"
    with patch(
        "homeassistant.components.camera.entity.create_stream", return_value=stream
    ):
        entity = camera.get_camera_from_entity_id(hass, "camera.front")
        assert await entity.async_create_stream() is stream

    async def poll() -> None:
        """Poll enough times so the coordinator's API throttling is passed."""
        for _ in range(11):
            freezer.tick(timedelta(seconds=30))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    await poll()
    stream.update_source.assert_not_called()

    vpn_url = new_url
    await poll()
    stream.update_source.assert_called_once_with(
        f"{new_url}/live/files/high/index.m3u8"
    )


async def test_service_set_person_away(
    hass: HomeAssistant, config_entry: MockConfigEntry, netatmo_auth: AsyncMock
) -> None:
    """Test service to set person as away."""
    with selected_platforms([Platform.CAMERA]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    await hass.async_block_till_done()

    data = {
        "entity_id": "camera.hall",
        "person": "Richard Doe",
    }

    with patch("pyatmo.home.Home.async_set_persons_away") as mock_set_persons_away:
        await hass.services.async_call(
            "netatmo", NetatmoService.SET_PERSON_AWAY, service_data=data
        )
        await hass.async_block_till_done()
        mock_set_persons_away.assert_called_once_with(
            person_id="91827376-7e04-5298-83af-a0cb8372dff3",
        )

    data = {
        "entity_id": "camera.hall",
    }

    with patch("pyatmo.home.Home.async_set_persons_away") as mock_set_persons_away:
        await hass.services.async_call(
            "netatmo", NetatmoService.SET_PERSON_AWAY, service_data=data
        )
        await hass.async_block_till_done()
        mock_set_persons_away.assert_called_once_with(
            person_id=None,
        )


async def test_service_set_person_away_invalid_person(
    hass: HomeAssistant, config_entry: MockConfigEntry, netatmo_auth: AsyncMock
) -> None:
    """Test service to set invalid person as away."""
    with selected_platforms([Platform.CAMERA]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    await hass.async_block_till_done()

    data = {
        "entity_id": "camera.hall",
        "person": "Batman",
    }

    with pytest.raises(HomeAssistantError) as excinfo:
        await hass.services.async_call(
            "netatmo",
            NetatmoService.SET_PERSON_AWAY,
            service_data=data,
            blocking=True,
        )
    await hass.async_block_till_done()

    assert str(excinfo.value) == "Person(s) not registered: Batman"


async def test_service_set_persons_home_invalid_person(
    hass: HomeAssistant, config_entry: MockConfigEntry, netatmo_auth: AsyncMock
) -> None:
    """Test service to set invalid persons as home."""
    with selected_platforms([Platform.CAMERA]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    await hass.async_block_till_done()

    data = {
        "entity_id": "camera.hall",
        "persons": "Batman",
    }

    with pytest.raises(HomeAssistantError) as excinfo:
        await hass.services.async_call(
            "netatmo",
            NetatmoService.SET_PERSONS_HOME,
            service_data=data,
            blocking=True,
        )
    await hass.async_block_till_done()

    assert str(excinfo.value) == "Person(s) not registered: Batman"


async def test_service_set_persons_home(
    hass: HomeAssistant, config_entry: MockConfigEntry, netatmo_auth: AsyncMock
) -> None:
    """Test service to set persons as home."""
    with selected_platforms([Platform.CAMERA]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    await hass.async_block_till_done()

    data = {
        "entity_id": "camera.hall",
        "persons": "John Doe",
    }

    with patch("pyatmo.home.Home.async_set_persons_home") as mock_set_persons_home:
        await hass.services.async_call(
            "netatmo", NetatmoService.SET_PERSONS_HOME, service_data=data
        )
        await hass.async_block_till_done()
        mock_set_persons_home.assert_called_once_with(
            person_ids=["91827374-7e04-5298-83ad-a0cb8372dff1"],
        )


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity"),
    [
        ("NOC", "12:34:56:10:b9:0e", "camera.front"),
    ],
)
async def test_light_component_with_webhook(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    netatmo_auth: AsyncMock,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
) -> None:
    """Test setup with webhook."""
    with selected_platforms([Platform.CAMERA]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    webhook_id = config_entry.data[CONF_WEBHOOK_ID]
    await hass.async_block_till_done()

    assert hass.states.get(camera_entity).state == "idle"

    response = {
        "event_type": "light_mode",
        "device_id": camera_id,
        "camera_id": camera_id,
        "event_id": "601dce1560abca1ebad9b723",
        "push_type": f"{camera_type}-light_mode",
        "sub_type": "on",
    }
    await simulate_webhook(hass, webhook_id, response)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes["light_state"] == "on"

    response = {
        "event_type": "light_mode",
        "device_id": camera_id,
        "camera_id": camera_id,
        "event_id": "601dce1560abca1ebad9b723",
        "push_type": f"{camera_type}-light_mode",
        "sub_type": "auto",
    }
    await simulate_webhook(hass, webhook_id, response)

    assert hass.states.get(camera_entity).attributes["light_state"] == "auto"

    response = {
        "event_type": "light_mode",
        "device_id": camera_id,
        "camera_id": camera_id,
        "event_id": "601dce1560abca1ebad9b723",
        "push_type": f"{camera_type}-light_mode",
    }
    await simulate_webhook(hass, webhook_id, response)

    assert hass.states.get(camera_entity).state == "idle"
    assert hass.states.get(camera_entity).attributes["light_state"] == "auto"


async def test_service_set_camera_light(
    hass: HomeAssistant, config_entry: MockConfigEntry, netatmo_auth: AsyncMock
) -> None:
    """Test service to set the outdoor camera light mode."""
    with selected_platforms([Platform.CAMERA]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    await hass.async_block_till_done()

    data = {
        "entity_id": "camera.front",
        "camera_light_mode": "on",
    }

    expected_data = {
        "modules": [
            {
                "id": "12:34:56:10:b9:0e",
                "floodlight": "on",
            },
        ],
    }
    with patch("pyatmo.home.Home.async_set_state") as mock_set_state:
        await hass.services.async_call(
            "netatmo", NetatmoService.SET_CAMERA_LIGHT, service_data=data
        )
        await hass.async_block_till_done()
        mock_set_state.assert_called_once_with(expected_data)


async def test_service_set_camera_light_invalid_type(
    hass: HomeAssistant, config_entry: MockConfigEntry, netatmo_auth: AsyncMock
) -> None:
    """Test service to set the indoor camera light mode."""
    with selected_platforms([Platform.CAMERA]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    await hass.async_block_till_done()

    data = {
        "entity_id": "camera.hall",
        "camera_light_mode": "on",
    }

    with (
        patch("pyatmo.home.Home.async_set_state") as mock_set_state,
        pytest.raises(HomeAssistantError) as excinfo,
    ):
        await hass.services.async_call(
            "netatmo",
            NetatmoService.SET_CAMERA_LIGHT,
            service_data=data,
            blocking=True,
        )
    await hass.async_block_till_done()

    mock_set_state.assert_not_called()
    assert str(excinfo.value) == "NACamera <Hall> does not have a floodlight"


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity", "expected_motion_detection"),
    [
        ("NACamera", "12:34:56:00:f1:62", "camera.hall", True),
        ("NOC", "12:34:56:10:b9:0e", "camera.front", True),
    ],
)
async def test_camera_reconnect_webhook(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
    expected_motion_detection: bool,
) -> None:
    """Test webhook event on camera reconnect."""
    fake_post_hits = 0

    # Mock data for payload_modifier to simulate camera status change
    mock_state = {
        "module_id": "aa:bb:cc:dd:ee:ff",
        "timestamp": None,
        "attributes": {"monitoring": "on", "alim_status": 2},
    }

    async def fake_camera_post(*args: Any, **kwargs: Any):
        """Fake camera status during requesting backend data."""
        nonlocal fake_post_hits
        fake_post_hits += 1
        callback = partial(
            payload_modifier,
            target_id=mock_state["module_id"],
            new_attributes=dict(mock_state["attributes"]),
            timestamp=mock_state["timestamp"],
        )
        return await fake_post_request(hass, *args, msg_callback=callback, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ) as mock_webhook,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_camera_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_webhook.return_value = "https://example.com"
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        webhook_id = config_entry.data[CONF_WEBHOOK_ID]

        # Fake webhook activation
        response = {
            "push_type": "webhook_activation",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert fake_post_hits == 9

        # Fake camera reconnect (incomplete event should not change anything)
        response = {
            "push_type": f"{camera_type}-connection",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert (
            hass.states.get(camera_entity).attributes.get("motion_detection")
            is expected_motion_detection
        )

        # Camera off event (meaning: monitoring off, but still connected)
        response = {
            "event_type": "off",
            "device_id": camera_id,
            "camera_id": camera_id,
            "event_id": "601dce1560abca1ebad9b723",
            "push_type": f"{camera_type}-off",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is False
        assert hass.states.get(camera_entity).attributes.get("motion_detection") is None

        # Change mocked status (sync optimistic off) to simulate camera status change after the webhook
        mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
        mock_state["module_id"] = camera_id
        mock_state["attributes"] = {
            "monitoring": "off",
        }

        # Trigger some polling cycle to let status change be picked up
        await advance_time(hass, freezer, **POLLING_INTERVAL)

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is False

        # Real camera disconnect
        response = {
            "event_type": "disconnection",
            "device_id": camera_id,
            "camera_id": camera_id,
            "event_id": "601dce1560abca1ebad9b723",
            "push_type": f"{camera_type}-disconnection",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "unavailable"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is None
        assert hass.states.get(camera_entity).attributes.get("motion_detection") is None

        # Change mocked status (sync optimistic disconnection) to simulate camera status change after the webhook
        mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
        mock_state["module_id"] = camera_id
        mock_state["attributes"] = {
            "reachable": False,
            "monitoring": "off",
        }

        # Trigger some polling cycle to let status change be picked up
        await advance_time(hass, freezer, **POLLING_INTERVAL)

        assert hass.states.get(camera_entity).state == "unavailable"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is None

        # Camera reconnect (making it available physically, but with monitoring off as it's not on yet)
        response = {
            "event_type": "connection",
            "device_id": camera_id,
            "camera_id": camera_id,
            "event_id": "646227f1dc0dfa000ec5f350",
            "push_type": f"{camera_type}-connection",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is False
        assert hass.states.get(camera_entity).attributes.get("motion_detection") is None

        # Change mocked status (sync optimistic connection) to simulate camera status change after the webhook
        mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
        mock_state["module_id"] = camera_id
        mock_state["attributes"] = {
            "reachable": True,
            "monitoring": "off",
        }

        # Trigger some polling cycle to let status change be picked up
        await advance_time(hass, freezer, **POLLING_INTERVAL)

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is False

        # Camera on event (meaning: monitoring is also resuming to on)
        response = {
            "event_type": "on",
            "device_id": camera_id,
            "camera_id": camera_id,
            "event_id": "646227f1dc0dfa000ec5f350",
            "push_type": f"{camera_type}-on",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert (
            hass.states.get(camera_entity).attributes.get("motion_detection")
            is expected_motion_detection
        )

        # Unhandled event type (new_module) should not change anything
        response = {
            "event_type": "new_module",
            "device_id": camera_id,
            "camera_id": camera_id,
            "event_id": "601dce1560abca1ebad9b723",
            "push_type": f"{camera_type}-new_module",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert (
            hass.states.get(camera_entity).attributes.get("motion_detection")
            is expected_motion_detection
        )


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity", "expected_motion_detection"),
    [
        ("NDB", "12:34:56:10:f1:66", "camera.netatmo_doorbell", None),
    ],
)
async def test_doorbell_reconnect_webhook(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
    expected_motion_detection: bool | None,
) -> None:
    """Test webhook event on camera reconnect."""
    fake_post_hits = 0

    # Mock data for payload_modifier to simulate doorbell status change
    mock_state = {
        "module_id": "aa:bb:cc:dd:ee:ff",
        "timestamp": None,
        "attributes": {"alim_status": 2},
    }

    async def fake_camera_post(*args: Any, **kwargs: Any):
        """Fake camera status during requesting backend data."""
        nonlocal fake_post_hits
        fake_post_hits += 1
        callback = partial(
            payload_modifier,
            target_id=mock_state["module_id"],
            new_attributes=dict(mock_state["attributes"]),
            timestamp=mock_state["timestamp"],
        )
        return await fake_post_request(hass, *args, msg_callback=callback, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ) as mock_webhook,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_camera_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_webhook.return_value = "https://example.com"
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        webhook_id = config_entry.data[CONF_WEBHOOK_ID]

        # Fake webhook activation
        response = {
            "push_type": "webhook_activation",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert fake_post_hits == 9

        # Fake doorbell reconnect (incomplete event should not change anything)
        response = {
            "push_type": f"{camera_type}-connection",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert (
            hass.states.get(camera_entity).attributes.get("motion_detection")
            is expected_motion_detection
        )

        # Real doorbell disconnect
        response = {
            "event_type": "disconnection",
            "device_id": camera_id,
            "camera_id": camera_id,
            "event_id": "601dce1560abca1ebad9b723",
            "push_type": f"{camera_type}-disconnection",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "unavailable"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is None
        assert hass.states.get(camera_entity).attributes.get("motion_detection") is None

        # Change mocked status (sync optimistic disconnection) to simulate doorbell status change after the webhook
        mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
        mock_state["module_id"] = camera_id
        mock_state["attributes"] = {
            "reachable": False,
        }

        # Trigger some polling cycle to let status change be picked up
        await advance_time(hass, freezer, **POLLING_INTERVAL)

        assert hass.states.get(camera_entity).state == "unavailable"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is None

        # Doorbell reconnect
        response = {
            "event_type": "connection",
            "device_id": camera_id,
            "camera_id": camera_id,
            "event_id": "646227f1dc0dfa000ec5f350",
            "push_type": f"{camera_type}-connection",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert hass.states.get(camera_entity).attributes.get("motion_detection") is None


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity", "home_id"),
    [
        # From the fixture the following combination is the only right one
        # camera_type, camera_id, camera_entity, home_id
        # "NOC", "12:34:56:10:b9:0e", "camera.front", "91763b24c43d3e344f424e8b"
        # will test all the wrong combinations to be sure that the validation works
        # Test1: wrong home_id
        ("NOC", "12:34:56:10:b9:0e", "camera.front", "91763b24c43d3e344f424e80"),
        # Test2: wrong camera_type (will result incorrect push_type)
        ("NACamera", "12:34:56:10:b9:0e", "camera.front", "91763b24c43d3e344f424e8b"),
        # Test3: wrong camera_id (id of NACamera)
        ("NOC", "12:34:56:00:f1:62", "camera.front", "91763b24c43d3e344f424e8b"),
        # Test4: missing camera_type (will result missing push_type)
        (None, "12:34:56:10:b9:0e", "camera.front", "91763b24c43d3e344f424e8b"),
        # Test5: missing camera_id
        ("NOC", None, "camera.front", "91763b24c43d3e344f424e8b"),
        # Note: missing home_id is not possible as it's mandatory in the webhook payload
        # (by experience it is filled by some logic even if missing)
    ],
)
async def test_camera_webhook_consistency(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
    home_id: str,
) -> None:
    """Test webhook event on camera reconnect."""
    fake_post_hits = 0

    async def fake_post(*args: Any, **kwargs: Any):
        """Fake error during requesting backend data."""
        nonlocal fake_post_hits
        fake_post_hits += 1
        return await fake_post_request(hass, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ) as mock_webhook,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_webhook.return_value = "https://example.com"
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        webhook_id = config_entry.data[CONF_WEBHOOK_ID]

        # Fake webhook activation
        response = {
            "push_type": "webhook_activation",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert fake_post_hits == 9

        calls = fake_post_hits

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True

        # Fake camera reconnect
        if camera_type is None:
            response = {
                "event_type": "disconnection",
                "home_id": home_id,
                "device_id": camera_id,
                "camera_id": camera_id,
            }
        elif camera_id is None:
            response = {
                "event_type": "disconnection",
                "home_id": home_id,
                "device_id": camera_id,
                "push_type": f"{camera_type}-disconnection",
            }
        else:
            response = {
                "event_type": "disconnection",
                "home_id": home_id,
                "device_id": camera_id,
                "camera_id": camera_id,
                "push_type": f"{camera_type}-disconnection",
            }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        async_fire_time_changed(
            hass,
            dt_util.utcnow() + timedelta(seconds=60),
        )
        await hass.async_block_till_done()
        assert fake_post_hits >= calls

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True


async def test_webhook_person_event(
    hass: HomeAssistant, config_entry: MockConfigEntry, netatmo_auth: AsyncMock
) -> None:
    """Test that person events are handled."""
    with selected_platforms(["camera"]):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

    test_netatmo_event = async_capture_events(hass, NETATMO_EVENT)
    assert not test_netatmo_event

    fake_webhook_event = {
        "persons": [
            {
                "id": "91827374-7e04-5298-83ad-a0cb8372dff1",
                "face_id": "a1b2c3d4e5",
                "face_key": "9876543",
                "is_known": True,
                "face_url": "https://netatmocameraimage.blob.core.windows.net/production/12345",
            }
        ],
        "snapshot_id": "123456789abc",
        "snapshot_key": "foobar123",
        "snapshot_url": "https://netatmocameraimage.blob.core.windows.net/production/12346",
        "event_type": "person",
        "camera_id": "12:34:56:00:f1:62",
        "device_id": "12:34:56:00:f1:62",
        "event_id": "1234567890",
        "message": "MYHOME: John Doe has been seen by Indoor Camera ",
        "push_type": "NACamera-person",
    }

    webhook_id = config_entry.data[CONF_WEBHOOK_ID]
    await simulate_webhook(hass, webhook_id, fake_webhook_event)

    assert test_netatmo_event


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity", "camera_events"),
    [
        ("NACamera", "12:34:56:00:f1:62", "camera.hall", ["person", "person_home"]),
    ],
)
async def test_camera_event_local(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
    camera_events: list[str],
) -> None:
    """Test local camera event processing."""
    fake_post_hits = 0

    async def fake_post(*args: Any, **kwargs: Any):
        """Fake error during requesting backend data."""
        nonlocal fake_post_hits
        fake_post_hits += 1
        return await fake_post_request(hass, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    netatmo_data = config_entry.runtime_data

    # Initial state checks
    assert hass.states.get(camera_entity).attributes.get("is_local") is True

    arrived_events = netatmo_data.events.get(camera_id)

    assert arrived_events is not None

    person_event_found = False
    for event_data in arrived_events.values():
        event_type = event_data.get("event_type")

        if event_type in camera_events:
            person_event_found = True

        assert "media_url" in event_data

    assert person_event_found


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity", "camera_events"),
    [
        ("NACamera", "12:34:56:00:f1:62", "camera.hall", ["person", "person_home"]),
    ],
)
async def test_camera_event_vpn(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
    camera_events: list[str],
) -> None:
    """Test vpn camera event processing."""
    home_id = "91763b24c43d3e344f424e8b"

    # Mock data for payload_modifier to simulate camera status change
    mock_state = {
        "module_id": "aa:bb:cc:dd:ee:ff",
        "timestamp": None,
        "attributes": {"alim_status": 2},
    }

    async def fake_camera_post(*args: Any, **kwargs: Any):
        """Fake camera status during requesting backend data."""
        callback = partial(
            payload_modifier,
            target_id=mock_state["module_id"],
            new_attributes=dict(mock_state["attributes"]),
            timestamp=mock_state["timestamp"],
        )
        return await fake_post_request(hass, *args, msg_callback=callback, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_camera_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    netatmo_data = config_entry.runtime_data

    # Initial state check
    assert hass.states.get(camera_entity).attributes.get("is_local") is True

    # Change mocked status to vpn
    mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
    mock_state["module_id"] = camera_id
    mock_state["attributes"] = {
        "is_local": False,
    }

    # Trigger some polling cycle to let local change be picked up
    await advance_time(hass, freezer, **POLLING_INTERVAL)

    # State checks after change
    assert hass.states.get(camera_entity).attributes.get("is_local") is False

    await netatmo_data.account.async_update_events(home_id=home_id)

    # Trigger the event update callback to parse them into runtime_data.events
    async_dispatcher_send(hass, f"event-{home_id}")

    processed_events = netatmo_data.events.get(camera_id)

    assert processed_events is not None

    person_event_found = False
    for event_data in processed_events.values():
        event_type = event_data.get("event_type")

        if event_type in camera_events:
            person_event_found = True

        assert "media_url" in event_data

    assert person_event_found


async def test_setup_component_no_devices(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test setup with no devices."""
    fake_post_hits = 0

    async def fake_post_no_data(*args: Any, **kwargs: Any):
        """Fake error during requesting backend data."""
        nonlocal fake_post_hits
        fake_post_hits += 1
        return await fake_post_request(hass, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post_no_data
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        assert fake_post_hits == 9


async def test_camera_image_raises_exception(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test setup with no devices."""
    fake_post_hits = 0

    async def fake_post(*args: Any, **kwargs: Any):
        """Return fake data."""
        nonlocal fake_post_hits
        fake_post_hits += 1

        if "endpoint" not in kwargs:
            return "{}"

        endpoint = kwargs["endpoint"].split("/")[-1]

        if "snapshot_720.jpg" in endpoint:
            raise pyatmo.ApiError

        return await fake_post_request(hass, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ),
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_get_image.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    camera_entity_indoor = "camera.hall"

    with pytest.raises(Exception) as excinfo:
        await camera.async_get_image(hass, camera_entity_indoor)

    assert excinfo.value.translation_key == "image_unavailable"
    assert fake_post_hits == 10


@pytest.mark.parametrize(
    (
        "camera_type",
        "camera_id",
        "camera_entity",
        "expected_motion_detection",
    ),
    [
        ("NACamera", "12:34:56:00:f1:62", "camera.hall", True),
        ("NOC", "12:34:56:10:b9:0e", "camera.front", True),
        ("NDB", "12:34:56:10:f1:66", "camera.netatmo_doorbell", None),
    ],
)
async def test_camera_initial_setup_and_images(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
    expected_motion_detection: bool | None,
) -> None:
    """Test camera initial state and snapshot retrieval."""

    # Mock data for payload_modifier to simulate camera status change
    mock_state = {
        "module_id": "aa:bb:cc:dd:ee:ff",
        "timestamp": None,
        "attributes": {"alim_status": 2},
    }

    async def fake_camera_post(*args: Any, **kwargs: Any):
        """Fake camera status during requesting backend data."""
        callback = partial(
            payload_modifier,
            target_id=mock_state["module_id"],
            new_attributes=dict(mock_state["attributes"]),
            timestamp=mock_state["timestamp"],
        )
        return await fake_post_request(hass, *args, msg_callback=callback, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ) as mock_webhook,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_camera_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_webhook.return_value = "https://example.com"
        mock_auth.return_value.async_get_image = AsyncMock(
            return_value=IMAGE_BYTES_FROM_STREAM
        )

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        # Initial state checks
        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert (
            hass.states.get(camera_entity).attributes.get("motion_detection")
            is expected_motion_detection
        )
        assert hass.states.get(camera_entity).attributes.get("alim_status") == 2

        # Validate image fetch works when available
        result = await camera.async_get_image(hass, camera_entity)
        assert result is not None
        assert result.content_type == "image/jpeg"
        assert result.content == IMAGE_BYTES_FROM_STREAM
        assert mock_auth.return_value.async_get_image.call_count == 1

        # Change mocked status to test image fetch failure
        mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
        mock_state["module_id"] = camera_id
        mock_state["attributes"] = {
            "alim_status": 1,
        }

        # Trigger some polling cycle to let status change be picked up
        await advance_time(hass, freezer, **POLLING_INTERVAL)

        # State checks after status change
        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert hass.states.get(camera_entity).attributes.get("motion_detection") is None
        assert hass.states.get(camera_entity).attributes.get("alim_status") == 1

        # Validate image fetch raises exception
        with pytest.raises(HomeAssistantError) as excinfo:
            await camera.async_get_image(hass, camera_entity)
        assert excinfo.value.translation_key == "camera_off"

        # Change mocked status to test image fetch recovery
        mock_state["timestamp"] = int(dt_util.utcnow().timestamp())
        mock_state["module_id"] = camera_id
        mock_state["attributes"] = {
            "alim_status": 2,
        }

        # Trigger some polling cycle to let status change be picked up
        await advance_time(hass, freezer, **POLLING_INTERVAL)

        # Recovery state checks
        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert (
            hass.states.get(camera_entity).attributes.get("motion_detection")
            is expected_motion_detection
        )
        assert hass.states.get(camera_entity).attributes.get("alim_status") == 2

        # Validate image fetch works when available
        result = await camera.async_get_image(hass, camera_entity)
        assert result is not None
        assert result.content_type == "image/jpeg"
        assert result.content == IMAGE_BYTES_FROM_STREAM
        assert mock_auth.return_value.async_get_image.call_count == 2


@pytest.mark.parametrize(
    ("attributes_payload", "expected_alim_status"),
    [
        ({"monitoring": "on", "alim_status": 1}, 1),
        ({"monitoring": "off", "alim_status": 1}, 1),
        ({"monitoring": "off", "alim_status": None}, None),
        ({"monitoring": None, "alim_status": None}, None),
        ({"monitoring": None, "alim_status": 1}, 1),
    ],
    ids=[
        "low_power",
        "monitoring_off_low_power",
        "missing_power_status",
        "null_attributes",
        "null_monitoring_low_power",
    ],
)
async def test_camera_unhealthy_status_scenarios(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    attributes_payload: dict[str, Any],
    expected_alim_status: int | None,
) -> None:
    """Test camera availability state across various degraded status payloads."""
    camera_entity = "camera.hall"
    camera_id = "12:34:56:00:f1:62"

    mock_state = {
        "module_id": camera_id,
        "timestamp": int(dt_util.utcnow().timestamp()),
        "attributes": attributes_payload,
    }

    async def fake_camera_post(*args: Any, **kwargs: Any):
        """Fake camera status during requesting backend data."""
        callback = partial(
            payload_modifier,
            target_id=mock_state["module_id"],
            new_attributes=dict(mock_state["attributes"]),
            timestamp=mock_state["timestamp"],
        )
        return await fake_post_request(hass, *args, msg_callback=callback, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
            return_value=AsyncMock(),
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ) as mock_webhook,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_camera_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_webhook.return_value = "https://example.com"

        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        # Advance time to force coordinator poll cycle with mock_state payload
        await advance_time(hass, freezer, **POLLING_INTERVAL)

        # Assert entity reflects target availability state cleanly
        assert hass.states.get(camera_entity).state == "idle"
        assert (
            hass.states.get(camera_entity).attributes.get("alim_status")
            is expected_alim_status
        )

        # Validate image fetch raises exception
        with pytest.raises(HomeAssistantError) as excinfo:
            await camera.async_get_image(hass, camera_entity)
        assert excinfo.value.translation_key == "camera_off"

    # Test turn_off services (early return, no call to pyatmo)
    with patch("pyatmo.home.Home.async_set_state") as mock_set_state:
        await hass.services.async_call(
            "camera", "turn_off", service_data={"entity_id": camera_entity}
        )
        await hass.async_block_till_done()
        mock_set_state.assert_not_called()

    # Test turn_on services (early return, no call to pyatmo)
    with patch("pyatmo.home.Home.async_set_state") as mock_set_state:
        await hass.services.async_call(
            "camera", "turn_on", service_data={"entity_id": camera_entity}
        )
        await hass.async_block_till_done()
        mock_set_state.assert_not_called()


@pytest.mark.parametrize(
    ("camera_type", "camera_id", "camera_entity", "expected_motion_detection"),
    [
        ("NACamera", "12:34:56:00:f1:62", "camera.hall", True),
        ("NOC", "12:34:56:10:b9:0e", "camera.front", True),
        ("NDB", "12:34:56:10:f1:66", "camera.netatmo_doorbell", None),
    ],
)
async def test_camera_availability_lifecycle(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    camera_type: str,
    camera_id: str,
    camera_entity: str,
    expected_motion_detection: bool,
) -> None:
    """Test webhook event on camera reconnect."""

    async def fake_post(*args: Any, **kwargs: Any):
        """Fake error during requesting backend data."""
        return await fake_post_request(hass, *args, **kwargs)

    with (
        patch(
            "homeassistant.components.netatmo.api.AsyncConfigEntryNetatmoAuth"
        ) as mock_auth,
        patch("homeassistant.components.netatmo.coordinator.PLATFORMS", ["camera"]),
        patch(
            "homeassistant.components.netatmo.async_get_config_entry_implementation",
        ),
        patch(
            "homeassistant.components.netatmo.webhook.webhook_generate_url",
        ) as mock_webhook,
    ):
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        mock_auth.return_value.async_addwebhook.side_effect = AsyncMock()
        mock_auth.return_value.async_dropwebhook.side_effect = AsyncMock()
        mock_webhook.return_value = "https://example.com"
        assert await hass.config_entries.async_setup(config_entry.entry_id)

        await hass.async_block_till_done()

        webhook_id = config_entry.data[CONF_WEBHOOK_ID]

        # Fake webhook activation
        response = {
            "push_type": "webhook_activation",
        }
        await simulate_webhook(hass, webhook_id, response)
        await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert (
            hass.states.get(camera_entity).attributes.get("motion_detection")
            is expected_motion_detection
        )

        netatmo_data = config_entry.runtime_data

        # Simulate API failure to test entity availability state change
        mock_auth.return_value.async_post_api_request.side_effect = pyatmo.ApiError(
            "API failure"
        )

        netatmo_data.last_update_success = False

        # Mark all publishers failed, we need 3 times
        for _ in range(3):
            for publisher in netatmo_data.publisher.values():
                publisher.last_update_success = False
                netatmo_data.async_force_update(publisher.name)
                await hass.async_block_till_done()

        await advance_time(hass, freezer, **POLLING_INTERVAL)

        for _ in range(3):
            for publisher in netatmo_data.publisher.values():
                await netatmo_data.async_fetch_data(publisher.name)
                await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "unavailable"

        # Simulate API recovery to test entity availability state change
        mock_auth.return_value.async_post_api_request.side_effect = fake_post
        netatmo_data.last_update_success = True

        # Mark all publishers ok, we need 3 times
        for _ in range(3):
            for publisher in netatmo_data.publisher.values():
                publisher.last_update_success = True
                netatmo_data.async_force_update(publisher.name)
                await hass.async_block_till_done()

        await advance_time(hass, freezer, **POLLING_INTERVAL)

        for _ in range(3):
            for publisher in netatmo_data.publisher.values():
                await netatmo_data.async_fetch_data(publisher.name)
                await hass.async_block_till_done()

        assert hass.states.get(camera_entity).state == "idle"
        assert hass.states.get(camera_entity).attributes.get("monitoring") is True
        assert (
            hass.states.get(camera_entity).attributes.get("motion_detection")
            is expected_motion_detection
        )
