"""Fakes for the third-party clients the agent talks to.

These exist so the tests never need a live llama.cpp, whisper.cpp or robot.
"""

from dataclasses import dataclass, field
from typing import Any, Iterable


class FakeMessage:
    """Mimics ``openai.types.chat.ChatCompletionMessage``."""

    def __init__(self, content: str | None = "") -> None:
        self.content = content
        self.role = "assistant"


class FakeChoice:
    """Mimics ``openai.types.chat.ChatCompletionChoice``."""

    def __init__(self, content: str | None = "", finish_reason: str | None = "stop"):
        self.message = FakeMessage(content)
        self.finish_reason = finish_reason


@dataclass
class FakeCompletion:
    """Mimics ``openai.types.chat.ChatCompletion``."""

    choices: list[FakeChoice] = field(default_factory=lambda: [FakeChoice("ok")])
    model: str = "fake"


class FakeCompletions:
    """Mimics ``client.chat.completions`` with scripted or callable responses.

    ``script`` items are returned in order. An item that is an exception is
    raised, which is how retry behaviour is tested. The last item is reused
    once the script runs out, so a script of one entry answers every call.
    """

    def __init__(self, script: Iterable[Any] | None = None) -> None:
        # None means "answer every call the same way". An empty list means the
        # script is exhausted, which must be loud rather than silently reused.
        self._script = list(script) if script is not None else [FakeCompletion()]
        self._calls: list[dict[str, Any]] = []

    @property
    def calls(self) -> list[dict[str, Any]]:
        """Keyword arguments of every ``create`` call, in order."""
        return self._calls

    def create(self, **kwargs: Any) -> Any:
        self._calls.append(kwargs)
        if not self._script:
            raise RuntimeError(
                "fake script exhausted: the test asked for more completions "
                "than it scripted"
            )
        if len(self._script) > 1:
            outcome = self._script.pop(0)
        else:
            outcome = self._script[0]
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(**kwargs)
        return outcome


class FakeOpenAIClient:
    """Duck-typed stand-in for ``openai.OpenAI``."""

    def __init__(self, script: Iterable[Any] | None = None) -> None:
        self.chat = type("Chat", (), {})()
        self.chat.completions = FakeCompletions(script)


class RecordingRobot:
    """Records what the robot was asked to do; performs no hardware I/O."""

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.executed: list[tuple[str, dict]] = []
        self.eyes: list[str | None] = []
        self.action_results: dict[str, str] = {}

    def speak(self, text: str) -> None:
        self.spoken.append(text)

    def set_eyes(self, mode: str | None) -> None:
        self.eyes.append(mode)

    def execute_action(self, name: str, *args: Any, **kwargs: Any) -> str:
        self.executed.append((name, kwargs))
        return self.action_results.get(name, f"did {name}")