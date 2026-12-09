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

logger = logging.getLogger(__name__)

TOOL_TIMEOUT: int = 30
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
        """Turn off eyes and speak text."""
        self.robot.set_eyes(None)
        self.robot.speak(text)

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

    def _respond(self, response: str) -> None:
        """Validate a model response and speak at least one thing from it.

        Args:
            response: Raw text from the model.
        """
        if not response:
            logger.error("Empty LLM response, speaking fallback")
            self._speak(FALLBACK_SPEECH)
            return
        result = validate_response(response)
        if result.ok and result.steps:
            self._speak_first(result.steps)
            return
        self._speak_fallback(response)

    def _run_followup(self, action_results: list[str]) -> None:
        """Generate a follow-up response from the LLM and speak it inline.

        Used when an ACTIONS_NEEDING_RESPONSE action runs, so the spoken
        answer happens at the right point in the step sequence.

        Args:
            action_results: Results from actions just executed.
        """
        self.llm.add_user_message("\n".join(action_results))
        logger.info("Action results in context: %s", action_results)
        self.robot.set_eyes("thinking")
        self._respond(self.llm.generate_response())

    def execute(self, raw: str) -> None:
        """Validate the model's steps and execute them in order.

        Steps are {"speak": "text"} or {"action": "name", "args": {...}}.
        For ACTIONS_NEEDING_RESPONSE: executes inline, then immediately runs
        a follow-up LLM call and speaks its answer. Subsequent steps continue
        from there, preserving the order requested by the user.

        A turn that ran an action but said nothing is not left silent: the
        results are answered by a follow-up call, because a robot that merely
        moves is indistinguishable from one that did not hear the request.

        Args:
            raw: Raw LLM response text containing steps.
        """
        result = validate_response(raw)
        if not result.ok or not result.steps:
            self._speak_fallback(raw)
            return

        action_results: list[str] = []
        spoke = False

        for step in result.steps:
            if ACTION_KEY in step:
                action_name: str = step[ACTION_KEY]
                action_args: dict = step.get(ARGS_KEY, {})
                action_result = self._execute_action(action_name, action_args)
                self.robot.set_eyes(None)

                action_results.append(f"[Result: {action_result}]")
                if action_name in ACTIONS_NEEDING_RESPONSE:
                    self._run_followup(action_results)
                    action_results.clear()
                    spoke = True
                    continue

            if SPEAK_KEY in step:
                self._speak(step[SPEAK_KEY])
                spoke = True

        if action_results:
            if spoke:
                # Something was said; the result still informs the next turn.
                self.llm.add_user_message("\n".join(action_results))
            else:
                self._run_followup(action_results)
