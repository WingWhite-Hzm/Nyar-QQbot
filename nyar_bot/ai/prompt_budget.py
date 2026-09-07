from dataclasses import dataclass

from nyar_bot.config import AiConfig


LONG_TERM_MEMORY_BUDGET_DIVISOR = 3
SHORT_TERM_REMAINING_RATIO = 0.65


@dataclass(frozen=True, slots=True)
class PromptBudgetState:
    """一次 prompt 组装开始时的预算状态。"""

    prompt_char_budget: int
    fixed_chars: int
    current_user_chars: int
    memory_chars: int
    rag_chars: int = 0
    degradation_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PromptLayerBudget:
    """各层动态记忆最终拿到的字符预算，便于后续调试工具展示。"""

    long_term_chars: int = 0
    rag_chars: int = 0
    short_term_chars: int = 0
    sensory_chars: int = 0


class PromptBudgetPlanner:
    """集中计算 prompt 动态记忆预算，避免各层记忆各自猜上下文余量。"""

    def __init__(
        self,
        *,
        ctx_size: int,
        max_tokens: int,
        safety_tokens: int,
        chars_per_token: int,
        min_memory_chars: int,
        rag_max_chars: int = 0,
    ):
        if ctx_size <= 0:
            raise ValueError("ctx_size 必须大于 0")
        if max_tokens <= 0:
            raise ValueError("max_tokens 必须大于 0")
        if safety_tokens <= 0:
            raise ValueError("prompt 安全余量必须大于 0")
        if chars_per_token <= 0:
            raise ValueError("prompt 字符/Token 估算值必须大于 0")
        if min_memory_chars <= 0:
            raise ValueError("prompt 最低记忆预算必须大于 0")
        if rag_max_chars < 0:
            raise ValueError("RAG prompt 预算不能小于 0")

        self.ctx_size = ctx_size
        self.max_tokens = max_tokens
        self.safety_tokens = safety_tokens
        self.chars_per_token = chars_per_token
        self.min_memory_chars = min_memory_chars
        self.rag_max_chars = rag_max_chars

    @classmethod
    def from_config(cls, config: AiConfig) -> "PromptBudgetPlanner":
        return cls(
            ctx_size=config.ctx_size,
            max_tokens=config.max_tokens,
            safety_tokens=config.prompt_context_safety_tokens,
            chars_per_token=config.prompt_chars_per_token,
            min_memory_chars=config.prompt_memory_min_chars,
            rag_max_chars=config.rag_prompt_chars,
        )

    def build_state(
        self,
        *,
        fixed_sections: list[str],
        current_user_message: str,
    ) -> PromptBudgetState:
        """计算动态记忆总预算；固定内容过长时记录降级原因。"""
        prompt_char_budget = self.estimate_prompt_char_budget()
        fixed_chars = len("\n\n".join(section for section in fixed_sections if section))
        current_user_chars = len(current_user_message)
        memory_chars = max(0, prompt_char_budget - fixed_chars - current_user_chars)
        degradation_reasons: list[str] = []
        if memory_chars <= 0:
            degradation_reasons.append("fixed_context_over_budget")
        elif memory_chars < self.min_memory_chars:
            degradation_reasons.append("memory_budget_below_min")
        return PromptBudgetState(
            prompt_char_budget=prompt_char_budget,
            fixed_chars=fixed_chars,
            current_user_chars=current_user_chars,
            memory_chars=memory_chars,
            rag_chars=min(self.rag_max_chars, memory_chars),
            degradation_reasons=tuple(degradation_reasons),
        )

    def estimate_prompt_char_budget(self) -> int:
        usable_tokens = self.ctx_size - self.max_tokens - self.safety_tokens
        # min_memory_chars 只用于报告降级，不能反向突破模型真实上下文上限。
        usable_tokens = max(0, usable_tokens)
        return usable_tokens * self.chars_per_token

    def long_term_limit(self, state: PromptBudgetState, *, max_chars: int) -> int:
        if max_chars <= 0 or state.memory_chars <= 0:
            return 0
        return min(max_chars, state.memory_chars // LONG_TERM_MEMORY_BUDGET_DIVISOR)

    def short_term_limit(self, remaining_chars: int) -> int:
        return max(0, int(max(0, remaining_chars) * SHORT_TERM_REMAINING_RATIO))

    def rag_limit(
        self,
        state: PromptBudgetState,
        *,
        remaining_chars: int | None = None,
    ) -> int:
        """返回独立 RAG 配额，并继续受本轮 prompt 总余量约束。"""
        available = state.memory_chars if remaining_chars is None else remaining_chars
        return min(state.rag_chars, max(0, available))

    def sensory_limit(self, remaining_chars: int) -> int:
        return max(0, remaining_chars)

    def remaining_after(
        self,
        state: PromptBudgetState,
        *rendered_memory_sections: str,
    ) -> int:
        used_chars = sum(len(section) for section in rendered_memory_sections)
        return max(0, state.memory_chars - used_chars)

    def layer_budget(
        self,
        *,
        state: PromptBudgetState,
        long_term_memory: str,
        rag_knowledge: str = "",
        short_term_memory: str,
    ) -> PromptLayerBudget:
        """按实际渲染长度给下一层让位，避免空层白白占住预算。"""
        after_rag = self.remaining_after(state, long_term_memory, rag_knowledge)
        short_term_chars = self.short_term_limit(after_rag)
        after_short_term = self.remaining_after(
            state,
            long_term_memory,
            rag_knowledge,
            short_term_memory,
        )
        return PromptLayerBudget(
            long_term_chars=len(long_term_memory),
            rag_chars=len(rag_knowledge),
            short_term_chars=short_term_chars,
            sensory_chars=self.sensory_limit(after_short_term),
        )
