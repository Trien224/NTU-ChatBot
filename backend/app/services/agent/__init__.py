"""Agent orchestration package (routing, guardrails, prompt caching, and tools)."""
from typing import Any

from app.services.agent.security.guardrails import (
    InputGuardrailResult,
    OutputGuardrailResult,
    check_input,
    parse_and_validate_structured_output,
    sanitize_output,
    strip_internal_xml_tags,
    wrap_official_regulation,
    wrap_student_memory,
    wrap_student_upload,
)
from app.services.agent.security.injection_classifier import (
    BaseInjectionClassifier,
    ClassificationResult,
    JudgeVerdict,
    LLMGuardrailJudge,
    LightweightMLInjectionClassifier,
    get_injection_classifier,
)
from app.services.agent.prompt_cache import (
    PromptCacheEntry,
    PromptCacheManager,
    prompt_cache_manager,
)
from app.services.agent.router import RouteDecision, classify_route
from app.services.agent.tools.context import ToolContext

__all__ = [
    "RouteDecision",
    "classify_route",
    "BaseInjectionClassifier",
    "ClassificationResult",
    "JudgeVerdict",
    "LightweightMLInjectionClassifier",
    "LLMGuardrailJudge",
    "get_injection_classifier",
    "InputGuardrailResult",
    "OutputGuardrailResult",
    "check_input",
    "parse_and_validate_structured_output",
    "sanitize_output",
    "strip_internal_xml_tags",
    "wrap_official_regulation",
    "wrap_student_memory",
    "wrap_student_upload",
    "PromptCacheEntry",
    "PromptCacheManager",
    "prompt_cache_manager",
    "ToolContext",
    "TOOL_DECLARATIONS",
    "get_gemini_tools",
    "dispatch_tool",
    "BaseSubAgent",
    "ChitchatSubAgent",
    "RegulationSubAgent",
    "StudentAuditSubAgent",
    "SUB_AGENTS",
    "get_sub_agent",
    "AgentState",
    "AgentOrchestrator",
    "agent_orchestrator",
]

_LAZY_TOOL_EXPORTS = frozenset({"TOOL_DECLARATIONS", "get_gemini_tools", "dispatch_tool"})
_LAZY_SUB_AGENT_EXPORTS = frozenset(
    {
        "BaseSubAgent",
        "ChitchatSubAgent",
        "RegulationSubAgent",
        "StudentAuditSubAgent",
        "SUB_AGENTS",
        "get_sub_agent",
    }
)
_LAZY_ORCHESTRATOR_EXPORTS = frozenset({"AgentState", "AgentOrchestrator", "agent_orchestrator"})


def __getattr__(name: str) -> Any:
    """Lazily expose tool, sub-agent, and orchestrator symbols to prevent circular imports."""
    if name in _LAZY_TOOL_EXPORTS:
        from app.services.agent import tools as _tools_pkg

        return getattr(_tools_pkg, name)
    if name in _LAZY_SUB_AGENT_EXPORTS:
        from app.services.agent import sub_agents as _sub_agents_mod

        return getattr(_sub_agents_mod, name)
    if name in _LAZY_ORCHESTRATOR_EXPORTS:
        from app.services.agent import orchestrator as _orch_mod

        return getattr(_orch_mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
