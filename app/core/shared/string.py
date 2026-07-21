import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import fields, is_dataclass
from typing import Any, TypeVar


def to_snake_case(s: str) -> str:
  if s.isupper():
    return s.lower()
  return re.sub(r"(?<!^)(?=[A-Z])", "_", s).lower()

T = TypeVar("T")

def traverse_strings_in_obj(obj: T, fn: Callable[[str], str]) -> T:
    if isinstance(obj, str):
        return fn(obj)

    if isinstance(obj, Mapping):
        out = obj.__class__()
        for k, v in obj.items():
            if isinstance(k, str) and not k.startswith("_"):
                out[k] = traverse_strings_in_obj(v, fn)
            else:
                out[k] = v
        return out

    if isinstance(obj, Sequence) and not isinstance(obj, (str, bytes, bytearray)):
        return obj.__class__(
            traverse_strings_in_obj(v, fn) for v in obj
        )

    if is_dataclass(obj):
        kwargs: dict[str, Any] = {}
        for f in fields(obj):
            val = getattr(obj, f.name)
            if not f.name.startswith("_"):
                val = traverse_strings_in_obj(val, fn)
            kwargs[f.name] = val
        return obj.__class__(**kwargs)

    if hasattr(obj, "__dict__"):
        for name, val in vars(obj).items():
            if not name.startswith("_"):
                setattr(obj, name, traverse_strings_in_obj(val, fn))
        return obj

    return obj
