import importlib
import sys
from importlib import util
from importlib.machinery import PathFinder
from typing import Any


def import_class(path: str | list) -> Any:
    if isinstance(path, list):
        return [import_class(p) for p in path]

    parts = path.split(".")

    # split module vs class path by casing
    module_parts = []
    attr_parts = []

    for part in parts:
        if part and part[0].islower():
            if attr_parts:
                return None  # invalid: module after class
            module_parts.append(part)
        else:
            attr_parts.append(part)

    if not module_parts:
        return None

    module = importlib.import_module(".".join(module_parts))

    obj = module
    for attr in attr_parts:
        if not hasattr(obj, attr):
            return None
        obj = getattr(obj, attr)

    return obj

def load_class(path: str | list):
  return import_class(path)()
