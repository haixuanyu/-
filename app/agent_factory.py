from typing import Any
from pydantic_ai import Agent
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.deepseek import DeepSeekProvider

from app.config import Settings
#带 Web Search 的 Agent
DEEPSEEK_ANTHROPIC_BASE_URL = (
    "https://api.deepseek.com/anthropic"
)
def create_agent(settings: Settings,
                 *,
                 output_type: type[Any],
                 instructions: str,
                 tools: list[Any] | None = None,
                 deps_type: type[Any] = object,
                 model_name: str | None = None,
                 model_settings: dict[str, Any] | None = None,
                 retries: Any = None,
                 ) -> Agent:

    selected_model = str(model_name or settings.agent_model).strip() or settings.agent_model

    if settings.agent_protocol == "openai":
        #OpenAIChatModel + DeepSeekProvider---->使用 OpenAI ChatCompletions 这种接口形式调用 DeepSeek
        model = OpenAIChatModel(
            selected_model,
            provider=DeepSeekProvider(
                api_key=settings.deepseek_api_key,
            ),
        )

    else:
        #AnthropicProvider 当前允许直接设置 api_key 和 base_url
        model = AnthropicModel(
            selected_model,
            provider=AnthropicProvider(
                api_key=settings.deepseek_api_key,
                base_url=DEEPSEEK_ANTHROPIC_BASE_URL,
            ),
        )

    return Agent(
        model,
        output_type=output_type,
        instructions=instructions,
        tools=tools or [],
        deps_type=deps_type,
        model_settings=model_settings,
        retries=retries,
    )
