"""Main entry point for the NAO robot agent."""

import logging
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

SYSTEM_PROMPT_PATH = Path(__file__).parent.parent / "data" / "system_msg.txt"


def load_user_prompt() -> str:
    """Read user-defined system prompt from data/system_msg.txt."""
    try:
        return SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.error("data/system_msg.txt not found")
        return ""


def main() -> None:
    """Main entry point of the application."""
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    load_dotenv()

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
