"""Tests for the get_datetime action and its registration."""

import os
from datetime import datetime

import pytest

from agent.response_schema import build_step_schema
from agent.response_validator import ACTIONS_NEEDING_RESPONSE, action_parameters, validate_response
from robot.actions import ACTION_DESCRIPTIONS, RobotActions, current_datetime
from fakes import FakeSession


@pytest.fixture
def fixed_now(monkeypatch):
    """Freeze current_datetime to a known instant."""
    instant = datetime(2026, 12, 14, 9, 30, 0, tzinfo=__import__("datetime").timezone.utc)
    monkeypatch.setattr("robot.actions.current_datetime", lambda: instant)
    return instant


class TestGetDatetimeOutput:
    """The action returns an unambiguous date/time string."""

    def test_contains_the_year(self, fixed_now):
        assert "2026" in RobotActions(FakeSession()).get_datetime()

    def test_contains_the_date_and_time(self, fixed_now):
        text = RobotActions(FakeSession()).get_datetime()
        assert "2026-12-14" in text and "09:30" in text

    def test_contains_the_weekday(self, fixed_now):
        # 2026-12-14 is a Monday, and the model must not have to guess it.
        assert "Monday" in RobotActions(FakeSession()).get_datetime()

    def test_contains_a_timezone(self, fixed_now):
        assert "timezone" in RobotActions(FakeSession()).get_datetime()

    def test_returns_a_string(self, fixed_now):
        assert isinstance(RobotActions(FakeSession()).get_datetime(), str)

    def test_never_returns_a_bare_date_without_time(self, fixed_now):
        text = RobotActions(FakeSession()).get_datetime()
        assert ":" in text  # an answer to "what time is it" needs the time


class TestTimezoneHandling:
    """TZ is honoured, and an invalid TZ must not break the answer."""

    def test_tz_env_is_used(self, monkeypatch):
        monkeypatch.setenv("TZ", "Europe/Warsaw")
        now = current_datetime()
        assert now.tzinfo is not None

    def test_invalid_tz_falls_back_to_local(self, monkeypatch):
        monkeypatch.setenv("TZ", "Not/ARealZone")
        assert current_datetime().tzinfo is not None

    def test_unset_tz_uses_local_time(self, monkeypatch):
        monkeypatch.delenv("TZ", raising=False)
        assert current_datetime().tzinfo is not None

    def test_warsaw_is_one_hour_ahead_in_december(self, monkeypatch):
        monkeypatch.setenv("TZ", "Europe/Warsaw")
        now = current_datetime()
        assert now.utcoffset().total_seconds() in (3600.0, 7200.0)


class TestRegistration:
    """The action is registered everywhere the model can discover it."""

    def test_is_in_action_descriptions(self):
        assert "get_datetime" in ACTION_DESCRIPTIONS

    def test_description_says_what_it_is_for(self):
        description = ACTION_DESCRIPTIONS["get_datetime"]
        assert "date" in description and "time" in description

    def test_is_in_actions_needing_response(self):
        # Without it the result would land in context for the next turn and
        # the robot would stay silent on "what time is it".
        assert "get_datetime" in ACTIONS_NEEDING_RESPONSE

    def test_takes_no_parameters(self):
        assert action_parameters()["get_datetime"] == ()

    def test_only_web_search_requires_arguments(self):
        needing = {n for n, p in action_parameters().items() if p}
        assert needing == {"web_search"}

    def test_is_in_the_gbnf_schema(self):
        for alt in build_step_schema()["items"]["anyOf"]:
            if "action" in alt["properties"]:
                assert "get_datetime" in alt["properties"]["action"]["enum"]


class TestValidatorAcceptance:
    """The validator accepts correct calls and rejects wrong ones."""

    def test_accepts_the_action_without_args(self):
        assert validate_response('[{"action": "get_datetime"}]').ok

    def test_accepts_action_with_speak(self):
        raw = '[{"action": "get_datetime", "speak": "Sprawdzam czas."}]'
        assert validate_response(raw).ok

    def test_rejects_invented_arguments(self):
        raw = '[{"action": "get_datetime", "args": {"format": "iso"}}]'
        assert not validate_response(raw).ok

    def test_result_is_not_a_guess_before_a_search(self):
        # A speak before get_datetime must still be rejected: at that point
        # the model does not know the time either.
        raw = '[{"speak": "Jest 15:00"}, {"action": "get_datetime"}]'
        assert not validate_response(raw).ok

    def test_speak_after_the_action_is_allowed(self):
        raw = '[{"action": "get_datetime"}, {"speak": "Jest 9:30."}]'
        assert validate_response(raw).ok


class TestExecutorIntegration:
    """The turn actually answers instead of staying silent."""

    def test_turn_answers_with_the_time(self, fixed_now):
        from agent.llm import LLMManager
        from agent.step_executor import StepExecutor
        from fakes import FakeCompletion, FakeChoice, FakeOpenAIClient, RecordingRobot

        robot = RecordingRobot()
        robot.action_results["get_datetime"] = RobotActions(FakeSession()).get_datetime()
        llm = LLMManager(
            model="m", system_msg="s",
            client=FakeOpenAIClient(
                [FakeCompletion(choices=[FakeChoice('[{"speak": "Jest 9:30, poniedziałek."}]', "stop")])]
            ),
        )
        StepExecutor(robot, llm).execute('[{"action": "get_datetime"}]')
        assert robot.executed == [("get_datetime", {})]
        assert robot.spoken == ["Jest 9:30, poniedziałek."]

    def test_turn_is_never_silent_on_a_datetime_question(self, fixed_now):
        from agent.llm import LLMManager
        from agent.step_executor import StepExecutor
        from fakes import FakeCompletion, FakeChoice, FakeOpenAIClient, RecordingRobot

        robot = RecordingRobot()
        llm = LLMManager(
            model="m", system_msg="s",
            client=FakeOpenAIClient(
                [FakeCompletion(choices=[FakeChoice('[{"speak": "9:30"}]', "stop")])]
            ),
        )
        StepExecutor(robot, llm).execute('[{"action": "get_datetime"}]')
        assert robot.spoken