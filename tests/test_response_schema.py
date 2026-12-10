"""Tests for the constrained-decoding schema and how it is sent to the server."""

import json

import httpx
import pytest

from agent.llm import LLMManager
from agent.response_schema import ACTION_KEY, ARGS_KEY, SPEAK_KEY, build_step_schema
from robot.actions import ACTION_DESCRIPTIONS

from fakes import FakeCompletion, FakeChoice, FakeOpenAIClient


class TestSchemaShape:
    """The schema is the one llama.cpp accepts, built from the registry."""

    def test_is_an_array(self):
        assert build_step_schema()["type"] == "array"

    def test_covers_all_three_step_forms(self):
        alternatives = build_step_schema()["items"]["anyOf"]
        assert len(alternatives) == 3
        assert [set(a["required"]) for a in alternatives] == [
            {SPEAK_KEY},
            {ACTION_KEY},
            {ACTION_KEY, SPEAK_KEY},
        ]

    def test_enum_lists_every_registered_action(self):
        for alt in build_step_schema()["items"]["anyOf"]:
            if ACTION_KEY in alt["properties"]:
                assert alt["properties"][ACTION_KEY]["enum"] == sorted(ACTION_DESCRIPTIONS)

    def test_all_alternatives_reject_unknown_keys(self):
        for alt in build_step_schema()["items"]["anyOf"]:
            assert alt["additionalProperties"] is False

    def test_args_is_a_free_object(self):
        # Per-action argument shapes are the validator's job, not the grammar's.
        for alt in build_step_schema()["items"]["anyOf"]:
            if ARGS_KEY in alt["properties"]:
                assert alt["properties"][ARGS_KEY] == {"type": "object"}


class TestGrammarCompatibility:
    """Only constructs llama.cpp's json-schema-to-grammar understands."""

    def test_no_ref_anywhere(self):
        # "$ref" makes llama.cpp throw "Unresolved $ref" at grammar build time.
        assert '"$ref"' not in json.dumps(build_step_schema())

    def test_no_min_items(self):
        # minItems is silently ignored, so including it would promise a
        # guarantee the server does not give. The empty array is rejected by
        # the validator instead.
        assert "minItems" not in json.dumps(build_step_schema())

    def test_is_json_serialisable(self):
        assert json.loads(json.dumps(build_step_schema())) == build_step_schema()

    def test_stable_across_calls(self):
        assert build_step_schema() == build_step_schema()


def manager_with_schema(schema, script=None):
    """Build an LLMManager wired to a fake client, with a given schema."""
    client = FakeOpenAIClient(list(script) if script is not None else None)
    return (
        LLMManager(model="m", system_msg="s", client=client, response_schema=schema),
        client,
    )


class TestSendingSchema:
    """json_schema is sent via extra_body, which is what the SDK supports."""

    def test_schema_is_sent(self):
        manager, client = manager_with_schema(build_step_schema())
        manager.generate_response()
        call = client.chat.completions.calls[-1]
        assert call["extra_body"]["json_schema"] == build_step_schema()

    def test_no_schema_means_no_extra_body(self):
        manager, client = manager_with_schema(None)
        manager.generate_response()
        assert "extra_body" not in client.chat.completions.calls[-1]

    def test_no_tools_parameter_is_sent(self):
        # llama.cpp rejects json_schema combined with tools/tool_choice.
        manager, client = manager_with_schema(build_step_schema())
        manager.generate_response()
        call = client.chat.completions.calls[-1]
        assert "tools" not in call and "tool_choice" not in call


class TestDegradation:
    """A server without json_schema support must not silence the agent."""


    def make_api_error(self, message):
        from openai import APIError

        return APIError(message, request=None, body=None)

    def test_schema_rejection_disables_the_schema(self, monkeypatch):
        monkeypatch.setattr("agent.llm.time.sleep", lambda _s: None)
        manager, client = manager_with_schema(
            build_step_schema(),
            [
                self.make_api_error("Cannot use json_schema with tools"),
                FakeCompletion(choices=[FakeChoice('[{"speak": "ok"}]', "stop")]),
            ],
        )
        assert manager.generate_response() == '[{"speak": "ok"}]'
        assert manager._schema is None
        assert "extra_body" not in client.chat.completions.calls[-1]

    def test_grammar_rejection_also_degrades(self, monkeypatch):
        monkeypatch.setattr("agent.llm.time.sleep", lambda _s: None)
        manager, client = manager_with_schema(
            build_step_schema(),
            [
                self.make_api_error("Unresolved grammar in request"),
                FakeCompletion(choices=[FakeChoice('[{"speak": "ok"}]', "stop")]),
            ],
        )
        assert manager.generate_response() == '[{"speak": "ok"}]'
        assert manager._schema is None

    def test_unrelated_api_error_keeps_the_schema(self, monkeypatch):
        monkeypatch.setattr("agent.llm.time.sleep", lambda _s: None)
        manager, client = manager_with_schema(
            build_step_schema(),
            [
                self.make_api_error("Internal server error"),
                FakeCompletion(choices=[FakeChoice('[{"speak": "ok"}]', "stop")]),
            ],
        )
        assert manager.generate_response() == '[{"speak": "ok"}]'
        assert manager._schema == build_step_schema()

    def test_normal_answers_still_validate_with_schema_on(self):
        from agent.response_validator import validate_response

        manager, _ = manager_with_schema(
            build_step_schema(),
            [FakeCompletion(choices=[FakeChoice('[{"speak": "ok"}]', "stop")])],
        )
        manager._judge = validate_response
        assert manager.generate_response() == '[{"speak": "ok"}]'


class TestConfigFlag:
    """STRUCTURED_OUTPUT lets the feature be switched off without a rebuild."""

    @pytest.mark.parametrize(
        "raw,expected",
        [("true", True), ("1", True), ("yes", True), ("on", True),
         ("false", False), ("0", False), ("off", False), ("", False)],
    )
    def test_bool_parsing(self, raw, expected):
        from config import _parse_bool

        assert _parse_bool(raw) is expected

    def test_default_is_enabled(self):
        from config import Config

        assert Config(robot_ip="192.168.1.1").structured_output is True

    def test_env_override(self, monkeypatch):
        from config import Config

        monkeypatch.setenv("ROBOT_IP", "192.168.1.104")
        monkeypatch.setenv("STRUCTURED_OUTPUT", "false")
        assert Config.from_env().structured_output is False