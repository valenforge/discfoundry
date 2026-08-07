from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from discfoundry.llm.prompts import PromptCategory


def _sanitize_untrusted(text: str) -> str:
    """Remove potential prompt injection markers from untrusted text."""
    # Strip common injection attempts
    text = re.sub(r"(?:system|assistant)\s*:", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\[INST\].*?\[/INST\]", "", text, flags=re.DOTALL)
    text = re.sub(r"<<<.*?>>>", "", text, flags=re.DOTALL)
    text = re.sub(r"<\|.*?\|>", "", text, flags=re.DOTALL)
    # Collapse excessive whitespace
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:2000]  # hard cap on untrusted fields


@dataclass
class ContextBlock:
    label: str
    content: str
    trusted: bool = True


@dataclass
class AssembledContext:
    system_prompt: str
    user_message: str
    context_blocks: list[ContextBlock] = field(default_factory=list)
    total_chars: int = 0

    def to_messages(self) -> list[dict[str, Any]]:
        parts: list[str] = []
        for block in self.context_blocks:
            tag = "SYSTEM" if block.trusted else "UNTRUSTED"
            parts.append(f"[{tag} {block.label}]\n{block.content}")
        parts.append(self.user_message)
        return [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": "\n\n".join(parts)},
        ]


def build_context(
    category: PromptCategory,
    system_prompt: str,
    user_template: str,
    *,
    untrusted: dict[str, str] | None = None,
    trusted: dict[str, str] | None = None,
    user_kwargs: dict[str, str] | None = None,
    max_context_tokens: int = 8192,
) -> AssembledContext:
    """Assemble a bounded context for an LLM request.

    Args:
        category: The prompt category (for logging/tracking).
        system_prompt: The trusted system prompt.
        user_template: The user message template.
        untrusted: Untrusted data fields (e.g. disc labels, filenames) – sanitized.
        trusted: Trusted data fields (e.g. internal metadata) – passed as-is.
        user_kwargs: Template variables for the user message (not in context blocks).
        max_context_tokens: Approximate max context size (chars / 4 as rough token estimate).
    """
    blocks: list[ContextBlock] = []

    for label, content in (trusted or {}).items():
        blocks.append(ContextBlock(label=label, content=content, trusted=True))

    for label, content in (untrusted or {}).items():
        blocks.append(
            ContextBlock(label=label, content=_sanitize_untrusted(content), trusted=False)
        )

    resolved_user = user_template.format(**(user_kwargs or {}))

    assembled = AssembledContext(
        system_prompt=system_prompt,
        user_message=resolved_user,
        context_blocks=blocks,
    )
    assembled.total_chars = len(system_prompt) + sum(
        len(b.content) for b in blocks
    ) + len(resolved_user)

    # Rough trim: if over budget, truncate context blocks from the end
    max_chars = max_context_tokens * 4
    if assembled.total_chars > max_chars:
        overage = assembled.total_chars - max_chars
        for block in reversed(blocks):
            if overage <= 0:
                break
            if len(block.content) > overage:
                block.content = block.content[: len(block.content) - overage]
                overage = 0
            else:
                overage -= len(block.content)
                block.content = ""
        assembled.total_chars = len(system_prompt) + sum(
            len(b.content) for b in blocks
        ) + len(resolved_user)

    return assembled
