from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pydantic
import pytest
from pydantic import BaseModel, Field

from trequests import Config, ConfigError
from trequests._overrides import Resolver


class Address(BaseModel):
    street: str
    zip_code: str


class User(BaseModel):
    id: int
    name: str
    nickname: str
    age: int = 30
    tags: list[str] = Field(default_factory=list)
    address: Address | None = None
    joined: dt.date | None = None


class Team(BaseModel):
    members: list[User]
    lead: User


def resolver(models: dict[str, Any]) -> Resolver:
    return Resolver(Config.from_mapping({"models": models}).resolve())


def fields(**overrides: dict[str, Any]) -> dict[str, Any]:
    return {"fields": overrides}


USER: dict[str, Any] = {"id": 1, "name": "Ada", "nickname": "ada"}


def dumped(r: Resolver, value: Any) -> Any:
    from pydantic_core import to_json

    return json.loads(to_json(r.convert(value), by_alias=True))


def test_no_overrides_returns_original_class() -> None:
    r = resolver({})
    assert r.model(User) is User
    assert r.type(list[User]) == list[User]


def test_derived_model_subclasses_original() -> None:
    r = resolver({"User": fields(nickname={"alias": "nick"})})
    derived = r.model(User)
    assert derived is not User
    assert issubclass(derived, User)
    assert derived.__name__ == "User"
    assert r.model(User) is derived  # cached
    assert r.model(derived) is derived  # idempotent


def test_alias_applies_in_both_directions() -> None:
    r = resolver({"User": fields(nickname={"alias": "nick"})})
    user = r.adapter(User).validate_python({"id": 1, "name": "Ada", "nick": "countess"})
    assert isinstance(user, User)
    assert user.nickname == "countess"
    assert dumped(r, User(**USER))["nick"] == "ada"
    with pytest.raises(pydantic.ValidationError):
        r.adapter(User).validate_python(USER)  # original key no longer accepted


def test_qualified_key_beats_bare_name() -> None:
    qualified = f"{User.__module__}.User"
    r = resolver(
        {
            "User": fields(nickname={"alias": "bare"}),
            qualified: fields(nickname={"alias": "qualified"}),
        }
    )
    assert r.model(User).model_fields["nickname"].alias == "qualified"


def test_required_false_makes_field_optional() -> None:
    r = resolver({"User": fields(nickname={"required": False})})
    user = r.adapter(User).validate_python({"id": 1, "name": "Ada"})
    assert user.nickname is None


def test_required_true_removes_default() -> None:
    r = resolver({"User": fields(age={"required": True}, tags={"required": True})})
    with pytest.raises(pydantic.ValidationError) as info:
        r.adapter(User).validate_python(USER)
    missing = {e["loc"][0] for e in info.value.errors()}
    assert missing == {"age", "tags"}


def test_default_override_is_validated() -> None:
    r = resolver({"User": fields(age={"default": "41"}, tags={"default": ["x"]})})
    user = r.adapter(User).validate_python(USER)
    assert user.age == 41
    assert user.tags == ["x"]


def test_default_factory_preserved_when_not_overridden() -> None:
    r = resolver({"User": fields(tags={"ge": 0}) | fields(nickname={"alias": "n"})})
    a = r.adapter(User).validate_python({"id": 1, "name": "A", "n": "a"})
    b = r.adapter(User).validate_python({"id": 2, "name": "B", "n": "b"})
    assert a.tags == [] and a.tags is not b.tags


def test_exclude_send() -> None:
    r = resolver({"User": fields(age={"exclude": "send"})})
    assert "age" not in dumped(r, User(**USER))
    assert r.adapter(User).validate_python(USER | {"age": 5}).age == 5


def test_exclude_receive() -> None:
    r = resolver({"User": fields(age={"exclude": "receive"})})
    assert r.adapter(User).validate_python(USER | {"age": 5}).age == 30
    assert dumped(r, User(**USER))["age"] == 30


def test_exclude_receive_with_alias_drops_aliased_key() -> None:
    r = resolver({"User": fields(age={"exclude": "both", "alias": "years"})})
    assert r.adapter(User).validate_python(USER | {"years": 5}).age == 30
    assert "years" not in dumped(r, User(**USER))


def test_exclude_receive_requires_default() -> None:
    r = resolver({"User": fields(name={"exclude": "receive"})})
    with pytest.raises(ConfigError, match="needs a default"):
        r.model(User)


def test_exclude_receive_with_required_false_is_allowed() -> None:
    r = resolver({"User": fields(name={"exclude": "receive", "required": False})})
    assert r.adapter(User).validate_python(USER).name is None


def test_constraints() -> None:
    r = resolver(
        {"User": fields(age={"ge": 0, "le": 150}, name={"min_length": 2, "pattern": "^[A-Z]"})}
    )
    adapter = r.adapter(User)
    adapter.validate_python(USER | {"age": 150})
    for bad in ({"age": -1}, {"age": 151}, {"name": "A"}, {"name": "ada"}):
        with pytest.raises(pydantic.ValidationError):
            adapter.validate_python(USER | bad)


def test_code_constraints_are_kept() -> None:
    class Bounded(BaseModel):
        n: int = Field(le=10)

    r = resolver({"Bounded": fields(n={"ge": 0})})
    adapter = r.adapter(Bounded)
    with pytest.raises(pydantic.ValidationError):
        adapter.validate_python({"n": 11})
    with pytest.raises(pydantic.ValidationError):
        adapter.validate_python({"n": -1})


def test_date_format() -> None:
    r = resolver({"User": fields(joined={"format": "%d/%m/%Y"})})
    user = r.adapter(User).validate_python(USER | {"joined": "02/01/2024"})
    assert user.joined == dt.date(2024, 1, 2)
    assert dumped(r, user)["joined"] == "02/01/2024"
    assert dumped(r, User(**USER))["joined"] is None
    with pytest.raises(pydantic.ValidationError):
        r.adapter(User).validate_python(USER | {"joined": "2024-01-02"})


def test_datetime_format() -> None:
    class Event(BaseModel):
        at: dt.datetime

    r = resolver({"Event": fields(at={"format": "%Y%m%dT%H%M"})})
    event = r.adapter(Event).validate_python({"at": "20240102T0304"})
    assert event.at == dt.datetime(2024, 1, 2, 3, 4)
    assert dumped(r, event) == {"at": "20240102T0304"}


def test_format_on_non_date_field_is_rejected() -> None:
    r = resolver({"User": fields(name={"format": "%Y"})})
    with pytest.raises(ConfigError, match="only applies"):
        r.model(User)


def test_unknown_field_is_rejected() -> None:
    r = resolver({"User": fields(nope={"alias": "x"})})
    with pytest.raises(ConfigError, match="nope"):
        r.model(User)


def test_nested_models_are_rewritten() -> None:
    r = resolver({"Address": fields(zip_code={"alias": "zip"})})
    assert r.model(User) is not User  # changed only through nesting
    payload = USER | {"address": {"street": "Main", "zip": "12345"}}
    user = r.adapter(User).validate_python(payload)
    assert user.address is not None and user.address.zip_code == "12345"
    assert dumped(r, User(**USER, address=Address(street="Main", zip_code="1")))["address"] == {
        "street": "Main",
        "zip": "1",
    }


def test_generic_containers() -> None:
    r = resolver({"User": fields(nickname={"alias": "nick"})})
    raw = {"id": 1, "name": "A", "nick": "a"}
    users = r.adapter(list[User]).validate_python([raw, raw])
    assert [u.nickname for u in users] == ["a", "a"]
    by_id = r.adapter(dict[str, User]).validate_python({"x": raw})
    assert by_id["x"].nickname == "a"
    team = r.adapter(Team).validate_python({"members": [raw], "lead": raw})
    assert team.lead.nickname == "a"
    assert dumped(r, [User(**USER)])[0]["nick"] == "ada"
    assert dumped(r, {"k": User(**USER)})["k"]["nick"] == "ada"


def test_self_referencing_model() -> None:
    class Node(BaseModel):
        value: int
        children: list[Node] = []

    Node.model_rebuild()
    r = resolver({"Node": fields(value={"alias": "v"})})
    node = r.adapter(Node).validate_python({"v": 1, "children": []})
    assert node.value == 1


class Employee(BaseModel):
    employee_id: int
    name: str


def test_path_reads_nested_value() -> None:
    r = resolver({"Employee": fields(employee_id={"path": ["emp", "ids", "empId"]})})
    e = r.adapter(Employee).validate_python({"emp": {"ids": {"empId": 7}}, "name": "A"})
    assert e.employee_id == 7
    assert isinstance(e, Employee)


def test_path_with_list_index() -> None:
    r = resolver({"Employee": fields(employee_id={"path": ["ids", 1]})})
    e = r.adapter(Employee).validate_python({"ids": [5, 7], "name": "A"})
    assert e.employee_id == 7


def test_path_missing_reports_location() -> None:
    r = resolver({"Employee": fields(employee_id={"path": ["identity", "employeeNumber"]})})
    with pytest.raises(pydantic.ValidationError) as info:
        r.adapter(Employee).validate_python({"identity": {}, "name": "A"})
    assert info.value.errors()[0]["loc"] == ("identity", "employeeNumber")


def test_path_is_receive_only() -> None:
    r = resolver({"Employee": fields(employee_id={"path": ["emp", "id"]})})
    assert dumped(r, Employee(employee_id=1, name="A")) == {"employee_id": 1, "name": "A"}


def test_path_with_alias_sends_alias() -> None:
    r = resolver({"Employee": fields(employee_id={"path": ["emp", "id"], "alias": "empId"})})
    e = r.adapter(Employee).validate_python({"emp": {"id": 3}, "name": "A"})
    assert e.employee_id == 3
    assert dumped(r, e) == {"empId": 3, "name": "A"}


def test_path_with_exclude_receive_rejected() -> None:
    r = resolver(
        {"Employee": fields(employee_id={"path": ["a"], "exclude": "receive", "default": 0})}
    )
    with pytest.raises(ConfigError, match="path"):
        r.model(Employee)


def test_derived_instances_compare_equal_to_originals() -> None:
    r = resolver({"User": fields(nickname={"alias": "nick"}), "Address": fields()})
    parsed = r.adapter(User).validate_python({"id": 1, "name": "A", "nick": "a"})
    built = User(id=1, name="A", nickname="a")
    assert type(parsed) is not User
    assert parsed == built
    assert built == parsed
    assert parsed != User(id=2, name="A", nickname="a")
    assert parsed != Address(street="x", zip_code="y")
    assert parsed != "not a model"


def test_equality_across_two_resolvers() -> None:
    a = resolver({"User": fields(nickname={"alias": "nick"})})
    b = resolver({"User": fields(nickname={"alias": "handle"})})
    from_a = a.adapter(User).validate_python({"id": 1, "name": "A", "nick": "a"})
    from_b = b.adapter(User).validate_python({"id": 1, "name": "A", "handle": "a"})
    assert from_a == from_b
    rehomed = b.convert(from_a)  # a model from client A sent through client B
    assert dumped(b, rehomed)["handle"] == "a"


def test_aliases_accept_any_listed_name() -> None:
    r = resolver({"Employee": fields(employee_id={"aliases": ["empId", ["ids", "id"]]})})
    adapter = r.adapter(Employee)
    for payload in (
        {"employee_id": 1, "name": "A"},  # the normal key still works
        {"empId": 1, "name": "A"},
        {"ids": {"id": 1}, "name": "A"},
    ):
        assert adapter.validate_python(payload).employee_id == 1


def test_aliases_first_match_wins() -> None:
    r = resolver({"Employee": fields(employee_id={"aliases": ["a", "b"]})})
    adapter = r.adapter(Employee)
    assert adapter.validate_python({"employee_id": 1, "a": 2, "name": "A"}).employee_id == 1
    assert adapter.validate_python({"b": 3, "a": 2, "name": "A"}).employee_id == 2


def test_aliases_after_alias_and_path() -> None:
    r = resolver({"Employee": fields(employee_id={"alias": "empId", "aliases": ["uid"]})})
    adapter = r.adapter(Employee)
    assert adapter.validate_python({"empId": 1, "name": "A"}).employee_id == 1
    assert adapter.validate_python({"uid": 2, "name": "A"}).employee_id == 2
    with pytest.raises(pydantic.ValidationError):  # alias replaces the field name
        adapter.validate_python({"employee_id": 3, "name": "A"})

    r = resolver({"Employee": fields(employee_id={"path": ["identity", "id"], "aliases": ["uid"]})})
    adapter = r.adapter(Employee)
    assert adapter.validate_python({"identity": {"id": 1}, "name": "A"}).employee_id == 1
    assert adapter.validate_python({"uid": 2, "name": "A"}).employee_id == 2


def test_aliases_keep_code_declared_choices() -> None:
    class Legacy(BaseModel):
        n: int = Field(validation_alias=pydantic.AliasChoices("num", "number"))

    r = resolver({"Legacy": fields(n={"aliases": ["count"]})})
    adapter = r.adapter(Legacy)
    for key in ("num", "number", "count"):
        assert adapter.validate_python({key: 5}).n == 5


def test_aliases_are_receive_only() -> None:
    r = resolver({"Employee": fields(employee_id={"aliases": ["empId"]})})
    e = r.adapter(Employee).validate_python({"empId": 1, "name": "A"})
    assert dumped(r, e) == {"employee_id": 1, "name": "A"}


def test_aliases_missing_value_is_an_error() -> None:
    r = resolver({"Employee": fields(employee_id={"aliases": ["empId"]})})
    with pytest.raises(pydantic.ValidationError):
        r.adapter(Employee).validate_python({"name": "A"})


def test_aliases_with_exclude_receive_rejected() -> None:
    r = resolver(
        {"Employee": fields(employee_id={"aliases": ["x"], "exclude": "both", "default": 0})}
    )
    with pytest.raises(ConfigError, match="aliases"):
        r.model(Employee)
