"""wireshape demo: one set of models, two incompatible versions of an HR API.

Run from the repository root:

    uv run python examples/employee_directory/demo.py

It starts the fake HR API from server.py on a free local port, then talks to it
over real HTTP. The models below never mention either API's field names or
envelopes; wireshape.toml (next to this file) maps them per API version.
"""

from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path

from pydantic import BaseModel
from server import make_server

from wireshape import (
    Client,
    ConfigError,
    HTTPStatusError,
    ResponseShapeError,
)

CONFIG = Path(__file__).with_name("wireshape.toml")


# -- The models: how *this app* wants to see an employee ---------------------


class Department(BaseModel):
    code: str
    name: str


class Employee(BaseModel):
    employee_id: int
    name: str
    email: str
    hired: date
    department: Department
    salary: int | None = None  # the config makes sure this is never filled in


class NewEmployee(BaseModel):
    name: str
    email: str
    hired: date
    department_code: str


# -- Version-agnostic application code ----------------------------------------
# Nothing below knows whether it is talking to v1 or v2.


def list_employees(client: Client) -> list[Employee]:
    return client.get("/employees", response=list[Employee])


def hire(client: Client, new: NewEmployee) -> Employee:
    # Both versions answer with the new record in their usual list envelope.
    [employee] = client.post("/employees", body=new, response=list[Employee])
    return employee


# -- The demo -----------------------------------------------------------------


def section(title: str) -> None:
    print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")


def show_employees(employees: list[Employee]) -> None:
    for e in employees:
        print(
            f"  #{e.employee_id:<3} {e.name:<20} {e.email:<20} "
            f"hired {e.hired.isoformat()}  {e.department.name}"
        )


def run(base_url: str) -> None:
    v1 = Client(f"{base_url}/v1", config=CONFIG, profile="v1")
    v2 = Client(f"{base_url}/v2", config=CONFIG, profile="v2")

    # 1 ------------------------------------------------------------------------
    section("1. The same function reads both API versions")
    print("Raw v1 JSON for one employee:")
    print("  " + json.dumps(v1.get("/employees").json()["results"][0]))
    print("Raw v2 JSON for the same employee:")
    print("  " + json.dumps(v2.get("/employees").json()["data"]["employees"][0]))

    from_v1 = list_employees(v1)
    from_v2 = list_employees(v2)
    print("\nlist_employees(v1):")
    show_employees(from_v1)
    print("list_employees(v2):")
    show_employees(from_v2)
    print(f"\nfrom_v1 == from_v2: {from_v1 == from_v2}")
    print(f"isinstance(from_v2[0], Employee): {isinstance(from_v2[0], Employee)}")

    # 2 ------------------------------------------------------------------------
    section("2. One request model, two wire formats")
    new = NewEmployee(
        name="Dorothy Vaughan",
        email="dorothy@example.com",
        hired=date(2024, 1, 15),
        department_code="OPS",
    )
    print(f"In Python:  {new!r}")
    print(f"Sent to v1: {v1.dump(new).decode()}")
    print(f"Sent to v2: {v2.dump(new).decode()}")

    # 3 ------------------------------------------------------------------------
    section("3. Hire through v1, read back through v2")
    hired = hire(v1, new)
    print(f"hire(v1, ...) returned: {hired!r}")
    seen_by_v2 = next(e for e in list_employees(v2) if e.employee_id == hired.employee_id)
    print(f"v2 sees:                {seen_by_v2!r}")
    print(f"Same employee: {hired == seen_by_v2}")

    # 4 ------------------------------------------------------------------------
    section("4. Fields the app must never hold")
    raw = v2.get("/employees").json()["data"]["employees"][0]
    print(f"v2 sends salary over the wire: {raw['salary']}")
    print(f"Parsed Employee.salary:        {list_employees(v2)[0].salary}")
    print('(exclude = "receive" drops it before validation)')

    # 5 ------------------------------------------------------------------------
    section("5. Per-call overrides for endpoints that break the pattern")
    print("v1 returns a single employee with no envelope, so turn unwrap off:")
    print(f"  {v1.get('/employees/2', response=Employee, unwrap=None)!r}")
    print("v2 wraps a single employee in a one-item list, so unwrap to index 0:")
    one = v2.get("/employees/2", response=Employee, unwrap=["data", "employees", 0])
    print(f"  {one!r}")

    # 6 ------------------------------------------------------------------------
    section("6. Failures are specific")

    try:
        v2.get("/employees/999", response=Employee, unwrap=["data", "employees", 0])
    except HTTPStatusError as exc:
        print(f"HTTPStatusError:    {exc}")

    try:  # a v1-configured client pointed at the v2 API
        v1.get(f"{base_url}/v2/employees", response=list[Employee])
    except ResponseShapeError as exc:
        print(f"ResponseShapeError: {exc}")

    try:  # skip the envelope, and the strict server refuses the body
        v2.post("/employees", body=new, wrap=None)
    except HTTPStatusError as exc:
        print(f"Server rejected an unwrapped body: {exc.response.json()['error']}")

    try:
        Client(base_url, config=CONFIG, profile="v3")
    except ConfigError as exc:
        print(f"ConfigError:        {exc}")

    v1.close()
    v2.close()


def main() -> None:
    server = make_server()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        run(f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
