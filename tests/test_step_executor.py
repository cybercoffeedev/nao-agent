"""Tests for StepExecutor against a recording robot and a fake LLM."""

from agent.llm import LLMManager

from fakes import FakeCompletion, FakeChoice, FakeOpenAIClient, RecordingRobot
from agent.step_executor import ACTIONS_NEEDING_RESPONSE, FALLBACK_SPEECH, StepExecutor


def make_executor(responses):
    """Wire StepExecutor to a RecordingRobot and a scripted fake LLM."""
    robot = RecordingRobot()
    llm = LLMManager(
        model="m", system_msg="s", client=FakeOpenAIClient(list(responses))
    )
    return StepExecutor(robot, llm), robot, llm


def execution_of(raw_text, responses=()):
    """Run one turn and return everything the robot was asked to do."""
    executor, robot, _ = make_executor(responses)
    executor.execute(raw_text)
    return robot


class TestSpeaking:
    """speak steps are spoken, in the order the model gave them."""

    def test_single_speak(self):
        robot = execution_of('[{"speak": "Cześć!"}]')
        assert robot.spoken == ["Cześć!"]

    def test_first_speak_wins_when_several(self):
        robot = execution_of('[{"speak": "raz"}, {"speak": "dwa"}]')
        assert robot.spoken == ["raz", "dwa"]

    def test_eyes_are_cleared_before_speaking(self):
        robot = execution_of('[{"speak": "Cześć!"}]')
        assert robot.eyes[-1] is None


class TestUnusableResponses:
    """When nothing usable comes back, the robot still says something."""

    def test_empty_response_speaks_fallback(self):
        # This is what a truncated answer now yields from generate_response.
        robot = execution_of("")
        assert robot.spoken == [FALLBACK_SPEECH]

    def test_whitespace_response_speaks_fallback(self):
        robot = execution_of("   \n  ")
        assert robot.spoken == [FALLBACK_SPEECH]

    def test_empty_response_runs_no_action(self):
        robot = execution_of("")
        assert robot.executed == []

    def test_fallback_is_spoken_in_polish(self):
        assert FALLBACK_SPEECH[0].isupper() and len(FALLBACK_SPEECH) < 60


class TestActions:
    """Actions are dispatched to the robot with their arguments."""

    def test_action_is_executed(self):
        # The action needs no answer itself, but the turn must still say
        # something, so a follow-up runs after it.
        robot = execution_of(
            '[{"action": "wave_right_hand"}]',
            responses=[FakeCompletion(choices=[FakeChoice('[{"speak": "Macha!"}]')])],
        )
        assert robot.executed == [("wave_right_hand", {})]

    def test_action_args_are_forwarded(self):
        # web_search needs a response, so the turn continues with a follow-up.
        robot = execution_of(
            '[{"action": "web_search", "args": {"query": "nao"}}]',
            responses=[FakeCompletion(choices=[FakeChoice('[{"speak": "Oto wynik."}]')])],
        )
        assert robot.executed == [("web_search", {"query": "nao"})]
        assert robot.spoken == ["Oto wynik."]

    def test_action_runs_before_the_paired_speak(self):
        robot = execution_of('[{"action": "sit_down", "speak": "Siadam."}]')
        assert robot.executed == [("sit_down", {})]
        assert robot.spoken == ["Siadam."]

    def test_unknown_action_never_reaches_the_robot(self):
        # The validator rejects names that are not in the registry, so a
        # hallucinated action is caught before the robot is asked for it.
        robot = execution_of('[{"action": "fly_away"}]')
        assert robot.executed == []
        assert robot.spoken == [FALLBACK_SPEECH]


class TestResultNeedingResponse:
    """web_search answers inline, from the model, not from the raw result."""

    def test_result_is_sent_back_to_the_model(self):
        executor, robot, llm = make_executor(
            [FakeCompletion(choices=[FakeChoice('[{"speak": "gotowe"}]')])]
        )
        executor.execute('[{"action": "web_search", "args": {"query": "nao"}}]')
        assert robot.executed == [("web_search", {"query": "nao"})]
        assert robot.spoken == ["gotowe"]
        user_msgs = [m for m in llm.context if m["role"] == "user"]
        assert user_msgs
        assert "[Result:" in user_msgs[0]["content"]

    def test_speak_before_search_is_rejected(self):
        # The log's behaviour: the model hedges and then searches in the same
        # breath. Both steps are dropped rather than saying the hedge aloud
        # and then answering correctly one message later.
        robot = execution_of(
            '[{"speak": "Nie wiem, co to jest."}, '
            '{"action": "web_search", "args": {"query": "q"}}]'
        )
        assert robot.spoken == [FALLBACK_SPEECH]
        assert robot.executed == []

    def test_search_then_speak_is_accepted(self):
        robot = execution_of(
            '[{"action": "web_search", "args": {"query": "q"}}, {"speak": "Sprawdziłem."}]',
            responses=[FakeCompletion(choices=[FakeChoice('[{"speak": "Gotowe."}]')])],
        )
        # The follow-up is answered inline at the point the search ran, so the
        # answer comes before the step that follows it.
        assert robot.executed == [("web_search", {"query": "q"})]
        assert robot.spoken == ["Gotowe.", "Sprawdziłem."]

    def test_thinking_eyes_are_set_during_follow_up(self):
        executor, robot, _ = make_executor(
            [FakeCompletion(choices=[FakeChoice('[{"speak": "x"}]')])]
        )
        executor.execute('[{"action": "web_search", "args": {"query": "q"}}]')
        assert "thinking" in robot.eyes


class TestActionResultBookkeeping:
    """Non-answer actions leave their result in context for the next turn."""

    def test_result_reaches_context_without_a_second_call(self):
        executor, robot, llm = make_executor(
            [FakeCompletion(choices=[FakeChoice('[{"speak": "Siadam."}]')])]
        )
        executor.execute('[{"action": "sit_down", "speak": "Siadam."}]')
        assert [m for m in llm.context if m["role"] == "user"]
        assert robot.executed == [("sit_down", {})]


class TestNeverSilent:
    """A turn that ran an action must still say something.

    A robot that just moves is indistinguishable from one that did not hear
    the request, so the leftover result is answered with a follow-up call
    rather than being left for the next turn.
    """

    def test_action_without_speak_is_answered(self):
        robot = execution_of(
            '[{"action": "sit_down"}]',
            responses=[FakeCompletion(choices=[FakeChoice('[{"speak": "Siadam."}]')])],
        )
        assert robot.executed == [("sit_down", {})]
        assert robot.spoken == ["Siadam."]

    def test_action_without_speak_does_not_fall_back_quietly(self):
        # Before the fix the result went into context and nothing was spoken.
        robot = execution_of(
            '[{"action": "stand_up"}]',
            responses=[FakeCompletion(choices=[FakeChoice('[{"speak": "Wstałem."}]')])],
        )
        assert robot.spoken == ["Wstałem."]

    def test_paired_speak_costs_no_extra_call(self):
        executor, robot, llm = make_executor([])
        before = len(llm.client.chat.completions.calls)
        executor.execute('[{"action": "sit_down", "speak": "Siadam."}]')
        assert len(llm.client.chat.completions.calls) == before
        assert robot.spoken == ["Siadam."]

    def test_pure_speak_turn_makes_no_extra_call(self):
        executor, robot, llm = make_executor([])
        before = len(llm.client.chat.completions.calls)
        executor.execute('[{"speak": "Cześć!"}]')
        assert len(llm.client.chat.completions.calls) == before
        assert robot.spoken == ["Cześć!"]

    def test_result_still_reaches_the_context(self):
        executor, _, llm = make_executor(
            [FakeCompletion(choices=[FakeChoice('[{"speak": "Siadam."}]')])]
        )
        executor.execute('[{"action": "sit_down"}]')
        users = [m for m in llm.context if m["role"] == "user"]
        assert any("[Result:" in m["content"] for m in users)

    def test_empty_answer_to_the_follow_up_speaks_the_fallback(self):
        robot = execution_of(
            '[{"action": "sit_down"}]',
            responses=[FakeCompletion(choices=[FakeChoice("", "stop")])],
        )
        assert robot.spoken == [FALLBACK_SPEECH]


def test_actions_needing_response_is_exactly_the_documented_set():
    assert ACTIONS_NEEDING_RESPONSE == frozenset(
        {"web_search", "get_status", "get_posture"}
    )


class TestUnusableResponsesAreNotScraped:
    """Unusable text gets the fallback line, never regex-salvaged speech.

    clean_for_tts used to strip JSON fragments out of whatever the model said
    and the robot said that. It deleted bracketed content outright and removed
    punctuation from Polish sentences ("Oto odpowiedź:" -> "Oto odpowiedź").
    """

    GARBAGE = [
        "Cześć, jestem robotem i chętnie z Tobą pogadam.",
        'Oto odpowiedź: bateria 82%, temperatura CPU 41.5°C.',
        "Mam na imię NAO [i jestem robotem] {tak}.",
        '{"speak": "Cześć!"}',          # object, not the required array
        "[]",                            # empty array
        '[{"speak": 42}]',               # wrong type
        '[{"action": "nope"}]',          # unknown action
        '[{"speak": "ok"}, {"bogus": 1}]',  # invented key
    ]

    def test_garbage_gets_the_fallback_line(self):
        for text in self.GARBAGE:
            robot = execution_of(text)
            assert robot.spoken == [FALLBACK_SPEECH], text

    def test_garbage_runs_no_action(self):
        for text in self.GARBAGE:
            assert execution_of(text).executed == [], text

    def test_bracketed_content_is_not_deleted(self):
        # Regression for "Mam na imię NAO [i jestem robotem] {tak}."
        robot = execution_of("Mam na imię NAO [i jestem robotem] {tak}.")
        assert robot.spoken == [FALLBACK_SPEECH]

    def test_prose_keeping_its_punctuation_is_not_spoken(self):
        # The regex used to turn "Oto odpowiedź:" into "Oto odpowiedź" and say it.
        robot = execution_of("Oto odpowiedź: bateria 82%.")
        assert robot.spoken == [FALLBACK_SPEECH]


class TestTruncationRegression:
    """End-to-end regression taken from a real 1024-token truncation in the log.

    Before the fix this fragment was spoken as-is by clean_for_tts, which
    extracted the half-sentence with a regex, and the same fragment was kept as
    conversation history so the model built on it next turn.
    """

    # Verbatim from the log: cut mid-string, no closing bracket, no "}"
    TRUNCATED_RESPONSE = (
        '[{"speak": "Pytałeś, o co śnią roboty. Oto moja odpowiedź: Roboty nie śnią, '
        "ponieważ nie mają zdolności do snu, jak rzeczywiste stworzenia. Są one "
        "zprogramowane do wykonywania określonych zadań i nie"
    )

    def test_truncated_answer_is_not_spoken_as_a_half_sentence(self):
        robot = RecordingRobot()
        llm = LLMManager(
            model="m",
            system_msg="s",
            client=FakeOpenAIClient(
                [FakeCompletion(choices=[FakeChoice(self.TRUNCATED_RESPONSE, "length")])]
            ),
        )
        executor = StepExecutor(robot, llm)

        response = llm.generate_response()
        assert response == ""

        executor.execute(response)
        assert robot.spoken == [FALLBACK_SPEECH]

    def test_truncated_answer_does_not_pollute_the_context(self):
        llm = LLMManager(
            model="m",
            system_msg="s",
            client=FakeOpenAIClient(
                [FakeCompletion(choices=[FakeChoice(self.TRUNCATED_RESPONSE, "length")])]
            ),
        )
        llm.generate_response()
        assert [m for m in llm.context if m["role"] == "assistant"] == []

    def test_complete_answer_still_reaches_the_robot(self):
        robot = RecordingRobot()
        llm = LLMManager(
            model="m",
            system_msg="s",
            client=FakeOpenAIClient(
                [FakeCompletion(choices=[FakeChoice('[{"speak": "Cześć!"}]', "stop")])]
            ),
        )
        StepExecutor(robot, llm).execute(llm.generate_response())
        assert robot.spoken == ["Cześć!"]