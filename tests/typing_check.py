"""Static typing checks for the Client overloads.

Checked by pyright (``uv run pyright``), never executed by pytest.
"""

from typing import assert_type

import requests
from pydantic import BaseModel

from trequests import Client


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
