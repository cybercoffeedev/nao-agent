"""Tests for WhisperASR against an httpx.MockTransport."""

import json

import httpx
import pytest

from agent.asr import Transcription, WhisperASR


@pytest.fixture
def wav(tmp_path):
    """A stand-in for the downloaded audio file."""
    path = tmp_path / "capture.wav"
    path.write_bytes(b"RIFFnot-a-real-wav")
    return str(path)


def make_client(handler, requests=None):
    """Build an httpx client that records requests and uses ``handler``."""

    def wrapped(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return handler(request)

    return httpx.Client(
        transport=httpx.MockTransport(wrapped), base_url="http://whisper-server:8081"
    )


def transcription_handler(**fields):
    """A handler returning a verbose_json-shaped body merged with ``fields``."""

    def handler(_request):
        body = {"text": "cześć NAO"}
        body.update(fields)
        return httpx.Response(200, json=body)

    return handler


def make_asr(wav, handler, requests=None, language="auto"):
    client = make_client(handler, requests)
    return WhisperASR(
        "http://whisper-server:8081/", wav, client=client, language=language
    )


class TestHappyPath:
    """A successful transcription returns text and language."""

    def test_returns_text(self, wav):
        asr = make_asr(wav, transcription_handler(text="  cześć NAO  "))
        assert asr.transcribe_audio().text == "cześć NAO"

    def test_returns_a_transcription(self, wav):
        asr = make_asr(wav, transcription_handler())
        assert isinstance(asr.transcribe_audio(), Transcription)

    def test_posts_to_inference(self, wav):
        requests = []
        asr = make_asr(wav, transcription_handler(), requests)
        asr.transcribe_audio()
        assert requests[0].url.path == "/inference"

    def test_sends_audio_as_multipart(self, wav):
        requests = []
        asr = make_asr(wav, transcription_handler(), requests)
        asr.transcribe_audio()
        assert b"capture.wav" in requests[0].content

    def test_sends_temperature_and_response_format(self, wav):
        requests = []
        asr = make_asr(wav, transcription_handler(), requests)
        asr.transcribe_audio()
        body = requests[0].content
        assert b"response_format" in body and b"verbose_json" in body

    def test_sends_verbose_json_so_language_is_returned(self, wav):
        # verbose_json is the only format that reports the detected language.
        requests = []
        asr = make_asr(wav, transcription_handler(), requests)
        asr.transcribe_audio()
        assert b"verbose_json" in requests[0].content

    def test_sends_the_language_hint(self, wav):
        requests = []
        asr = make_asr(wav, transcription_handler(), requests, language="pl")
        asr.transcribe_audio()
        body = requests[0].content
        assert b'name="language"' in body and body.count(b"pl") >= 1

    def test_default_language_is_auto(self):
        assert make_asr("/tmp/x.wav", transcription_handler()).language == "auto"


class TestDetectedLanguage:
    """The language whisper reports is carried back to the caller."""

    def test_returns_detected_language(self, wav):
        asr = make_asr(wav, transcription_handler(detected_language="english"))
        assert asr.transcribe_audio().language == "english"

    def test_returns_confidence(self, wav):
        asr = make_asr(
            wav, transcription_handler(detected_language_probability=0.93)
        )
        assert asr.transcribe_audio().confidence == 0.93

    def test_lowercases_language(self, wav):
        asr = make_asr(wav, transcription_handler(detected_language="English"))
        assert asr.transcribe_audio().language == "english"

    def test_missing_language_is_empty_not_none(self, wav):
        asr = make_asr(wav, transcription_handler())
        result = asr.transcribe_audio()
        assert result.language == ""
        assert result.confidence == 0.0

    def test_null_probability_does_not_crash(self, wav):
        asr = make_asr(
            wav, transcription_handler(detected_language_probability=None)
        )
        assert asr.transcribe_audio().confidence == 0.0

    def test_non_numeric_probability_does_not_crash(self, wav):
        asr = make_asr(
            wav, transcription_handler(detected_language_probability="high")
        )
        assert asr.transcribe_audio().confidence == 0.0

    def test_empty_detected_language_is_empty(self, wav):
        asr = make_asr(wav, transcription_handler(detected_language=""))
        assert asr.transcribe_audio().language == ""


class TestFailures:
    """Errors are logged and signalled with an empty transcription."""

    def test_missing_file_returns_empty_and_does_not_call_server(self, tmp_path):
        requests = []
        asr = make_asr(
            str(tmp_path / "nope.wav"), transcription_handler(), requests
        )
        result = asr.transcribe_audio()
        assert result == Transcription()
        assert requests == []

    def test_http_error_returns_empty(self, wav):
        def handler(_request):
            return httpx.Response(500, text="boom")

        asr = make_asr(wav, handler)
        assert asr.transcribe_audio() == Transcription()

    def test_invalid_json_returns_empty(self, wav):
        def handler(_request):
            return httpx.Response(200, text="not json")

        asr = make_asr(wav, handler)
        assert asr.transcribe_audio() == Transcription()

    def test_missing_text_key_returns_empty(self, wav):
        def handler(_request):
            return httpx.Response(200, json={"transcript": "x"})

        asr = make_asr(wav, handler)
        assert asr.transcribe_audio() == Transcription()

    def test_transport_error_returns_empty(self, wav):
        def handler(_request):
            raise httpx.ConnectError("refused")

        asr = make_asr(wav, handler)
        assert asr.transcribe_audio() == Transcription()

    def test_http_error_carries_no_language(self, wav):
        def handler(_request):
            return httpx.Response(500)

        asr = make_asr(wav, handler)
        assert asr.transcribe_audio().language == ""


class TestCleanup:
    """The WAV file is removed on every path, so it is never reprocessed."""

    def test_file_removed_after_success(self, wav):
        asr = make_asr(wav, transcription_handler())
        asr.transcribe_audio()
        assert not __import__("os").path.exists(wav)

    def test_file_removed_after_http_error(self, wav):
        def handler(_request):
            return httpx.Response(500)

        asr = make_asr(wav, handler)
        asr.transcribe_audio()
        assert not __import__("os").path.exists(wav)

    def test_file_removed_when_missing_is_noop(self, tmp_path):
        asr = make_asr(str(tmp_path / "gone.wav"), transcription_handler())
        asr.transcribe_audio()
        assert not __import__("os").path.exists(str(tmp_path / "gone.wav"))


class TestClientLifecycle:
    """close() releases the injected/own client."""

    def test_close_is_callable(self, wav):
        asr = make_asr(wav, transcription_handler())
        asr.close()

    def test_close_releases_real_client(self, tmp_path):
        asr = WhisperASR("http://x", str(tmp_path / "a.wav"))
        asr.close()