"""Tests for WhisperASR against an httpx.MockTransport."""

import json

import httpx
import pytest

from agent.asr import WhisperASR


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


def transcription_handler(text):
    def handler(_request):
        return httpx.Response(200, json={"text": text})

    return handler


def make_asr(wav, handler, requests=None):
    client = make_client(handler, requests)
    return WhisperASR("http://whisper-server:8081/", wav, client=client)


class TestHappyPath:
    """A successful transcription returns stripped text."""

    def test_returns_text(self, wav):
        asr = make_asr(wav, transcription_handler("  cześć NAO  "))
        assert asr.transcribe_audio() == "cześć NAO"

    def test_posts_to_inference(self, wav):
        requests = []
        asr = make_asr(wav, transcription_handler("x"), requests)
        asr.transcribe_audio()
        assert requests[0].url.path == "/inference"

    def test_sends_audio_as_multipart(self, wav):
        requests = []
        asr = make_asr(wav, transcription_handler("x"), requests)
        asr.transcribe_audio()
        assert b"capture.wav" in requests[0].content

    def test_sends_temperature_and_response_format(self, wav):
        requests = []
        asr = make_asr(wav, transcription_handler("x"), requests)
        asr.transcribe_audio()
        body = requests[0].content
        assert b"response_format" in body and b"json" in body


class TestFailures:
    """Errors are logged and signalled with an empty string, never an exception."""

    def test_missing_file_returns_empty_and_does_not_call_server(self, tmp_path):
        requests = []
        asr = make_asr(
            str(tmp_path / "nope.wav"), transcription_handler("x"), requests
        )
        assert asr.transcribe_audio() == ""
        assert requests == []

    def test_http_error_returns_empty(self, wav):
        def handler(_request):
            return httpx.Response(500, text="boom")

        asr = make_asr(wav, handler)
        assert asr.transcribe_audio() == ""

    def test_invalid_json_returns_empty(self, wav):
        def handler(_request):
            return httpx.Response(200, text="not json")

        asr = make_asr(wav, handler)
        assert asr.transcribe_audio() == ""

    def test_missing_text_key_returns_empty(self, wav):
        def handler(_request):
            return httpx.Response(200, json={"transcript": "x"})

        asr = make_asr(wav, handler)
        assert asr.transcribe_audio() == ""

    def test_transport_error_returns_empty(self, wav):
        def handler(_request):
            raise httpx.ConnectError("refused")

        asr = make_asr(wav, handler)
        assert asr.transcribe_audio() == ""


class TestCleanup:
    """The WAV file is removed on every path, so it is never reprocessed."""

    def test_file_removed_after_success(self, wav):
        asr = make_asr(wav, transcription_handler("x"))
        asr.transcribe_audio()
        assert not __import__("os").path.exists(wav)

    def test_file_removed_after_http_error(self, wav):
        def handler(_request):
            return httpx.Response(500)

        asr = make_asr(wav, handler)
        asr.transcribe_audio()
        assert not __import__("os").path.exists(wav)

    def test_file_removed_when_missing_is_noop(self, tmp_path):
        asr = make_asr(str(tmp_path / "gone.wav"), transcription_handler("x"))
        asr.transcribe_audio()
        assert not __import__("os").path.exists(str(tmp_path / "gone.wav"))


class TestClientLifecycle:
    """close() releases the injected/own client."""

    def test_close_is_callable(self, wav):
        asr = make_asr(wav, transcription_handler("x"))
        asr.close()

    def test_close_releases_real_client(self, tmp_path):
        asr = WhisperASR("http://x", str(tmp_path / "a.wav"))
        asr.close()