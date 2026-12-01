from pathlib import Path

SCHEMAS = Path(__file__).resolve().parents[2] / "packages" / "contract" / "schemas"


def test_schema_files_match_models() -> None:
    from sdlc_contract.schemas import SCHEMA_TYPES, schema_json

    assert set(SCHEMA_TYPES) == {
        "JobSpec",
        "StageReport",
        "HumanRequest",
        "HumanReply",
        "MailMessage",
        "PlanDoc",
        "RepoConfig",
    }
    for name in SCHEMA_TYPES:
        path = SCHEMAS / f"{name}.json"
        assert path.is_file(), f"{path} missing: run `uv run python dev/contract_files.py --write`"
        assert path.read_text() == schema_json(name) + "\n", (
            f"{name}: run `uv run python dev/contract_files.py --write`"
        )


def test_no_stray_schema_files() -> None:
    from sdlc_contract.schemas import SCHEMA_TYPES

    assert {p.stem for p in SCHEMAS.glob("*.json")} == set(SCHEMA_TYPES)
