"""Robot agent - orchestrates speech, LLM and robot actions."""

import logging
import time

import paramiko

from .asr import WhisperASR
from .llm import LLMManager
from robot import Robot
from .speech_detector import SpeechDetector
from .step_executor import StepExecutor

logger = logging.getLogger(__name__)


class RobotAgent:
    """Orchestrates speech recognition, LLM and robot actions."""

    # Below this probability, whisper's language guess is not trusted enough to
    # switch voices mid-conversation.
    LANGUAGE_CONFIDENCE: float = 0.6

    def __init__(
        self,
        robot: Robot,
        asr: WhisperASR,
        llm: LLMManager,
        default_language: str = "polish",
    ) -> None:
        """Initialize the robot agent.

        Args:
            robot: Robot instance for controlling the NAO robot.
            asr: Speech recognition service.
            llm: Language model manager.
            default_language: Language to keep when whisper is not confident
                enough to justify a switch, and on startup.
        """
        self.robot = robot
        self.asr = asr
        self.llm = llm
        self.default_language = default_language
        self._current_language = default_language
        self.speech_detector = SpeechDetector(robot)
        self.step_executor = StepExecutor(robot, llm)

    def _pick_language(self, language: str, confidence: float) -> str:
        """Choose the language for this turn, with hysteresis.

        A single short or noisy utterance should not change the voice of a
        conversation, so the detected language is only adopted when whisper is
        reasonably confident.

        Args:
            language: Language reported by ASR, or empty.
            confidence: ASR's probability for that detection.

        Returns:
            Language name to use for this turn.
        """
        if language and confidence >= self.LANGUAGE_CONFIDENCE:
            self._current_language = language
        elif not self._current_language:
            self._current_language = self.default_language
        return self._current_language

    def run(self) -> None:
        """Main loop - listen, transcribe, generate, execute."""
        self.robot.connect()

        try:
            while True:
                try:
                    self.speech_detector.listen()
                    self.robot.download_audio()
                    self.robot.set_eyes("thinking")

                    transcription = self.asr.transcribe_audio()
                    if transcription.text:
                        language = self._pick_language(
                            transcription.language, transcription.confidence
                        )
                        logger.info(
                            "User (%s, %.0f%%): %s",
                            language,
                            transcription.confidence * 100,
                            transcription.text,
                        )
                        # One language for the whole turn: the prompt, the
                        # validator and the TTS voice all follow the ASR result.
                        self.llm.set_language(language)
                        self.llm.add_user_message(transcription.text)
                        response = self.llm.generate_response()
                        self.llm.log_preview(response)
                        self.step_executor.execute(response, language=language)
                    time.sleep(0.5 if not transcription.text else 1.0)
                except (ConnectionError, paramiko.SSHException) as e:
                    logger.warning("Connection lost, reconnecting to robot... %s", e)
                    self.robot.set_eyes(None)
                    self.robot.reconnect()
                except RuntimeError as e:
                    if self.robot.is_socket_error(e):
                        logger.warning("Socket lost, reconnecting to robot...")
                        self.robot.set_eyes(None)
                        self.robot.reconnect()
                    else:
                        raise
        except KeyboardInterrupt:
            logger.info("Shutting down...")
        finally:
            self.step_executor.shutdown()
            self.asr.close()
            self.robot.disconnect()
