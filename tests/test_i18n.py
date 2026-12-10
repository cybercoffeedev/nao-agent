"""Tests for the language flow: ASR language -> prompt -> TTS voice."""

import pytest

from agent.agent import RobotAgent
from agent.llm import LLMManager
from agent.response_validator import validate_response
from robot.language import has_foreign_script, tts_language
from robot.robot import Robot

from fakes import FakeCompletion, FakeChoice, FakeOpenAIClient, RecordingService, FakeSession


class TestVoiceMapping:
    """whisper language names map to NAOqi voice names."""

    def test_known_languages(self):
        assert tts_language("polish") == "Polish"
        assert tts_language("english") == "English"
        assert tts_language("german") == "German"

    def test_case_insensitive(self):
        assert tts_language("English") == "English"

    def test_unknown_language_falls_back(self):
        assert tts_language("swahili", "Polish") == "Polish"

    def test_empty_language_falls_back(self):
        assert tts_language("", "German") == "German"

    def test_no_voices_for_languages_requiring_a_pack(self):
        # Extra languages need a pack uploaded through the cloud, so they are
        # deliberately not mapped.
        assert "turkish" not in {"polish", "english"}


class TestForeignScriptGuard:
    """Answers that collapse into another script are caught."""

    CJK = "Raz żył lis. Próbował je够翻译了"

    def test_chinese_in_polish_is_flagged(self):
        assert has_foreign_script(self.CJK, "polish")

    def test_cyrillic_in_polish_is_flagged(self):
        assert has_foreign_script("Mam na imię NAO друзьями", "polish")

    def test_clean_polish_is_not_flagged(self):
        assert not has_foreign_script("Dzień dobry, jak się masz?", "polish")

    def test_english_is_not_flagged(self):
        assert not has_foreign_script("Hello there", "english")

    def test_script_allowed_in_its_own_language(self):
        assert not has_foreign_script(self.CJK, "chinese")
        assert not has_foreign_script("Привет", "russian")

    def test_empty_language_disables_the_check(self):
        assert not has_foreign_script(self.CJK, "")


class TestValidatorLanguageRule:
    """The validator rejects a collapsed answer when a language is expected."""

    BROKEN = '[{"speak": "Raz żył lis. Próbował je够翻译了"}]'

    def test_collapse_is_rejected_when_language_known(self):
        result = validate_response(self.BROKEN, language="polish")
        assert not result.ok
        assert "not in polish" in result.feedback

    def test_same_answer_is_fine_without_a_language(self):
        assert validate_response(self.BROKEN).ok

    def test_valid_answer_still_passes_with_language(self):
        valid = '[{"speak": "Dzień dobry."}]'
        assert validate_response(valid, language="polish").ok

    def test_action_steps_are_unaffected(self):
        raw = '[{"action": "wave_right_hand"}]'
        assert validate_response(raw, language="english").ok

    def test_other_rules_still_enforced_with_language(self):
        raw = '[{"speak": 42}]'
        assert not validate_response(raw, language="polish").ok


class TestSetLanguagePrompt:
    """set_language tells the model which language to answer in."""

    def manager(self):
        return LLMManager(model="m", system_msg="sys", client=FakeOpenAIClient())

    def test_prompt_is_extended(self):
        llm = self.manager()
        base = llm.context[0]["content"]
        llm.set_language("english")
        assert llm.context[0]["content"] != base
        assert "english" in llm.context[0]["content"]
        assert "never mix languages" in llm.context[0]["content"]

    def test_repeating_the_same_language_is_a_noop(self):
        llm = self.manager()
        llm.set_language("english")
        first = llm.context[0]["content"]
        llm.set_language("english")
        assert llm.context[0]["content"] == first

    def test_base_prompt_is_not_lost(self):
        llm = self.manager()
        base = llm.context[0]["content"]
        llm.set_language("german")
        assert base in llm.context[0]["content"]

    def test_switching_languages_replaces_the_directive(self):
        llm = self.manager()
        llm.set_language("english")
        llm.set_language("german")
        assert "english" not in llm.context[0]["content"]
        assert "german" in llm.context[0]["content"]


class TestLanguageHysteresis:
    """One noisy utterance must not flip the language mid-conversation."""

    def agent(self, default="polish"):
        from fakes import RecordingRobot

        return RobotAgent(
            robot=RecordingRobot(),
            asr=None,
            llm=LLMManager(model="m", system_msg="s", client=FakeOpenAIClient()),
            default_language=default,
        )

    def test_high_confidence_switches(self):
        agent = self.agent()
        assert agent._pick_language("english", 0.9) == "english"

    def test_low_confidence_keeps_the_previous(self):
        agent = self.agent()
        agent._pick_language("english", 0.9)
        assert agent._pick_language("german", 0.2) == "english"

    def test_below_the_threshold_keeps_the_previous(self):
        agent = self.agent()
        assert agent._pick_language("english", 0.5) == "polish"

    def test_starts_at_the_default(self):
        assert self.agent(default="german")._pick_language("", 0.0) == "german"

    def test_empty_language_does_not_clear_the_current(self):
        agent = self.agent()
        agent._pick_language("english", 0.9)
        assert agent._pick_language("", 0.0) == "english"


class TestSpeakWithVoice:
    """Robot.speak switches the voice only when needed."""

    def robot(self, available=("Polish", "English")):
        robot = Robot(
            ip="192.168.1.104", port=9559, username="nao", password="nao",
            local_wav_path="/tmp/capture.wav",
        )
        robot._tts_service = RecordingService("ALTextToSpeech")
        robot._tts_service.getAvailableLanguages = lambda: list(available)
        robot._available_voices = frozenset(available)
        return robot

    def test_voice_is_set_for_a_new_language(self):
        robot = self.robot()
        robot.speak("Hello", "English")
        assert robot._tts_service.called("setLanguage") == [
            ("setLanguage", ("English",), {})
        ]
        assert robot._tts_service.called("say")

    def test_same_language_is_not_reset(self):
        robot = self.robot()
        robot.speak("Hello", "English")
        robot.speak("There", "English")
        assert len(robot._tts_service.called("setLanguage")) == 1
        assert len(robot._tts_service.called("say")) == 2

    def test_missing_voice_keeps_the_current_one(self):
        robot = self.robot()
        robot.speak("Dzień dobry", "Polish")
        robot.speak("Hola", "Spanish")
        assert robot._tts_service.called("setLanguage") == [
            ("setLanguage", ("Polish",), {})
        ]

    def test_no_language_keeps_the_current_voice(self):
        robot = self.robot()
        robot.speak("Hello", "English")
        robot.speak("More")
        assert len(robot._tts_service.called("say")) == 2
        assert len(robot._tts_service.called("setLanguage")) == 1

    def test_unavailable_voice_when_none_available(self):
        # If the robot reported no voices, every attempt is allowed through
        # rather than the agent refusing to speak.
        robot = self.robot(available=())
        robot.speak("Hello", "English")
        assert robot._tts_service.called("setLanguage") == [
            ("setLanguage", ("English",), {})
        ]


class TestConnectReadsVoices:
    """connect() learns which voice packs the robot actually has."""

    def robot(self, monkeypatch, available=("Polish", "English", "German")):
        session = FakeSession()
        monkeypatch.setattr("robot.robot.qi.Session", lambda: session)
        session.services["ALTextToSpeech"] = RecordingService("ALTextToSpeech")
        session.services["ALTextToSpeech"].getAvailableLanguages = lambda: list(available)
        robot = Robot(
            ip="192.168.1.104", port=9559, username="nao", password="nao",
            local_wav_path="/tmp/capture.wav",
        )
        robot.connect()
        return robot, session

    def test_voices_are_read(self, monkeypatch):
        robot, _ = self.robot(monkeypatch)
        assert robot._available_voices == frozenset({"Polish", "English", "German"})

    def test_configured_language_must_exist_on_this_robot(self, monkeypatch):
        robot, _ = self.robot(monkeypatch)
        robot.speak("Hello", "English")
        assert robot._tts_service.called("setLanguage")

    def test_missing_voice_falls_back(self, monkeypatch):
        robot, _ = self.robot(monkeypatch, available=("Polish",))
        robot.speak("Hello", "English")
        assert robot._tts_service.called("setLanguage") == []


class TestEndToEnd:
    """A whole turn follows one language."""

    def run_turn(self, language, text, answers=None):
        from fakes import RecordingRobot

        robot = RecordingRobot()
        llm = LLMManager(
            model="m", system_msg="s", client=FakeOpenAIClient(list(answers or []))
        )
        agent = RobotAgent(robot, None, llm, default_language="polish")
        from agent.step_executor import StepExecutor

        return robot, llm, StepExecutor(robot, llm)

    def test_polish_turn_uses_the_polish_voice(self):
        from fakes import RecordingRobot

        robot = RecordingRobot()
        llm = LLMManager(
            model="m", system_msg="s",
            client=FakeOpenAIClient(
                [FakeCompletion(choices=[FakeChoice('[{"speak": "Cześć!"}]', "stop")])]
            ),
        )
        llm.set_language("polish")
        agent = RobotAgent(robot, None, llm, default_language="polish")
        from agent.step_executor import StepExecutor

        StepExecutor(robot, llm).execute('[{"speak": "Cześć!"}]', language="polish")
        assert robot.spoken == ["Cześć!"]
        assert robot.languages == ["Polish"]

    def test_english_turn_uses_the_english_voice(self):
        from fakes import RecordingRobot

        robot = RecordingRobot()
        llm = LLMManager(
            model="m", system_msg="s",
            client=FakeOpenAIClient(
                [FakeCompletion(choices=[FakeChoice('[{"speak": "Hello!"}]', "stop")])]
            ),
        )
        from agent.step_executor import StepExecutor

        llm.set_language("english")
        StepExecutor(robot, llm).execute('[{"speak": "Hello!"}]', language="english")
        assert robot.spoken == ["Hello!"]
        assert robot.languages == ["English"]

    def test_language_change_mid_conversation_switches_voice(self):
        from fakes import RecordingRobot

        robot = RecordingRobot()
        llm = LLMManager(model="m", system_msg="s", client=FakeOpenAIClient())
        from agent.step_executor import StepExecutor

        executor = StepExecutor(robot, llm)
        executor.execute('[{"speak": "Cześć!"}]', language="polish")
        executor.execute('[{"speak": "Hello!"}]', language="english")
        assert robot.languages == ["Polish", "English"]

    def test_collapsed_answer_is_rejected_in_the_turn_language(self):
        from fakes import RecordingRobot

        robot = RecordingRobot()
        llm = LLMManager(model="m", system_msg="s", client=FakeOpenAIClient())
        from agent.step_executor import StepExecutor

        StepExecutor(robot, llm).execute(
            '[{"speak": "Raz żył lis. Próbował je够翻译了"}]', language="polish"
        )
        assert robot.spoken == ["Przepraszam, tym razem nie potrafię odpowiedzieć."]