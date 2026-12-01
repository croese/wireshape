from __future__ import annotations

from pathlib import Path

import pytest

from wireshape import Config, ConfigError, find_pyproject_config, load_config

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
    config = load_config(write(tmp_path / "wireshape.toml", STANDALONE))
    assert config.models["User"].fields["user_id"].alias == "userId"
    age = config.models["app.models.User"].fields["age"]
    assert age.ge == 0
    assert age.exclude == "send"


def test_load_explicit_pyproject_reads_tool_table(tmp_path: Path) -> None:
    text = '[project]\nname = "x"\n\n[tool.wireshape.models.User.fields.id]\nalias = "ID"\n'
    config = load_config(write(tmp_path / "pyproject.toml", text))
    assert config.models["User"].fields["id"].alias == "ID"


def test_find_pyproject_walks_up(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", '[tool.wireshape.models.A.fields.x]\nalias = "X"\n')
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    config = find_pyproject_config(nested)
    assert config is not None
    assert config.models["A"].fields["x"].alias == "X"


def test_find_pyproject_defaults_to_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path / "pyproject.toml", '[tool.wireshape.models.A.fields.x]\nalias = "X"\n')
    monkeypatch.chdir(tmp_path)
    assert find_pyproject_config() is not None


def test_find_pyproject_stops_at_nearest(tmp_path: Path) -> None:
    write(tmp_path / "pyproject.toml", '[tool.wireshape.models.A.fields.x]\nalias = "X"\n')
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


PROFILES = """
unwrap = ["data"]
wrap = ["data"]

[models.Employee.fields.employee_id]
alias = "id"
default = 0

[models.Employee.fields.hired]
format = "%Y-%m-%d"

[profiles.v1]

[profiles.v2]
unwrap = ["data", "employees"]
wrap = []

[profiles.v2.models."app.Employee".fields.employee_id]
path = ["identity", "employeeNumber"]
required = true
"""


class Employee:
    pass


Employee.__module__ = "app"


def test_profiles_parse_and_resolve(tmp_path: Path) -> None:
    config = load_config(write(tmp_path / "c.toml", PROFILES))
    assert set(config.profiles) == {"v1", "v2"}

    base = config.resolve()
    assert (base.unwrap, base.wrap) == (("data",), ("data",))

    v1 = config.resolve("v1")  # empty profile inherits everything
    assert (v1.unwrap, v1.wrap) == (("data",), ("data",))
    assert v1.overrides_for(Employee) == base.overrides_for(Employee)

    v2 = config.resolve("v2")
    assert v2.unwrap == ("data", "employees")
    assert v2.wrap == ()  # [] clears the base value


def test_profile_merges_key_by_key(tmp_path: Path) -> None:
    config = load_config(write(tmp_path / "c.toml", PROFILES))
    emp = config.resolve("v2").overrides_for(Employee)
    employee_id = emp["employee_id"]
    assert employee_id.alias == "id"  # inherited from base
    assert employee_id.path == ("identity", "employeeNumber")  # added by profile
    assert employee_id.required is True  # replaces the base default...
    assert not employee_id.has_default  # ...rather than conflicting with it
    assert emp["hired"].format == "%Y-%m-%d"  # untouched field inherited


def test_profile_default_replaces_base_required() -> None:
    config = Config.from_mapping(
        {
            "models": {"Employee": {"fields": {"x": {"required": True}}}},
            "profiles": {"p": {"models": {"Employee": {"fields": {"x": {"default": 1}}}}}},
        }
    )
    x = config.resolve("p").overrides_for(Employee)["x"]
    assert x.has_default and x.default == 1 and x.required is None


def test_unknown_profile() -> None:
    config = Config.from_mapping({"profiles": {"v1": {}}})
    with pytest.raises(ConfigError, match=r"unknown profile 'v3' \(available: v1\)"):
        config.resolve("v3")


@pytest.mark.parametrize(
    "text",
    [
        "[models.A.fields.x]\npath = []\n",
        "[models.A.fields.x]\npath = [0, 'a']\n",
        "wrap = [0]\n",
        "[profiles.v2]\nprofiles = {}\n",  # no nesting profiles
        "[profiles.v2]\nunknown = 1\n",
    ],
)
def test_invalid_profile_config(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError):
        load_config(write(tmp_path / "c.toml", text))


def test_mixed_aliases_parse_from_toml(tmp_path: Path) -> None:
    text = '[models.A.fields.x]\naliases = ["userId", "uid", ["identity", "id", 0]]\n'
    config = load_config(write(tmp_path / "c.toml", text))
    assert config.models["A"].fields["x"].aliases == ("userId", "uid", ("identity", "id", 0))


@pytest.mark.parametrize("aliases", ["[]", "[[]]", "[[0, 'a']]", "[1]", "'userId'"])
def test_invalid_aliases(tmp_path: Path, aliases: str) -> None:
    with pytest.raises(ConfigError):
        load_config(write(tmp_path / "c.toml", f"[models.A.fields.x]\naliases = {aliases}\n"))


def test_profile_aliases_replace_base_list() -> None:
    class A:
        pass

    config = Config.from_mapping(
        {
            "models": {"A": {"fields": {"x": {"aliases": ["one", "two"], "alias": "X"}}}},
            "profiles": {"p": {"models": {"A": {"fields": {"x": {"aliases": ["three"]}}}}}},
        }
    )
    x = config.resolve("p").overrides_for(A)["x"]
    assert x.aliases == ("three",)
    assert x.alias == "X"
