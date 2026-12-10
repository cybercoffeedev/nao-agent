"""Step executor - executes parsed action steps."""

import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError

from .llm import LLMManager
from .response_validator import (
    ACTIONS_NEEDING_RESPONSE,
    ACTION_KEY,
    ARGS_KEY,
    SPEAK_KEY,
    validate_response,
)
from robot import Robot
from robot.language import tts_language

logger = logging.getLogger(__name__)

TOOL_TIMEOUT: int = 30
# Hard cap on follow-up calls per turn. A follow-up that produces another
# action needing a response would otherwise search again and again, so the turn
# has to be able to end without the answer.
MAX_FOLLOWUPS: int = 2
# ACTIONS_NEEDING_RESPONSE is re-exported here for the executor below; the single
# source of truth is response_validator, which must agree with the registry.
# Spoken when the model produced nothing usable. The robot must say something:
# silence reads as "the robot did not hear me", which is worse.
FALLBACK_SPEECH: str = "Przepraszam, tym razem nie potrafię odpowiedzieć."


class StepExecutor:
    """Executes parsed action steps from LLM responses."""

    def __init__(self, robot: Robot, llm: LLMManager) -> None:
        """Initialize step executor.

        Args:
            robot: Robot instance for executing actions.
            llm: Language model manager.
        """
        self.robot = robot
        self.llm = llm
        self._executor = ThreadPoolExecutor(max_workers=1)
        # Reset at the start of every turn; a bounded number of follow-ups is
        # what keeps a turn from looping forever.
        self._followups = 0
        self._language = ""

    def shutdown(self) -> None:
        """Shut down the thread pool."""
        self._executor.shutdown(wait=True)

    def _execute_action(self, action_name: str, action_args: dict) -> str:
        """Execute a single action with timeout.

        Args:
            action_name: Name of the action to execute.
            action_args: Arguments to pass to the action.

        Returns:
            Action result string.
        """
        logger.info("Executing: %s %s", action_name, action_args or "")
        future = self._executor.submit(
            self.robot.execute_action, action_name, **action_args
        )
        try:
            return future.result(timeout=TOOL_TIMEOUT)
        except FuturesTimeoutError:
            logger.warning("Timeout after %ds for %s", TOOL_TIMEOUT, action_name)
            return f"Timeout after {TOOL_TIMEOUT}s"
        except Exception as e:
            logger.error("Error: %s", e)
            return f"Error: {e}"

    def _speak(self, text: str) -> None:
        """Turn off eyes and speak text in the turn's language."""
        self.robot.set_eyes(None)
        self.robot.speak(text, tts_language(self._language))

    def _speak_first(self, steps: list[dict]) -> None:
        """Speak the first speak step found.

        Args:
            steps: Already validated steps, so the key is known to be present.
        """
        for step in steps:
            if SPEAK_KEY in step:
                self._speak(step[SPEAK_KEY])
                return

    def _speak_fallback(self, raw: str) -> None:
        """Log an unusable response and speak a fixed line instead.

        The previous behaviour scraped text out of the fragment with a regex
        and said that, which deleted bracketed content and stripped the
        punctuation out of Polish sentences. An unusable answer now gets a
        fixed line and a full log entry, so the failure is diagnosable rather
        than audible.

        Args:
            raw: Raw LLM response text, logged in full rather than trimmed.
        """
        logger.error("Unusable LLM response, speaking fallback: %r", raw)
        self._speak(FALLBACK_SPEECH)

    def _respond(self, response: str, *, allow_speak_before_search: bool = False) -> bool:
        """Validate a model response and speak the first thing it says.

        Args:
            response: Raw text from the model.
            allow_speak_before_search: True for the follow-up after an action
                result, where "nothing useful found, searching again" is
                legitimate rather than a guess.

        Returns:
            True when something was spoken.
        """
        if not response:
            logger.error("Empty LLM response")
            return False
        result = validate_response(
            response, allow_speak_before_search=allow_speak_before_search
        )
        if result.ok and result.steps:
            self._speak_first(result.steps)
            return True
        logger.error("Unusable LLM response: %r", response)
        return False

    def _can_follow_up(self) -> bool:
        """Report whether another follow-up is allowed, logging when not.

        A follow-up answer that itself contains an action needing a response
        would search again and again, so the recursion has to be able to end
        without the answer.
        """
        if self._followups >= MAX_FOLLOWUPS:
            logger.warning(
                "Follow-up limit of %d reached; running no more of the plan",
                MAX_FOLLOWUPS,
            )
            return False
        self._followups += 1
        return True

    def _run_followup(self, action_results: list[str]) -> bool:
        """Answer the results of an action with a follow-up response.

        Used when an ACTIONS_NEEDING_RESPONSE action runs, so the spoken answer
        happens at the right point in the step sequence. The follow-up runs the
        same steps as the answer that produced it, so a "search again" in the
        follow-up is a real search rather than a silently dropped one.

        Args:
            action_results: Results from actions just executed.

        Returns:
            True when something was spoken.
        """
        if not self._can_follow_up():
            return False
        self.llm.add_user_message("\n".join(action_results))
        logger.info("Action results in context: %s", action_results)
        self.robot.set_eyes("thinking")
        return self._run_steps(
            self.llm.generate_response(allow_speak_before_search=True),
            allow_speak_before_search=True,
        )

    def execute(self, raw: str, *, language: str = "") -> None:
        """Validate the model's steps and execute them in order.

        Steps are {"speak": "text"} or {"action": "name", "args": {...}}.
        For ACTIONS_NEEDING_RESPONSE: executes inline, then immediately runs
        a follow-up LLM call and answers with its result. Subsequent steps
        continue from there, preserving the order requested by the user.

        A turn that ran an action but said nothing is not left silent: the
        results are answered by a follow-up call, because a robot that merely
        moves is indistinguishable from one that did not hear the request. The
        apology for a failed turn is spoken last, never between the steps, so
        it does not precede a "where is what you searched for" that follows.

        Args:
            raw: Raw LLM response text containing steps.
            language: Language reported by ASR for this turn. The TTS voice and
                the validator's script check both follow it.
        """
        self._followups = 0
        self._language = language
        if not self._run_steps(raw):
            self._speak(FALLBACK_SPEECH)

    def _run_steps(self, raw: str, *, allow_speak_before_search: bool = False) -> bool:
        """Execute one validated response and report whether it said anything.

        Args:
            raw: Raw model response text for this level of the turn.
            allow_speak_before_search: True deep in the turn, where the model
                has already produced a result and may legitimately say it found
                nothing useful before searching again.

        Returns:
            True when something was spoken at this level.
        """
        result = validate_response(
            raw,
            allow_speak_before_search=allow_speak_before_search,
            language=self._language,
        )
        if not result.ok or not result.steps:
            # No apology here: an apology belongs at the end of the turn, once.
            logger.error("Unusable LLM response, skipping these steps: %r", raw)
            return False

        spoke = False
        action_results: list[str] = []

        for step in result.steps:
            if ACTION_KEY in step:
                action_name: str = step[ACTION_KEY]
                action_args: dict = step.get(ARGS_KEY, {})
                action_result = self._execute_action(action_name, action_args)
                self.robot.set_eyes(None)

                action_results.append(f"[Result: {action_result}]")
                if action_name in ACTIONS_NEEDING_RESPONSE:
                    if self._run_followup(action_results):
                        spoke = True
                    action_results.clear()
                    continue

            if SPEAK_KEY in step:
                self._speak(step[SPEAK_KEY])
                spoke = True

        if action_results:
            if spoke:
                # Something was said; the result still informs the next turn.
                self.llm.add_user_message("\n".join(action_results))
            else:
                spoke = self._run_followup(action_results)

        return spoke
