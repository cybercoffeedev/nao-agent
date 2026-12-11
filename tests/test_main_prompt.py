"""Tests for locating the user system prompt in dev and production layouts."""

import os
from pathlib import Path

import pytest

from main import _candidate_prompt_paths, load_user_prompt


def make_layout(root: Path, layout: str, content: str = "Jestes robotem NAO."):
    """Create a system_msg.txt in one of the two supported layouts."""
    directory = root / ("infra/data" if layout == "dev" else "data")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "system_msg.txt").write_text(content, encoding="utf-8")


class TestCandidatePaths:
    """Both layouts are offered, most specific first."""

    def test_dev_layout_is_offered(self, tmp_path):
        paths = _candidate_prompt_paths(tmp_path)
        assert tmp_path / "infra" / "data" / "system_msg.txt" in paths

    def test_production_layout_is_offered(self, tmp_path):
        paths = _candidate_prompt_paths(tmp_path)
        assert tmp_path / "data" / "system_msg.txt" in paths

    def test_dev_layout_comes_first(self, tmp_path):
        paths = _candidate_prompt_paths(tmp_path)
        assert paths[0] == tmp_path / "infra" / "data" / "system_msg.txt"

    def test_env_override_wins(self, tmp_path, monkeypatch):
        override = tmp_path / "custom.txt"
        monkeypatch.setenv("SYSTEM_PROMPT_PATH", str(override))
        assert _candidate_prompt_paths(tmp_path)[0] == override

    def test_env_override_keeps_the_fallbacks(self, tmp_path, monkeypatch):
        monkeypatch.setenv("SYSTEM_PROMPT_PATH", str(tmp_path / "custom.txt"))
        paths = _candidate_prompt_paths(tmp_path)
        assert len(paths) == 3


class TestLoading:
    """load_user_prompt reads whichever layout is present."""

    def test_reads_the_dev_layout(self, tmp_path, monkeypatch):
        make_layout(tmp_path, "dev")
        monkeypatch.setattr("main.PROJECT_ROOT", tmp_path)
        assert load_user_prompt() == "Jestes robotem NAO."

    def test_reads_the_production_layout(self, tmp_path, monkeypatch):
        make_layout(tmp_path, "prod")
        monkeypatch.setattr("main.PROJECT_ROOT", tmp_path)
        assert load_user_prompt() == "Jestes robotem NAO."

    def test_env_override_is_read(self, tmp_path, monkeypatch):
        override = tmp_path / "custom.txt"
        override.write_text("Custom prompt.", encoding="utf-8")
        monkeypatch.setenv("SYSTEM_PROMPT_PATH", str(override))
        assert load_user_prompt() == "Custom prompt."

    def test_env_override_beats_the_default_layout(self, tmp_path, monkeypatch):
        make_layout(tmp_path, "dev", content="default")
        override = tmp_path / "custom.txt"
        override.write_text("override", encoding="utf-8")
        monkeypatch.setenv("SYSTEM_PROMPT_PATH", str(override))
        assert load_user_prompt() == "override"

    def test_missing_file_returns_empty(self, tmp_path, monkeypatch):
        monkeypatch.setattr("main.PROJECT_ROOT", tmp_path)
        assert load_user_prompt() == ""

    def test_missing_file_logs_the_paths_tried(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr("main.PROJECT_ROOT", tmp_path)
        with caplog.at_level("ERROR"):
            load_user_prompt()
        assert "system_msg.txt not found" in caplog.text
        assert str(tmp_path) in caplog.text

    def test_found_file_is_logged(self, tmp_path, monkeypatch, caplog):
        make_layout(tmp_path, "dev")
        monkeypatch.setattr("main.PROJECT_ROOT", tmp_path)
        with caplog.at_level("INFO"):
            load_user_prompt()
        assert "Using system prompt" in caplog.text

    def test_directory_named_system_msg_is_not_read(self, tmp_path, monkeypatch):
        # is_file() must be false for a directory of the same name.
        (tmp_path / "infra" / "data" / "system_msg.txt").mkdir(parents=True)
        monkeypatch.setattr("main.PROJECT_ROOT", tmp_path)
        assert load_user_prompt() == ""


class TestRealRepository:
    """The dev layout in this repository actually resolves."""

    def test_devcontainer_layout_exists(self):
        from main import PROJECT_ROOT

        dev_path = PROJECT_ROOT / "infra" / "data" / "system_msg.txt"
        assert dev_path.is_file(), dev_path

    def test_loads_the_real_prompt_without_error(self, caplog):
        with caplog.at_level("ERROR"):
            prompt = load_user_prompt()
        assert prompt
        assert "not found" not in caplog.text