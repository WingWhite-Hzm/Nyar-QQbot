import unittest

from nyar_bot.ai.prompt_budget import PromptBudgetPlanner
from nyar_bot.config import AiConfig


class PromptBudgetPlannerTest(unittest.TestCase):
    def test_build_state_estimates_available_memory_budget(self):
        planner = PromptBudgetPlanner.from_config(AiConfig())

        state = planner.build_state(
            fixed_sections=["系统提示", "静态记忆"],
            current_user_message="当前消息",
        )

        self.assertEqual(state.prompt_char_budget, 5632)
        self.assertEqual(state.memory_chars, 5632 - len("系统提示\n\n静态记忆") - len("当前消息"))
        self.assertEqual(state.degradation_reasons, ())

    def test_build_state_reports_fixed_context_over_budget(self):
        planner = PromptBudgetPlanner(
            ctx_size=32,
            max_tokens=16,
            safety_tokens=8,
            chars_per_token=2,
            min_memory_chars=20,
        )

        state = planner.build_state(
            fixed_sections=["固定内容" * 20],
            current_user_message="当前消息",
        )

        self.assertEqual(state.memory_chars, 0)
        self.assertEqual(state.degradation_reasons, ("fixed_context_over_budget",))

    def test_layer_limits_follow_degradation_order(self):
        planner = PromptBudgetPlanner.from_config(
            AiConfig(long_term_memory_prompt_chars=6000)
        )
        state = planner.build_state(
            fixed_sections=["system"],
            current_user_message="question",
        )

        long_term_limit = planner.long_term_limit(state, max_chars=6000)
        remaining_after_long = planner.remaining_after(state, "L" * 100)
        short_term_limit = planner.short_term_limit(remaining_after_long)
        sensory_limit = planner.sensory_limit(
            planner.remaining_after(state, "L" * 100, "S" * 200)
        )

        self.assertEqual(long_term_limit, state.memory_chars // 3)
        self.assertEqual(short_term_limit, int((state.memory_chars - 100) * 0.65))
        self.assertEqual(sensory_limit, state.memory_chars - 300)

    def test_long_term_limit_respects_configured_cap(self):
        planner = PromptBudgetPlanner.from_config(AiConfig())
        state = planner.build_state(
            fixed_sections=["system"],
            current_user_message="question",
        )

        self.assertEqual(planner.long_term_limit(state, max_chars=120), 120)

    def test_rag_uses_an_independent_cap_but_never_exceeds_total_remaining(self):
        planner = PromptBudgetPlanner.from_config(AiConfig(rag_prompt_chars=900))
        state = planner.build_state(
            fixed_sections=["system"],
            current_user_message="question",
        )

        self.assertEqual(state.rag_chars, 900)
        self.assertEqual(planner.rag_limit(state), 900)
        self.assertEqual(
            planner.rag_limit(state, remaining_chars=240),
            240,
        )

    def test_prompt_budget_never_expands_past_context_for_minimum_memory(self):
        planner = PromptBudgetPlanner(
            ctx_size=32,
            max_tokens=16,
            safety_tokens=8,
            chars_per_token=2,
            min_memory_chars=200,
        )

        self.assertEqual(planner.estimate_prompt_char_budget(), 16)


if __name__ == "__main__":
    unittest.main()
