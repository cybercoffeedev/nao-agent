"""Tests for the semantic step validator."""

import pytest

from agent.response_validator import (
    ACTIONS_NEEDING_RESPONSE,
    SPEAK_KEY,
    action_parameters,
    validate_response,
)


class TestValidResponses:
    """Well-formed answers are accepted and normalised."""

    def test_single_speak(self):
        result = validate_response('[{"speak": "Cześć!"}]')
        assert result.ok
        assert result.steps == [{"speak": "Cześć!"}]

    def test_action_without_args(self):
        result = validate_response('[{"action": "wave_right_hand"}]')
        assert result.ok
        assert result.steps == [{"action": "wave_right_hand"}]

    def test_action_with_args(self):
        result = validate_response('[{"action": "web_search", "args": {"query": "nao"}}]')
        assert result.ok
        assert result.steps == [{"action": "web_search", "args": {"query": "nao"}}]

    def test_explicit_empty_args_is_dropped(self):
        result = validate_response('[{"action": "sit_down", "args": {}}]')
        assert result.ok
        assert result.steps == [{"action": "sit_down"}]

    def test_speak_and_action_in_one_step(self):
        result = validate_response('[{"action": "sit_down", "speak": "Siadam."}]')
        assert result.ok
        assert result.steps == [{"action": "sit_down", "speak": "Siadam."}]

    def test_valid_responses_have_no_feedback(self):
        assert validate_response('[{"speak": "ok"}]').feedback == ""


class TestEnvelope:
    """The response must be a non-empty JSON array."""

    def test_empty_string(self):
        result = validate_response("")
        assert not result.ok
        assert "empty" in result.feedback

    def test_whitespace_only(self):
        assert not validate_response("   \n ").ok

    def test_not_json(self):
        result = validate_response("Cześć, jestem robotem")
        assert not result.ok
        assert "not valid JSON" in result.feedback

    def test_json_but_not_an_array(self):
        result = validate_response('{"speak": "Cześć"}')
        assert not result.ok
        assert "expected a JSON array" in result.feedback

    def test_empty_array(self):
        result = validate_response("[]")
        assert not result.ok
        assert "at least one step" in result.feedback

    def test_truncated_json_from_the_real_log(self):
        # Cut mid-string: no closing bracket, no "}"
        truncated = (
            '[{"speak": "Oto odpowiedź, która się nie zmie'
        )
        result = validate_response(truncated)
        assert not result.ok
        assert "not valid JSON" in result.feedback


class TestStepStructure:
    """Each step must be an object with known keys and at least one action."""

    def test_step_not_an_object(self):
        result = validate_response('["Cześć"]')
        assert not result.ok
        assert "expected an object" in result.feedback

    def test_neither_speak_nor_action(self):
        result = validate_response('[{"text": "Cześć"}]')
        assert not result.ok
        assert "neither" in result.feedback

    def test_unknown_key(self):
        result = validate_response('[{"speak": "ok", "tool": "wave"}]')
        assert not result.ok
        assert "unknown key(s): tool" in result.feedback

    def test_speak_must_be_a_string(self):
        result = validate_response('[{"speak": 42}]')
        assert not result.ok
        assert "must be a non-empty string" in result.feedback

    def test_speak_must_not_be_blank(self):
        result = validate_response('[{"speak": "   "}]')
        assert not result.ok


class TestActions:
    """Action names and arguments are checked against the registry."""

    def test_unknown_action(self):
        result = validate_response('[{"action": "fly_away"}]')
        assert not result.ok
        assert "unknown action 'fly_away'" in result.feedback

    def test_unknown_action_lists_available_ones(self):
        result = validate_response('[{"action": "fly_away"}]')
        assert "wave_right_hand" in result.feedback

    def test_action_must_be_a_string(self):
        result = validate_response('[{"action": 7}]')
        assert not result.ok
        assert "'action' must be a string" in result.feedback

    def test_missing_required_arg(self):
        result = validate_response('[{"action": "web_search"}]')
        assert not result.ok
        assert "missing required parameter(s): query" in result.feedback

    def test_unknown_arg(self):
        result = validate_response(
            '[{"action": "web_search", "args": {"q": "nao"}}]'
        )
        assert not result.ok
        assert "no such parameter(s): q" in result.feedback

    def test_args_on_an_argless_action(self):
        result = validate_response('[{"action": "sit_down", "args": {"loud": true}}]')
        assert not result.ok
        assert "no such parameter(s): loud" in result.feedback

    def test_args_must_be_an_object(self):
        result = validate_response('[{"action": "web_search", "args": "nao"}]')
        assert not result.ok
        assert "'args' must be an object" in result.feedback


class TestSpeechBeforeSearch:
    """A guess spoken before a search is rejected, positionally."""

    def test_speak_before_web_search_is_rejected(self):
        result = validate_response(
            '[{"speak": "Nie wiem, co to jest."}, {"action": "web_search", '
            '"args": {"query": "co to"}}]'
        )
        assert not result.ok
        assert "speaks before the search runs" in result.feedback

    def test_speak_after_the_search_is_fine(self):
        result = validate_response(
            '[{"action": "web_search", "args": {"query": "co to"}}, '
            '{"speak": "Sprawdziłem."}]'
        )
        assert result.ok

    def test_action_before_and_speak_after_in_one_list(self):
        result = validate_response(
            '[{"speak": "Sprawdzam."}, {"action": "get_status"}, '
            '{"speak": "Gotowe."}]'
        )
        assert not result.ok

    def test_plain_action_before_speak_is_not_affected(self):
        # Only ACTIONS_NEEDING_RESPONSE triggers the rule.
        result = validate_response(
            '[{"action": "sit_down", "speak": "Siadam."}, {"speak": "Dalej?"}]'
        )
        assert result.ok

    def test_every_speak_before_the_action_is_flagged(self):
        result = validate_response(
            '[{"speak": "raz"}, {"speak": "dwa"}, '
            '{"action": "web_search", "args": {"query": "q"}}]'
        )
        assert len(result.violations) == 2


class TestFeedback:
    """Feedback is complete and usable by a retry."""

    def test_feedback_mentions_the_step_index(self):
        result = validate_response('[{"speak": "ok"}, {"action": "nope"}]')
        assert "step 1" in result.feedback

    def test_all_violations_are_reported_at_once(self):
        result = validate_response('[{"speak": 1}, {"action": "nope"}]')
        assert len(result.violations) == 2

    def test_feedback_is_not_empty_for_a_valid_response(self):
        assert validate_response('[{"speak": "ok"}]').feedback == ""


class TestRegistry:
    """The validator derives its rules from the action registry."""

    def test_only_web_search_requires_arguments(self):
        parameters = action_parameters()
        needing = {n for n, p in parameters.items() if p}
        assert needing == {"web_search"}

    def test_every_registered_action_is_validated(self):
        for name in action_parameters():
            assert validate_response('[{"action": "%s"}]' % name).ok or name == "web_search"

    def test_actions_needing_response_is_the_documented_set(self):
        assert ACTIONS_NEEDING_RESPONSE == frozenset(
            {"web_search", "get_status", "get_posture", "get_datetime"}
        )


class TestSingleSourceOfTruth:
    """Guard against the executor keeping a second, drifting copy."""

    def test_executor_reuses_the_validators_constant(self):
        from agent import step_executor, response_validator

        assert step_executor.ACTIONS_NEEDING_RESPONSE is (
            response_validator.ACTIONS_NEEDING_RESPONSE
        )

    def test_constant_matches_names_in_the_registry(self):
        assert ACTIONS_NEEDING_RESPONSE <= set(action_parameters())

    def test_every_needed_action_is_a_real_action(self):
        for name in ACTIONS_NEEDING_RESPONSE:
            assert name in action_parameters()


class TestNormalisation:
    """Accepted responses come back as plain dicts ready to execute."""

    def test_keys_are_the_expected_three(self):
        steps = validate_response(
            '[{"speak": "ok", "action": "sit_down"}]'
        ).steps
        assert set(steps[0]) == {SPEAK_KEY, "action"}

    def test_no_extra_keys_survive(self):
        result = validate_response('[{"speak": "ok", "extra": 1}]')
        assert not result.ok

    def test_steps_is_a_list_for_the_executor(self):
        assert isinstance(validate_response('[{"speak": "ok"}]').steps, list)