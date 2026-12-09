"""LLM conversation manager using OpenAI-compatible API."""

import logging
import time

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
        self.context: list[dict[str, str]] = [{"role": "system", "content": system_msg}]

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

    def generate_response(self) -> str:
        """Generate a response from the LLM with retry.

        Returns:
            The generated response text, or empty string on error or truncation.
        """
        for attempt in range(MAX_RETRIES):
            try:
                completion = self.client.chat.completions.create(
                    model=self.model,
                    messages=self.context,
                    max_tokens=MAX_TOKENS,
                    stream=False,
                )
                if not completion.choices:
                    logger.error("LLM returned no choices")
                    return ""
                choice = completion.choices[0]
                text: str = choice.message.content or ""

                if getattr(choice, "finish_reason", None) == TRUNCATED_FINISH_REASON:
                    # Returning a cut-off answer would let the caller speak a
                    # half-sentence and would put it in the context as history,
                    # where the model then builds on its own fragment. Report
                    # the whole thing: log_preview truncates to 200 chars, which
                    # is precisely how this failure stayed invisible.
                    logger.error("LLM response truncated: %r", text)
                    return ""

                if text:
                    self.context.append({"role": "assistant", "content": text})
                    self._trim_context()
                return text
            except APIError as e:
                if attempt < MAX_RETRIES - 1:
                    delay = BASE_DELAY * (2 ** attempt)
                    logger.warning(
                        "LLM error (attempt %d/%d), retrying in %.1fs: %s",
                        attempt + 1, MAX_RETRIES, delay, e,
                    )
                    time.sleep(delay)
                else:
                    logger.error("LLM error after %d attempts: %s", MAX_RETRIES, e)
                    return ""
