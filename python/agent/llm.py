"""LLM conversation manager using OpenAI-compatible API."""

import logging
import time
from typing import Any, Callable

from openai import APIError, OpenAI

logger = logging.getLogger(__name__)

MAX_RETRIES: int = 3
BASE_DELAY: float = 1.0
# The model answers as a JSON array of steps whose "speak" strings hold Polish
# prose. 1024 tokens truncated real answers mid-sentence, and because the caller
# scraped something out of the fragment anyway, the truncation was invisible.
MAX_TOKENS: int = 2048
# finish_reason that means the answer was cut off and is unusable as-is
TRUNCATED_FINISH_REASON: str = "length"
# How many times the model is told what was wrong with its answer and re-asked.
# One extra pass is enough for the hedge-then-search case; more just doubles
# the latency of a failure.
MAX_CORRECTIONS: int = 1


def _mentions_schema_error(error: APIError) -> bool:
    """Report whether an API error is about the json_schema field.

    Args:
        error: The API error raised by the server.

    Returns:
        True when the message points at the schema parameter itself, which is
        the only failure worth degrading to free-form generation for.
    """
    message = str(error).lower()
    return "json_schema" in message or "json schema" in message or "grammar" in message

CORE_SYSTEM_PROMPT = """\
You are a voice assistant for a NAO robot. Always respond in the same language as the user.

Always respond as a JSON array of steps. Format:
[{"speak": "text"}, {"action": "name", "args": {"param": "value"}}]

Rules:
- Never use Markdown
- Always return a JSON array
- Actions without arguments do not require the "args" field
- Use "speak" to say something to the user
- Combine "action" and "speak" in the same step when the robot should do something and say something
- When action results are provided in context (marked as [Result: ...]), use ONLY that data in your response. Never generate information from your own knowledge
- If you need information you do not have, run web_search BEFORE you speak. Do not say that you do not know something and then search for it in the same answer: at that point you would be guessing, and the search will give you the answer you need.
"""


def build_system_prompt(actions: dict[str, str], user_prompt: str = "") -> str:
    """Build full system prompt from core instructions, actions and user customization.

    Args:
        actions: Mapping of action name to description.
        user_prompt: Optional user-defined prompt appended at the end.
    """
    sections = [CORE_SYSTEM_PROMPT]

    if actions:
        lines = ["Available actions:"]
        for name, desc in actions.items():
            lines.append(f"- {name} - {desc}")
        sections.append("\n".join(lines) + "\n")

    if user_prompt.strip():
        sections.append(user_prompt.strip())

    return "\n".join(sections)


class LLMManager:
    """Manages LLM conversations via an OpenAI-compatible API."""

    def __init__(
        self,
        url: str = "",
        model: str = "",
        system_msg: str = "",
        api_key: str = "",
        max_turns: int = 8,
        client: OpenAI | None = None,
        judge: Callable[[str], Any] | None = None,
        response_schema: dict | None = None,
    ) -> None:
        """Initialize LLM manager.

        Args:
            url: Base URL for the OpenAI-compatible API. Unused when ``client``
                is given.
            model: Model name to use for completions.
            system_msg: Full system prompt for the LLM.
            api_key: Optional API key for authentication.
            max_turns: Maximum number of conversation turns to keep in context.
            client: Pre-built client to use instead of building one from ``url``.
                Lets tests substitute a fake instead of touching a live server.
            judge: Callable that inspects an answer and reports whether it is
                usable, conventionally ``response_validator.validate_response``.
                Its ``.ok`` attribute decides whether the answer is kept, and
                its ``.feedback`` attribute is sent back to the model so it can
                correct itself. Without a judge every answer is accepted,
                which is the previous behaviour.
            response_schema: JSON Schema for constrained decoding, as built by
                ``response_schema.build_step_schema``. When set, it is sent to
                the server as ``json_schema`` and the server guarantees the
                answer is syntactically valid. Without it the model is free to
                return anything, which is the previous behaviour.
        """
        if not model:
            raise ValueError("model cannot be empty")

        if client is None:
            if not url:
                raise ValueError("url is required when no client is given")
            client = OpenAI(base_url=url, api_key=api_key, timeout=30.0, max_retries=0)

        self.model = model
        self.client = client
        self.max_turns = max_turns
        self._judge = judge
        self._schema = response_schema
        self._base_prompt = system_msg
        self._language = ""
        # Position to roll back to when a rejected answer is left uncorrected.
        self._mark: int = 1
        self.context: list[dict[str, str]] = [{"role": "system", "content": system_msg}]

    def set_language(self, language: str) -> None:
        """Tell the model which language to answer in for the next turns.

        Args:
            language: Language reported by ASR for the current utterance, e.g.
                "english". Rebuilds the system prompt only when it changes, so
                a whole conversation in one language costs nothing extra.
        """
        if language == self._language:
            return
        self._language = language
        self.context[0]["content"] = self._base_prompt + (
            f"\n\nThe user is speaking {language}. Respond in {language}, and "
            "never mix languages within a single answer."
        )

    def _trim_context(self) -> None:
        """Trim context to keep the most recent assistant turns."""
        assistant_count = sum(1 for m in self.context if m.get("role") == "assistant")
        if assistant_count <= self.max_turns:
            return

        target = assistant_count - self.max_turns + 1
        count = 0
        for i, msg in enumerate(self.context):
            if msg.get("role") == "assistant":
                count += 1
                if count == target:
                    cut = max(1, i - 1)
                    self.context = [self.context[0]] + self.context[cut:]
                    return

    def add_user_message(self, text: str) -> None:
        """Add a user message to the context."""
        self.context.append({"role": "user", "content": text})
        self._trim_context()

    def log_preview(self, response: str, limit: int = 200) -> None:
        """Log a preview of a non-empty response."""
        if response:
            logger.info("LLM: %s", response[:limit])

    def generate_response(self, *, allow_speak_before_search: bool = False) -> str:
        """Generate a response from the LLM, retrying and self-correcting.

        Args:
            allow_speak_before_search: Forwarded to the judge. Set it for the
                follow-up after an action result, where "nothing useful found,
                searching again" is legitimate rather than a guess.

        Returns:
            The generated response text, or empty string when nothing usable
            came back: an API failure, a truncated answer, or an answer the
            judge rejected and the model failed to fix.
        """
        for correction in range(MAX_CORRECTIONS + 1):
            requested = self._request()
            if requested is None:
                return ""
            _choice, text = requested

            if self._is_truncated(_choice, text):
                return ""

            verdict = (
                self._judge(
                    text,
                    allow_speak_before_search=allow_speak_before_search,
                    language=self._language,
                )
                if self._judge is not None
                else None
            )
            if verdict is None or verdict.ok:
                return self._accept(text)

            if correction == MAX_CORRECTIONS:
                # The correction did not arrive, so drop the failed exchange
                # rather than keeping it as conversation history.
                del self.context[self._mark:]
                logger.error(
                    "Answer rejected and not corrected after %d attempt(s): %r",
                    MAX_CORRECTIONS, text,
                )
                return ""

            # Keep the alternation intact so the model can see what it said
            # wrong, then ask for a fix. Both turns are dropped above if the
            # fix never arrives.
            self._mark = len(self.context)
            self.context.append({"role": "assistant", "content": text})
            self.context.append({"role": "user", "content": verdict.feedback})
            logger.info(
                "Answer rejected, asking for a correction: %s", verdict.feedback
            )
        return ""

    def _request(self) -> tuple[Any, str] | None:
        """Call the API with retries, returning the choice and its text.

        Returns:
            The completion choice and its text, or None when every attempt
            failed. An empty answer is reported as a choice with empty text so
            the caller can decide what an empty answer means.
        """
        for attempt in range(MAX_RETRIES):
            try:
                payload: dict[str, Any] = {
                    "model": self.model,
                    "messages": self.context,
                    "max_tokens": MAX_TOKENS,
                    "stream": False,
                }
                if self._schema is not None:
                    # The server turns this into a GBNF grammar and guarantees
                    # syntactically valid output. It must not be combined with a
                    # tools/tool_choice parameter: llama.cpp rejects that pair.
                    payload["extra_body"] = {"json_schema": self._schema}
                completion = self.client.chat.completions.create(**payload)
                if not completion.choices:
                    logger.error("LLM returned no choices")
                    return None
                choice = completion.choices[0]
                return choice, choice.message.content or ""
            except APIError as e:
                if self._schema is not None and _mentions_schema_error(e):
                    # A server that does not understand json_schema should not
                    # silently disable every answer: fall back to free-form
                    # generation for the rest of the session and say why once.
                    logger.warning(
                        "Server rejected json_schema (%s); continuing without it", e
                    )
                    self._schema = None
                    continue
                if attempt < MAX_RETRIES - 1:
                    delay = BASE_DELAY * (2 ** attempt)
                    logger.warning(
                        "LLM error (attempt %d/%d), retrying in %.1fs: %s",
                        attempt + 1, MAX_RETRIES, delay, e,
                    )
                    time.sleep(delay)
                else:
                    logger.error("LLM error after %d attempts: %s", MAX_RETRIES, e)
                    return None
        return None

    def _is_truncated(self, choice: Any, text: str) -> bool:
        """Report whether the answer was cut off, and log it in full if so.

        Returning a cut-off answer would let the caller speak a half sentence
        and would put it in the context as history, where the model then
        builds on its own fragment. Report the whole thing: log_preview
        truncates to 200 chars, which is precisely how this failure stayed
        invisible.

        Args:
            choice: Completion choice carrying ``finish_reason``.
            text: The answer text, logged in full when truncated.

        Returns:
            True when the answer must be discarded.
        """
        if getattr(choice, "finish_reason", None) == TRUNCATED_FINISH_REASON:
            logger.error("LLM response truncated: %r", text)
            return True
        return False

    def _accept(self, text: str) -> str:
        """Record an answer as history and return it."""
        if text:
            self.context.append({"role": "assistant", "content": text})
            self._trim_context()
        return text
