"""AI Task integration for OpenRouter."""

import base64
from json import JSONDecodeError
import logging
from typing import Any, override

import openai
from openai.types.chat import (
    ChatCompletionContentPartImageParam,
    ChatCompletionContentPartParam,
    ChatCompletionContentPartTextParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionUserMessageParam,
)
from openai.types.shared_params import ResponseFormatJSONSchema
from python_open_router import Modality

from homeassistant.components import ai_task, conversation
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.json import json_dumps
from homeassistant.util import slugify
from homeassistant.util.json import json_loads
from homeassistant.util.ulid import secure_ulid_now

from . import OpenRouterConfigEntry
from .const import CONF_INPUT_MODALITIES, CONF_OUTPUT_MODALITIES, DOMAIN
from .entity import OpenRouterEntity, _transform_stream

_LOGGER = logging.getLogger(__name__)

EVALUATION_IMAGE_MIME_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
_DECISIONS_ANSWER_FIELDS = {
    "noul": frozenset({"type", "noul", "confidence", "evidence"}),
    "choice": frozenset({"type", "choice", "probabilities", "confidence", "evidence"}),
    "score": frozenset(
        {"type", "score", "probabilities", "legend", "confidence", "evidence"}
    ),
}

_EVALUATION_SYSTEM_PROMPT = (
    "You evaluate questions about the provided state and attachments. "
    "Respond with only a JSON object whose keys are the question IDs, each mapping "
    "to exactly one answer object with only the allowed fields. Do not include "
    "explanations or extra fields. For each question type:\n"
    '- noul: {"noul": <number from 0 to 1>} estimating the probability that the '
    "instructions are true.\n"
    '- choice: {"choice": "<criterion key>", "probabilities": '
    "{<criterion key>: <number from 0 to 1>, ...}} where probabilities contains "
    "every criterion key and sums to 1.\n"
    '- score: {"score": <expected level index from 0 to N-1>, "probabilities": '
    "[<number from 0 to 1>, ...]} with one probability per criterion in order, "
    "summing to 1."
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: OpenRouterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AI Task entities."""
    for subentry in config_entry.subentries.values():
        if subentry.subentry_type == "ai_task_data":
            entity: ai_task.AITaskEntity = OpenRouterAITaskEntity(
                config_entry, subentry
            )
        elif subentry.subentry_type == "ai_task_evaluate":
            entity = OpenRouterEvaluationEntity(config_entry, subentry)
        else:
            continue

        async_add_entities(
            [entity],
            config_subentry_id=subentry.subentry_id,
        )


class OpenRouterAITaskEntity(
    ai_task.AITaskEntity,
    OpenRouterEntity,
):
    """OpenRouter AI Task entity."""

    _attr_name = None

    def __init__(self, entry: OpenRouterConfigEntry, subentry: ConfigSubentry) -> None:
        """Initialize the entity."""
        super().__init__(entry, subentry)
        self._attr_supported_features = (
            ai_task.AITaskEntityFeature.GENERATE_DATA
            | ai_task.AITaskEntityFeature.SUPPORT_ATTACHMENTS
        )
        if Modality.IMAGE in subentry.data.get(CONF_OUTPUT_MODALITIES, []):
            self._attr_supported_features |= ai_task.AITaskEntityFeature.GENERATE_IMAGE

    @override
    async def _async_generate_data(
        self,
        task: ai_task.GenDataTask,
        chat_log: conversation.ChatLog,
    ) -> ai_task.GenDataTaskResult:
        """Handle a generate data task."""
        await self._async_handle_chat_log(chat_log, task.name, task.structure)

        if not isinstance(chat_log.content[-1], conversation.AssistantContent):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="response_not_found"
            )

        text = chat_log.content[-1].content or ""

        if not task.structure:
            return ai_task.GenDataTaskResult(
                conversation_id=chat_log.conversation_id,
                data=text,
            )
        try:
            data = json_loads(text)
        except JSONDecodeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="json_parse_error"
            ) from err

        return ai_task.GenDataTaskResult(
            conversation_id=chat_log.conversation_id,
            data=data,
        )

    @override
    async def _async_generate_image(
        self,
        task: ai_task.GenImageTask,
        chat_log: conversation.ChatLog,
    ) -> ai_task.GenImageTaskResult:
        """Handle a generate image task."""
        await self._async_handle_chat_log(chat_log, force_image=True)

        content = chat_log.content[-1]
        if not isinstance(content, conversation.AssistantContent):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="response_not_found"
            )

        if not content.native:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="no_image_returned"
            )

        # OpenRouter returns images as data URIs: `data:image/png;base64,<data>`
        try:
            image_url: str = content.native[0]["image_url"]["url"]
            metadata, _, encoded = image_url.partition(",")
            image_data = base64.b64decode(encoded, validate=True)
        except (LookupError, TypeError, ValueError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_image_returned"
            ) from err

        mime_type = metadata.removeprefix("data:").split(";")[0]
        if not metadata.startswith("data:") or not mime_type or not image_data:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_image_returned"
            )

        return ai_task.GenImageTaskResult(
            image_data=image_data,
            conversation_id=chat_log.conversation_id,
            mime_type=mime_type,
            model=self.model,
        )


def _invalid_evaluation_response() -> HomeAssistantError:
    """Return the error raised for malformed evaluation responses."""
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key="invalid_evaluation_response"
    )


def _format_question(question_id: str, question: ai_task.EvaluationQuestion) -> str:
    """Format an evaluation question for the prompt."""
    lines = [
        f"Question ID: {question_id}",
        f"Type: {question['type']}",
        f"Instructions: {question['instructions']}",
    ]
    if question["type"] == "choice":
        lines.append("Criteria (the choice must be one of these keys):")
        lines.extend(
            f"- {key}: {description}"
            for key, description in question["criteria"].items()
        )
    elif question["type"] == "score":
        lines.append("Criteria (levels from lowest to highest, indexed from 0):")
        lines.extend(
            f"- {index}: {description}"
            for index, description in enumerate(question["criteria"])
        )
    return "\n".join(lines)


def _build_evaluation_prompt(task: ai_task.EvaluationTask) -> str:
    """Build the user prompt for an evaluation task."""
    parts = [
        "Questions:",
        "\n\n".join(
            _format_question(question_id, question)
            for question_id, question in task.questions.items()
        ),
    ]
    if task.state is not None:
        state_text = (
            task.state if isinstance(task.state, str) else json_dumps(task.state)
        )
        parts.append(f"State:\n{state_text}")
    return "\n\n".join(parts)


def _build_evaluation_schema(
    questions: dict[str, ai_task.EvaluationQuestion],
) -> dict[str, Any]:
    """Build the strict JSON schema for evaluation answers."""
    properties: dict[str, Any] = {}
    for question_id, question in questions.items():
        if question["type"] == "noul":
            properties[question_id] = {
                "type": "object",
                "properties": {"noul": {"type": "number", "minimum": 0, "maximum": 1}},
                "required": ["noul"],
                "additionalProperties": False,
            }
        elif question["type"] == "choice":
            criteria = question["criteria"]
            properties[question_id] = {
                "type": "object",
                "properties": {
                    "choice": {
                        "type": "string",
                        "enum": list(criteria),
                    },
                    "probabilities": {
                        "type": "object",
                        "properties": {
                            key: {"type": "number", "minimum": 0, "maximum": 1}
                            for key in criteria
                        },
                        "required": list(criteria),
                        "additionalProperties": False,
                    },
                },
                "required": ["choice", "probabilities"],
                "additionalProperties": False,
            }
        else:
            count = len(question["criteria"])
            properties[question_id] = {
                "type": "object",
                "properties": {
                    "score": {
                        "type": "number",
                        "minimum": 0,
                        "maximum": count - 1,
                    },
                    "probabilities": {
                        "type": "array",
                        "items": {"type": "number", "minimum": 0, "maximum": 1},
                        "minItems": count,
                        "maxItems": count,
                    },
                },
                "required": ["score", "probabilities"],
                "additionalProperties": False,
            }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _prepare_evaluation_images(
    attachments: list[conversation.Attachment],
) -> list[ChatCompletionContentPartParam]:
    """Validate and read image attachments as inline image parts."""
    content: list[ChatCompletionContentPartParam] = []
    for attachment in attachments:
        mime_type = attachment.mime_type.partition(";")[0].strip().lower()
        if mime_type == "image/jpg":
            mime_type = "image/jpeg"
        if mime_type not in EVALUATION_IMAGE_MIME_TYPES:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unsupported_evaluation_attachment",
                translation_placeholders={"mime_type": attachment.mime_type},
            )
        try:
            encoded = base64.b64encode(attachment.path.read_bytes()).decode("ascii")
        except OSError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="attachment_read_error",
                translation_placeholders={"file_path": str(attachment.path)},
            ) from err
        content.append(
            ChatCompletionContentPartImageParam(
                type="image_url",
                image_url={"url": f"data:{mime_type};base64,{encoded}"},
            )
        )
    return content


def _as_number(value: Any) -> float:
    """Validate a numeric answer value."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise _invalid_evaluation_response()
    return float(value)


def _as_probability(value: Any) -> float:
    """Validate a probability answer value."""
    probability = _as_number(value)
    if not 0 <= probability <= 1:
        raise _invalid_evaluation_response()
    return probability


def _parse_evaluation_response(
    task: ai_task.EvaluationTask, data: Any
) -> dict[str, ai_task.EvaluationAnswer]:
    """Validate and map an evaluation response to answers."""
    if not isinstance(data, dict) or set(data) != set(task.questions):
        raise _invalid_evaluation_response()

    answers: dict[str, ai_task.EvaluationAnswer] = {}
    for question_id, question in task.questions.items():
        answer = data[question_id]
        if not isinstance(answer, dict):
            raise _invalid_evaluation_response()

        if question["type"] == "noul":
            if set(answer) != {"noul"}:
                raise _invalid_evaluation_response()
            answers[question_id] = ai_task.NoulAnswer(
                noul=_as_probability(answer["noul"])
            )
        elif question["type"] == "choice":
            criteria = question["criteria"]
            if set(answer) != {"choice", "probabilities"}:
                raise _invalid_evaluation_response()
            choice = answer["choice"]
            raw_choice_probabilities = answer["probabilities"]
            if (
                not isinstance(choice, str)
                or choice not in criteria
                or not isinstance(raw_choice_probabilities, dict)
                or set(raw_choice_probabilities) != set(criteria)
            ):
                raise _invalid_evaluation_response()
            choice_probabilities = {
                key: _as_probability(raw_choice_probabilities[key]) for key in criteria
            }
            if abs(sum(choice_probabilities.values()) - 1.0) > 0.01:
                raise _invalid_evaluation_response()
            answers[question_id] = ai_task.ChoiceAnswer(
                choice=choice, probabilities=choice_probabilities
            )
        else:
            score_criteria = question["criteria"]
            if set(answer) != {"score", "probabilities"}:
                raise _invalid_evaluation_response()
            score = _as_number(answer["score"])
            raw_score_probabilities = answer["probabilities"]
            if (
                not 0 <= score <= len(score_criteria) - 1
                or not isinstance(raw_score_probabilities, list)
                or len(raw_score_probabilities) != len(score_criteria)
            ):
                raise _invalid_evaluation_response()
            score_probabilities = [
                _as_probability(probability) for probability in raw_score_probabilities
            ]
            if abs(sum(score_probabilities) - 1.0) > 0.01:
                raise _invalid_evaluation_response()
            answers[question_id] = ai_task.ScoreAnswer(
                score=score, probabilities=score_probabilities
            )
    return answers


def _parse_decisions_response(
    task: ai_task.EvaluationTask, data: Any
) -> dict[str, ai_task.EvaluationAnswer]:
    """Validate and map a Decisions API response to answers."""
    if not isinstance(data, dict):
        raise _invalid_evaluation_response()
    raw_answers = data.get("answers")
    if not isinstance(raw_answers, dict) or set(raw_answers) != set(task.questions):
        raise _invalid_evaluation_response()

    answers: dict[str, ai_task.EvaluationAnswer] = {}
    for question_id, question in task.questions.items():
        answer = raw_answers[question_id]
        if not isinstance(answer, dict):
            raise _invalid_evaluation_response()

        if question["type"] == "noul":
            if (
                answer.get("type") != "noul"
                or not set(answer) <= _DECISIONS_ANSWER_FIELDS["noul"]
            ):
                raise _invalid_evaluation_response()
            answers[question_id] = ai_task.NoulAnswer(
                noul=_as_probability(answer.get("noul"))
            )
        elif question["type"] == "choice":
            criteria = question["criteria"]
            raw_choice_probabilities = answer.get("probabilities")
            choice = answer.get("choice")
            if (
                answer.get("type") != "choice"
                or not set(answer) <= _DECISIONS_ANSWER_FIELDS["choice"]
                or not isinstance(choice, str)
                or choice not in criteria
                or not isinstance(raw_choice_probabilities, dict)
                or set(raw_choice_probabilities) != set(criteria)
            ):
                raise _invalid_evaluation_response()
            choice_probabilities = {
                key: _as_probability(raw_choice_probabilities[key]) for key in criteria
            }
            if abs(sum(choice_probabilities.values()) - 1.0) > 0.01:
                raise _invalid_evaluation_response()
            answers[question_id] = ai_task.ChoiceAnswer(
                choice=choice, probabilities=choice_probabilities
            )
        else:
            score_criteria = question["criteria"]
            raw_score_probabilities = answer.get("probabilities")
            if (
                answer.get("type") != "score"
                or not set(answer) <= _DECISIONS_ANSWER_FIELDS["score"]
            ):
                raise _invalid_evaluation_response()
            score = _as_number(answer.get("score"))
            expected_keys = {str(index) for index in range(len(score_criteria))}
            if (
                not 0 <= score <= len(score_criteria) - 1
                or not isinstance(raw_score_probabilities, dict)
                or set(raw_score_probabilities) != expected_keys
            ):
                raise _invalid_evaluation_response()
            score_probabilities = [
                _as_probability(raw_score_probabilities[str(index)])
                for index in range(len(score_criteria))
            ]
            if abs(sum(score_probabilities) - 1.0) > 0.01:
                raise _invalid_evaluation_response()
            answers[question_id] = ai_task.ScoreAnswer(
                score=score, probabilities=score_probabilities
            )
    return answers


class OpenRouterEvaluationEntity(
    ai_task.AITaskEntity,
    OpenRouterEntity,
):
    """OpenRouter AI Task evaluation entity."""

    _attr_name = None
    _attr_supported_features = ai_task.AITaskEntityFeature.EVALUATE

    def __init__(self, entry: OpenRouterConfigEntry, subentry: ConfigSubentry) -> None:
        """Initialize the entity."""
        super().__init__(entry, subentry)
        if Modality.IMAGE in subentry.data.get(CONF_INPUT_MODALITIES, []):
            self._attr_supported_features = (
                self._attr_supported_features
                | ai_task.AITaskEntityFeature.SUPPORT_ATTACHMENTS
            )

    @override
    async def _async_evaluate(
        self, task: ai_task.EvaluationTask
    ) -> ai_task.EvaluationTaskResult:
        """Evaluate questions using a decisions model or structured output."""
        if "decisions" in self.subentry.data.get(CONF_OUTPUT_MODALITIES, []):
            return await self._async_evaluate_decisions(task)
        return await self._async_evaluate_structured(task)

    async def _async_evaluate_decisions(
        self, task: ai_task.EvaluationTask
    ) -> ai_task.EvaluationTaskResult:
        """Evaluate questions using the OpenRouter Decisions API."""
        state_text = (
            task.state
            if isinstance(task.state, str) or task.state is None
            else json_dumps(task.state)
        )
        state: str | list[str | ChatCompletionContentPartParam]
        if task.attachments:
            state_parts: list[str | ChatCompletionContentPartParam] = []
            if state_text is not None:
                state_parts.append(state_text)
            state_parts.extend(
                await self.hass.async_add_executor_job(
                    _prepare_evaluation_images, task.attachments
                )
            )
            state = state_parts
        else:
            state = state_text or ""

        body: dict[str, Any] = {
            "model": self.model,
            "state": state,
            "questions": task.questions,
            "session_id": secure_ulid_now(),
        }
        client = self.entry.runtime_data
        try:
            data = await client.post(
                "/decisions",
                cast_to=dict[str, Any],
                body=body,
                options={
                    "headers": {
                        "X-Title": "Home Assistant",
                        "HTTP-Referer": (
                            "https://www.home-assistant.io/integrations/open_router"
                        ),
                    }
                },
            )
        except openai.OpenAIError as err:
            # pylint: disable-next=home-assistant-log-and-raise
            _LOGGER.error("Error talking to API: %s", err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="api_error",
                translation_placeholders={"error": str(err)},
            ) from err

        return ai_task.EvaluationTaskResult(
            answers=_parse_decisions_response(task, data)
        )

    async def _async_evaluate_structured(
        self, task: ai_task.EvaluationTask
    ) -> ai_task.EvaluationTaskResult:
        """Evaluate questions using structured output."""
        prompt = _build_evaluation_prompt(task)
        content: str | list[ChatCompletionContentPartParam]
        if task.attachments:
            parts: list[ChatCompletionContentPartParam] = [
                ChatCompletionContentPartTextParam(type="text", text=prompt)
            ]
            parts.extend(
                await self.hass.async_add_executor_job(
                    _prepare_evaluation_images, task.attachments
                )
            )
            content = parts
        else:
            content = prompt

        conversation_id = secure_ulid_now()
        response_format = ResponseFormatJSONSchema(
            type="json_schema",
            json_schema={
                "name": slugify(task.name)[:64] or "evaluation",
                "strict": True,
                "schema": _build_evaluation_schema(task.questions),
            },
        )
        model_args: dict[str, Any] = {
            "model": self.model,
            "user": conversation_id,
            "extra_headers": {
                "X-Title": "Home Assistant",
                "HTTP-Referer": "https://www.home-assistant.io/integrations/open_router",
            },
            "extra_body": {
                "provider": {"require_parameters": True},
                "session_id": conversation_id,
            },
            "messages": [
                ChatCompletionSystemMessageParam(
                    role="system", content=_EVALUATION_SYSTEM_PROMPT
                ),
                ChatCompletionUserMessageParam(role="user", content=content),
            ],
            "response_format": response_format,
        }

        client = self.entry.runtime_data
        try:
            stream = await client.chat.completions.create(**model_args, stream=True)
            text_parts = [
                chunk_content
                async for delta in _transform_stream(stream)
                if (chunk_content := delta.get("content"))
            ]
        except openai.OpenAIError as err:
            # pylint: disable-next=home-assistant-log-and-raise
            _LOGGER.error("Error talking to API: %s", err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="api_error",
                translation_placeholders={"error": str(err)},
            ) from err

        if not (text := "".join(text_parts)):
            raise _invalid_evaluation_response()

        try:
            data = json_loads(text)
        except JSONDecodeError as err:
            raise _invalid_evaluation_response() from err

        return ai_task.EvaluationTaskResult(
            answers=_parse_evaluation_response(task, data)
        )
