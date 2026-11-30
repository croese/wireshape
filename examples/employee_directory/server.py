"""A fake HR API that serves the same employees in two incompatible shapes.

Standard library only. Run it on its own with ``python server.py [port]`` to
poke at it with curl, or let ``demo.py`` start it in the background.

v1 (legacy)                                v2 (current)
-----------------------------------------  -----------------------------------------
GET  /v1/employees                         GET  /v2/employees
  {"results": [<v1 employee>], "count": n}   {"data": {"employees": [<v2 employee>]},
                                              "meta": {"total": n}}
GET  /v1/employees/<id>                    GET  /v2/employees/<id>
  <v1 employee>          (no envelope)       {"data": {"employees": [<v2 employee>]}}
POST /v1/employees                         POST /v2/employees
  {"employee": {"full_name", "mail",         {"data": {"displayName", "email",
                "start_date": "dd/mm/YYYY",            "hiredOn": "YYYY-MM-DD",
                "dept_code"}}                          "departmentCode"}}
  -> {"results": [<new>], "count": 1}        -> {"data": {"employees": [<new>]}}

v1 employee:                               v2 employee:
  {"emp": {"ids": {"empId": 7}},             {"identity": {"employeeNumber": 7},
   "full_name": "Ada Lovelace",               "displayName": "Ada Lovelace",
   "mail": "ada@example.com",                 "email": "ada@example.com",
   "start_date": "04/03/2021",                "hiredOn": "2021-03-04",
   "dept": {"code": "ENG",                    "department": {"code": "ENG",
            "title": "Engineering"}}                         "name": "Engineering"},
                                              "salary": 120000}
"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DEPARTMENTS = {"ENG": "Engineering", "OPS": "Operations", "FIN": "Finance"}


class Directory:
    """In-memory employee store shared by both API versions."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.employees: dict[int, dict[str, Any]] = {}
        self.next_id = 1
        self.add("Ada Lovelace", "ada@example.com", date(2021, 3, 4), "ENG", 120_000)
        self.add("Grace Hopper", "grace@example.com", date(2019, 11, 18), "ENG", 135_000)
        self.add("Katherine Johnson", "kj@example.com", date(2022, 6, 1), "OPS", 98_000)

    def add(self, name: str, email: str, hired: date, dept: str, salary: int) -> dict[str, Any]:
        with self.lock:
            record = {
                "id": self.next_id,
                "name": name,
                "email": email,
                "hired": hired,
                "dept": dept,
                "salary": salary,
            }
            self.employees[self.next_id] = record
            self.next_id += 1
            return record


def v1_employee(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "emp": {"ids": {"empId": r["id"]}},
        "full_name": r["name"],
        "mail": r["email"],
        "start_date": r["hired"].strftime("%d/%m/%Y"),
        "dept": {"code": r["dept"], "title": DEPARTMENTS[r["dept"]]},
    }


def v2_employee(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "identity": {"employeeNumber": r["id"]},
        "displayName": r["name"],
        "email": r["email"],
        "hiredOn": r["hired"].isoformat(),
        "department": {"code": r["dept"], "name": DEPARTMENTS[r["dept"]]},
        "salary": r["salary"],
    }


class BadRequest(Exception):
    pass


def _require(body: Any, *keys: str) -> dict[str, Any]:
    """Accept exactly the given keys, so a body in the wrong shape is rejected."""
    if not isinstance(body, dict) or set(body) != set(keys):
        got = sorted(body) if isinstance(body, dict) else type(body).__name__
        raise BadRequest(f"expected exactly {sorted(keys)}, got {got}")
    return body


class Handler(BaseHTTPRequestHandler):
    directory: Directory  # set by make_server

    def log_message(self, format: str, *args: Any) -> None:
        pass  # keep the demo output clean

    def _send(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _route(self) -> tuple[str, str | None]:
        parts = self.path.strip("/").split("/")
        if len(parts) not in (2, 3) or parts[0] not in ("v1", "v2") or parts[1] != "employees":
            return "", None
        return parts[0], parts[2] if len(parts) == 3 else None

    def do_GET(self) -> None:
        version, ident = self._route()
        if not version:
            return self._send(404, {"error": "not found"})
        render = v1_employee if version == "v1" else v2_employee
        if ident is None:
            items = [render(r) for r in self.directory.employees.values()]
            if version == "v1":
                return self._send(200, {"results": items, "count": len(items)})
            return self._send(200, {"data": {"employees": items}, "meta": {"total": len(items)}})
        record = self.directory.employees.get(int(ident)) if ident.isdigit() else None
        if record is None:
            return self._send(404, {"error": f"no employee {ident}"})
        if version == "v1":
            return self._send(200, render(record))
        return self._send(200, {"data": {"employees": [render(record)]}})

    def do_POST(self) -> None:
        version, ident = self._route()
        if not version or ident is not None:
            return self._send(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if version == "v1":
                fields = _require(
                    _require(body, "employee")["employee"],
                    "full_name",
                    "mail",
                    "start_date",
                    "dept_code",
                )
                record = self.directory.add(
                    fields["full_name"],
                    fields["mail"],
                    datetime.strptime(fields["start_date"], "%d/%m/%Y").date(),
                    fields["dept_code"],
                    salary=90_000,
                )
                return self._send(201, {"results": [v1_employee(record)], "count": 1})
            fields = _require(
                _require(body, "data")["data"],
                "displayName",
                "email",
                "hiredOn",
                "departmentCode",
            )
            record = self.directory.add(
                fields["displayName"],
                fields["email"],
                date.fromisoformat(fields["hiredOn"]),
                fields["departmentCode"],
                salary=90_000,
            )
            return self._send(201, {"data": {"employees": [v2_employee(record)]}})
        except (BadRequest, ValueError, KeyError) as exc:
            return self._send(400, {"error": str(exc)})


def make_server(port: int = 0) -> ThreadingHTTPServer:
    """Create a server on localhost (port 0 picks a free port)."""
    handler = type("BoundHandler", (Handler,), {"directory": Directory()})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


if __name__ == "__main__":
    server = make_server(int(sys.argv[1]) if len(sys.argv) > 1 else 8000)
    print(f"HR API on http://127.0.0.1:{server.server_port} (Ctrl+C to stop)")
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
