"""Test initialization of the AI Task component."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockUser,
    flush_store,
    import_and_test_deprecated_constant_enum,
)

from homeassistant.components import media_source
from homeassistant.components.ai_task import (
    AITaskPreferences,
    AITaskService,
    AITaskServiceArgument,
    async_is_automatic_evaluation_enabled,
    const as ai_task_const,
)
from homeassistant.components.ai_task.const import (
    DATA_MEDIA_SOURCE,
    DATA_PREFERENCES,
    DOMAIN,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import selector

from .conftest import TEST_ENTITY_ID, MockAITaskEntity


async def test_automatic_evaluation_without_setup(hass: HomeAssistant) -> None:
    """Automatic evaluation is disabled when AI Task has not been set up."""
    assert async_is_automatic_evaluation_enabled(hass) is False


@pytest.mark.usefixtures("init_components")
async def test_automatic_evaluation_preference(hass: HomeAssistant) -> None:
    """The public helper reflects the default and subsequent preference changes."""
    assert async_is_automatic_evaluation_enabled(hass) is False

    preferences = hass.data[DATA_PREFERENCES]
    preferences.async_set_preferences(allow_automatic_evaluation=True)
    assert async_is_automatic_evaluation_enabled(hass) is True

    preferences.async_set_preferences(allow_automatic_evaluation=False)
    assert async_is_automatic_evaluation_enabled(hass) is False


async def test_preferences_storage_load(
    hass: HomeAssistant,
) -> None:
    """Test that AITaskPreferences are stored and loaded correctly."""
    preferences = AITaskPreferences(hass)
    await preferences.async_load()

    # Initial state should be None for entity IDs
    assert preferences.as_dict() == {
        "gen_data_entity_id": None,
        "gen_image_entity_id": None,
        "evaluate_entity_id": None,
        "allow_automatic_evaluation": False,
    }

    new_values = {
        "gen_data_entity_id": "ai_task.data",
        "gen_image_entity_id": "ai_task.image",
        "evaluate_entity_id": "ai_task.decision",
        "allow_automatic_evaluation": True,
    }

    preferences.async_set_preferences(**new_values)

    # Verify that current preferences object is updated
    for key, value in new_values.items():
        assert getattr(preferences, key) == value, (
            f"Current {key} should match set value"
        )

    await flush_store(preferences._store)

    # Create a new preferences instance to test loading from store
    new_preferences_instance = AITaskPreferences(hass)
    await new_preferences_instance.async_load()

    for key in AITaskPreferences.KEYS:
        assert getattr(preferences, key) == getattr(new_preferences_instance, key), (
            f"Loaded {key} should match saved value"
        )


@pytest.mark.parametrize(
    ("set_preferences", "msg_extra"),
    [
        (
            {"gen_data_entity_id": TEST_ENTITY_ID},
            {},
        ),
        (
            {},
            {
                "entity_id": TEST_ENTITY_ID,
                "attachments": [
                    {
                        "media_content_id": "media-source://mock/blah_blah_blah.mp4",
                        "media_content_type": "video/mp4",
                    }
                ],
            },
        ),
    ],
)
async def test_generate_data_service(
    hass: HomeAssistant,
    init_components: None,
    freezer: FrozenDateTimeFactory,
    set_preferences: dict[str, str | None],
    msg_extra: dict[str, str],
    mock_ai_task_entity: MockAITaskEntity,
) -> None:
    """Test the generate data service."""
    context = Context()
    preferences = hass.data[DATA_PREFERENCES]
    preferences.async_set_preferences(**set_preferences)

    with patch(
        "homeassistant.components.media_source.async_resolve_media",
        return_value=media_source.PlayMedia(
            url="http://example.com/media.mp4",
            mime_type="video/mp4",
            path=Path("media.mp4"),
        ),
    ):
        result = await hass.services.async_call(
            DOMAIN,
            "generate_data",
            {
                "task_name": "Test Name",
                "instructions": "Test prompt",
            }
            | msg_extra,
            blocking=True,
            return_response=True,
            context=context,
        )

    assert result["data"] == "Mock result"
    assert hass.states.get(TEST_ENTITY_ID).context is context

    assert len(mock_ai_task_entity.mock_generate_data_tasks) == 1
    task = mock_ai_task_entity.mock_generate_data_tasks[0]

    assert len(task.attachments or []) == len(
        msg_attachments := msg_extra.get("attachments", [])
    )

    for msg_attachment, attachment in zip(
        msg_attachments, task.attachments or [], strict=False
    ):
        assert attachment.mime_type == "video/mp4"
        assert attachment.media_content_id == msg_attachment["media_content_id"]
        assert attachment.path == Path("media.mp4")


async def test_generate_data_service_structure_fields(
    hass: HomeAssistant,
    init_components: None,
    mock_ai_task_entity: MockAITaskEntity,
) -> None:
    """Test the entity can generate structured data with a top level object schema."""
    result = await hass.services.async_call(
        DOMAIN,
        "generate_data",
        {
            "task_name": "Profile Generation",
            "instructions": "Please generate a profile for a new user",
            "entity_id": TEST_ENTITY_ID,
            "structure": {
                "name": {
                    "description": (
                        "First and last name of the user such as Alice Smith"
                    ),
                    "required": True,
                    "selector": {"text": {}},
                },
                "age": {
                    "description": "Age of the user",
                    "selector": {
                        "number": {
                            "min": 0,
                            "max": 120,
                        }
                    },
                },
            },
        },
        blocking=True,
        return_response=True,
    )
    # Arbitrary data returned by the mock entity
    # (not determined by above schema in test)
    assert result["data"] == {
        "name": "Tracy Chen",
        "age": 30,
    }

    assert mock_ai_task_entity.mock_generate_data_tasks
    task = mock_ai_task_entity.mock_generate_data_tasks[0]
    assert task.instructions == "Please generate a profile for a new user"
    assert task.structure
    assert isinstance(task.structure, probatio.Schema)
    schema = list(task.structure.schema.items())
    assert len(schema) == 2

    name_key, name_value = schema[0]
    assert name_key == "name"
    assert isinstance(name_key, probatio.Required)
    assert name_key.description == "First and last name of the user such as Alice Smith"
    assert isinstance(name_value, selector.TextSelector)

    age_key, age_value = schema[1]
    assert age_key == "age"
    assert isinstance(age_key, probatio.Optional)
    assert age_key.description == "Age of the user"
    assert isinstance(age_value, selector.NumberSelector)
    assert age_value.config["min"] == 0
    assert age_value.config["max"] == 120


@pytest.mark.parametrize(
    ("structure", "expected_exception", "expected_error"),
    [
        (
            {
                "name": {
                    "description": (
                        "First and last name of the user such as Alice Smith"
                    ),
                    "selector": {"invalid-selector": {}},
                },
            },
            probatio.Invalid,
            r"Unknown selector type invalid-selector.*",
        ),
        (
            {
                "name": {
                    "description": (
                        "First and last name of the user such as Alice Smith"
                    ),
                    "selector": {
                        "text": {
                            "extra-config": False,
                        }
                    },
                },
            },
            probatio.Invalid,
            r"not a valid option.*",
        ),
        (
            {
                "name": {
                    "description": (
                        "First and last name of the user such as Alice Smith"
                    ),
                },
            },
            probatio.Invalid,
            r"required key not provided.*selector.*",
        ),
        (12345, probatio.Invalid, r"xpected a mapping.*"),
        ("name", probatio.Invalid, r"xpected a mapping.*"),
        (["name"], probatio.Invalid, r"xpected a mapping.*"),
        (
            {
                "name": {
                    "description": (
                        "First and last name of the user such as Alice Smith"
                    ),
                    "selector": {"text": {}},
                    "extra-fields": "Some extra fields",
                },
            },
            probatio.Invalid,
            r"not a valid option .*",
        ),
        (
            {
                "name": {
                    "description": (
                        "First and last name of the user such as Alice Smith"
                    ),
                    "selector": "invalid-schema",
                },
            },
            probatio.Invalid,
            r"xpected a dictionary.*",
        ),
    ],
    ids=(
        "invalid-selector",
        "invalid-selector-config",
        "missing-selector",
        "structure-is-int-not-object",
        "structure-is-str-not-object",
        "structure-is-list-not-object",
        "extra-fields",
        "invalid-selector-schema",
    ),
)
async def test_generate_data_service_invalid_structure(
    hass: HomeAssistant,
    init_components: None,
    structure: Any,
    expected_exception: Exception,
    expected_error: str,
) -> None:
    """Test the entity can generate structured data."""
    with pytest.raises(expected_exception, match=expected_error):
        await hass.services.async_call(
            DOMAIN,
            "generate_data",
            {
                "task_name": "Profile Generation",
                "instructions": "Please generate a profile for a new user",
                "entity_id": TEST_ENTITY_ID,
                "structure": structure,
            },
            blocking=True,
            return_response=True,
        )


@pytest.mark.parametrize(
    ("set_preferences", "msg_extra"),
    [
        ({}, {"entity_id": TEST_ENTITY_ID}),
        ({"gen_image_entity_id": TEST_ENTITY_ID}, {}),
        (
            {"gen_image_entity_id": "ai_task.other_entity"},
            {"entity_id": TEST_ENTITY_ID},
        ),
    ],
)
@pytest.mark.freeze_time("2025-06-14 22:59:00")
async def test_generate_image_service(
    hass: HomeAssistant,
    init_components: None,
    set_preferences: dict[str, str | None],
    msg_extra: dict[str, str],
    mock_ai_task_entity: MockAITaskEntity,
) -> None:
    """Test the generate image service."""
    context = Context()
    preferences = hass.data[DATA_PREFERENCES]
    preferences.async_set_preferences(**set_preferences)

    with patch.object(
        hass.data[DATA_MEDIA_SOURCE],
        "async_upload_media",
        return_value="media-source://ai_task/image/2025-06-14_225900_test_task.png",
    ) as mock_upload_media:
        result = await hass.services.async_call(
            DOMAIN,
            "generate_image",
            {
                "task_name": "Test Image",
                "instructions": "Generate a test image",
            }
            | msg_extra,
            blocking=True,
            return_response=True,
            context=context,
        )

    mock_upload_media.assert_called_once()
    assert hass.states.get(TEST_ENTITY_ID).context is context
    assert "image_data" not in result
    assert (
        result["media_source_id"]
        == "media-source://ai_task/image/2025-06-14_225900_test_task.png"
    )
    assert result["url"].startswith(
        "/ai_task/image/2025-06-14_225900_test_task.png?authSig="
    )
    assert result["mime_type"] == "image/png"
    assert result["model"] == "mock_model"
    assert result["revised_prompt"] == "mock_revised_prompt"

    assert len(mock_ai_task_entity.mock_generate_image_tasks) == 1
    task = mock_ai_task_entity.mock_generate_image_tasks[0]
    assert task.instructions == "Generate a test image"


async def test_generate_image_service_no_entity(
    hass: HomeAssistant,
    init_components: None,
) -> None:
    """Test the generate image service with no entity specified."""
    with pytest.raises(
        ServiceValidationError,
        match="No entity_id provided and no preferred entity set",
    ):
        await hass.services.async_call(
            DOMAIN,
            "generate_image",
            {
                "task_name": "Test Image",
                "instructions": "Generate a test image",
            },
            blocking=True,
            return_response=True,
        )


async def test_preferences_existing_storage(hass: HomeAssistant) -> None:
    """Existing installations do not opt in to automatic evaluation on upgrade."""
    preferences = AITaskPreferences(hass)
    await preferences._store.async_save(
        {"gen_data_entity_id": "ai_task.data", "evaluate_entity_id": "ai_task.decision"}
    )
    await preferences.async_load()
    assert preferences.gen_data_entity_id == "ai_task.data"
    assert preferences.evaluate_entity_id == "ai_task.decision"
    assert preferences.allow_automatic_evaluation is False

    preferences.async_set_preferences(allow_automatic_evaluation=True)
    await flush_store(preferences._store)
    preferences.async_set_preferences(allow_automatic_evaluation=False)
    await flush_store(preferences._store)

    loaded = AITaskPreferences(hass)
    await loaded.async_load()
    assert loaded.allow_automatic_evaluation is False
    assert loaded.evaluate_entity_id == "ai_task.decision"


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize("service", ["generate_data", "generate_image"])
async def test_generate_service_explicit_entity_permission(
    hass: HomeAssistant,
    hass_read_only_user: MockUser,
    mock_ai_task_entity: MockAITaskEntity,
    service: str,
) -> None:
    """Reject an explicit entity before resolving attachments or calling a provider."""
    with (
        patch("homeassistant.components.ai_task.task._resolve_attachments") as resolve,
        pytest.raises(Unauthorized) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                "task_name": "Test",
                "instructions": "Test prompt",
                "entity_id": TEST_ENTITY_ID,
            },
            blocking=True,
            return_response=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    assert err.value.entity_id == TEST_ENTITY_ID
    resolve.assert_not_called()
    assert not mock_ai_task_entity.mock_generate_data_tasks
    assert not mock_ai_task_entity.mock_generate_image_tasks


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize("service", ["generate_data", "generate_image"])
@pytest.mark.parametrize("domain", ["camera", "image"])
@pytest.mark.parametrize("entity_selection", [{}, {"entity_id": TEST_ENTITY_ID}])
async def test_generate_service_attachment_permission(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mock_ai_task_entity: MockAITaskEntity,
    service: str,
    domain: str,
    entity_selection: dict[str, str],
) -> None:
    """Camera and image attachments require read permission for either task choice."""
    hass.data[DATA_PREFERENCES].async_set_preferences(
        gen_data_entity_id=TEST_ENTITY_ID, gen_image_entity_id=TEST_ENTITY_ID
    )
    hass_admin_user.mock_policy(
        {"entities": {"entity_ids": {TEST_ENTITY_ID: {"control": True}}}}
    )
    attachment_entity_id = f"{domain}.test"
    with (
        patch("homeassistant.components.ai_task.task._resolve_attachments") as resolve,
        pytest.raises(Unauthorized) as err,
    ):
        await hass.services.async_call(
            DOMAIN,
            service,
            {
                "task_name": "Test",
                "instructions": "Test prompt",
                "attachments": [
                    {
                        "media_content_id": f"media-source://{domain}/{attachment_entity_id}",
                        "media_content_type": "image/jpeg",
                    }
                ],
            }
            | entity_selection,
            blocking=True,
            return_response=True,
            context=Context(user_id=hass_admin_user.id),
        )
    assert err.value.entity_id == attachment_entity_id
    resolve.assert_not_called()
    assert not mock_ai_task_entity.mock_generate_data_tasks
    assert not mock_ai_task_entity.mock_generate_image_tasks


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize("service", ["generate_data", "generate_image"])
async def test_generate_service_default_permission(
    hass: HomeAssistant,
    hass_read_only_user: MockUser,
    service: str,
) -> None:
    """Read-only users can use the configured default task entity."""
    hass.data[DATA_PREFERENCES].async_set_preferences(
        gen_data_entity_id=TEST_ENTITY_ID, gen_image_entity_id=TEST_ENTITY_ID
    )
    context = Context(user_id=hass_read_only_user.id)
    with patch.object(
        hass.data[DATA_MEDIA_SOURCE],
        "async_upload_media",
        return_value="media-source://ai_task/image/test.png",
    ):
        result = await hass.services.async_call(
            DOMAIN,
            service,
            {"task_name": "Test", "instructions": "Test prompt"},
            blocking=True,
            return_response=True,
            context=context,
        )
    assert result
    assert hass.states.get(TEST_ENTITY_ID).context is context


@pytest.mark.parametrize(
    ("replacement", "constant_prefix"),
    [
        (AITaskService.CLEAR_IMAGES, "SERVICE_"),
        (AITaskService.EVALUATE, "SERVICE_"),
        (AITaskService.GENERATE_DATA, "SERVICE_"),
        (AITaskService.GENERATE_IMAGE, "SERVICE_"),
        (AITaskServiceArgument.ATTACHMENTS, "ATTR_"),
        (AITaskServiceArgument.DAYS, "ATTR_"),
        (AITaskServiceArgument.INSTRUCTIONS, "ATTR_"),
        (AITaskServiceArgument.QUESTIONS, "ATTR_"),
        (AITaskServiceArgument.STRUCTURE, "ATTR_"),
        (AITaskServiceArgument.TASK_NAME, "ATTR_"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    replacement: AITaskService | AITaskServiceArgument,
    constant_prefix: str,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, ai_task_const, replacement, constant_prefix, "2028.2.0"
    )
