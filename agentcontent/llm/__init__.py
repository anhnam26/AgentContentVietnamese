"""Model adapters. create_model() picks one from configs/agent.toml [model]."""

from agentcontent.llm.base import AssistantTurn, ChatModel, ModelError, ToolCall


def create_model(config, client=None):
    if config.provider == "ollama":
        from agentcontent.llm.ollama import OllamaModel
        return OllamaModel(config, client)
    if config.provider == "openai":
        from agentcontent.llm.openai_compat import OpenAICompatModel
        return OpenAICompatModel(config, client)
    raise ModelError(f"Provider không hỗ trợ: {config.provider}")


__all__ = ["AssistantTurn", "ChatModel", "ModelError", "ToolCall", "create_model"]
