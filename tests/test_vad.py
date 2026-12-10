"""Tests for VAD arming and sensitivity, against fake NAOqi services."""

import pytest

from fakes import FakeSession, RecordingService
from robot.audio import SUBSCRIBER_NAME, RobotAudio
from robot.robot import Robot


def make_audio():
    """Build a RobotAudio with recording services, never a real robot."""
    recorder = RecordingService("ALAudioRecorder")
    speech = RecordingService("ALSpeechRecognition")
    memory = RecordingService("ALMemory", data={"SpeechDetected": True})
    audio = RobotAudio(
        recorder,
        speech,
        memory,
        "/home/nao/capture.wav",
        ssh_host="192.168.1.104",
        ssh_username="nao",
        ssh_password="nao",
    )
    return audio, recorder, speech, memory


def make_robot(monkeypatch, sensitivity=None):
    """Build a Robot whose qi.Session is a fake, then connect it."""
    session = FakeSession()
    monkeypatch.setattr("robot.robot.qi.Session", lambda: session)
    # The TTS service must answer getAvailableLanguages, or connect() cannot
    # read the robot's voice pack list.
    session.services["ALTextToSpeech"] = RecordingService("ALTextToSpeech")
    session.services["ALTextToSpeech"].getAvailableLanguages = lambda: [
        "Polish",
        "English",
        "German",
    ]
    robot = Robot(
        ip="192.168.1.104",
        port=9559,
        username="nao",
        password="nao",
        local_wav_path="/tmp/capture.wav",
        vad_sensitivity=sensitivity,
    )
    robot.connect()
    return robot, session


class TestRecordingDoesNotRestartDetection:
    """Recording must not subscribe/unsubscribe the engine every turn."""

    def test_start_recording_does_not_subscribe(self):
        audio, recorder, speech, _ = make_audio()
        audio.start_recording()
        assert speech.called("subscribe") == []
        assert recorder.called("startMicrophonesRecording")

    def test_stop_recording_does_not_unsubscribe(self):
        audio, recorder, speech, _ = make_audio()
        audio.start_recording()
        audio.stop_recording()
        assert speech.called("unsubscribe") == []
        assert recorder.called("stopMicrophonesRecording")

    def test_many_turns_do_not_restart_the_engine(self):
        audio, _, speech, _ = make_audio()
        for _ in range(5):
            audio.start_recording()
            audio.stop_recording()
        assert speech.called("subscribe") == []
        assert speech.called("unsubscribe") == []

    def test_start_recording_stops_any_previous_recording(self):
        audio, recorder, _, _ = make_audio()
        audio.start_recording()
        assert recorder.called("stopMicrophonesRecording")


class TestArming:
    """Detection is armed once, at startup."""

    def test_subscribes_with_the_module_name(self):
        audio, _, speech, _ = make_audio()
        audio.start_speech_detection()
        assert speech.called("subscribe") == [("subscribe", (SUBSCRIBER_NAME,), {})]

    def test_no_sensitivity_keeps_the_robot_default(self):
        audio, _, speech, _ = make_audio()
        audio.start_speech_detection(None)
        assert speech.called("setParameter") == []

    def test_sensitivity_is_applied_when_configured(self):
        audio, _, speech, _ = make_audio()
        audio.start_speech_detection(0.8)
        assert speech.called("setParameter") == [("setParameter", ("Sensitivity", 0.8), {})]

    def test_sensitivity_is_applied_after_subscribe(self):
        audio, _, speech, _ = make_audio()
        audio.start_speech_detection(0.8)
        assert speech.call_names() == ["subscribe", "setParameter"]


class TestSensitivityValidation:
    """The sensitivity range NAOqi accepts is enforced client-side."""

    @pytest.mark.parametrize("value", [-0.1, 1.1, 5, -1])
    def test_out_of_range_rejected(self, value):
        audio, _, speech, _ = make_audio()
        with pytest.raises(ValueError):
            audio.set_sensitivity(value)
        assert speech.called("setParameter") == []

    @pytest.mark.parametrize("value", [0.0, 0.5, 1.0])
    def test_boundaries_accepted(self, value):
        audio, _, speech, _ = make_audio()
        audio.set_sensitivity(value)
        assert speech.called("setParameter") == [
            ("setParameter", ("Sensitivity", value), {})
        ]


class TestSpeechDetectedRead:
    """is_speech_detected reads the NAOqi memory key."""

    def test_reads_speech_detected(self):
        audio, _, _, memory = make_audio()
        assert audio.is_speech_detected() is True
        assert memory.called("getData") == [("getData", ("SpeechDetected",), {})]

    def test_false_when_no_speech(self):
        audio, _, _, memory = make_audio()
        memory.data["SpeechDetected"] = False
        assert audio.is_speech_detected() is False


class TestConnectWiring:
    """connect() arms detection exactly once."""

    def test_subscribes_once(self, monkeypatch):
        _, session = make_robot(monkeypatch)
        speech = session.services["ALSpeechRecognition"]
        assert len(speech.called("subscribe")) == 1
        assert speech.called("subscribe")[0][1] == (SUBSCRIBER_NAME,)

    def test_connect_does_not_unsubscribe(self, monkeypatch):
        _, session = make_robot(monkeypatch)
        assert session.services["ALSpeechRecognition"].called("unsubscribe") == []

    def test_sensitivity_forwarded_from_config(self, monkeypatch):
        _, session = make_robot(monkeypatch, sensitivity=0.75)
        assert session.services["ALSpeechRecognition"].called("setParameter") == [
            ("setParameter", ("Sensitivity", 0.75), {})
        ]

    def test_no_sensitivity_forwarded_when_unset(self, monkeypatch):
        _, session = make_robot(monkeypatch)
        assert session.services["ALSpeechRecognition"].called("setParameter") == []

    def test_language_and_vocabulary_unchanged(self, monkeypatch):
        _, session = make_robot(monkeypatch)
        speech = session.services["ALSpeechRecognition"]
        assert speech.called("setLanguage") == [("setLanguage", ("Polish",), {})]
        assert speech.called("setVocabulary") == [("setVocabulary", (["NAO"], False), {})]


class TestConfig:
    """VAD_SENSITIVITY parsing."""

    def test_default_is_none(self):
        from config import Config

        assert Config(robot_ip="192.168.1.1").vad_sensitivity is None

    def test_unset_env_keeps_default(self, monkeypatch):
        from config import Config

        monkeypatch.setenv("ROBOT_IP", "192.168.1.104")
        monkeypatch.delenv("VAD_SENSITIVITY", raising=False)
        assert Config.from_env().vad_sensitivity is None

    def test_empty_env_keeps_default(self, monkeypatch):
        from config import Config

        monkeypatch.setenv("ROBOT_IP", "192.168.1.104")
        monkeypatch.setenv("VAD_SENSITIVITY", "")
        assert Config.from_env().vad_sensitivity is None

    def test_valid_value(self, monkeypatch):
        from config import Config

        monkeypatch.setenv("ROBOT_IP", "192.168.1.104")
        monkeypatch.setenv("VAD_SENSITIVITY", "0.8")
        assert Config.from_env().vad_sensitivity == 0.8

    @pytest.mark.parametrize("bad", ["1.5", "-0.2", "abc"])
    def test_invalid_value_rejected(self, monkeypatch, bad):
        from config import Config

        monkeypatch.setenv("ROBOT_IP", "192.168.1.104")
        monkeypatch.setenv("VAD_SENSITIVITY", bad)
        with pytest.raises(ValueError):
            Config.from_env()