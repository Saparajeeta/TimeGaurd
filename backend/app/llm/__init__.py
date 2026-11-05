"""Governed LLM client abstraction and minimal privacy-preserving context builder."""

from .client import LLMClient, LLMGenerationResult, MockLLMClient, OllamaClient, build_llm_client
from .context_builder import SYSTEM_PROMPT, build_llm_context, build_user_prompt

__all__ = [
    "LLMClient",
    "LLMGenerationResult",
    "MockLLMClient",
    "OllamaClient",
    "SYSTEM_PROMPT",
    "build_llm_client",
    "build_llm_context",
    "build_user_prompt",
]
