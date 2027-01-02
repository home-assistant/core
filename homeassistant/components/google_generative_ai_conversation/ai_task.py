"""AI Task integration for Google Generative AI Conversation."""

import importlib
from json import JSONDecodeError
from typing import TYPE_CHECKING, cast, override

from google import genai

# google-genai has no public export of the Interactions error hierarchy; the
# Decisions client's wrap_sdk_call translates GenAiError into it.
from google.genai._interactions_errors import APIError as InteractionsAPIError
from google.genai.decisions import (
    ChoiceAnswer,
    DecisionInputContentParam,
    NoulAnswer,
    QuestionParam,
    ScoreAnswer,
)
from google.genai.errors import APIError
from google.genai.types import GenerateContentConfig, Part, PartUnionDict

from homeassistant.components import ai_task, conversation
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.json import json_dumps
from homeassistant.util.json import json_loads

from .const import (
    CONF_CHAT_MODEL,
    CONF_RECOMMENDED,
    LOGGER,
    MAX_EVALUATION_ATTACHMENT_BYTES,
    RECOMMENDED_AI_TASK_MAX_TOKENS,
    RECOMMENDED_IMAGE_MODEL,
)
from .entity import (
    ERROR_GETTING_RESPONSE,
    GoogleGenerativeAILLMBaseEntity,
    TokenUsage,
    async_prepare_files_for_prompt,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigSubentry

    from . import GoogleGenerativeAIConfigEntry


_MIME_TYPE_ALIASES = {
    "image/jpg": "image/jpeg",
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/vnd.wave": "audio/wav",
    "audio/mp4": "audio/m4a",
    "video/quicktime": "video/mov",
}


_DECISIONS_LAZY_MODULES = (
    "google.genai._gaos.google_genai",
    "google.genai._gaos.models.createdecision",
    "google.genai._gaos.utils.headers",
    "google.genai._gaos.utils.queryparams",
)


def _warm_decisions_imports(genai_client: genai.Client) -> None:
    """Load the Decisions SDK lazy modules off the event loop."""
    _ = genai_client.aio.decisions
    for module_name in _DECISIONS_LAZY_MODULES:
        importlib.import_module(module_name)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GoogleGenerativeAIConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AI Task entities."""
    for subentry in config_entry.subentries.values():
        if subentry.subentry_type == "ai_task_data":
            entity: ai_task.AITaskEntity = GoogleGenerativeAITaskEntity(
                config_entry, subentry
            )
        elif subentry.subentry_type == "ai_task_evaluate":
            entity = GoogleGenerativeAIEvaluationEntity(config_entry, subentry)
        else:
            continue

        async_add_entities(
            [entity],
            config_subentry_id=subentry.subentry_id,
        )


class GoogleGenerativeAITaskEntity(
    ai_task.AITaskEntity,
    GoogleGenerativeAILLMBaseEntity,
):
    """Google Generative AI AI Task entity."""

    def __init__(
        self,
        entry: GoogleGenerativeAIConfigEntry,
        subentry: ConfigSubentry,
    ) -> None:
        """Initialize the entity."""
        super().__init__(entry, subentry)
        self._attr_supported_features = (
            ai_task.AITaskEntityFeature.GENERATE_DATA
            | ai_task.AITaskEntityFeature.SUPPORT_ATTACHMENTS
        )

        if (
            subentry.data.get(CONF_RECOMMENDED)
            or "-image" in subentry.data.get(CONF_CHAT_MODEL, "")
            or "-nano-banana" in subentry.data.get(CONF_CHAT_MODEL, "")
        ):
            self._attr_supported_features |= ai_task.AITaskEntityFeature.GENERATE_IMAGE

    @override
    async def _async_generate_data(
        self,
        task: ai_task.GenDataTask,
        chat_log: conversation.ChatLog,
    ) -> ai_task.GenDataTaskResult:
        """Handle a generate data task."""
        await self._async_handle_chat_log(
            chat_log,
            task.structure,
            default_max_tokens=RECOMMENDED_AI_TASK_MAX_TOKENS,
            max_iterations=1000,
        )

        if not isinstance(chat_log.content[-1], conversation.AssistantContent):
            # pylint: disable-next=home-assistant-log-and-raise
            LOGGER.error(
                "Last content in chat log is not an AssistantContent: %s."
                " This could be due to the model not returning a valid response",
                chat_log.content[-1],
            )
            raise HomeAssistantError(ERROR_GETTING_RESPONSE)

        text = chat_log.content[-1].content or ""

        if not task.structure:
            return ai_task.GenDataTaskResult(
                conversation_id=chat_log.conversation_id,
                data=text,
            )

        try:
            data = json_loads(text)
        except JSONDecodeError as err:
            # pylint: disable-next=home-assistant-log-and-raise
            LOGGER.error(
                "Failed to parse JSON response: %s. Response: %s",
                err,
                text,
            )
            raise HomeAssistantError(ERROR_GETTING_RESPONSE) from err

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
        # Get the user prompt from the chat log
        user_message = chat_log.content[-1]
        assert isinstance(user_message, conversation.UserContent)

        model = self.subentry.data.get(CONF_CHAT_MODEL, RECOMMENDED_IMAGE_MODEL)
        prompt_parts: list[PartUnionDict] = [user_message.content]
        if user_message.attachments:
            prompt_parts.extend(
                await async_prepare_files_for_prompt(
                    self.hass,
                    self._genai_client,
                    [(a.path, a.mime_type) for a in user_message.attachments],
                )
            )

        try:
            response = await self._genai_client.aio.models.generate_content(
                model=model,
                contents=prompt_parts,
                config=GenerateContentConfig(
                    response_modalities=["TEXT", "IMAGE"],
                ),
            )
        except (APIError, ValueError) as err:
            raise HomeAssistantError(f"Error generating image: {err}") from err

        if response.usage_metadata is not None:
            self._async_report_usage(
                TokenUsage.from_generate_content_usage(response.usage_metadata)
            )

        if response.prompt_feedback:
            raise HomeAssistantError(
                "Error generating content due to content"
                " violations, reason:"
                f" {response.prompt_feedback.block_reason_message}"
            )

        if (
            not response.candidates
            or not response.candidates[0].content
            or not response.candidates[0].content.parts
        ):
            raise HomeAssistantError("Unknown error generating image")

        # Parse response
        response_text = ""
        response_image: Part | None = None
        for part in response.candidates[0].content.parts:
            if (
                part.inline_data
                and part.inline_data.data
                and part.inline_data.mime_type
                and part.inline_data.mime_type.startswith("image/")
            ):
                if response_image is None:
                    response_image = part
                else:
                    LOGGER.warning("Prompt generated multiple images")
            elif isinstance(part.text, str) and not part.thought:
                response_text += part.text

        if response_image is None:
            raise HomeAssistantError("Response did not include image")

        assert response_image.inline_data is not None
        assert response_image.inline_data.data is not None
        assert response_image.inline_data.mime_type is not None

        image_data = response_image.inline_data.data
        mime_type = response_image.inline_data.mime_type

        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(
                agent_id=self.entity_id,
                content=response_text,
            )
        )

        return ai_task.GenImageTaskResult(
            image_data=image_data,
            conversation_id=chat_log.conversation_id,
            mime_type=mime_type,
            model=model.partition("/")[-1],
        )


def _read_attachments(
    attachments: list[conversation.Attachment],
) -> list[DecisionInputContentParam]:
    """Read attachments as Decisions API content blocks."""
    content: list[DecisionInputContentParam] = []
    remaining = MAX_EVALUATION_ATTACHMENT_BYTES
    for attachment in attachments:
        mime_type = attachment.mime_type.partition(";")[0].strip().lower()
        mime_type = _MIME_TYPE_ALIASES.get(mime_type, mime_type)
        block_type = mime_type.partition("/")[0]
        if block_type not in ("image", "audio", "video"):
            block_type = "document"
        try:
            with attachment.path.open("rb") as file:
                data = file.read(remaining + 1)
        except OSError as err:
            raise HomeAssistantError("Unable to read evaluation attachment") from err
        if len(data) > remaining:
            raise HomeAssistantError(
                "Evaluation attachments exceed the "
                f"{MAX_EVALUATION_ATTACHMENT_BYTES // 1_000_000} MB size limit"
            )
        remaining -= len(data)

        content.append(
            cast(
                DecisionInputContentParam,
                {"type": block_type, "data": data, "mime_type": mime_type},
            )
        )
    return content


class GoogleGenerativeAIEvaluationEntity(
    ai_task.AITaskEntity,
    GoogleGenerativeAILLMBaseEntity,
):
    """Google Generative AI decision task entity."""

    _attr_supported_features = (
        ai_task.AITaskEntityFeature.EVALUATE
        | ai_task.AITaskEntityFeature.SUPPORT_ATTACHMENTS
    )

    def __init__(
        self,
        entry: GoogleGenerativeAIConfigEntry,
        subentry: ConfigSubentry,
    ) -> None:
        """Initialize the entity."""
        super().__init__(entry, subentry)
        self._decisions_warmed = False

    @override
    async def _async_evaluate(
        self, task: ai_task.EvaluationTask
    ) -> ai_task.EvaluationTaskResult:
        """Evaluate questions using the Gemini Decisions API."""
        input_blocks: list[DecisionInputContentParam] = []
        if task.state is not None:
            state_text = (
                task.state if isinstance(task.state, str) else json_dumps(task.state)
            )
            input_blocks.append({"type": "text", "text": state_text})
        if task.attachments:
            input_blocks.extend(
                await self.hass.async_add_executor_job(
                    _read_attachments, task.attachments
                )
            )

        # Unlike generate_content, the generated Decisions client does not add
        # the "models/" prefix to bare model names.
        model = self.subentry.data.get(CONF_CHAT_MODEL, self.default_model)
        if "/" not in model:
            model = f"models/{model}"

        # Warm the Decisions SDK's lazy imports and async client once off the
        # event loop so subsequent calls on the event loop do not trigger
        # blocking-I/O warnings.
        if not self._decisions_warmed:
            await self.hass.async_add_executor_job(
                _warm_decisions_imports, self._genai_client
            )
            self._decisions_warmed = True

        try:
            response = await self._genai_client.aio.decisions.create(
                model=model,
                input=input_blocks,
                # HA's EvaluationQuestion schema matches the API's QuestionParam
                questions=cast(dict[str, QuestionParam], task.questions),
            )
        except InteractionsAPIError as err:
            raise HomeAssistantError(f"Error evaluating Gemini task: {err}") from err

        if response.usage is not None:
            self._async_report_usage(TokenUsage.from_interaction_usage(response.usage))

        if response.prompt_feedback and response.prompt_feedback.block_reason:
            raise HomeAssistantError(
                "Error evaluating Gemini task due to content violations, reason: "
                f"{response.prompt_feedback.block_reason}"
            )

        if not response.answers:
            raise HomeAssistantError("Gemini returned no evaluation answers")

        if response.answers.keys() != task.questions.keys():
            raise HomeAssistantError(
                "Gemini evaluation answers do not match requested questions"
            )

        answers: dict[str, ai_task.EvaluationAnswer] = {}
        for question_id, question in task.questions.items():
            raw_answer = response.answers[question_id]
            if question["type"] == "noul" and isinstance(raw_answer, NoulAnswer):
                answers[question_id] = ai_task.NoulAnswer(noul=raw_answer.noul)
            elif question["type"] == "choice" and isinstance(raw_answer, ChoiceAnswer):
                if (
                    raw_answer.choice not in question["criteria"]
                    or raw_answer.probabilities.keys() != question["criteria"].keys()
                ):
                    raise HomeAssistantError(
                        f"Gemini returned an invalid choice for {question_id}"
                    )
                answers[question_id] = ai_task.ChoiceAnswer(
                    choice=raw_answer.choice,
                    probabilities=raw_answer.probabilities,
                )
            elif question["type"] == "score" and isinstance(raw_answer, ScoreAnswer):
                expected_keys = {str(i) for i in range(len(question["criteria"]))}
                if raw_answer.probabilities.keys() != expected_keys:
                    raise HomeAssistantError(
                        f"Gemini returned invalid score levels for {question_id}"
                    )
                answers[question_id] = ai_task.ScoreAnswer(
                    score=raw_answer.score,
                    probabilities=[
                        raw_answer.probabilities[str(i)]
                        for i in range(len(question["criteria"]))
                    ],
                )
            else:
                raise HomeAssistantError(
                    f"Gemini returned a {raw_answer.type} answer for "
                    f"{question['type']} question {question_id}"
                )

        return ai_task.EvaluationTaskResult(answers=answers)
