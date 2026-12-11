"""Application configuration loaded from environment variables."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    """Application configuration loaded from environment variables."""

    robot_ip: str
    robot_port: int = 9559
    robot_username: str = "nao"
    robot_password: str = "nao"
    whisper_url: str = "http://whisper-server:8081"
    openai_base_url: str = "http://llama-server:8080/v1"
    openai_api_key: str = "dummy"
    model: str = "model"
    local_wav_path: str = "./capture.wav"
    ssh_port: int = 22
    # Constrained decoding: send the step schema to llama.cpp so the answer is
    # guaranteed to be syntactically valid. Off means free-form generation.
    structured_output: bool = True
    # Optional voice activity detector sensitivity (0.0–1.0). Unset keeps the
    # robot's default, so this only changes behaviour when explicitly configured.
    vad_sensitivity: float | None = None
    # Language hint sent to whisper. "auto" detects it per utterance and reports
    # it back, which is what the LLM prompt and the TTS voice follow.
    asr_language: str = "auto"
    # Language to keep when detection is not confident enough to switch, and at
    # startup. Must be a language the robot has a voice pack for.
    default_language: str = "polish"

    def __post_init__(self) -> None:
        """Validate required fields after initialization."""
        required_fields = {
            "robot_ip": self.robot_ip,
        }
        missing = [name for name, value in required_fields.items() if not value]
        if missing:
            raise ValueError(f"Required config fields are empty: {', '.join(missing)}")

    @classmethod
    def from_env(cls) -> "Config":
        robot_ip = os.environ.get("ROBOT_IP", "")
        if not robot_ip:
            raise ValueError(
                "ROBOT_IP environment variable is required. Set it in infra/.env "
                "(e.g. ROBOT_IP=192.168.1.104) or export ROBOT_IP before running."
            )

        kwargs = {}
        for env_name, field_name, transform in [
            ("ROBOT_PORT", "robot_port", int),
            ("ROBOT_USERNAME", "robot_username", str),
            ("ROBOT_PASSWORD", "robot_password", str),
            ("WHISPER_URL", "whisper_url", str),
            ("OPENAI_BASE_URL", "openai_base_url", str),
            ("OPENAI_API_KEY", "openai_api_key", str),
            ("MODEL", "model", str),
            ("SSH_PORT", "ssh_port", int),
            ("LOCAL_WAV_PATH", "local_wav_path", str),
            ("STRUCTURED_OUTPUT", "structured_output", _parse_bool),
            ("VAD_SENSITIVITY", "vad_sensitivity", _parse_sensitivity),
            ("ASR_LANGUAGE", "asr_language", str),
            ("DEFAULT_LANGUAGE", "default_language", str),
        ]:
            value = os.environ.get(env_name)
            if value is not None:
                kwargs[field_name] = transform(value)

        return cls(robot_ip=robot_ip, **kwargs)


def _parse_bool(value: str) -> bool:
    """Interpret an environment variable as a boolean.

    Args:
        value: Raw string from the environment.

    Returns:
        True for yes/1/true/on, False for no/0/false/off (case-insensitive).
    """
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_sensitivity(value: str) -> float | None:
    """Interpret an environment variable as a VAD sensitivity.

    Args:
        value: Raw string from the environment.

    Returns:
        The sensitivity as a float in [0.0, 1.0], or None when the variable is
        empty so the robot's default stays in effect.

    Raises:
        ValueError: Not a number, or outside the range NAOqi accepts.
    """
    value = value.strip()
    if not value:
        return None
    sensitivity = float(value)
    if not 0.0 <= sensitivity <= 1.0:
        raise ValueError(
            f"VAD_SENSITIVITY must be between 0.0 and 1.0, got {value}"
        )
    return sensitivity
