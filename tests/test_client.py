from __future__ import annotations

import datetime
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import requests
import responses
from pydantic import BaseModel
from responses import matchers

from trequests import (
    Client,
    Config,
    ConfigError,
    HTTPStatusError,
    ResponseShapeError,
    ResponseValidationError,
)

BASE = "https://api.example.test"


class NewUser(BaseModel):
    name: str
    password: str


class User(BaseModel):
    id: int
    name: str
    password: str = ""


@pytest.fixture
def mocked() -> Iterator[responses.RequestsMock]:
    with responses.RequestsMock() as rsps:
        yield rsps


@pytest.fixture
def client() -> Iterator[Client]:
    with Client(BASE, config=Config()) as c:
        yield c


def test_get_typed(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.get(f"{BASE}/users/1", json={"id": 1, "name": "Ada"})
    user = client.get("/users/1", response=User)
    assert user == User(id=1, name="Ada")


def test_get_list(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.get(f"{BASE}/users", json=[{"id": 1, "name": "A"}, {"id": 2, "name": "B"}])
    users = client.get("users", response=list[User])
    assert [u.id for u in users] == [1, 2]


def test_raw_response_when_no_type(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.get(f"{BASE}/health", body="ok")
    resp = client.get("/health")
    assert isinstance(resp, requests.Response)
    assert resp.text == "ok"


def test_post_body_and_response(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.post(
        f"{BASE}/users",
        match=[
            matchers.json_params_matcher({"name": "Ada", "password": "pw"}),
            matchers.header_matcher({"Content-Type": "application/json"}),
        ],
        json={"id": 7, "name": "Ada"},
        status=201,
    )
    created = client.post("/users", body=NewUser(name="Ada", password="pw"), response=User)
    assert created.id == 7


@pytest.mark.parametrize("method", ["put", "patch"])
def test_put_patch(mocked: responses.RequestsMock, client: Client, method: str) -> None:
    mocked.add(method.upper(), f"{BASE}/users/1", json={"id": 1, "name": "B"})
    send = getattr(client, method)
    assert send("/users/1", body={"name": "B"}, response=User).name == "B"


def test_delete(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.delete(f"{BASE}/users/1", status=204)
    assert client.delete("/users/1").status_code == 204


def test_absolute_url_bypasses_base(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.get("https://other.test/x", json={"id": 1, "name": "A"})
    assert client.get("https://other.test/x", response=User).id == 1


def test_kwargs_pass_through(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.get(
        f"{BASE}/users",
        match=[
            matchers.query_param_matcher({"page": "2"}),
            matchers.header_matcher({"X-Token": "t"}),
        ],
        json=[],
    )
    assert (
        client.get("/users", response=list[User], params={"page": 2}, headers={"X-Token": "t"})
        == []
    )


def test_body_and_json_conflict(client: Client) -> None:
    with pytest.raises(TypeError):
        client.post("/x", body={"a": 1}, json={"a": 1})


def test_http_error(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.get(f"{BASE}/missing", status=404)
    with pytest.raises(HTTPStatusError) as info:
        client.get("/missing", response=User)
    assert info.value.status_code == 404


def test_http_error_disabled(mocked: responses.RequestsMock) -> None:
    mocked.get(f"{BASE}/missing", status=404)
    with Client(BASE, config=Config(), raise_for_status=False) as c:
        assert c.get("/missing").status_code == 404


def test_validation_error(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.get(f"{BASE}/users/1", json={"id": "not-an-int", "name": "A"})
    with pytest.raises(ResponseValidationError) as info:
        client.get("/users/1", response=User)
    assert info.value.errors()[0]["loc"] == ("id",)
    assert info.value.response.status_code == 200


def test_invalid_json_is_validation_error(mocked: responses.RequestsMock, client: Client) -> None:
    mocked.get(f"{BASE}/users/1", body="<html>")
    with pytest.raises(ResponseValidationError):
        client.get("/users/1", response=User)


def test_default_timeout(mocked: responses.RequestsMock) -> None:
    mocked.get(f"{BASE}/x", match=[matchers.request_kwargs_matcher({"timeout": 3})])
    with Client(BASE, config=Config(), timeout=3) as c:
        c.get("/x")


def test_external_session_not_closed() -> None:
    session = requests.Session()
    closed: list[bool] = []
    session.close = lambda: closed.append(True)  # type: ignore[method-assign]
    Client(session=session, config=Config()).close()
    assert closed == []


def test_overrides_from_toml_file(mocked: responses.RequestsMock, tmp_path: Path) -> None:
    config = tmp_path / "trequests.toml"
    config.write_text(
        "[models.User.fields.id]\nalias = 'userId'\n"
        "[models.User.fields.password]\nexclude = 'both'\n"
        "[models.NewUser.fields.name]\nalias = 'fullName'\n"
    )
    mocked.post(
        f"{BASE}/users",
        match=[matchers.json_params_matcher({"fullName": "Ada", "password": "pw"})],
        json={"userId": 3, "name": "Ada", "password": "leaked"},
    )
    with Client(BASE, config=config) as c:
        user = c.post("/users", body=NewUser(name="Ada", password="pw"), response=User)
        assert user.id == 3
        assert user.password == ""
        assert isinstance(user, User)
        assert json.loads(c.dump(user)) == {"userId": 3, "name": "Ada"}


def test_config_discovered_from_pyproject(
    mocked: responses.RequestsMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.trequests.models.User.fields.id]\nalias = 'ID'\n"
    )
    monkeypatch.chdir(tmp_path)
    mocked.get(f"{BASE}/u", json={"ID": 5, "name": "A"})
    with Client(BASE) as c:
        assert c.get("/u", response=User).id == 5


# -- profiles & envelopes ----------------------------------------------------


class Employee(BaseModel):
    employee_id: int
    name: str


EMPLOYEE_CONFIG = """
[profiles.v1]
unwrap = ["results"]
wrap = ["employee"]

[profiles.v1.models.Employee.fields.employee_id]
path = ["emp", "ids", "empId"]
alias = "empId"

[profiles.v2]
unwrap = ["data", "employees"]
wrap = ["data"]

[profiles.v2.models.Employee.fields.employee_id]
path = ["identity", "employeeNumber"]
alias = "employeeNumber"
"""

V1_LIST = {"results": [{"emp": {"ids": {"empId": 7}}, "name": "Ada"}], "count": 1}
V2_LIST = {"data": {"employees": [{"identity": {"employeeNumber": 7}, "name": "Ada"}]}}


@pytest.fixture
def employee_config(tmp_path: Path) -> Path:
    path = tmp_path / "trequests.toml"
    path.write_text(EMPLOYEE_CONFIG)
    return path


@pytest.mark.parametrize(("profile", "payload"), [("v1", V1_LIST), ("v2", V2_LIST)])
def test_same_model_across_api_versions(
    mocked: responses.RequestsMock, employee_config: Path, profile: str, payload: object
) -> None:
    mocked.get(f"{BASE}/employees", json=payload)
    with Client(BASE, config=employee_config, profile=profile) as c:
        employees = c.get("/employees", response=list[Employee])
    assert employees == [Employee(employee_id=7, name="Ada")]
    assert all(isinstance(e, Employee) for e in employees)


@pytest.mark.parametrize(
    ("profile", "sent"),
    [
        ("v1", {"employee": {"empId": 7, "name": "Ada"}}),
        ("v2", {"data": {"employeeNumber": 7, "name": "Ada"}}),
    ],
)
def test_wrap_request_body(
    mocked: responses.RequestsMock, employee_config: Path, profile: str, sent: dict[str, object]
) -> None:
    mocked.post(f"{BASE}/employees", match=[matchers.json_params_matcher(sent)])
    with Client(BASE, config=employee_config, profile=profile) as c:
        c.post("/employees", body=Employee(employee_id=7, name="Ada"))


def test_per_request_unwrap_and_wrap(mocked: responses.RequestsMock, employee_config: Path) -> None:
    mocked.get(f"{BASE}/count", json={"count": 3})
    mocked.get(f"{BASE}/one", json={"results": [{"emp": {"ids": {"empId": 1}}, "name": "A"}]})
    mocked.post(f"{BASE}/raw", match=[matchers.json_params_matcher({"k": 1})])
    with Client(BASE, config=employee_config, profile="v1") as c:
        assert c.get("/count", response=dict[str, int], unwrap=None) == {"count": 3}
        assert c.get("/one", response=Employee, unwrap=["results", 0]).employee_id == 1
        c.post("/raw", body={"k": 1}, wrap=None)


def test_raw_response_is_never_unwrapped(
    mocked: responses.RequestsMock, employee_config: Path
) -> None:
    mocked.get(f"{BASE}/employees", json=V1_LIST)
    with Client(BASE, config=employee_config, profile="v1") as c:
        assert c.get("/employees").json() == V1_LIST


def test_missing_envelope_is_shape_error(
    mocked: responses.RequestsMock, employee_config: Path
) -> None:
    mocked.get(f"{BASE}/employees", json={"data": {"staff": []}})
    with (
        Client(BASE, config=employee_config, profile="v2") as c,
        pytest.raises(ResponseShapeError) as info,
    ):
        c.get("/employees", response=list[Employee])
    assert info.value.path == ("data", "employees")
    assert info.value.response is not None
    assert "no 'employees' at data" in str(info.value)


def test_unwrap_index_out_of_range(client: Client) -> None:
    with pytest.raises(ResponseShapeError, match=r"cannot unwrap 'items\[2\]'"):
        client.load(b'{"items": [1]}', int, unwrap=["items", 2])


def test_unwrap_keeps_json_mode_semantics(client: Client) -> None:
    class Strict(BaseModel, strict=True):
        when: datetime.date

    got = client.load(b'{"d": {"when": "2024-01-02"}}', Strict, unwrap=["d"])
    assert got.when == datetime.date(2024, 1, 2)


def test_unwrap_invalid_json_is_validation_error(
    mocked: responses.RequestsMock, employee_config: Path
) -> None:
    mocked.get(f"{BASE}/employees", body="<html>")
    with (
        Client(BASE, config=employee_config, profile="v1") as c,
        pytest.raises(ResponseValidationError),
    ):
        c.get("/employees", response=list[Employee])


def test_dump_and_load_use_profile(employee_config: Path) -> None:
    with Client(config=employee_config, profile="v2") as c:
        emp = Employee(employee_id=7, name="Ada")
        assert json.loads(c.dump(emp)) == {"data": {"employeeNumber": 7, "name": "Ada"}}
        assert json.loads(c.dump(emp, wrap=None)) == {"employeeNumber": 7, "name": "Ada"}
        assert c.load(json.dumps(V2_LIST), list[Employee]) == [emp]


def test_unknown_profile_fails_fast(employee_config: Path) -> None:
    with pytest.raises(ConfigError, match="unknown profile"):
        Client(config=employee_config, profile="v9")
