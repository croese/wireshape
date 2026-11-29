from __future__ import annotations

from pathlib import Path

import pytest

from trequests import Config, ConfigError, find_pyproject_config, load_config

STANDALONE = """
[models.User.fields.user_id]
alias = "userId"

[models."app.models.User".fields.age]
ge = 0
exclude = "send"
"""


def write(path: Path, text: str) -> Path:
    path.write_text(text)
    return path


def test_load_standalone_file(tmp_path: Path) -> None:
    config = load_config(write(tmp_path / "trequests.toml", STANDALONE))
    assert config.models["User"].fields["user_id"].alias == "userId"
    age = config.models["app.models.User"].fields["age"]
    assert age.ge == 0
    assert age.exclude == "send"


def test_load_explicit_pyproject_reads_tool_table(tmp_path: Path) -> None:
    text = '[project]\nname = "x"\n\n[tool.trequests.models.User.fields.id]\nalias = "ID"\n'
    config = load_config(write(tmp_path / "pyproject.toml", text))
    assert config.models["User"].fields["id"].alias == "ID"


def test_find_pyproject_walks_up(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", '[tool.trequests.models.A.fields.x]\nalias = "X"\n')
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    config = find_pyproject_config(nested)
    assert config is not None
    assert config.models["A"].fields["x"].alias == "X"


def test_find_pyproject_defaults_to_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path / "pyproject.toml", '[tool.trequests.models.A.fields.x]\nalias = "X"\n')
    monkeypatch.chdir(tmp_path)
    assert find_pyproject_config() is not None


def test_find_pyproject_stops_at_nearest(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", '[tool.trequests.models.A.fields.x]\nalias = "X"\n')
    inner = tmp_path / "inner"
    inner.mkdir()
    write(inner / "pyproject.toml", '[project]\nname = "inner"\n')
    assert find_pyproject_config(inner) is None


def test_default_presence_is_tracked(tmp_path: Path) -> None:
    text = "[models.A.fields.x]\ndefault = 0\n[models.A.fields.y]\nalias = 'Y'\n"
    config = load_config(write(tmp_path / "c.toml", text))
    assert config.models["A"].fields["x"].has_default
    assert not config.models["A"].fields["y"].has_default


@pytest.mark.parametrize(
    "text",
    [
        "[models.A.fields.x]\nunknown_key = 1\n",
        "[models.A.fields.x]\nexclude = 'sometimes'\n",
        "[models.A.fields.x]\nrequired = true\ndefault = 1\n",
        "[models.A]\nfeilds = {}\n",
        "[other]\nx = 1\n",
    ],
)
def test_invalid_config_is_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError):
        load_config(write(tmp_path / "c.toml", text))


def test_invalid_toml(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(write(tmp_path / "c.toml", "[[[nope"))


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "missing.toml")


def test_lookup_precedence() -> None:
    class User:
        pass

    config = Config.from_mapping(
        {
            "models": {
                "User": {"fields": {"a": {"alias": "bare"}}},
                f"{User.__module__}.{User.__qualname__}": {"fields": {"a": {"alias": "full"}}},
            }
        }
    )
    assert config.overrides_for(User)["a"].alias == "full"
