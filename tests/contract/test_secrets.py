from pathlib import Path

import pytest

from sdlc_contract.secrets import SecretFileError, read_secret_file


def test_read_secret_file(tmp_path: Path) -> None:
    key = tmp_path / "llm.key"
    key.write_text("key\n")
    assert read_secret_file(key).get_secret_value() == "key"
    blank = tmp_path / "blank.key"
    blank.write_text("  \n")
    for path in (tmp_path / "missing.key", blank):
        with pytest.raises(SecretFileError, match=f"LLM key file missing or empty: {path}"):
            read_secret_file(path, "LLM key file")
    with pytest.raises(SecretFileError, match="LLM key file missing or empty: None"):
        read_secret_file(None, "LLM key file")


def test_read_secret_file_label() -> None:
    with pytest.raises(SecretFileError, match="^Sonar token file missing or empty: /x$"):
        read_secret_file(Path("/x"), "Sonar token file")
