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