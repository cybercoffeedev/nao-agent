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


class RecordingService:
    """Duck-typed NAOqi service that records every call made to it.

    Unknown methods return None, which is enough for the services the agent
    uses during connect() and recording. ``getData`` reads from ``data``.
    """

    def __init__(self, name: str = "service", data: dict | None = None) -> None:
        self.name = name
        self.calls: list[tuple[str, tuple, dict]] = []
        self.data = data or {}

    def __getattr__(self, method: str):
        if method.startswith("_"):
            raise AttributeError(method)

        def _call(*args, **kwargs):
            self.calls.append((method, args, kwargs))
            if method == "getData":
                return self.data.get(args[0])
            return None

        return _call

    def called(self, method: str) -> list[tuple[str, tuple, dict]]:
        """Every call to one method name, in order."""
        return [c for c in self.calls if c[0] == method]

    def call_names(self) -> list[str]:
        """Method names in the order they were invoked."""
        return [c[0] for c in self.calls]


class FakeSession:
    """Duck-typed qi.Session returning recording services for any name."""

    def __init__(self) -> None:
        self.services: dict[str, RecordingService] = {}
        self.address: str | None = None
        self.closed = False

    def connect(self, address: str) -> None:
        self.address = address

    def service(self, name: str) -> RecordingService:
        return self.services.setdefault(name, RecordingService(name))

    def close(self) -> None:
        self.closed = True


class RecordingRobot:
    """Records what the robot was asked to do; performs no hardware I/O."""

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.languages: list[str | None] = []
        self.executed: list[tuple[str, dict]] = []
        self.eyes: list[str | None] = []
        self.voices: list[str] = []
        self.available_voices = {"Polish", "English", "German", "French",
                                "Spanish", "Italian", "Chinese", "Japanese",
                                "Korean", "Russian", "Portuguese", "Dutch",
                                "Danish", "Finnish", "Swedish"}
        self.action_results: dict[str, str] = {}

    def speak(self, text: str, language: str | None = None) -> None:
        self.spoken.append(text)
        self.languages.append(language)

    def set_eyes(self, mode: str | None) -> None:
        self.eyes.append(mode)

    def setLanguage(self, language: str) -> None:
        self.voices.append(language)

    def getAvailableLanguages(self):
        return list(self.available_voices)

    def execute_action(self, name: str, *args: Any, **kwargs: Any) -> str:
        self.executed.append((name, kwargs))
        return self.action_results.get(name, f"did {name}")