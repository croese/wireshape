"""Static typing checks for the Client overloads.

Checked by pyright (``uv run pyright``), never executed by pytest.
"""

from typing import assert_type

import requests
from pydantic import BaseModel

from trequests import DEFAULT, Client


class User(BaseModel):
    id: int


def check(client: Client) -> None:
    assert_type(client.get("/u", response=User), User)
    assert_type(client.get("/u", response=list[User]), list[User])
    assert_type(client.get("/u"), requests.Response)
    assert_type(client.post("/u", body=User(id=1), response=User), User)
    assert_type(client.post("/u", body=User(id=1)), requests.Response)
    assert_type(client.put("/u", body=User(id=1), response=dict[str, User]), dict[str, User])
    assert_type(client.patch("/u", response=User), User)
    assert_type(client.delete("/u"), requests.Response)
    assert_type(client.request("GET", "/u", response=User), User)
    assert_type(client.load(b"{}", User), User)


def check_envelopes(client: Client) -> None:
    assert_type(client.get("/u", response=User, unwrap=["data", 0]), User)
    assert_type(client.get("/u", response=User, unwrap=None), User)
    assert_type(client.get("/u", unwrap=DEFAULT), requests.Response)
    assert_type(client.post("/u", body=User(id=1), wrap=["data"], response=User), User)
    assert_type(client.dump(User(id=1), wrap=None), bytes)
    assert_type(client.load(b"{}", list[User], unwrap=["items"]), list[User])
