"""Test decision tasks and their result contract."""

from collections.abc import Generator
from datetime import timedelta
from math import inf, nan
from pathlib import Path
from unittest.mock import AsyncMock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockUser, async_fire_time_changed
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import ai_task
from homeassistant.components.ai_task.const import DATA_PREFERENCES
from homeassistant.components.media_source import MediaImage
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import chat_session
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonValueType

from .conftest import TEST_ENTITY_ID, MockAITaskEntity

QUESTIONS: dict[str, ai_task.EvaluationQuestion] = {
    "delivered": {"type": "noul", "instructions": "Has the package arrived?"},
    "location": {
        "type": "choice",
        "instructions": "Where was it left?",
        "criteria": {"door": "At the door", "other": "Somewhere else"},
    },
    "attention": {
        "type": "score",
        "instructions": "How urgent is it?",
        "criteria": ["No action", "Action needed", "Action needed today"],
    },
}
ANSWERS: dict[str, ai_task.EvaluationAnswer] = {
    "delivered": ai_task.NoulAnswer(noul=0.97),
    "location": ai_task.ChoiceAnswer(
        choice="door", probabilities={"door": 0.9, "other": 0.1}
    ),
    "attention": ai_task.ScoreAnswer(score=0.15, probabilities=[0.9, 0.05, 0.05]),
}


@pytest.fixture(autouse=True)
def mock_evaluate(mock_ai_task_entity: MockAITaskEntity) -> Generator[AsyncMock]:
    """Enable evaluation without a generation or conversation dependency."""
    mock_ai_task_entity._attr_supported_features = (
        ai_task.AITaskEntityFeature.EVALUATE
        | ai_task.AITaskEntityFeature.SUPPORT_ATTACHMENTS
    )
    with patch.object(
        mock_ai_task_entity,
        "_async_evaluate",
        return_value=ai_task.EvaluationTaskResult(answers=ANSWERS),
    ) as mock:
        yield mock


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    "state",
    [
        pytest.param("Delivered at the door", id="text"),
        pytest.param({"message": "Delivered", "count": 1}, id="object"),
        pytest.param(["Delivered", True], id="array"),
        pytest.param(0, id="zero"),
        pytest.param(False, id="false"),
    ],
)
@pytest.mark.freeze_time("2026-10-08 12:00:00")
async def test_evaluate(
    hass: HomeAssistant,
    mock_evaluate: AsyncMock,
    state: JsonValueType,
    snapshot: SnapshotAssertion,
) -> None:
    """Evaluate mixed questions and preserve state, context, and score ordering."""
    context = Context()
    response = await hass.services.async_call(
        "ai_task",
        "evaluate",
        {
            "task_name": "Delivery",
            "entity_id": TEST_ENTITY_ID,
            "state": state,
            "questions": QUESTIONS,
        },
        blocking=True,
        return_response=True,
        context=context,
    )
    assert response == snapshot
    task = mock_evaluate.call_args.args[0]
    assert task.state == state
    assert task.questions == QUESTIONS
    assert task.name == "Delivery"
    assert task.attachments is None
    entity_state = hass.states.get(TEST_ENTITY_ID)
    assert entity_state.context is context
    assert entity_state.state == "2026-10-08T12:00:00+00:00"


@pytest.mark.usefixtures("init_components")
async def test_preferences(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Set and clear the preferred evaluation entity through the public API."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "ai_task/preferences/set", "evaluate_entity_id": TEST_ENTITY_ID}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"]["evaluate_entity_id"] == TEST_ENTITY_ID
    result = await ai_task.async_evaluate(
        hass, task_name="Delivery", state="Delivered", questions=QUESTIONS
    )
    assert result.answers == ANSWERS
    await client.send_json_auto_id(
        {"type": "ai_task/preferences/set", "evaluate_entity_id": None}
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert hass.data[DATA_PREFERENCES].evaluate_entity_id is None


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("entity_id", "error"),
    [
        pytest.param(None, "No entity_id", id="no-preference"),
        pytest.param("ai_task.unknown", "not found", id="unknown-entity"),
    ],
)
async def test_missing_entity(
    hass: HomeAssistant, entity_id: str | None, error: str
) -> None:
    """Report missing entities or preferences."""
    with pytest.raises(ServiceValidationError, match=error):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=entity_id,
            state="Delivered",
            questions=QUESTIONS,
        )


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("features", "attachments", "error"),
    [
        pytest.param(
            ai_task.AITaskEntityFeature.GENERATE_DATA
            | ai_task.AITaskEntityFeature.SUPPORT_ATTACHMENTS,
            [],
            "does not support evaluation",
            id="no-evaluation",
        ),
        pytest.param(
            ai_task.AITaskEntityFeature.EVALUATE,
            [
                {
                    "media_content_id": "media-source://camera/camera.front_door",
                    "media_content_type": "image/jpeg",
                }
            ],
            "does not support attachments",
            id="no-attachments",
        ),
    ],
)
async def test_features(
    hass: HomeAssistant,
    mock_ai_task_entity: MockAITaskEntity,
    features: ai_task.AITaskEntityFeature,
    attachments: list[dict[str, str]],
    error: str,
    mock_evaluate: AsyncMock,
) -> None:
    """Require evaluation support and the shared attachment capability."""
    mock_ai_task_entity.supported_features = features
    with pytest.raises(ServiceValidationError, match=error):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=TEST_ENTITY_ID,
            state="Delivered",
            questions=QUESTIONS,
            attachments=attachments,
        )
    mock_evaluate.assert_not_called()


@pytest.mark.usefixtures("init_components")
async def test_camera_only(hass: HomeAssistant, mock_evaluate: AsyncMock) -> None:
    """Resolve a camera once and clean its temporary file after evaluation."""
    captured_paths: list[Path] = []

    async def evaluate(task: ai_task.EvaluationTask) -> ai_task.EvaluationTaskResult:
        assert task.state is None
        assert len(task.attachments) == 1
        attachment = task.attachments[0]
        assert attachment.mime_type == "image/jpeg"
        assert (
            await hass.async_add_executor_job(attachment.path.read_bytes)
            == b"camera image"
        )
        captured_paths.append(attachment.path)
        return ai_task.EvaluationTaskResult(answers=ANSWERS)

    mock_evaluate.side_effect = evaluate
    with patch(
        "homeassistant.components.media_source.async_get_media_image",
        return_value=MediaImage(mime_type="image/jpeg", content=b"camera image"),
    ) as get_image:
        await hass.services.async_call(
            "ai_task",
            "evaluate",
            {
                "task_name": "Delivery",
                "entity_id": TEST_ENTITY_ID,
                "questions": QUESTIONS,
                "attachments": [
                    {
                        "media_content_id": "media-source://camera/camera.front_door",
                        "media_content_type": "image/jpeg",
                    }
                ],
            },
            blocking=True,
            return_response=True,
        )
    get_image.assert_awaited_once()
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + chat_session.CONVERSATION_TIMEOUT + timedelta(seconds=1),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(captured_paths) == 1
    assert not captured_paths[0].exists()


@pytest.mark.usefixtures("init_components")
async def test_missing_input(hass: HomeAssistant, mock_evaluate: AsyncMock) -> None:
    """Reject a task with neither state nor attachments."""
    with pytest.raises(ServiceValidationError, match="requires state or attachments"):
        await ai_task.async_evaluate(
            hass, task_name="Delivery", entity_id=TEST_ENTITY_ID, questions=QUESTIONS
        )
    mock_evaluate.assert_not_called()


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    "questions",
    [
        pytest.param({}, id="empty"),
        pytest.param({"q": {"instructions": "Question"}}, id="missing-type"),
        pytest.param(
            {"q": {"type": "unknown", "instructions": "Question"}}, id="unknown-type"
        ),
        pytest.param({"q": {"type": "noul"}}, id="missing-instructions"),
        pytest.param(
            {"q": {"type": "noul", "instructions": ""}}, id="empty-instructions"
        ),
        pytest.param(
            {
                "q": {
                    "type": "choice",
                    "instructions": "Question",
                    "criteria": {"only": "One"},
                }
            },
            id="one-choice",
        ),
        pytest.param(
            {"q": {"type": "score", "instructions": "Question", "criteria": ["only"]}},
            id="one-level",
        ),
        pytest.param(
            {"q": {"type": "noul", "instructions": "Question", "criteria": []}},
            id="extra-field",
        ),
        pytest.param({"": {"type": "noul", "instructions": "Question"}}, id="empty-id"),
        pytest.param(
            {
                "q": {
                    "type": "choice",
                    "instructions": "Question",
                    "criteria": {"yes": "", "no": "No"},
                }
            },
            id="empty-choice-description",
        ),
        pytest.param(
            {
                "q": {
                    "type": "score",
                    "instructions": "Question",
                    "criteria": ["", "High"],
                }
            },
            id="empty-score-description",
        ),
    ],
)
async def test_invalid_questions(
    hass: HomeAssistant,
    questions: dict,
    mock_evaluate: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Report question-specific errors before calling a provider."""
    with pytest.raises(probatio.Invalid) as err:
        await ai_task.async_evaluate(
            hass,
            task_name="Invalid",
            entity_id=TEST_ENTITY_ID,
            state="State",
            questions=questions,
        )
    assert str(err.value) == snapshot
    mock_evaluate.assert_not_called()


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    "second_image",
    [
        MediaImage(mime_type="image/jpeg", content=b"camera image"),
        HomeAssistantError("Task failed"),
    ],
)
async def test_failed_task_cleans_snapshots(
    hass: HomeAssistant,
    mock_evaluate: AsyncMock,
    tmp_path: Path,
    second_image: MediaImage | HomeAssistantError,
) -> None:
    """Clean temporary camera files when resolution or evaluation fails."""
    snapshot_path = tmp_path / "snapshot.jpg"
    snapshot_path.write_bytes(b"camera image")
    mock_evaluate.side_effect = HomeAssistantError("Task failed")
    image = MediaImage(mime_type="image/jpeg", content=b"camera image")
    with (
        patch(
            "homeassistant.components.media_source.async_get_media_image",
            side_effect=[image, second_image],
        ),
        patch(
            "homeassistant.components.ai_task.task._save_media_image",
            return_value=snapshot_path,
        ),
        pytest.raises(HomeAssistantError, match="Task failed"),
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=TEST_ENTITY_ID,
            questions=QUESTIONS,
            attachments=[
                {"media_content_id": "media-source://camera/camera.front_door"},
                {"media_content_id": "media-source://camera/camera.back_door"},
            ],
        )
    assert chat_session.current_session.get() is None
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + chat_session.CONVERSATION_TIMEOUT + timedelta(seconds=1),
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not snapshot_path.exists()


@pytest.mark.usefixtures("init_components")
async def test_explicit_entity_permission(
    hass: HomeAssistant,
    hass_read_only_user: MockUser,
    mock_evaluate: AsyncMock,
) -> None:
    """Reject an explicit entity before resolving attachments or invoking it."""
    with (
        patch("homeassistant.components.ai_task.task._resolve_attachments") as resolve,
        pytest.raises(Unauthorized),
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=TEST_ENTITY_ID,
            state="Delivered",
            questions=QUESTIONS,
            context=Context(user_id=hass_read_only_user.id),
        )
    resolve.assert_not_called()
    mock_evaluate.assert_not_called()


@pytest.mark.usefixtures("init_components")
async def test_default_entity_permission(
    hass: HomeAssistant, hass_read_only_user: MockUser
) -> None:
    """Allow the default decision entity without control permission."""
    hass.data[DATA_PREFERENCES].async_set_preferences(evaluate_entity_id=TEST_ENTITY_ID)
    result = await ai_task.async_evaluate(
        hass,
        task_name="Delivery",
        state="Delivered",
        questions=QUESTIONS,
        context=Context(user_id=hass_read_only_user.id),
    )
    assert result.answers == ANSWERS


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize("entity_id", [None, TEST_ENTITY_ID])
@pytest.mark.parametrize("domain", ["camera", "image"])
async def test_attachment_permission(
    hass: HomeAssistant,
    hass_admin_user: MockUser,
    mock_evaluate: AsyncMock,
    entity_id: str | None,
    domain: str,
) -> None:
    """Always reject unreadable attachments, including with the default entity."""
    hass.data[DATA_PREFERENCES].async_set_preferences(evaluate_entity_id=TEST_ENTITY_ID)
    hass_admin_user.mock_policy(
        {"entities": {"entity_ids": {TEST_ENTITY_ID: {"control": True}}}}
    )
    with (
        patch("homeassistant.components.ai_task.task._resolve_attachments") as resolve,
        pytest.raises(Unauthorized),
    ):
        await ai_task.async_evaluate(
            hass,
            task_name="Delivery",
            entity_id=entity_id,
            questions=QUESTIONS,
            attachments=[
                {"media_content_id": f"media-source://{domain}/{domain}.test"}
            ],
            context=Context(user_id=hass_admin_user.id),
        )
    resolve.assert_not_called()
    mock_evaluate.assert_not_called()


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    "answers",
    [
        pytest.param({}, id="missing-questions"),
        pytest.param(
            {**ANSWERS, "extra": ai_task.NoulAnswer(noul=0.5)}, id="extra-question"
        ),
        pytest.param(
            {
                **ANSWERS,
                "delivered": ai_task.ScoreAnswer(score=0, probabilities=[1, 0]),
            },
            id="wrong-answer-type",
        ),
        *[
            pytest.param(
                {**ANSWERS, "delivered": ai_task.NoulAnswer(noul=value)},
                id=f"invalid-noul-{value}",
            )
            for value in (True, "yes", -0.1, 1.1, nan, inf)
        ],
        pytest.param(
            {
                **ANSWERS,
                "location": ai_task.ChoiceAnswer(
                    choice="unknown", probabilities={"door": 0.9, "other": 0.1}
                ),
            },
            id="unknown-choice",
        ),
        pytest.param(
            {
                **ANSWERS,
                "location": ai_task.ChoiceAnswer(
                    choice="other", probabilities={"door": 0.9, "other": 0.1}
                ),
            },
            id="nonmaximal-choice",
        ),
        pytest.param(
            {
                **ANSWERS,
                "attention": ai_task.ScoreAnswer(
                    score=1, probabilities=[0.9, 0.05, 0.05]
                ),
            },
            id="inconsistent-score",
        ),
        pytest.param(
            {
                **ANSWERS,
                "location": ai_task.ChoiceAnswer(
                    choice="door", probabilities={"door": 1}
                ),
            },
            id="missing-option",
        ),
        pytest.param(
            {
                **ANSWERS,
                "location": ai_task.ChoiceAnswer(
                    choice="door", probabilities={"door": 0.9, "other": 0.1, "extra": 0}
                ),
            },
            id="extra-option",
        ),
        pytest.param(
            {
                **ANSWERS,
                "location": ai_task.ChoiceAnswer(
                    choice="door", probabilities={"door": 0.2, "other": 0.1}
                ),
            },
            id="unnormalized-choice",
        ),
        pytest.param(
            {
                **ANSWERS,
                "location": ai_task.ChoiceAnswer(
                    choice="door", probabilities={"door": 2, "other": -1}
                ),
            },
            id="out-of-range-choice",
        ),
        pytest.param(
            {
                **ANSWERS,
                "attention": ai_task.ScoreAnswer(score=1, probabilities=[0.5, 0.5]),
            },
            id="wrong-level-count",
        ),
        pytest.param(
            {
                **ANSWERS,
                "attention": ai_task.ScoreAnswer(score=1, probabilities=[0, 0, 0]),
            },
            id="zero-distribution",
        ),
        pytest.param(
            {
                **ANSWERS,
                "attention": ai_task.ScoreAnswer(score=1, probabilities=[True, 0, 0]),
            },
            id="boolean-probability",
        ),
        *[
            pytest.param(
                {
                    **ANSWERS,
                    "attention": ai_task.ScoreAnswer(
                        score=value, probabilities=[0, 1, 0]
                    ),
                },
                id=f"invalid-score-{value}",
            )
            for value in (True, "high", -1, 3, nan, inf)
        ],
    ],
)
async def test_invalid_provider_answers(
    hass: HomeAssistant,
    mock_evaluate: AsyncMock,
    answers: dict[str, ai_task.EvaluationAnswer],
) -> None:
    """Reject invalid integration results through the public service contract."""
    mock_evaluate.return_value = ai_task.EvaluationTaskResult(answers=answers)
    with pytest.raises(HomeAssistantError, match="Evaluation returned") as exc:
        await hass.services.async_call(
            "ai_task",
            "evaluate",
            {
                "task_name": "Delivery",
                "entity_id": TEST_ENTITY_ID,
                "state": "Delivered",
                "questions": QUESTIONS,
            },
            blocking=True,
            return_response=True,
        )
    assert exc.value.translation_key == (
        "mismatched_evaluation_answers"
        if answers.keys() != QUESTIONS.keys()
        else "invalid_evaluation_answer"
    )


@pytest.mark.usefixtures("init_components")
@pytest.mark.parametrize(
    ("question_id", "answer"),
    [
        pytest.param(
            "location",
            ai_task.ChoiceAnswer(
                choice="door", probabilities={"door": 0.5, "other": 0.5}
            ),
            id="first-tied-choice",
        ),
        pytest.param(
            "location",
            ai_task.ChoiceAnswer(
                choice="other", probabilities={"door": 0.5, "other": 0.5}
            ),
            id="second-tied-choice",
        ),
        pytest.param(
            "attention",
            ai_task.ScoreAnswer(score=0.1500001, probabilities=[0.9, 0.05, 0.05]),
            id="rounded-score",
        ),
    ],
)
async def test_consistent_provider_answers(
    hass: HomeAssistant,
    mock_evaluate: AsyncMock,
    question_id: str,
    answer: ai_task.EvaluationAnswer,
) -> None:
    """Accept ties and numerical rounding without rewriting the provider's result."""
    answers = {**ANSWERS, question_id: answer}
    mock_evaluate.return_value = ai_task.EvaluationTaskResult(answers=answers)
    result = await ai_task.async_evaluate(
        hass,
        task_name="Delivery",
        entity_id=TEST_ENTITY_ID,
        state="Delivered",
        questions=QUESTIONS,
    )
    assert result.answers == answers
