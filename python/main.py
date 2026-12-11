"""Main entry point for the NAO robot agent."""

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

from agent import RobotAgent, LLMManager, WhisperASR
from agent.llm import build_system_prompt
from agent.response_schema import build_step_schema
from agent.response_validator import validate_response
from config import Config
from robot import Robot
from robot.actions import ACTION_DESCRIPTIONS

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _candidate_prompt_paths(root: Path | None = None) -> list[Path]:
    """Locations to look for the user prompt, in priority order.

    The dev container mounts the repository at /workspace/nao-agent, where the
    file lives in infra/data. The production image mounts it at /app/data. An
    explicit SYSTEM_PROMPT_PATH environment variable always wins.

    Args:
        root: Project root to resolve relative paths against. Defaults to the
            directory containing ``python/``.

    Returns:
        Candidate paths, most specific first.
    """
    paths: list[Path] = []
    env_path = os.environ.get("SYSTEM_PROMPT_PATH")
    if env_path:
        paths.append(Path(env_path))
    root = root or PROJECT_ROOT
    paths.append(root / "infra" / "data" / "system_msg.txt")
    paths.append(root / "data" / "system_msg.txt")
    return paths


def _candidate_env_paths(root: Path | None = None) -> list[Path]:
    """Locations for the .env file, in priority order.

    Args:
        root: Project root to resolve against. Defaults to PROJECT_ROOT.

    Returns:
        The root .env first, then infra/.env, which is where this project
        actually keeps it. .env.example is deliberately never offered: it
        contains a placeholder robot address.
    """
    root = root or PROJECT_ROOT
    return [root / ".env", root / "infra" / ".env"]


def load_environment(root: Path | None = None) -> None:
    """Load environment variables from whichever .env layout is present.

    ``load_dotenv()`` only looks at the current working directory, so running
    ``python main.py`` from the repository root found nothing and
    ``Config.from_env()`` raised before the robot was ever contacted. That is
    what happens when the file is launched from an editor instead of the shell.

    The file wins over the process environment, because a devcontainer has its
    variables baked in at creation time and they go stale when infra/.env is
    edited afterwards: an exported ROBOT_IP from an old container would
    otherwise silently point the agent at a robot that no longer exists.
    """
    for path in _candidate_env_paths(root):
        if path.is_file():
            logger.info("Loading environment from %s", path)
            load_dotenv(path, override=True)
            return
    logger.warning(
        "No .env file found in %s; relying on the process environment",
        root or PROJECT_ROOT,
    )


def load_user_prompt() -> str:
    """Read the user-defined system prompt, or return an empty string.

    Tries every candidate location rather than a single hardcoded one, so
    running ``python main.py`` from the repository works the same as the
    production container. A missing file is reported with the paths tried,
    which makes the failure diagnosable instead of silent.
    """
    candidates = _candidate_prompt_paths()
    for path in candidates:
        if path.is_file():
            logger.info("Using system prompt: %s", path)
            return path.read_text(encoding="utf-8")
    logger.error(
        "system_msg.txt not found; looked in: %s",
        ", ".join(str(p) for p in candidates),
    )
    return ""


def main() -> None:
    """Main entry point of the application."""
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    load_environment()

    config = Config.from_env()

    robot = Robot(
        ip=config.robot_ip,
        port=config.robot_port,
        username=config.robot_username,
        password=config.robot_password,
        local_wav_path=config.local_wav_path,
        ssh_port=config.ssh_port,
        vad_sensitivity=config.vad_sensitivity,
    )
    asr = WhisperASR(
        whisper_url=config.whisper_url,
        local_wav_path=config.local_wav_path,
        language=config.asr_language,
    )
    llm = LLMManager(
        url=config.openai_base_url,
        model=config.model,
        api_key=config.openai_api_key,
        system_msg=build_system_prompt(
            actions=ACTION_DESCRIPTIONS,
            user_prompt=load_user_prompt(),
        ),
        # Answers that validate_response rejects are sent back to the model
        # with the reason, instead of being executed or kept as history.
        judge=validate_response,
        # Constrained decoding makes the answer syntactically valid in the
        # first place, so the validator has less to reject.
        response_schema=build_step_schema() if config.structured_output else None,
    )

    RobotAgent(robot, asr, llm, default_language=config.default_language).run()


if __name__ == "__main__":
    main()
