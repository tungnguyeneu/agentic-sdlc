from pathlib import Path

import pytest


def test_worker_settings_have_no_control_plane_fields() -> None:
    from sdlc_worker.settings import WorkerSettings

    fields = set(WorkerSettings.model_fields)
    assert not fields & {"database_url", "git_api_token_file", "launcher", "worker_idle_s", "dispatcher_enabled"}
    assert {"work_dir", "llm_model", "llm_api_key_file", "git_token_file", "sonar_url"} <= fields


def test_worker_settings_blank_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    from sdlc_worker.settings import WorkerSettings

    monkeypatch.setenv("SDLC_LLM_MODEL", "")
    monkeypatch.setenv("SDLC_SONAR_URL", " ")
    s = WorkerSettings()
    assert (s.llm_model, s.sonar_url) == (None, None)


def test_cli_needs_run_id_and_token(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from sdlc_worker.cli import main

    monkeypatch.delenv("SDLC_RUN_TOKEN_FILE", raising=False)
    monkeypatch.delenv("SDLC_RUN_ID", raising=False)
    assert main([]) == 2
    assert main(["--run-id", "3"]) == 2
    assert "--token-file" in capsys.readouterr().err


def test_cli_crash_returns_1_and_redacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sdlc_worker.cli as cli

    token = tmp_path / "token"
    token.write_text("secret-run-token\n")

    def boom(settings: object) -> object:
        def run(run_id: int, client: object) -> object:
            raise RuntimeError("failed with secret-run-token inside")

        return run

    monkeypatch.setattr(cli, "build_worker", boom)
    argv = ["--run-id", "3", "--control-plane", "http://127.0.0.1:1", "--token-file", str(token)]
    assert cli.main(argv) == 1
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "secret-run-token" not in err


def test_cli_refuses_broken_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sdlc_worker.cli import main

    (tmp_path / "common" / "plan").mkdir(parents=True)  # no profile, system or task files
    monkeypatch.setenv("SDLC_PROMPTS_DIR", str(tmp_path))
    token = tmp_path / "token"
    token.write_text("t\n")
    assert main(["--run-id", "3", "--control-plane", "http://127.0.0.1:1", "--token-file", str(token)]) == 1
    assert "worker prompts are broken" in capsys.readouterr().err
