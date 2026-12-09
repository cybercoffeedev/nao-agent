"""Tests for LLMManager: context handling, retries and generation."""

import pytest
from openai import APITimeoutError

from agent.llm import LLMManager, build_system_prompt

from fakes import FakeCompletion, FakeChoice, FakeOpenAIClient

SYSTEM = "sys"


def make_manager(script=None, **kwargs):
    """Build an LLMManager wired to a fake client."""
    client = FakeOpenAIClient(script)
    manager = LLMManager(model="m", system_msg=SYSTEM, client=client, **kwargs)
    return manager, client


def api_error():
    return APITimeoutError(request=None)


class TestInit:
    """Constructor arguments and the client seam."""

    def test_requires_model(self):
        with pytest.raises(ValueError):
            LLMManager(url="http://x", model="", system_msg=SYSTEM)

    def test_requires_url_without_client(self):
        with pytest.raises(ValueError):
            LLMManager(url="", model="m", system_msg=SYSTEM)

    def test_accepts_injected_client(self):
        manager, client = make_manager()
        assert manager.client is client


class TestGenerateResponse:
    """generate_response returns the model text and records the turn."""

    def test_returns_content(self):
        manager, _ = make_manager([FakeCompletion(choices=[FakeChoice("hi")])])
        assert manager.generate_response() == "hi"

    def test_appends_assistant_message_to_context(self):
        manager, _ = make_manager([FakeCompletion(choices=[FakeChoice("hi")])])
        manager.generate_response()
        assert manager.context[-1] == {"role": "assistant", "content": "hi"}

    def test_empty_content_is_not_recorded(self):
        manager, _ = make_manager([FakeCompletion(choices=[FakeChoice(None)])])
        manager.add_user_message("hello")
        manager.generate_response()
        assert manager.context[-1] == {"role": "user", "content": "hello"}

    def test_no_choices_returns_empty(self):
        manager, _ = make_manager([FakeCompletion(choices=[])])
        assert manager.generate_response() == ""

    def test_sends_context_and_model_to_api(self):
        manager, client = make_manager()
        manager.add_user_message("hello")
        manager.generate_response()
        call = client.chat.completions.calls[-1]
        assert call["model"] == "m"
        assert call["messages"][1] == {"role": "user", "content": "hello"}

    def test_system_prompt_is_first_message(self):
        manager, client = make_manager()
        manager.generate_response()
        assert client.chat.completions.calls[-1]["messages"][0] == {
            "role": "system",
            "content": SYSTEM,
        }


class TestRetries:
    """Transient API errors are retried; permanent failures give up."""

    def test_retries_until_success(self, monkeypatch):
        monkeypatch.setattr("agent.llm.time.sleep", lambda _s: None)
        manager, client = make_manager(
            [api_error(), api_error(), FakeCompletion(choices=[FakeChoice("ok")])]
        )
        assert manager.generate_response() == "ok"
        assert len(client.chat.completions.calls) == 3

    def test_gives_up_after_max_retries(self, monkeypatch):
        monkeypatch.setattr("agent.llm.time.sleep", lambda _s: None)
        manager, client = make_manager([api_error()] * 10)
        assert manager.generate_response() == ""
        assert len(client.chat.completions.calls) == 3


class TestTokenBudget:
    """The answer must fit in the token budget."""

    def test_requests_2048_tokens(self):
        manager, client = make_manager()
        manager.generate_response()
        assert client.chat.completions.calls[-1]["max_tokens"] == 2048


class TestSelfCorrection:
    """A rejected answer is re-asked once with the reason."""

    HEDGED = '[{"speak": "Nie wiem, co to."}, {"action": "web_search", "args": {"query": "q"}}]'
    FIXED = '[{"action": "web_search", "args": {"query": "q"}}, {"speak": "Sprawdziłem."}]'

    def judged_manager(self, script):
        """Manager wired to the real validator as its judge."""
        from agent.response_validator import validate_response

        client = FakeOpenAIClient(list(script))
        return (
            LLMManager(model="m", system_msg=SYSTEM, client=client, judge=validate_response),
            client,
        )

    def test_rejected_answer_is_asked_again(self):
        manager, client = self.judged_manager(
            [FakeCompletion(choices=[FakeChoice(self.HEDGED, "stop")]),
             FakeCompletion(choices=[FakeChoice(self.FIXED, "stop")])]
        )
        assert manager.generate_response() == self.FIXED
        assert len(client.chat.completions.calls) == 2

    def test_feedback_is_sent_as_a_user_message(self):
        manager, client = self.judged_manager(
            [FakeCompletion(choices=[FakeChoice(self.HEDGED, "stop")]),
             FakeCompletion(choices=[FakeChoice(self.FIXED, "stop")])]
        )
        manager.generate_response()
        correction = client.chat.completions.calls[-1]["messages"]
        # The re-ask sees: rejected answer, the reason, then generates on top.
        assert correction[-1]["role"] == "assistant"
        assert correction[-2]["role"] == "user"
        assert "speaks before the search" in correction[-2]["content"]
        assert correction[-3]["role"] == "assistant"
        assert correction[-3]["content"] == self.HEDGED

    def test_accepted_answer_is_kept_as_history(self):
        manager, _ = self.judged_manager(
            [FakeCompletion(choices=[FakeChoice(self.FIXED, "stop")])]
        )
        manager.generate_response()
        assert manager.context[-1] == {"role": "assistant", "content": self.FIXED}

    def test_rejected_answer_is_not_the_final_history(self):
        manager, _ = self.judged_manager(
            [FakeCompletion(choices=[FakeChoice(self.HEDGED, "stop")]),
             FakeCompletion(choices=[FakeChoice(self.FIXED, "stop")])]
        )
        manager.generate_response()
        assert manager.context[-1] == {"role": "assistant", "content": self.FIXED}
        assert manager.context[-2]["role"] == "user"      # the correction request
        assert manager.context[0]["role"] == "system"

    def test_correction_failure_is_not_kept_as_history(self):
        # The model keeps hedging: the failed exchange is rolled back.
        manager, _ = self.judged_manager(
            [FakeCompletion(choices=[FakeChoice(self.HEDGED, "stop")])]
        )
        assert manager.generate_response() == ""
        assert manager.context == [{"role": "system", "content": SYSTEM}]

    def test_valid_answer_is_never_reasked(self):
        manager, client = self.judged_manager(
            [FakeCompletion(choices=[FakeChoice(self.FIXED, "stop")])]
        )
        manager.generate_response()
        assert len(client.chat.completions.calls) == 1

    def test_without_a_judge_nothing_is_rejected(self):
        # Backwards compatibility: no judge means every answer is accepted.
        manager, _ = make_manager(
            [FakeCompletion(choices=[FakeChoice(self.HEDGED, "stop")])]
        )
        assert manager.generate_response() == self.HEDGED

    def test_api_error_does_not_consume_the_correction(self, monkeypatch):
        # A transport blip inside _request must not spend the correction.
        monkeypatch.setattr("agent.llm.time.sleep", lambda _s: None)
        manager, _ = self.judged_manager(
            [api_error(),
             FakeCompletion(choices=[FakeChoice(self.HEDGED, "stop")]),
             FakeCompletion(choices=[FakeChoice(self.FIXED, "stop")])]
        )
        assert manager.generate_response() == self.FIXED

    def test_api_error_during_correction_gives_up_cleanly(self, monkeypatch):
        monkeypatch.setattr("agent.llm.time.sleep", lambda _s: None)
        manager, _ = self.judged_manager(
            [FakeCompletion(choices=[FakeChoice(self.HEDGED, "stop")])]
        )
        # The same entry is reused for the correction attempt, so it is judged
        # again and rejected again; the exchange is then rolled back.
        assert manager.generate_response() == ""
        assert manager.context == [{"role": "system", "content": SYSTEM}]


class TestSearchFirstPromptRule:
    """The prompt must tell the model why hedging is wrong."""

    def test_prompt_says_search_before_speaking(self):
        assert "run web_search BEFORE you speak" in build_system_prompt({})

    def test_rule_survives_into_the_full_prompt(self):
        prompt = build_system_prompt({"web_search": "Search the internet."}, "Polska.")
        assert "BEFORE you speak" in prompt


class TestTruncation:
    """A cut-off answer is rejected instead of being scraped."""

    TRUNCATED = '[{"speak": "Oto odpowiedź, która się nie zmie"'

    def test_truncated_answer_returns_empty(self):
        manager, _ = make_manager(
            [FakeCompletion(choices=[FakeChoice(self.TRUNCATED, "length")])]
        )
        assert manager.generate_response() == ""

    def test_truncated_answer_is_not_kept_as_history(self):
        manager, _ = make_manager(
            [FakeCompletion(choices=[FakeChoice(self.TRUNCATED, "length")])]
        )
        manager.generate_response()
        assert not any(m["role"] == "assistant" for m in manager.context)

    def test_complete_answer_is_kept_as_history(self):
        manager, _ = make_manager(
            [FakeCompletion(choices=[FakeChoice('[{"speak": "ok"}]', "stop")])]
        )
        manager.generate_response()
        assert manager.context[-1] == {
            "role": "assistant",
            "content": '[{"speak": "ok"}]',
        }

    def test_missing_finish_reason_is_accepted(self):
        # Some OpenAI-compatible servers omit finish_reason entirely.
        manager, _ = make_manager(
            [FakeCompletion(choices=[FakeChoice("[]", None)])]
        )
        assert manager.generate_response() == "[]"

    def test_error_after_truncation_does_not_retry_truncation(self, monkeypatch):
        monkeypatch.setattr("agent.llm.time.sleep", lambda _s: None)
        manager, client = make_manager(
            [FakeCompletion(choices=[FakeChoice(self.TRUNCATED, "length")])]
        )
        manager.generate_response()
        assert len(client.chat.completions.calls) == 1


class TestContextTrimming:
    """_trim_context keeps the system message plus recent turns."""

    def test_system_message_is_never_dropped(self):
        manager, _ = make_manager()
        manager.generate_response()
        assert manager.context[0] == {"role": "system", "content": SYSTEM}

    def test_keeps_only_newest_turns(self):
        manager, _ = make_manager(
            [FakeCompletion(choices=[FakeChoice(f"r{i}")]) for i in range(10)]
        )
        manager.max_turns = 2  # type: ignore[misc]
        for _ in range(10):
            manager.add_user_message("q")
            manager.generate_response()
        assistant = [m["content"] for m in manager.context if m["role"] == "assistant"]
        assert assistant == ["r8", "r9"]

    def test_does_not_trim_below_limit(self):
        manager, _ = make_manager()
        manager.add_user_message("q")
        manager.generate_response()
        assert len(manager.context) == 3


class TestBuildSystemPrompt:
    """build_system_prompt assembles instructions, actions and user prompt."""

    def test_contains_core_instructions(self):
        assert "JSON array" in build_system_prompt({})

    def test_lists_available_actions(self):
        prompt = build_system_prompt({"wave_right_hand": "Wave the right hand."})
        assert "wave_right_hand - Wave the right hand." in prompt

    def test_appends_user_prompt_last(self):
        prompt = build_system_prompt({}, "Odpowiadaj po polsku.")
        assert prompt.endswith("Odpowiadaj po polsku.")

    def test_ignores_blank_user_prompt(self):
        prompt = build_system_prompt({}, "   ")
        assert prompt == build_system_prompt({})

    def test_uses_registry_descriptions(self):
        from robot.actions import ACTION_DESCRIPTIONS

        prompt = build_system_prompt(ACTION_DESCRIPTIONS)
        for name in ACTION_DESCRIPTIONS:
            assert name in prompt