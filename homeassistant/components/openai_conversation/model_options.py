"""Model capabilities shared by the OpenAI settings and request builders."""

from dataclasses import dataclass

from .const import (
    RECOMMENDED_REASONING_EFFORT,
    SUPPORTED_FLEX_SERVICE_TIERS_MODELS,
    ULTRAFAST_SERVICE_TIERS_MODELS,
    UNSUPPORTED_CODE_INTERPRETER_MODELS,
    UNSUPPORTED_IMAGE_MODELS,
    UNSUPPORTED_PRIORITY_SERVICE_TIERS_MODELS,
    UNSUPPORTED_WEB_SEARCH_MODELS,
)

_GPT_REASONING_MODELS = ("gpt-5", "gpt-6")


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """Features available for a model and billing method."""

    name: str
    chatgpt: bool

    @property
    def supports_verbosity(self) -> bool:
        """Return whether the model accepts text verbosity."""
        return self.name.startswith(_GPT_REASONING_MODELS)

    @property
    def supports_reasoning(self) -> bool:
        """Return whether the model supports reasoning."""
        return self.name.startswith(("o", *_GPT_REASONING_MODELS))

    def supports_sampling(self, effort: str | None) -> bool:
        """Return whether the request can include temperature and top_p."""
        return not self.chatgpt and (
            not self.name.startswith(_GPT_REASONING_MODELS) or effort == "none"
        )

    @property
    def supports_pro_mode(self) -> bool:
        """Return whether Pro mode is available."""
        return (
            not self.chatgpt
            and self.name.startswith(("gpt-5.6", "gpt-6"))
            and not self.name.startswith("gpt-6.3-astra")
        )

    @property
    def supports_code_interpreter(self) -> bool:
        """Return whether the hosted code interpreter is available."""
        return not self.chatgpt and not self.name.startswith(
            tuple(UNSUPPORTED_CODE_INTERPRETER_MODELS)
        )

    @property
    def supports_images(self) -> bool:
        """Return whether the model can generate images."""
        return not self.chatgpt and not self.name.startswith(
            tuple(UNSUPPORTED_IMAGE_MODELS)
        )

    @property
    def supports_web_search(self) -> bool:
        """Return whether the model supports web search."""
        return not self.name.startswith(tuple(UNSUPPORTED_WEB_SEARCH_MODELS))

    @property
    def reasoning_efforts(self) -> list[str]:
        """Return the supported reasoning effort levels in ascending order."""
        if not self.supports_reasoning:
            return []
        if self.name.startswith("gpt-5-pro"):
            return ["high"]
        if self.name.startswith(("gpt-6-luna", "gpt-6.1-terra", "gpt-5.6")):
            return ["none", "low", "medium", "high", "xhigh", "max"]
        if self.name.startswith("gpt-6"):
            return ["low", "medium", "high", "xhigh", "max"]
        if self.name.startswith(("gpt-5.2-pro", "gpt-5.4-pro", "gpt-5.5-pro")):
            return ["medium", "high", "xhigh"]
        if self.name.startswith(("gpt-5.2", "gpt-5.3", "gpt-5.4", "gpt-5.5")):
            return ["none", "low", "medium", "high", "xhigh"]
        if self.name.startswith("gpt-5.1"):
            return ["none", "low", "medium", "high"]
        if self.name.startswith("gpt-5"):
            return ["minimal", "low", "medium", "high"]
        return ["low", "medium", "high"]

    def reasoning_effort(self, preferred: str | None = None) -> str:
        """Use the supported preference, recommended effort or lowest available level."""
        levels = self.reasoning_efforts
        if preferred is not None and preferred in levels:
            return preferred
        if not levels or RECOMMENDED_REASONING_EFFORT in levels:
            return RECOMMENDED_REASONING_EFFORT
        return levels[0]

    @property
    def reasoning_summaries(self) -> list[str]:
        """Return the selectable reasoning summary modes."""
        if not self.supports_reasoning:
            return []
        if self.name.startswith("o"):
            return ["off", "auto", "detailed"]
        return ["off", "auto", "concise", "detailed"]

    @property
    def service_tiers(self) -> list[str]:
        """Return service tiers when the user can choose one."""
        if self.chatgpt:
            return []
        tiers = ["auto"]
        if self.name in SUPPORTED_FLEX_SERVICE_TIERS_MODELS:
            tiers.append("flex")
        tiers.append("default")
        if not self.name.startswith(tuple(UNSUPPORTED_PRIORITY_SERVICE_TIERS_MODELS)):
            tiers.append("priority")
        if self.name.startswith(tuple(ULTRAFAST_SERVICE_TIERS_MODELS)):
            tiers.append("ultrafast")
        return tiers if tiers != ["auto", "default"] else []
