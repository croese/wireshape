# trequests

Strongly typed HTTP calls on top of [`requests`](https://requests.readthedocs.io/).
You declare the type you send and the type you expect back as
[pydantic](https://docs.pydantic.dev/) models, and trequests handles the JSON
serialization and validation. Field-level details such as wire names, defaults,
exclusions, constraints and date formats can be adjusted from a TOML file
without touching the models.

Requires Python 3.13+.

## Quick start

```python
from pydantic import BaseModel
from trequests import Client


class NewUser(BaseModel):
    name: str
    email: str


class User(BaseModel):
    id: int
    name: str
    email: str


with Client("https://api.example.com") as client:
    user = client.get("/users/1", response=User)  # -> User
    users = client.get("/users", response=list[User])  # -> list[User]
    created = client.post(
        "/users", body=NewUser(name="Ada", email="ada@example.com"), response=User
    )
    raw = client.get("/health")  # -> requests.Response
```

- `response=` takes any type pydantic can validate: a model, `list[Model]`,
  `dict[str, Model]` and so on. Without it you get the raw `requests.Response`.
  Type checkers infer the return type from it.
- `body=` takes a model, or anything pydantic can serialize such as dicts and
  lists. It's sent as JSON with `Content-Type: application/json`.
- Any other keyword argument (`params`, `headers`, `auth`, `timeout`, ...) goes
  straight to `requests.Session.request`.
- The verbs are `get`, `post`, `put`, `patch` and `delete`, plus
  `request(method, url, ...)` for anything else.

### Client options

```python
Client(
    base_url=None,  # prefix for relative URLs; absolute URLs bypass it
    config=None,  # Config, or a path to a TOML file (see below)
    session=None,  # bring your own requests.Session (not closed by the client)
    raise_for_status=True,  # raise HTTPStatusError on 4xx/5xx
    timeout=None,  # default timeout for every request
)
```

`client.dump(obj) -> bytes` and `client.load(data, Type)` expose the same
serialization, with overrides applied, without making a request.

### Errors

All errors derive from `trequests.TrequestsError`:

| Exception                 | When                                                                 |
| ------------------------- | -------------------------------------------------------------------- |
| `HTTPStatusError`         | 4xx/5xx response (`.response`, `.status_code`)                       |
| `ResponseValidationError` | body isn't valid JSON or doesn't match `response=` (`.response`, `.errors()`) |
| `ConfigError`             | invalid TOML, unknown keys, or overrides that don't fit the model    |

## TOML field overrides

### Where config comes from

1. `Client(config="path/to/trequests.toml")`: a standalone file. If the file is
   named `pyproject.toml`, its `[tool.trequests]` table is used.
2. `Client(config=Config(...))`: an already loaded config, for example from
   `trequests.load_config(path)`.
3. With no `config`, the `[tool.trequests]` table of the nearest
   `pyproject.toml`, searching upward from the current directory, is used if
   there is one.

Pass `config=Config()` to turn overrides off completely.

### Format

```toml
# standalone file; in pyproject.toml prefix every table with "tool.trequests."
[models.User.fields.user_id]
alias = "userId"           # JSON key used for both sending and receiving

[models.User.fields.nickname]
required = false           # optional; defaults to None unless `default` is given
default = "anon"           # new default (validated against the field type)

[models.User.fields.password]
exclude = "send"           # "send" | "receive" | "both"

[models.User.fields.age]
ge = 0                     # gt, ge, lt, le, multiple_of,
le = 150                   # min_length, max_length, pattern

[models.User.fields.created]
format = "%d/%m/%Y"        # strptime/strftime format for date, datetime or time fields
```

| Key        | Effect                                                                                     |
| ---------- | ------------------------------------------------------------------------------------------ |
| `alias`    | Wire name, used for both validation and serialization.                                     |
| `required` | `false` makes the field optional (`T \| None`, default `None`); `true` removes a code-declared default. Can't be combined with `default`. |
| `default`  | Replaces the default value.                                                                |
| `exclude`  | `send`: left out of request bodies. `receive`: ignored in responses, so the field must have a default. `both`: both. |
| constraints| Added to the constraints already declared in code.                                         |
| `format`   | Parses and renders date, datetime and time fields with the given format.                   |

**Model keys** can be the fully qualified class name (`"myapp.models.User"`,
which needs quoting), the qualified name (`"Outer.User"`), or the bare class
name (`User`). The most specific match wins, and entries are not merged.

Unknown keys are rejected when the config is loaded. Field names are checked
against the model the first time that model is used.

### How it works

For each model that has overrides, either directly or through a nested model
field, trequests builds a subclass with those fields redefined. Validated
responses are instances of that subclass, so `isinstance(user, User)` holds and
the static type is still `User`. Before a request body is serialized, its
instances are converted to the subclass so that send-side overrides apply too.

## Limitations

- **Self-referencing models.** In a model such as
  `class Node: children: list[Node]`, overrides apply only at the top level,
  not to the recursive references.
- **Union response types are untyped.** `response=User | None` (or any other
  union) works at runtime, but type checkers reject the argument, because
  `response` is typed as `type[T]` and a union isn't a class. Until Python
  gains `TypeForm`, cast the result yourself:

  ```python
  from typing import cast

  user = cast(
      "User | None",
      client.get("/users/1", response=User | None),  # pyright: ignore[reportArgumentType]
  )
  ```

  The same applies to `Literal[...]`, `Annotated[...]` and other type
  expressions that aren't classes. `list[User]`, `dict[str, User]` and similar
  generics are fine.

## Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright        # strict on src/ and tests/typing_check.py
```
