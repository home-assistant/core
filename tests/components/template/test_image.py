"""The tests for the Template image platform."""

import asyncio
from collections.abc import AsyncGenerator, Generator
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from io import BytesIO
import os
from pathlib import Path
import stat
import threading
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import httpx2
from PIL import Image
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    assert_setup_component,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.typing import ClientSessionGenerator
import respx
from syrupy.assertion import SnapshotAssertion
from typing_extensions import Sentinel as sentinel

from homeassistant import setup
from homeassistant.components import image
from homeassistant.components.input_text import (
    DOMAIN as INPUT_TEXT_DOMAIN,
    InputTextService,
    InputTextServiceArgument,
)
from homeassistant.components.template import DOMAIN, image as template_image
from homeassistant.components.template.const import (
    DATA_LINKED_ENTITIES,
    TemplateService,
)
from homeassistant.components.template.image import DEFAULT_NAME, ImageExtraStoredData
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.core_config import Config
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.reload import async_reload_integration_platforms
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.util import dt as dt_util
from homeassistant.util.json import json_loads_object

from .conftest import (
    ConfigurationStyle,
    TemplatePlatformSetup,
    assert_attributes_template,
    assert_extra_template_attributes,
    assert_state_and_attributes,
    async_trigger,
    make_test_trigger,
    setup_entity,
)

_DEFAULT = sentinel("_DEFAULT")


@pytest.fixture
async def pending_image_removal(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> AsyncGenerator[tuple[str, asyncio.Event, dict]]:
    """Re-enable a linked image while its previous cache save is pending."""
    owner = MockConfigEntry()
    owner.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("test", "camera")}
    )
    config = {
        "template": {
            "image": {
                "name": "Linked",
                "unique_id": "linked_image",
                "device_id": device.id,
                "url": "https://example.com/image.png",
            }
        }
    }
    assert await setup.async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(
        image.DOMAIN, DOMAIN, "linked_image"
    )
    assert entity_id is not None
    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow_dump() -> None:
        started.set()
        await finish.wait()

    with patch.object(
        template_image.AbstractTemplateImage,
        "_async_dump_cache_locked",
        side_effect=slow_dump,
    ):
        device_registry.async_update_device(
            device.id, disabled_by=dr.DeviceEntryDisabler.USER
        )
        await started.wait()
        device_registry.async_update_device(device.id, disabled_by=None)
        await asyncio.sleep(0)
        try:
            yield entity_id, finish, config
        finally:
            finish.set()


async def test_yaml_device_enable_during_cache_save(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    pending_image_removal: tuple[str, asyncio.Event, dict],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Restore an image renamed during removal."""
    entity_id, finish, _ = pending_image_removal
    renamed = entity_registry.async_update_entity(
        entity_id, new_entity_id="image.renamed"
    )
    finish.set()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id) is None
    entry = entity_registry.async_get(renamed.entity_id)
    assert entry is not None
    assert entry.id == renamed.id
    assert not entry.disabled
    state = hass.states.get(renamed.entity_id)
    assert state is not None
    assert not state.attributes.get(EntityStateAttribute.RESTORED)
    assert "Entity id already exists" not in caplog.text


@pytest.mark.parametrize("cancel_queued", [False, True])
async def test_yaml_image_reload_during_cache_save(
    hass: HomeAssistant,
    cancel_queued: bool,
    entity_registry: er.EntityRegistry,
    pending_image_removal: tuple[str, asyncio.Event, dict],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reload waits for the old image to release its state."""
    entity_id, finish, config = pending_image_removal
    with (
        patch("homeassistant.config.async_hass_config_yaml", return_value=config),
        patch(
            "homeassistant.components.template.services.async_reload_integration_platforms",
            wraps=async_reload_integration_platforms,
        ) as reload_platforms,
    ):
        reload_task = hass.async_create_task(
            hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True),
            eager_start=True,
        )
        async with asyncio.timeout(5):
            while hass.data[DATA_LINKED_ENTITIES]:
                await asyncio.sleep(0)
        entry = entity_registry.async_get(entity_id)
        assert entry is not None
        assert er.async_can_restore_entity(hass, entry)
        second_reload = hass.async_create_task(
            hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True),
            eager_start=True,
        )
        await asyncio.sleep(0)
        reload_platforms.assert_not_called()
        if cancel_queued:
            second_reload.cancel()
            with pytest.raises(asyncio.CancelledError):
                await second_reload
        finish.set()
        await reload_task
        if not cancel_queued:
            await second_reload
        await hass.async_block_till_done()
        assert reload_platforms.await_count == (1 if cancel_queued else 2)
    state = hass.states.get(entity_id)
    assert state is not None
    assert not state.attributes.get(EntityStateAttribute.RESTORED)
    assert "Entity id already exists" not in caplog.text


@pytest.mark.parametrize(
    "device_id",
    [pytest.param(None, id="linked"), pytest.param("missing", id="missing")],
)
async def test_yaml_image_disable_during_restore(
    hass: HomeAssistant,
    device_id: str | None,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Finish a pending image add before replacing it on a second enable."""
    owner = MockConfigEntry()
    owner.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=owner.entry_id, identifiers={("test", "camera")}
    )
    config = {
        "template": {
            "image": {
                "name": "Camera",
                "unique_id": "camera",
                "device_id": device_id or device.id,
                "url": "https://example.com/image.png",
            }
        }
    }
    assert await setup.async_setup_component(hass, DOMAIN, config)
    await hass.async_block_till_done()
    entity_id = entity_registry.async_get_entity_id(image.DOMAIN, DOMAIN, "camera")
    assert entity_id is not None
    entity_registry.async_update_entity(
        entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow_restore() -> None:
        started.set()
        await finish.wait()

    with patch.object(
        template_image.AbstractTemplateImage,
        "async_restore_last_state",
        side_effect=slow_restore,
    ) as restore:
        entity_registry.async_update_entity(entity_id, disabled_by=None)
        await started.wait()
        entity_registry.async_update_entity(
            entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
        entity_registry.async_update_entity(entity_id, disabled_by=None)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        finish.set()
        restore.assert_awaited_once()
        await hass.async_block_till_done()
        assert restore.await_count == 2
    assert hass.states.get(entity_id) is not None
    assert "Entity id already exists" not in caplog.text


async def test_reload_waits_for_sibling_of_invalid_link(hass: HomeAssistant) -> None:
    """An invalid linked definition leaves no factory to track the sibling add."""
    config = {
        "template": {
            "image": [
                {
                    "name": "Invalid",
                    "unique_id": "invalid",
                    "device_id": "missing",
                    "url": "https://example.com/invalid.png",
                },
                {"name": "Temporary", "url": "https://example.com/temporary.png"},
            ]
        }
    }
    started = asyncio.Event()
    finish = asyncio.Event()

    async def restore() -> None:
        started.set()
        await finish.wait()

    with (
        patch(
            "homeassistant.components.template.helpers.validate_actions_and_conditions_config",
            side_effect=[False, True],
        ),
        patch.object(
            template_image.AbstractTemplateImage,
            "async_restore_last_state",
            side_effect=restore,
        ),
        patch("homeassistant.config.async_hass_config_yaml", return_value={}),
    ):
        assert await setup.async_setup_component(hass, DOMAIN, config)
        async with asyncio.timeout(5):
            await started.wait()
        assert DATA_LINKED_ENTITIES not in hass.data
        task = hass.async_create_task(
            hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True)
        )
        await asyncio.wait({task}, timeout=0.1)
        finish.set()
        assert not task.done()
        await task
        await hass.async_block_till_done()
    assert hass.states.get("image.temporary") is None


@pytest.mark.parametrize("cancel_reload", [False, True])
async def test_reload_during_unregistered_image_add(
    hass: HomeAssistant,
    cancel_reload: bool,
) -> None:
    """A timed-out image restore cannot republish state after platform reset."""
    linked = {
        "name": "Linked",
        "unique_id": "linked",
        "device_id": "missing",
        "url": "https://example.com/linked.png",
    }
    assert await setup.async_setup_component(
        hass, DOMAIN, {"template": {"image": linked}}
    )
    await hass.async_block_till_done()
    config = {
        "template": {
            "image": [
                {"name": "Temporary", "url": "https://example.com/temporary.png"},
                linked,
            ]
        }
    }
    started = asyncio.Event()
    finish = asyncio.Event()

    async def restore(entity: template_image.AbstractTemplateImage) -> None:
        if entity.unique_id is None:
            started.set()
            await finish.wait()

    with (
        patch(
            "homeassistant.config.async_hass_config_yaml",
            return_value=config,
        ) as read_config,
        patch.object(
            template_image.AbstractTemplateImage,
            "async_restore_last_state",
            autospec=True,
            side_effect=restore,
        ),
    ):
        with patch("homeassistant.helpers.entity_platform.SLOW_SETUP_MAX_WAIT", 0.01):
            await hass.services.async_call(
                DOMAIN, TemplateService.RELOAD, blocking=True
            )
        assert started.is_set()
        read_config.return_value = {"template": {"image": linked}}
        task = hass.async_create_task(
            hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True),
            eager_start=True,
        )
        await asyncio.wait({task}, timeout=0.1)
        if cancel_reload:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            task = hass.async_create_task(
                hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True)
            )
            await asyncio.wait({task}, timeout=0.1)
        finish.set()
        assert not task.done()
        await task
        await hass.async_block_till_done()
    assert hass.states.get("image.temporary") is None
    assert hass.states.get("image.linked") is not None


@pytest.mark.parametrize("target_first", [False, True])
async def test_unlink_image_in_second_section(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    target_first: bool,
) -> None:
    """Keep the replacement pending while another image restores its cache."""
    target = {
        "name": "Camera",
        "unique_id": "camera",
        "url": "https://example.com/image.png",
    }
    assert await setup.async_setup_component(
        hass, DOMAIN, {"template": {"image": {**target, "device_id": "missing"}}}
    )
    await hass.async_block_till_done()
    entity_id = "image.camera"
    entity_registry.async_update_entity(
        entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    config = {
        "template": [
            {"image": {"name": "First", "url": "https://example.com/first.png"}},
            {
                "image": [
                    {
                        "name": "Slow",
                        "unique_id": "slow",
                        "url": "https://example.com/slow.png",
                    },
                    target,
                ]
            },
        ]
    }
    started = asyncio.Event()
    finish = asyncio.Event()

    if target_first:
        config["template"][1]["image"].reverse()

    async def restore(entity: template_image.AbstractTemplateImage) -> None:
        if entity.unique_id == "slow":
            started.set()
            await finish.wait()

    with (
        patch("homeassistant.config.async_hass_config_yaml", return_value=config),
        patch.object(
            template_image.AbstractTemplateImage,
            "async_restore_last_state",
            autospec=True,
            side_effect=restore,
        ),
    ):
        task = hass.async_create_task(
            hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True)
        )
        async with asyncio.timeout(5):
            await started.wait()
        entry = entity_registry.async_update_entity(entity_id, disabled_by=None)
        finish.set()
        assert er.async_can_restore_entity(hass, entry) is not target_first
        await task
        await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert (EntityStateAttribute.RESTORED in state.attributes) is target_first
    assert not er.async_can_restore_entity(hass, entry)


_TEST_IMAGE = "image.template_image"
_URL_INPUT_TEXT = "input_text.url"
_URL_TEMPLATE = (
    "{{ states('sensor.test_state') if 'sensor.test_state' | has_value else none }}"
)

TEST_STATE_ENTITY_ID = "sensor.test_state"

TEST_IMAGE = TemplatePlatformSetup(
    image.DOMAIN,
    "test_template_image",
    make_test_trigger(TEST_STATE_ENTITY_ID, _TEST_IMAGE, _URL_INPUT_TEXT),
)

_RESTORED_STATE = State(TEST_IMAGE.entity_id, "2021-07-13T00:00:00+00:00")
_SAVED_EXTRA_DATA = {
    "image_last_updated": {
        "__type": "<class 'datetime.datetime'>",
        "isoformat": "2021-07-13T00:00:00+00:00",
    },
}


@pytest.fixture(autouse=True)
def images_cache_dir(tmp_path: Path) -> Generator[Path]:
    """Keep the image cache out of the shared testing config directory."""
    cache_dir = tmp_path / ".cache"
    with patch.object(
        Config, "cache_path", lambda _, *path: str(cache_dir.joinpath(*path))
    ):
        yield cache_dir / DOMAIN / "images"


@pytest.fixture
def imgbytes_jpg():
    """Image in RAM for testing."""
    buf = BytesIO()  # fake image in ram for testing.
    Image.new("RGB", (1, 1)).save(buf, format="jpeg")
    return bytes(buf.getbuffer())


@pytest.fixture
def imgbytes2_jpg():
    """Image in RAM for testing."""
    buf = BytesIO()  # fake image in ram for testing.
    Image.new("RGB", (1, 1), 100).save(buf, format="jpeg")
    return bytes(buf.getbuffer())


def _image_bytes(image_format: str) -> bytes:
    """Return a 1x1 image in the given format."""
    buf = BytesIO()
    Image.new("RGB", (1, 1), 100).save(buf, format=image_format)
    return bytes(buf.getbuffer())


_CACHED_JPEG = _image_bytes("jpeg")
_DOWNLOADED_PNG = _image_bytes("png")


def _write_cache(
    images_cache_dir: Path,
    content: bytes,
    *,
    content_type: str = "image/jpeg",
    image_url: str = "http://example2.com",
    image_last_updated: str = "2021-07-13T00:00:00+00:00",
) -> None:
    """Write a cached image with its metadata header."""
    images_cache_dir.mkdir(parents=True)
    header = json_dumps(
        {
            "image_url": image_url,
            "image_last_updated": image_last_updated,
            "content_type": content_type,
        }
    )
    (images_cache_dir / f"{TEST_IMAGE.entity_id}.bin").write_bytes(
        header.encode() + b"\n" + content
    )


def _header_only_cache(image_url: str | None, image_last_updated: str) -> bytes:
    """Return a cache file of an image that was never fetched."""
    return (
        json_dumps(
            {
                "image_url": image_url,
                "image_last_updated": image_last_updated,
                "content_type": None,
            }
        ).encode()
        + b"\n"
    )


async def _assert_state(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    expected_state: str,
    expected_image: bytes | None,
    entity_id: str = _TEST_IMAGE,
    expected_content_type: str = "image/jpeg",
    expected_entity_picture: Any = _DEFAULT,
    expected_status: HTTPStatus = HTTPStatus.OK,
):
    """Verify image's state."""
    state = hass.states.get(entity_id)
    attributes = state.attributes
    assert state.state == expected_state
    if expected_entity_picture is _DEFAULT:
        expected_entity_picture = (
            f"/api/image_proxy/{entity_id}?token={attributes['access_token']}"
        )

    assert (
        attributes.get(EntityStateAttribute.ENTITY_PICTURE) == expected_entity_picture
    )

    client = await hass_client()

    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.content_type == expected_content_type
    assert resp.status == expected_status
    body = await resp.read()
    assert body == expected_image


@respx.mock
@pytest.mark.freeze_time("2024-07-09 00:00:00+00:00")
async def test_setup_config_entry(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    imgbytes_jpg,
) -> None:
    """Test the config flow."""

    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    template_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "image",
            "url": "http://example.com",
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("image.my_template")
    assert state is not None
    assert state.state == "2024-07-09T00:00:00+00:00"


@respx.mock
@pytest.mark.freeze_time("2023-04-01 00:00:00+00:00")
async def test_platform_config(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, imgbytes_jpg
) -> None:
    """Test configuring under the platform key does not work."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    with assert_setup_component(1, "image"):
        assert await setup.async_setup_component(
            hass,
            "image",
            {
                "image": {
                    "platform": "template",
                    "url": "{{ 'http://example.com' }}",
                }
            },
        )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0


@respx.mock
@pytest.mark.freeze_time("2023-04-01 00:00:00+00:00")
async def test_missing_optional_config(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, imgbytes_jpg
) -> None:
    """Test: missing optional template is ok."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    with assert_setup_component(1, "template"):
        assert await setup.async_setup_component(
            hass,
            DOMAIN,
            {
                "template": {
                    "image": {
                        "url": "{{ 'http://example.com' }}",
                    }
                }
            },
        )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    expected_state = dt_util.utcnow().isoformat()
    await _assert_state(hass, hass_client, expected_state, imgbytes_jpg)
    assert respx.get("http://example.com").call_count == 1

    # Check the image is not refetched
    await _assert_state(hass, hass_client, expected_state, imgbytes_jpg)
    assert respx.get("http://example.com").call_count == 1


@respx.mock
@pytest.mark.freeze_time("2023-04-01 00:00:00+00:00")
async def test_multiple_configs(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    imgbytes_jpg,
    imgbytes2_jpg,
) -> None:
    """Test: multiple image entities get created."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    respx.get("http://example2.com").respond(
        stream=imgbytes2_jpg, content_type="image/png"
    )

    with assert_setup_component(1, "template"):
        assert await setup.async_setup_component(
            hass,
            DOMAIN,
            {
                "template": {
                    "image": [
                        {
                            "url": "{{ 'http://example.com' }}",
                        },
                        {
                            "url": "{{ 'http://example2.com' }}",
                        },
                    ]
                }
            },
        )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    expected_state = dt_util.utcnow().isoformat()
    await _assert_state(hass, hass_client, expected_state, imgbytes_jpg)
    await _assert_state(
        hass,
        hass_client,
        expected_state,
        imgbytes2_jpg,
        f"{_TEST_IMAGE}_2",
        expected_content_type="image/png",
    )


async def test_missing_required_keys(hass: HomeAssistant) -> None:
    """Test: missing required fields will fail."""
    with assert_setup_component(0, "template"):
        assert await setup.async_setup_component(
            hass,
            DOMAIN,
            {
                "template": {
                    "image": {
                        "name": "a name",
                    }
                }
            },
        )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    assert hass.states.async_all("image") == []


async def test_unique_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test unique_id configuration."""
    with assert_setup_component(1, "template"):
        assert await setup.async_setup_component(
            hass,
            DOMAIN,
            {
                "template": {
                    "unique_id": "b",
                    "image": {
                        "url": "http://example.com",
                        "unique_id": "a",
                    },
                }
            },
        )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    entry = entity_registry.async_get(_TEST_IMAGE)
    assert entry
    assert entry.unique_id == "b-a"


@respx.mock
@pytest.mark.freeze_time("2023-04-01 00:00:00+00:00")
async def test_custom_entity_picture(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, imgbytes_jpg
) -> None:
    """Test custom entity picture."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    with assert_setup_component(1, "template"):
        assert await setup.async_setup_component(
            hass,
            DOMAIN,
            {
                "template": {
                    "image": {
                        "url": "http://example.com",
                        "picture": "http://example2.com",
                    },
                }
            },
        )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    expected_state = dt_util.utcnow().isoformat()
    await _assert_state(
        hass,
        hass_client,
        expected_state,
        imgbytes_jpg,
        expected_entity_picture="http://example2.com",
    )


@respx.mock
async def test_template_error(
    hass: HomeAssistant, hass_client: ClientSessionGenerator
) -> None:
    """Test handling template error."""
    respx.get("http://example.com").side_effect = httpx2.TimeoutException

    with assert_setup_component(1, "template"):
        assert await setup.async_setup_component(
            hass,
            DOMAIN,
            {
                "template": {
                    "image": {
                        "url": "{{ no_such_variable.url }}",
                    },
                }
            },
        )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    await _assert_state(
        hass,
        hass_client,
        STATE_UNKNOWN,
        b"500: Internal Server Error",
        expected_status=HTTPStatus.INTERNAL_SERVER_ERROR,
        expected_content_type="text/plain",
    )


@respx.mock
@pytest.mark.freeze_time("2023-04-01 00:00:00+00:00")
async def test_templates_with_entities(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    imgbytes_jpg,
    imgbytes2_jpg,
) -> None:
    """Test templates with values from other entities."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    respx.get("http://example2.com").respond(
        stream=imgbytes2_jpg, content_type="image/png"
    )

    with assert_setup_component(1, "input_text"):
        assert await setup.async_setup_component(
            hass,
            "input_text",
            {
                "input_text": {
                    "url": {
                        "initial": "http://example.com",
                        "name": "url",
                    },
                }
            },
        )

    with assert_setup_component(1, "template"):
        assert await setup.async_setup_component(
            hass,
            DOMAIN,
            {
                "template": {
                    "image": {
                        "url": f"{{{{ states('{_URL_INPUT_TEXT}') }}}}",
                    },
                }
            },
        )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    expected_state = dt_util.utcnow().isoformat()
    await _assert_state(hass, hass_client, expected_state, imgbytes_jpg)
    assert respx.get("http://example.com").call_count == 1

    # Check the image is not refetched
    await _assert_state(hass, hass_client, expected_state, imgbytes_jpg)
    assert respx.get("http://example.com").call_count == 1

    await hass.services.async_call(
        INPUT_TEXT_DOMAIN,
        InputTextService.SET_VALUE,
        {
            TargetKey.ENTITY_ID: _URL_INPUT_TEXT,
            InputTextServiceArgument.VALUE: "http://example2.com",
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    await _assert_state(
        hass,
        hass_client,
        expected_state,
        imgbytes2_jpg,
        expected_content_type="image/png",
    )


@respx.mock
@pytest.mark.freeze_time("2023-04-01 00:00:00+00:00")
async def test_trigger_image(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    imgbytes_jpg,
    imgbytes2_jpg,
) -> None:
    """Test trigger based template image."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    respx.get("http://example2.com").respond(
        stream=imgbytes2_jpg, content_type="image/png"
    )

    assert await setup.async_setup_component(
        hass,
        DOMAIN,
        {
            "template": [
                {
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "image": [
                        {
                            "url": "{{ trigger.event.data.url }}",
                        },
                    ],
                },
            ],
        },
    )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    # No image is loaded, expect error
    await _assert_state(
        hass,
        hass_client,
        "unknown",
        b"500: Internal Server Error",
        expected_status=HTTPStatus.INTERNAL_SERVER_ERROR,
        expected_content_type="text/plain",
    )

    hass.bus.async_fire("test_event", {"url": "http://example.com"})
    await hass.async_block_till_done()
    expected_state = dt_util.utcnow().isoformat()
    await _assert_state(hass, hass_client, expected_state, imgbytes_jpg)
    assert respx.get("http://example.com").call_count == 1

    # Check the image is not refetched
    await _assert_state(hass, hass_client, expected_state, imgbytes_jpg)
    assert respx.get("http://example.com").call_count == 1

    hass.bus.async_fire("test_event", {"url": "http://example2.com"})
    await hass.async_block_till_done()
    await _assert_state(
        hass,
        hass_client,
        expected_state,
        imgbytes2_jpg,
        expected_content_type="image/png",
    )


@respx.mock
@pytest.mark.freeze_time("2023-04-01 00:00:00+00:00")
async def test_trigger_image_custom_entity_picture(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, imgbytes_jpg
) -> None:
    """Test trigger based template image with custom entity picture."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    assert await setup.async_setup_component(
        hass,
        DOMAIN,
        {
            "template": [
                {
                    "trigger": {"platform": "event", "event_type": "test_event"},
                    "image": [
                        {
                            "url": "{{ trigger.event.data.url }}",
                            "picture": "http://example2.com",
                        },
                    ],
                },
            ],
        },
    )

    await hass.async_block_till_done()
    await hass.async_start()
    await hass.async_block_till_done()

    # No image is loaded, expect error
    await _assert_state(
        hass,
        hass_client,
        "unknown",
        b"500: Internal Server Error",
        expected_status=HTTPStatus.INTERNAL_SERVER_ERROR,
        expected_entity_picture="http://example2.com",
        expected_content_type="text/plain",
    )

    hass.bus.async_fire("test_event", {"url": "http://example.com"})
    await hass.async_block_till_done()
    expected_state = dt_util.utcnow().isoformat()
    await _assert_state(
        hass,
        hass_client,
        expected_state,
        imgbytes_jpg,
        expected_entity_picture="http://example2.com",
    )


@respx.mock
async def test_device_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test for device for image template."""

    device_config_entry = MockConfigEntry()
    device_config_entry.add_to_hass(hass)
    device_entry = device_registry.async_get_or_create(
        config_entry_id=device_config_entry.entry_id,
        identifiers={("test", "identifier_test")},
        connections={("mac", "30:31:32:33:34:35")},
    )
    await hass.async_block_till_done()
    assert device_entry is not None
    assert device_entry.id is not None

    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    template_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "image",
            "url": "http://example.com",
            "device_id": device_entry.id,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    template_entity = entity_registry.async_get("image.mock_title_my_template")
    assert template_entity is not None
    assert template_entity.device_id == device_entry.id


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_extra_template_attributes(
    hass: HomeAssistant, style: ConfigurationStyle
) -> None:
    """Test extra attributes."""
    await assert_extra_template_attributes(
        hass,
        TEST_IMAGE,
        style,
        {
            "url": "{{ 'http://example.com' }}",
        },
    )


@pytest.mark.parametrize("attribute", list(image.ImageEntityStateAttribute))
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_blocked_template_attributes(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    attribute: image.ImageEntityStateAttribute,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test blocked extra attributes."""
    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        0,
        {
            "url": "{{ 'http://example.com' }}",
            "attributes": {str(attribute): "{{ 'does not matter' }}"},
        },
    )
    assert (
        f"Unsupported attribute(s) found for {DEFAULT_NAME}: {attribute}" in caplog.text
    )


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_attributes_template(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test attributes as a single template."""
    await assert_attributes_template(
        hass,
        TEST_IMAGE,
        style,
        {
            "url": "{{ 'http://example.com' }}",
        },
        caplog,
    )


@pytest.mark.parametrize("attribute", list(image.ImageEntityStateAttribute))
@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
async def test_attributes_template_with_blocked_attributes(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    attribute: image.ImageEntityStateAttribute,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test blocked attributes for a single attributes template."""
    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        {
            "url": "{{ 'http://example.com' }}",
            "attributes": f"{{{{ dict({attribute}='does not matter') }}}}",
        },
    )

    await async_trigger(hass, "sensor.test_extra_attributes", "anything")

    error = f"Unsupported attribute(s) found for {TEST_IMAGE.entity_id}: {attribute}"
    assert error in caplog.text


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    ("cached_image", "content_type"),
    [
        pytest.param(_image_bytes("jpeg"), "image/jpeg", id="jpeg"),
        pytest.param(_image_bytes("png"), "image/png", id="png"),
        pytest.param(
            b'<svg xmlns="http://www.w3.org/2000/svg"/>', "image/svg+xml", id="svg"
        ),
    ],
)
@respx.mock
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_restore_state(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    cached_image: bytes,
    content_type: str,
    imgbytes_jpg: bytes,
) -> None:
    """Test restoring the state and the cached image."""
    _write_cache(images_cache_dir, cached_image, content_type=content_type)

    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, _SAVED_EXTRA_DATA),))

    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )

    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        cached_image,
        entity_id=TEST_IMAGE.entity_id,
        expected_content_type=content_type,
    )

    await async_trigger(hass, "sensor.test_state", "http://example.com")

    await _assert_state(
        hass,
        hass_client,
        "2026-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id=TEST_IMAGE.entity_id,
    )
    assert respx.get("http://example.com").call_count == 1


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    "saved_state",
    [
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    ],
)
@respx.mock
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_restore_bad_state_does_not_restore(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    saved_state: str,
    imgbytes_jpg: bytes,
) -> None:
    """Test restore state does not restore."""
    _write_cache(images_cache_dir, _CACHED_JPEG)

    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    mock_restore_cache_with_extra_data(
        hass, ((State(TEST_IMAGE.entity_id, saved_state), _SAVED_EXTRA_DATA),)
    )

    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )

    assert_state_and_attributes(hass, TEST_IMAGE, STATE_UNKNOWN)

    await async_trigger(hass, "sensor.test_state", "http://example.com")

    await _assert_state(
        hass,
        hass_client,
        "2026-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id=TEST_IMAGE.entity_id,
    )
    assert respx.get("http://example.com").call_count == 1


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@respx.mock
@pytest.mark.freeze_time("2021-07-13 00:00:00+00:00")
async def test_saving_state(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
    hass_storage: dict[str, Any],
) -> None:
    """Test restore saved state."""

    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )

    await async_trigger(hass, TEST_STATE_ENTITY_ID, "http://example.com")

    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id=TEST_IMAGE.entity_id,
    )

    await async_mock_restore_state_shutdown_restart(hass)

    assert len(hass_storage[RESTORE_STATE_KEY]["data"]) == 1
    state = hass_storage[RESTORE_STATE_KEY]["data"][0]["state"]
    assert state["entity_id"] == TEST_IMAGE.entity_id

    extra_data = hass_storage[RESTORE_STATE_KEY]["data"][0]["extra_data"]
    assert extra_data == _SAVED_EXTRA_DATA

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    cache_file = images_cache_dir / f"{TEST_IMAGE.entity_id}.bin"
    header, _, content = cache_file.read_bytes().partition(b"\n")
    assert json_loads_object(header) == {
        "image_url": "http://example.com",
        "image_last_updated": "2021-07-13T00:00:00+00:00",
        "content_type": "image/jpeg",
    }
    assert content == imgbytes_jpg
    # The URL can contain credentials.
    assert stat.S_IMODE(cache_file.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    ("saved_extra_data"),
    [
        pytest.param(
            {
                "image_last_update": {
                    "__type": "<class 'datetime.datetime'>",
                    "isoformat": datetime(2021, 7, 13, 0, 0, 0, tzinfo=UTC).isoformat(),
                },
            },
            id="missing_image_last_updated",
        ),
        pytest.param(
            {
                "image_last_updated": {
                    "__ty": "<class 'datetime.datetime'>",
                    "isoformat": datetime(2021, 7, 13, 0, 0, 0, tzinfo=UTC).isoformat(),
                },
            },
            id="missing_type",
        ),
        pytest.param(
            {
                "image_last_updated": "2021-07-13T00:00:00+00:00",
            },
            id="image_last_updated_not_dict",
        ),
        pytest.param(
            {
                "image_last_updated": {
                    "__type": "<class 'str'>",
                    "isoformat": "2021-07-13T00:00:00+00:00",
                },
            },
            id="unknown_type",
        ),
        pytest.param(
            {
                "image_last_updated": {
                    "__type": "<class 'datetime.datetime'>",
                    "isoformat": 123,
                },
            },
            id="isoformat_not_str",
        ),
        pytest.param(
            {
                "image_last_updated": {
                    "__type": "<class 'datetime.datetime'>",
                    "isoformat": "not a datetime",
                },
            },
            id="isoformat_unparsable",
        ),
        pytest.param(
            {
                "image_last_updated": {
                    "__type": "<class 'datetime.datetime'>",
                    "isoformat": "2021-13-45T00:00:00+00:00",
                },
            },
            id="isoformat_invalid_date",
        ),
    ],
)
@respx.mock
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_restore_bad_extra_data_does_not_restore(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    saved_extra_data: dict,
    imgbytes_jpg: bytes,
) -> None:
    """Test restore state does not restore with bad extra data."""
    _write_cache(images_cache_dir, _CACHED_JPEG)
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )

    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, saved_extra_data),))

    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )

    assert_state_and_attributes(
        hass,
        TEST_IMAGE,
        STATE_UNKNOWN,
    )

    await async_trigger(hass, "sensor.test_state", "http://example.com")

    await _assert_state(
        hass,
        hass_client,
        "2026-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id=TEST_IMAGE.entity_id,
    )
    assert respx.get("http://example.com").call_count == 1


@pytest.mark.parametrize(
    "extra_data",
    [
        pytest.param(
            ImageExtraStoredData(image_last_updated=datetime(2021, 7, 13, tzinfo=UTC)),
            id="populated",
        ),
        pytest.param(
            ImageExtraStoredData(image_last_updated=None),
            id="empty",
        ),
    ],
)
def test_extra_stored_data_round_trip(extra_data: ImageExtraStoredData) -> None:
    """Test extra stored data survives serialization to restore state."""
    assert (
        ImageExtraStoredData.from_dict(
            json_loads_object(json_dumps(extra_data.as_dict()))
        )
        == extra_data
    )


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@respx.mock
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_unviewed_image_saved_without_content(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    images_cache_dir: Path,
) -> None:
    """Test an image that was never fetched is saved with its URL only."""
    # A previous image must not be restored with the newer URL.
    _write_cache(images_cache_dir, _CACHED_JPEG)
    cache_file = images_cache_dir / f"{TEST_IMAGE.entity_id}.bin"

    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "http://example.com")

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    assert cache_file.read_bytes() == _header_only_cache(
        "http://example.com", "2026-07-13T00:00:00+00:00"
    )


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    "cache_file_content",
    [
        pytest.param(
            b'{"image_url":"http://example2.com",'
            b'"image_last_updated":"2021-07-12T00:00:00+00:00",'
            b'"content_type":"image/jpeg"}\n' + _CACHED_JPEG,
            id="different_last_updated",
        ),
        pytest.param(
            b'{"image_url":5,'
            b'"image_last_updated":"2021-07-13T00:00:00+00:00",'
            b'"content_type":"image/jpeg"}\n' + _CACHED_JPEG,
            id="invalid_url",
        ),
        pytest.param(
            b'{"image_url":"http://example2.com",'
            b'"image_last_updated":"2021-07-13T00:00:00+00:00",'
            b'"content_type":"text/plain"}\n' + _CACHED_JPEG,
            id="invalid_content_type",
        ),
        pytest.param(
            b'{"image_url":"http://example2.com",'
            b'"image_last_updated":"not a datetime",'
            b'"content_type":"image/jpeg"}\n' + _CACHED_JPEG,
            id="invalid_last_updated",
        ),
        pytest.param(
            b'{"image_url":"http://example2.com","content_type":"image/jpeg"}\n'
            + _CACHED_JPEG,
            id="missing_key",
        ),
        pytest.param(_CACHED_JPEG, id="no_header"),
        pytest.param(
            b'{"image_url":"http://example2.com",'
            b'"image_last_updated":"2021-07-13T00:00:00+00:00",'
            b'"content_type":"image/jpeg"}\n',
            id="empty_content",
        ),
        pytest.param(
            b'{"image_url":null,'
            b'"image_last_updated":"2021-07-13T00:00:00+00:00",'
            b'"content_type":null}\n',
            id="no_url_or_content",
        ),
    ],
)
@respx.mock
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_restore_mismatched_cache_not_restored(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    cache_file_content: bytes,
) -> None:
    """Test a cached image that doesn't match the restored state is not used."""
    images_cache_dir.mkdir(parents=True)
    (images_cache_dir / f"{TEST_IMAGE.entity_id}.bin").write_bytes(cache_file_content)

    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, _SAVED_EXTRA_DATA),))

    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )

    # The timestamp is only restored together with its image.
    assert_state_and_attributes(hass, TEST_IMAGE, STATE_UNKNOWN)


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@respx.mock
@pytest.mark.freeze_time("2021-07-13 00:00:00+00:00")
async def test_cache_cleared_while_saving(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
) -> None:
    """Test the image being saved is not affected by an update during the write."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "http://example.com")
    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id=TEST_IMAGE.entity_id,
    )

    write_cache_file = template_image._write_cache_file
    write_started = threading.Event()
    release_write = threading.Event()

    def _paused_write(image_path: Path, payload: bytes) -> None:
        write_started.set()
        release_write.wait()
        write_cache_file(image_path, payload)

    with patch.object(template_image, "_write_cache_file", _paused_write):
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        try:
            await hass.async_add_executor_job(write_started.wait)

            freezer.tick(1)
            # async_trigger would wait for the paused write.
            hass.states.async_set(TEST_STATE_ENTITY_ID, "http://example2.com")
            await asyncio.sleep(0)
            assert (
                hass.states.get(TEST_IMAGE.entity_id).state
                == "2021-07-13T00:00:01+00:00"
            )
        finally:
            # A failed assertion must not leave the writer thread blocked.
            release_write.set()
        await hass.async_block_till_done()

    cache_file = images_cache_dir / f"{TEST_IMAGE.entity_id}.bin"
    assert list(images_cache_dir.iterdir()) == [cache_file]
    assert cache_file.read_bytes().partition(b"\n")[2] == imgbytes_jpg


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@respx.mock
@pytest.mark.freeze_time("2021-07-13 00:00:00+00:00")
async def test_cache_write_error_does_not_block_removal(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    style: ConfigurationStyle,
    imgbytes_jpg: bytes,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed cache write is logged and the entity is still removed."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "http://example.com")
    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id=TEST_IMAGE.entity_id,
    )

    with (
        patch.object(
            template_image,
            "_write_cache_file",
            side_effect=OSError("No space left on device"),
        ),
        patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value={"template": []},
        ),
    ):
        await hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert hass.states.get(TEST_IMAGE.entity_id) is None
    assert "Unable to save image cache" in caplog.text


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_cache_read_error_does_not_block_setup(
    hass: HomeAssistant,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unreadable cache is logged and the image waits for the template."""
    # Opening a directory raises IsADirectoryError, an OSError.
    (images_cache_dir / f"{TEST_IMAGE.entity_id}.bin").mkdir(parents=True)

    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, _SAVED_EXTRA_DATA),))

    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )

    assert_state_and_attributes(hass, TEST_IMAGE, STATE_UNKNOWN)
    assert "Unable to read image cache" in caplog.text


@respx.mock
@pytest.mark.freeze_time("2021-07-13 00:00:00+00:00")
async def test_overlapping_cache_dumps(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
    imgbytes2_jpg: bytes,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a removal during the shutdown save waits for it, and saves last."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    respx.get("http://example2.com").respond(
        stream=imgbytes2_jpg, content_type="image/jpeg"
    )
    hass.states.async_set(TEST_STATE_ENTITY_ID, "http://example.com")
    template_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "image",
            "url": _URL_TEMPLATE,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()
    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id="image.my_template",
    )

    write_cache_file = template_image._write_cache_file
    first_write_started = threading.Event()
    release_first_write = threading.Event()
    counter_lock = threading.Lock()
    write_calls = 0
    active_writes = 0
    max_active_writes = 0

    def _write(image_path: Path, payload: bytes) -> None:
        nonlocal write_calls, active_writes, max_active_writes
        with counter_lock:
            write_calls += 1
            first_write = write_calls == 1
            active_writes += 1
            max_active_writes = max(max_active_writes, active_writes)
        try:
            if first_write:
                first_write_started.set()
                release_first_write.wait()
            write_cache_file(image_path, payload)
        finally:
            with counter_lock:
                active_writes -= 1

    with patch.object(template_image, "_write_cache_file", _write):
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        try:
            await hass.async_add_executor_job(first_write_started.wait)

            # async_trigger would wait for the paused write.
            hass.states.async_set(TEST_STATE_ENTITY_ID, "http://example2.com")
            client = await hass_client()
            resp = await client.get("/api/image_proxy/image.my_template")
            assert await resp.read() == imgbytes2_jpg

            # Disabling removes the entity, which saves the new image.
            entity_registry.async_update_entity(
                "image.my_template", disabled_by=er.RegistryEntryDisabler.USER
            )
            for _ in range(10):
                await asyncio.sleep(0)
        finally:
            # A failed assertion must not leave the writer thread blocked.
            release_first_write.set()
        await hass.async_block_till_done()

    assert write_calls == 2
    assert max_active_writes == 1
    cache_file = (
        images_cache_dir / f"{entity_registry.async_get('image.my_template').id}.bin"
    )
    assert list(images_cache_dir.iterdir()) == [cache_file]
    assert cache_file.read_bytes().partition(b"\n")[2] == imgbytes2_jpg
    # The stop listener already removed itself when the entity is removed.
    assert "Unable to remove unknown job listener" not in caplog.text


@respx.mock
@pytest.mark.freeze_time("2021-07-13 00:00:00+00:00")
async def test_cache_follows_registry_id_across_rename(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
) -> None:
    """Test the cached image is restored after disabling, renaming and re-enabling."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    hass.states.async_set(TEST_STATE_ENTITY_ID, "http://example.com")
    template_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "image",
            "url": _URL_TEMPLATE,
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id="image.my_template",
    )
    registry_id = entity_registry.async_get("image.my_template").id

    entity_registry.async_update_entity(
        "image.my_template", disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert list(images_cache_dir.iterdir()) == [images_cache_dir / f"{registry_id}.bin"]

    entity_registry.async_update_entity(
        "image.my_template", new_entity_id="image.renamed"
    )
    entity_registry.async_update_entity("image.renamed", disabled_by=None)
    # The URL source is gone, so only the cache can provide the image.
    hass.states.async_remove(TEST_STATE_ENTITY_ID)
    await hass.config_entries.async_reload(template_config_entry.entry_id)
    await hass.async_block_till_done()

    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id="image.renamed",
    )
    assert respx.get("http://example.com").call_count == 1


@respx.mock
@pytest.mark.freeze_time("2021-07-13 00:00:00+00:00")
async def test_cache_deleted_with_entity(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
) -> None:
    """Test the cached image is deleted when the entity is deleted."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    template_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "image",
            "url": "http://example.com",
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id="image.my_template",
    )
    # Unloading the entity saves the image.
    await hass.config_entries.async_reload(template_config_entry.entry_id)
    await hass.async_block_till_done()
    assert list(images_cache_dir.iterdir()) == [
        images_cache_dir / f"{entity_registry.async_get('image.my_template').id}.bin"
    ]

    entity_registry.async_remove("image.my_template")
    await hass.async_block_till_done()

    assert hass.states.get("image.my_template") is None
    assert list(images_cache_dir.iterdir()) == []


@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_orphaned_cache_pruned_once_at_start(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
) -> None:
    """Test cache files that can't be restored are pruned at integration setup."""
    registered = entity_registry.async_get_or_create(
        image.DOMAIN, DOMAIN, "registered_image"
    )
    deleted = entity_registry.async_get_or_create(image.DOMAIN, DOMAIN, "deleted_image")
    # Disabled long enough for its stored state to expire.
    expired_state = entity_registry.async_get_or_create(
        image.DOMAIN, DOMAIN, "expired_state_image"
    )
    mock_restore_cache(
        hass,
        (
            State("image.unregistered", "2026-01-01T00:00:00"),
            State(registered.entity_id, "2026-01-01T00:00:00"),
            State(deleted.entity_id, "2026-01-01T00:00:00"),
        ),
    )
    # Re-creating the entity reuses the registry id and its stored state.
    entity_registry.async_remove(deleted.entity_id)

    images_cache_dir.mkdir(parents=True)
    # Files of restorable entities are kept even after a long shutdown.
    expired = (dt_util.utcnow() - timedelta(days=30)).timestamp()
    kept = [
        images_cache_dir / f"{registered.id}.bin",
        # Saved before a unique_id was added, migrated when the entity loads.
        images_cache_dir / f"{registered.entity_id}.bin",
        images_cache_dir / "image.unregistered.bin",
        images_cache_dir / f"{deleted.id}.bin",
    ]
    for path in (
        *kept,
        images_cache_dir / "0123456789abcdef0123456789abcdef.bin",
        images_cache_dir / "image.removed.bin",
        images_cache_dir / f"{expired_state.id}.bin",
        images_cache_dir / f"{expired_state.entity_id}.bin",
        images_cache_dir / "tmpk3j2_x9a",
    ):
        path.write_bytes(imgbytes_jpg)
        os.utime(path, (expired, expired))

    # No template image is configured, the cache is still pruned.
    assert await setup.async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert sorted(images_cache_dir.iterdir()) == sorted(kept)

    # Later setups, such as reloads, don't prune again.
    orphan = images_cache_dir / "image.removed.bin"
    orphan.write_bytes(imgbytes_jpg)
    template_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "image",
            "url": "http://example.com",
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    assert sorted(images_cache_dir.iterdir()) == sorted([*kept, orphan])


async def test_cache_prune_error_does_not_block_setup(
    hass: HomeAssistant,
    images_cache_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unreadable cache directory is logged and the image still loads."""
    images_cache_dir.parent.mkdir(parents=True)
    # Listing a file as a directory raises NotADirectoryError, an OSError.
    images_cache_dir.write_bytes(b"")

    await setup_entity(
        hass,
        TEST_IMAGE,
        ConfigurationStyle.MODERN,
        1,
        config={"url": "{{ 'http://example.com' }}"},
    )

    assert hass.states.get(TEST_IMAGE.entity_id) is not None
    assert "Unable to prune image cache" in caplog.text


@pytest.mark.parametrize(
    "disabled_by", [None, er.RegistryEntryDisabler.USER], ids=["enabled", "disabled"]
)
@respx.mock
@pytest.mark.freeze_time("2021-07-13 00:00:00+00:00")
async def test_cache_deleted_with_config_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test the cached image is deleted when the template helper is deleted."""
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    template_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My template",
            "template_type": "image",
            "url": "http://example.com",
        },
        title="My template",
    )
    template_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(template_config_entry.entry_id)
    await hass.async_block_till_done()

    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id="image.my_template",
    )
    # Unloading the entity saves the image.
    await hass.config_entries.async_reload(template_config_entry.entry_id)
    await hass.async_block_till_done()
    entity_registry.async_update_entity("image.my_template", disabled_by=disabled_by)
    await hass.async_block_till_done()
    assert list(images_cache_dir.iterdir()) == [
        images_cache_dir / f"{entity_registry.async_get('image.my_template').id}.bin"
    ]
    # Saved under the entity_id by an entity without a unique_id, never migrated.
    (images_cache_dir / "image.my_template.bin").write_bytes(imgbytes_jpg)

    await hass.config_entries.async_remove(template_config_entry.entry_id)
    await hass.async_block_till_done()

    assert list(images_cache_dir.iterdir()) == []


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@respx.mock
@pytest.mark.freeze_time("2021-07-13 00:00:00+00:00")
async def test_url_changed_during_download(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
) -> None:
    """Test an image downloaded for a previous URL is not kept."""
    download_started = asyncio.Event()
    release_download = asyncio.Event()

    async def _slow_download(request: httpx2.Request) -> httpx2.Response:
        download_started.set()
        await release_download.wait()
        return httpx2.Response(
            200, content=imgbytes_jpg, headers={"content-type": "image/jpeg"}
        )

    respx.get("http://example.com").mock(side_effect=_slow_download)
    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "http://example.com")

    client = await hass_client()
    # Not tracked by hass, so async_trigger doesn't wait for the paused download.
    request = asyncio.create_task(
        client.get(f"/api/image_proxy/{TEST_IMAGE.entity_id}")
    )
    await download_started.wait()
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "http://example2.com")
    release_download.set()
    resp = await request

    # The request still gets the image it asked for.
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == imgbytes_jpg

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    # Only the URL is saved, the downloaded image belongs to the previous one.
    assert (
        images_cache_dir / f"{TEST_IMAGE.entity_id}.bin"
    ).read_bytes() == _header_only_cache(
        "http://example2.com", "2021-07-13T00:00:00+00:00"
    )


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@pytest.mark.parametrize(
    ("outdated_status", "expected_status", "expected_content_type"),
    [
        pytest.param(HTTPStatus.OK, HTTPStatus.OK, "image/png", id="outdated_succeeds"),
        pytest.param(
            HTTPStatus.INTERNAL_SERVER_ERROR,
            HTTPStatus.INTERNAL_SERVER_ERROR,
            "text/plain",
            id="outdated_fails",
        ),
    ],
)
@respx.mock
@pytest.mark.freeze_time("2021-07-13 00:00:00+00:00")
async def test_outdated_download_keeps_current_image(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    style: ConfigurationStyle,
    outdated_status: HTTPStatus,
    expected_status: HTTPStatus,
    expected_content_type: str,
    imgbytes2_jpg: bytes,
) -> None:
    """Test a download for a previous URL finishing last keeps the current image."""
    download_started = asyncio.Event()
    release_download = asyncio.Event()
    outdated_image = _image_bytes("png")

    async def _slow_download(request: httpx2.Request) -> httpx2.Response:
        download_started.set()
        await release_download.wait()
        return httpx2.Response(
            outdated_status,
            content=outdated_image,
            headers={"content-type": "image/png"},
        )

    respx.get("http://example.com").mock(side_effect=_slow_download)
    respx.get("http://example2.com").respond(
        stream=imgbytes2_jpg, content_type="image/jpeg"
    )
    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": _URL_TEMPLATE,
        },
    )
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "http://example.com")

    client = await hass_client()
    # Not tracked by hass, so async_trigger doesn't wait for the paused download.
    outdated_request = asyncio.create_task(
        client.get(f"/api/image_proxy/{TEST_IMAGE.entity_id}")
    )
    await download_started.wait()
    await async_trigger(hass, TEST_STATE_ENTITY_ID, "http://example2.com")
    resp = await client.get(f"/api/image_proxy/{TEST_IMAGE.entity_id}")
    assert resp.content_type == "image/jpeg"
    assert await resp.read() == imgbytes2_jpg

    release_download.set()
    resp = await outdated_request
    # The outdated image is served with its own content type.
    assert resp.status == expected_status
    assert resp.content_type == expected_content_type

    resp = await client.get(f"/api/image_proxy/{TEST_IMAGE.entity_id}")
    assert resp.content_type == "image/jpeg"
    assert await resp.read() == imgbytes2_jpg
    # The current image is still cached.
    assert respx.get("http://example2.com").call_count == 1


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@respx.mock
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_restore_cache_after_unique_id_added(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    entity_registry: er.EntityRegistry,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    imgbytes2_jpg: bytes,
) -> None:
    """Test the cache saved under the entity_id is restored once a unique_id is set."""
    _write_cache(images_cache_dir, imgbytes2_jpg)
    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, _SAVED_EXTRA_DATA),))

    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "unique_id": "now_registered",
            "url": _URL_TEMPLATE,
        },
    )
    registry_entry = entity_registry.async_get(TEST_IMAGE.entity_id)
    assert registry_entry is not None
    assert list(images_cache_dir.iterdir()) == [
        images_cache_dir / f"{registry_entry.id}.bin"
    ]

    # example2.com isn't mocked, the image comes from the cache.
    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes2_jpg,
        entity_id=TEST_IMAGE.entity_id,
    )

    entity_registry.async_remove(TEST_IMAGE.entity_id)
    await hass.async_block_till_done()

    assert list(images_cache_dir.iterdir()) == []


@respx.mock
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_render_at_start_refreshes_restored_image(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    images_cache_dir: Path,
) -> None:
    """Test the render at start fetches the image again, even for the same URL."""
    _write_cache(images_cache_dir, _CACHED_JPEG, image_url="http://example.com")
    respx.get("http://example.com").respond(
        stream=_DOWNLOADED_PNG, content_type="image/png"
    )
    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, _SAVED_EXTRA_DATA),))

    hass.set_state(CoreState.not_running)
    # Starts hass, which renders the template after the restore.
    await setup_entity(
        hass,
        TEST_IMAGE,
        ConfigurationStyle.MODERN,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "url": "http://example.com",
        },
    )

    # A static URL can serve a new image, such as a camera snapshot.
    await _assert_state(
        hass,
        hass_client,
        "2026-07-13T00:00:00+00:00",
        _DOWNLOADED_PNG,
        entity_id=TEST_IMAGE.entity_id,
        expected_content_type="image/png",
    )
    assert respx.get("http://example.com").call_count == 1


@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_mismatched_legacy_cache_not_migrated(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    images_cache_dir: Path,
) -> None:
    """Test a legacy cache file of another state is not adopted, and is removed."""
    _write_cache(
        images_cache_dir,
        _CACHED_JPEG,
        image_last_updated="2021-07-12T00:00:00+00:00",
    )
    legacy_cache_file = images_cache_dir / f"{TEST_IMAGE.entity_id}.bin"
    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, _SAVED_EXTRA_DATA),))

    await setup_entity(
        hass,
        TEST_IMAGE,
        ConfigurationStyle.MODERN,
        1,
        config={
            "default_entity_id": TEST_IMAGE.entity_id,
            "unique_id": "now_registered",
            "url": _URL_TEMPLATE,
        },
    )
    assert_state_and_attributes(hass, TEST_IMAGE, STATE_UNKNOWN)
    assert list(images_cache_dir.iterdir()) == [legacy_cache_file]

    entity_registry.async_remove(TEST_IMAGE.entity_id)
    await hass.async_block_till_done()

    assert list(images_cache_dir.iterdir()) == []


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@respx.mock
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_restore_unviewed_image(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
) -> None:
    """Test an image that was never fetched is fetched from the restored URL."""
    images_cache_dir.mkdir(parents=True)
    (images_cache_dir / f"{TEST_IMAGE.entity_id}.bin").write_bytes(
        _header_only_cache("http://example.com", "2021-07-13T00:00:00+00:00")
    )
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, _SAVED_EXTRA_DATA),))

    # Restored before the templates render on start, as on a restart
    hass.set_state(CoreState.not_running)
    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={"default_entity_id": TEST_IMAGE.entity_id, "url": _URL_TEMPLATE},
        start_hass=False,
    )

    await _assert_state(
        hass,
        hass_client,
        "2021-07-13T00:00:00+00:00",
        imgbytes_jpg,
        entity_id=TEST_IMAGE.entity_id,
    )
    assert respx.get("http://example.com").call_count == 1


@pytest.mark.parametrize(
    "style", [ConfigurationStyle.MODERN, ConfigurationStyle.TRIGGER]
)
@respx.mock
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_unchanged_cache_not_rewritten(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    style: ConfigurationStyle,
    images_cache_dir: Path,
    imgbytes_jpg: bytes,
) -> None:
    """Test the cache file is only written when the saved state changed."""
    _write_cache(images_cache_dir, _CACHED_JPEG)
    respx.get("http://example.com").respond(
        stream=imgbytes_jpg, content_type="image/jpeg"
    )
    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, _SAVED_EXTRA_DATA),))
    # Restored before the templates render on start, as on a restart
    hass.set_state(CoreState.not_running)
    await setup_entity(
        hass,
        TEST_IMAGE,
        style,
        1,
        config={"default_entity_id": TEST_IMAGE.entity_id, "url": _URL_TEMPLATE},
        start_hass=False,
    )

    with (
        patch.object(
            template_image,
            "_write_cache_file",
            wraps=template_image._write_cache_file,
        ) as write_cache_file,
        patch(
            "homeassistant.config.load_yaml_config_file",
            autospec=True,
            return_value={"template": []},
        ),
    ):
        # The restored state is already in the file.
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        assert write_cache_file.call_count == 0

        await hass.async_start()
        await hass.async_block_till_done()

        await async_trigger(hass, TEST_STATE_ENTITY_ID, "http://example.com")
        await _assert_state(
            hass,
            hass_client,
            "2026-07-13T00:00:00+00:00",
            imgbytes_jpg,
            entity_id=TEST_IMAGE.entity_id,
        )
        # Removing the entity saves the new image.
        await hass.services.async_call(DOMAIN, TemplateService.RELOAD, blocking=True)
        await hass.async_block_till_done()
        assert write_cache_file.call_count == 1

    header, _, content = (
        (images_cache_dir / f"{TEST_IMAGE.entity_id}.bin").read_bytes().partition(b"\n")
    )
    assert json_loads_object(header)["image_last_updated"] == (
        "2026-07-13T00:00:00+00:00"
    )
    assert content == imgbytes_jpg


@pytest.mark.parametrize(
    ("trigger_state", "expected_state"),
    [
        pytest.param("http://example.com", "2026-07-13T00:00:00+00:00", id="url"),
        # Renders no URL, which keeps the timestamp unset.
        pytest.param(STATE_UNAVAILABLE, STATE_UNKNOWN, id="none"),
    ],
)
@pytest.mark.freeze_time("2026-07-13 00:00:00+00:00")
async def test_trigger_during_cache_read_wins(
    hass: HomeAssistant,
    images_cache_dir: Path,
    trigger_state: str,
    expected_state: str,
) -> None:
    """Test a trigger while the cache is read is not overwritten by the restore."""
    _write_cache(images_cache_dir, _CACHED_JPEG)
    mock_restore_cache_with_extra_data(hass, ((_RESTORED_STATE, _SAVED_EXTRA_DATA),))

    read_cache_file = template_image._read_cache_file
    read_started = threading.Event()
    release_read = threading.Event()

    def _paused_read(image_path: Path) -> bytes:
        read_started.set()
        release_read.wait()
        return read_cache_file(image_path)

    with patch.object(template_image, "_read_cache_file", _paused_read):
        # Not tracked by hass, the setup waits for tracked tasks when it starts hass.
        setup = asyncio.create_task(
            setup_entity(
                hass,
                TEST_IMAGE,
                ConfigurationStyle.TRIGGER,
                1,
                config={
                    "default_entity_id": TEST_IMAGE.entity_id,
                    "url": _URL_TEMPLATE,
                },
            )
        )
        try:
            await hass.async_add_executor_job(read_started.wait)
            # async_trigger would wait for the paused read.
            hass.states.async_set(TEST_STATE_ENTITY_ID, trigger_state)
            for _ in range(10):
                await asyncio.sleep(0)
        finally:
            # A failed assertion must not leave the reader thread blocked.
            release_read.set()
        await setup

    assert hass.states.get(TEST_IMAGE.entity_id).state == expected_state
