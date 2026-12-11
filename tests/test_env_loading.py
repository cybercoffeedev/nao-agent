"""Tests for locating and loading the .env file from the repository."""

from pathlib import Path

import pytest

from main import _candidate_env_paths, load_environment


def write_env(root: Path, layout: str, ip: str) -> Path:
    """Write a minimal .env in one of the two layouts."""
    directory = root if layout == "root" else root / "infra"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ".env"
    path.write_text(f"ROBOT_IP={ip}\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def clean_robot_ip(monkeypatch):
    """Make sure tests never see a robot address from the real environment."""
    monkeypatch.delenv("ROBOT_IP", raising=False)


class TestCandidatePaths:
    """Only real env files are offered, never the example."""

    def test_root_env_first(self, tmp_path):
        assert _candidate_env_paths(tmp_path)[0] == tmp_path / ".env"

    def test_infra_env_is_the_fallback(self, tmp_path):
        assert tmp_path / "infra" / ".env" in _candidate_env_paths(tmp_path)

    def test_example_is_never_offered(self, tmp_path):
        for path in _candidate_env_paths(tmp_path):
            assert path.name != ".env.example"


class TestLoading:
    """load_environment finds the file wherever it lives."""

    def test_loads_infra_env(self, tmp_path):
        write_env(tmp_path, "infra", "192.168.1.102")
        load_environment(tmp_path)
        assert __import__("os").environ["ROBOT_IP"] == "192.168.1.102"

    def test_loads_root_env(self, tmp_path):
        write_env(tmp_path, "root", "192.168.1.104")
        load_environment(tmp_path)
        assert __import__("os").environ["ROBOT_IP"] == "192.168.1.104"

    def test_root_env_wins_over_infra(self, tmp_path):
        write_env(tmp_path, "root", "192.168.1.104")
        write_env(tmp_path, "infra", "192.168.1.102")
        load_environment(tmp_path)
        assert __import__("os").environ["ROBOT_IP"] == "192.168.1.104"

    def test_stale_container_env_is_overridden_by_the_file(self, tmp_path, monkeypatch):
        # A devcontainer bakes ROBOT_IP in at creation. Once infra/.env is
        # edited, that old value must not keep winning: it points at a robot
        # that may not exist any more, which is exactly the failure seen here.
        monkeypatch.setenv("ROBOT_IP", "192.168.1.104")
        write_env(tmp_path, "infra", "192.168.1.102")
        load_environment(tmp_path)
        assert __import__("os").environ["ROBOT_IP"] == "192.168.1.102"

    def test_config_uses_the_file_not_the_stale_env(self, tmp_path, monkeypatch):
        from config import Config

        monkeypatch.setenv("ROBOT_IP", "192.168.1.104")
        write_env(tmp_path, "infra", "192.168.1.102")
        load_environment(tmp_path)
        assert Config.from_env().robot_ip == "192.168.1.102"

    def test_missing_file_does_not_raise(self, tmp_path):
        load_environment(tmp_path)  # must not throw

    def test_missing_file_logs_a_warning(self, tmp_path, caplog):
        with caplog.at_level("WARNING"):
            load_environment(tmp_path)
        assert "No .env file found" in caplog.text

    def test_found_file_is_logged(self, tmp_path, caplog):
        write_env(tmp_path, "infra", "192.168.1.102")
        with caplog.at_level("INFO"):
            load_environment(tmp_path)
        assert "Loading environment from" in caplog.text


class TestEndToEnd:
    """The exact F5 scenario: no env in the working directory."""

    def test_config_loads_after_infra_env_is_found(self, tmp_path, monkeypatch):
        from config import Config

        write_env(tmp_path, "infra", "192.168.1.102")
        load_environment(tmp_path)
        assert Config.from_env().robot_ip == "192.168.1.102"

    def test_missing_env_raises_with_a_helpful_message(self, monkeypatch):
        from config import Config

        monkeypatch.delenv("ROBOT_IP", raising=False)
        with pytest.raises(ValueError, match="infra/.env"):
            Config.from_env()

    def test_error_names_the_file_to_edit(self, monkeypatch):
        from config import Config

        monkeypatch.delenv("ROBOT_IP", raising=False)
        with pytest.raises(ValueError, match="ROBOT_IP="):
            Config.from_env()


class TestRealRepository:
    """infra/.env exists here and is the file that gets loaded."""

    def test_infra_env_is_found(self):
        from main import PROJECT_ROOT

        assert (PROJECT_ROOT / "infra" / ".env").is_file()

    def test_example_is_not_used_for_robot_ip(self):
        # Loading the example would point the agent at a placeholder address.
        from main import PROJECT_ROOT

        assert not any(
            p.name == ".env.example" for p in _candidate_env_paths(PROJECT_ROOT)
        )