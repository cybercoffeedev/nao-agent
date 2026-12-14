"""Semantic validation of the LLM's step list.

The model is constrained by prompting only, so it can return anything at all.
This module is the semantic safety net that turns "the model returned syf" into
a specific, correctable report: which step was wrong, and why.

It is deliberately free of robot and network dependencies — the action registry
is plain metadata — so the rules are unit-testable without a NAO, a GPU or a
network.
"""

import inspect
import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from robot.actions import ACTION_DESCRIPTIONS, RobotActions
from robot.language import has_foreign_script

logger = logging.getLogger(__name__)

SPEAK_KEY = "speak"
ACTION_KEY = "action"
ARGS_KEY = "args"

# The only keys a step may carry. Anything else means the model invented a field.
_ALLOWED_KEYS: frozenset[str] = frozenset({SPEAK_KEY, ACTION_KEY, ARGS_KEY})

# Actions whose result the model must answer with in the same turn, rather than
# letting it land in the context for the next one.
ACTIONS_NEEDING_RESPONSE: frozenset[str] = frozenset(
    {"web_search", "get_status", "get_posture", "get_datetime"}
)


@dataclass(frozen=True)
class Violation:
    """One reason a response cannot be executed."""

    reason: str
    step_index: int | None = None

    def __str__(self) -> str:
        where = f"step {self.step_index}" if self.step_index is not None else "response"
        return f"{where}: {self.reason}"


@dataclass(frozen=True)
class ValidationResult:
    """Outcome of validating a raw LLM response."""

    steps: list[dict[str, Any]] | None
    violations: tuple[Violation, ...] = ()

    @property
    def ok(self) -> bool:
        """True when the response can be executed as-is."""
        return not self.violations and self.steps is not None

    @property
    def feedback(self) -> str:
        """Correction text for a retry, suitable as a message to the model."""
        if self.ok:
            return ""
        return "Your last answer was rejected: " + "; ".join(
            str(v) for v in self.violations
        )


@lru_cache(maxsize=1)
def action_parameters() -> dict[str, tuple[str, ...]]:
    """Map each action name to its required parameter names.

    Read from the registry so that adding an ``@action`` method automatically
    teaches the validator about it, with no second list to keep in sync.
    """
    parameters: dict[str, tuple[str, ...]] = {}
    for name in ACTION_DESCRIPTIONS:
        signature = inspect.signature(getattr(RobotActions, name))
        parameters[name] = tuple(
            p.name
            for p in signature.parameters.values()
            if p.name != "self" and p.default is inspect.Parameter.empty
        )
    return parameters


def validate_response(
    raw: str, *, allow_speak_before_search: bool = False, language: str = ""
) -> ValidationResult:
    """Check a raw LLM response against the step format.

    Args:
        raw: Raw text returned by the model.
        allow_speak_before_search: Relax the positional rule. Must be true for
            the follow-up that runs after an action result: at that point
            "nothing useful found, searching again" is legitimate, and rejecting
            it makes the model search again and again instead of answering.
        language: Language the answer is supposed to be in, as reported by ASR.
            When set, a step whose text contains CJK, Hangul or Cyrillic script
            in a Latin-script language is rejected, which is how the model
            collapsing into Chinese mid-sentence is caught. Empty disables the
            check, so a caller without language information is unaffected.

    Returns:
        ValidationResult with parsed steps when usable, plus every violation
        found. Violations are collected, not raised, so the caller can hand the
        complete list back to the model in one retry.
    """
    if not raw or not raw.strip():
        return ValidationResult(None, (Violation("the response is empty"),))

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        return ValidationResult(None, (Violation(f"not valid JSON ({e.msg})"),))

    if not isinstance(parsed, list):
        return ValidationResult(
            None,
            (
                Violation(
                    f"expected a JSON array, got {type(parsed).__name__}"
                ),
            ),
        )

    if not parsed:
        return ValidationResult(
            None,
            (
                Violation(
                    "the JSON array is empty; it must contain at least one step"
                ),
            ),
        )

    violations: list[Violation] = []
    steps: list[dict[str, Any]] = []
    first_answer_action: int | None = None

    for index, step in enumerate(parsed):
        if isinstance(step, dict) and step.get(ACTION_KEY) in ACTIONS_NEEDING_RESPONSE:
            first_answer_action = index

        step_violations, clean = _validate_step(step, index, language)
        violations.extend(step_violations)
        if clean is not None:
            steps.append(clean)

    if first_answer_action is not None and not allow_speak_before_search:
        violations.extend(_check_no_speech_before_search(parsed, first_answer_action))

    if violations:
        return ValidationResult(None, tuple(violations))

    return ValidationResult(steps)


def _validate_step(step: Any, index: int, language: str = "") -> tuple[list[Violation], dict | None]:
    """Validate one step, returning its violations and a cleaned copy.

    Args:
        step: The step object from the response array.
        index: Position in the array, used in the violation message.
        language: Expected language of the spoken text; empty disables the
            foreign-script check.
    """
    if not isinstance(step, dict):
        return (
            [Violation(f"expected an object, got {type(step).__name__}", index)],
            None,
        )

    violations: list[Violation] = []

    unknown = set(step) - _ALLOWED_KEYS
    if unknown:
        violations.append(
            Violation(f"unknown key(s): {', '.join(sorted(unknown))}", index)
        )

    has_speak = SPEAK_KEY in step
    has_action = ACTION_KEY in step
    if not has_speak and not has_action:
        violations.append(Violation(f"neither '{SPEAK_KEY}' nor '{ACTION_KEY}'", index))
        return violations, None

    clean: dict[str, Any] = {}

    if has_speak:
        text = step[SPEAK_KEY]
        if not isinstance(text, str) or not text.strip():
            violations.append(Violation(f"'{SPEAK_KEY}' must be a non-empty string", index))
        else:
            clean[SPEAK_KEY] = text
            if language and has_foreign_script(text, language):
                violations.append(
                    Violation(
                        f"the text is not in {language}; it contains script from "
                        "another language. Answer in one language only.",
                        index,
                    )
                )

    if has_action:
        name = step[ACTION_KEY]
        if not isinstance(name, str):
            violations.append(Violation(f"'{ACTION_KEY}' must be a string", index))
        elif name not in ACTION_DESCRIPTIONS:
            violations.append(
                Violation(
                    f"unknown action '{name}'; available: "
                    f"{', '.join(sorted(ACTION_DESCRIPTIONS))}",
                    index,
                )
            )
        else:
            clean[ACTION_KEY] = name
            clean.update(_validate_args(name, step.get(ARGS_KEY), index, violations))

    return violations, (None if violations else clean)


def _validate_args(
    action_name: str,
    args: Any,
    index: int,
    violations: list[Violation],
) -> dict[str, Any]:
    """Validate the ``args`` object against the action's real signature."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        violations.append(Violation(f"'{ARGS_KEY}' must be an object", index))
        return {}

    expected = action_parameters().get(action_name, ())
    extra = set(args) - set(expected)
    if extra:
        violations.append(
            Violation(
                f"{action_name}() takes no such parameter(s): "
                f"{', '.join(sorted(extra))}",
                index,
            )
        )
    missing = set(expected) - set(args)
    if missing:
        violations.append(
            Violation(
                f"{action_name}() is missing required parameter(s): "
                f"{', '.join(sorted(missing))}",
                index,
            )
        )
    # Keep only parameters the action actually declares, and drop the key
    # entirely for actions that take none, so a normalised step stays minimal.
    kept = {k: args[k] for k in expected if k in args}
    return {ARGS_KEY: kept} if kept else {}


def _check_no_speech_before_search(
    parsed: list[Any], first_answer_action: int
) -> list[Violation]:
    """Flag speech that precedes an action needing a response.

    At that point the model has no data yet, so anything it says is a guess —
    which is how "I don't know" followed by a search and then the correct
    answer happened. This rule is purely positional: no language heuristics,
    so it cannot false-positive on legitimate wording.
    """
    violations: list[Violation] = []
    for index in range(first_answer_action):
        step = parsed[index]
        if isinstance(step, dict) and SPEAK_KEY in step:
            violations.append(
                Violation(
                    "speaks before the search runs; the model has no data yet, "
                    "so it can only guess. Search first, then speak.",
                    index,
                )
            )
    return violations