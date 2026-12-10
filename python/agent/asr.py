"""Speech recognition using local whisper.cpp HTTP server."""

import logging
import os
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

# whisper.cpp transcribes a full utterance; give it room on a cold model load
REQUEST_TIMEOUT_S: float = 60.0


@dataclass(frozen=True)
class Transcription:
    """One utterance, with the language it was spoken in.

    Attributes:
        text: Recognised text. Empty when nothing usable came back.
        language: Language detected by whisper (e.g. "polish", "english").
            Empty when the server did not report one.
        confidence: Whisper's own probability for that detection, 0.0 to 1.0.
            Used by the caller to avoid switching languages on a noisy guess.
    """

    text: str = ""
    language: str = ""
    confidence: float = 0.0


class WhisperASR:
    """Speech recognition using a local whisper.cpp HTTP server."""

    def __init__(
        self,
        whisper_url: str,
        local_wav_path: str,
        client: httpx.Client | None = None,
        language: str = "auto",
    ) -> None:
        """Initialize the Whisper ASR client.

        Args:
            whisper_url: Base URL of the whisper.cpp server (e.g. http://127.0.0.1:8080).
            local_wav_path: Local path where the WAV audio file is stored.
            client: Pre-built HTTP client to use instead of the default one.
                Lets tests substitute an httpx.MockTransport rather than a live
                whisper.cpp server.
            language: Language hint sent to whisper. "auto" lets whisper detect
                the language and report it back with the transcription.
        """
        if not whisper_url:
            raise ValueError("whisper_url cannot be empty")

        self.whisper_url = whisper_url.rstrip("/")
        self.local_wav_path = local_wav_path
        self.language = language
        self._client = (
            client if client is not None else httpx.Client(timeout=REQUEST_TIMEOUT_S)
        )

    def close(self) -> None:
        """Release the underlying HTTP connection pool."""
        self._client.close()

    def _cleanup(self) -> None:
        """Safely remove the local WAV file if it exists."""
        try:
            if os.path.exists(self.local_wav_path):
                os.remove(self.local_wav_path)
        except OSError as e:
            logger.warning("Could not remove WAV file: %s", e)

    def transcribe_audio(self) -> Transcription:
        """Send the audio file to whisper.cpp and return text plus language.

        Returns:
            A Transcription. Its text is empty on any failure, so callers can
            use one check for both "nothing heard" and "request failed".
        """
        if not os.path.exists(self.local_wav_path):
            logger.error("WAV file not found: %s", self.local_wav_path)
            return Transcription()

        url = f"{self.whisper_url}/inference"
        try:
            with open(self.local_wav_path, "rb") as f:
                response = self._client.post(
                    url,
                    files={"file": ("capture.wav", f, "audio/wav")},
                    data={
                        "temperature": "0.0",
                        "temperature_inc": "0.2",
                        # verbose_json is the only format that also reports the
                        # detected language; plain json returns just {"text"}.
                        "response_format": "verbose_json",
                        "language": self.language,
                    },
                )
            response.raise_for_status()
            data = response.json()
            return Transcription(
                text=data.get("text", "").strip(),
                language=(data.get("detected_language") or "").lower(),
                confidence=float(data.get("detected_language_probability") or 0.0),
            )
        except httpx.HTTPError as e:
            logger.error("whisper.cpp request failed: %s", e)
            return Transcription()
        except (ValueError, KeyError, TypeError) as e:
            logger.error("Failed to parse whisper.cpp response: %s", e)
            return Transcription()
        finally:
            self._cleanup()
