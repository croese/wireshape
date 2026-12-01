# Example: one model, two API versions

This example uses a fake HR API that serves the same employees through two
incompatible versions. `demo.py` talks to both with a single set of pydantic
models. Every difference between the versions is handled in
[`wireshape.toml`](wireshape.toml), so the application code never checks which
version it's using.

```sh
# from the repository root
uv run python examples/employee_directory/demo.py
```

The demo starts the server from [`server.py`](server.py) on a free local port
and makes real HTTP requests to it; nothing is mocked. The server is strict:
it rejects request bodies that aren't in its own version's shape.

## What differs between the versions

The same employee, as each version returns it:

```jsonc
// v1: GET /v1/employees  →  {"results": [ ... ], "count": 3}
{"emp": {"ids": {"empId": 1}}, "full_name": "Ada Lovelace", "mail": "ada@example.com",
 "start_date": "04/03/2021", "dept": {"code": "ENG", "title": "Engineering"}}

// v2: GET /v2/employees  →  {"data": {"employees": [ ... ]}, "meta": {...}}
{"identity": {"employeeNumber": 1}, "displayName": "Ada Lovelace", "email": "ada@example.com",
 "hiredOn": "2021-03-04", "department": {"code": "ENG", "name": "Engineering"},
 "salary": 120000}
```

| Difference                  | v1                        | v2                                  | Handled by                       |
| --------------------------- | ------------------------- | ----------------------------------- | -------------------------------- |
| Response envelope           | `{"results": [...]}`      | `{"data": {"employees": [...]}}`    | `unwrap` per profile             |
| Request envelope            | `{"employee": {...}}`     | `{"data": {...}}`                   | `wrap` per profile               |
| Employee ID                 | `emp.ids.empId`           | `identity.employeeNumber`           | `path` per profile               |
| Field names                 | `full_name`, `mail`, ...  | `displayName`, `hiredOn`, ...       | `alias` per profile              |
| Hire date                   | `"04/03/2021"`            | `"2021-03-04"`                      | `format` in the v1 profile       |
| Department name             | `title`                   | `name`                              | `aliases` in the base layer      |
| Salary                      | not sent                  | sent                                | `exclude = "receive"`, base layer |

## What the demo shows

1. **Reading.** `list_employees(client)` returns identical `Employee` lists
   from both versions. The lists compare equal, and every item is a real
   `Employee`.
2. **Sending.** One `NewEmployee` becomes each version's wire format, which
   `client.dump()` prints. Dates are rendered as `15/01/2024` for v1 and
   `2024-01-15` for v2.
3. **Round trip.** An employee hired through v1 is read back through v2 and
   compares equal.
4. **Fields the app never holds.** v2 sends `salary`, but the parsed
   `Employee.salary` is `None`.
5. **Per-call overrides.** Two endpoints don't follow their version's usual
   envelope, so the call overrides it: `unwrap=None` for v1's bare
   single-employee response, and `unwrap=["data", "employees", 0]` for v2.
6. **Specific errors.**
   - `HTTPStatusError` for a missing employee.
   - `ResponseShapeError` when a v1-configured client reads the v2 API.
   - The server's own 400 when the envelope is skipped with `wrap=None`.
   - `ConfigError` for an unknown profile.

## Running the server on its own

```sh
uv run python examples/employee_directory/server.py 8000
curl localhost:8000/v1/employees
curl localhost:8000/v2/employees/1
```
