from typing import get_args, get_origin
from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator
from app.core.shared.config import load_class


_BUILTIN_SCALARS = {str, int, float, bool, bytes}


class ConfigModel(BaseModel):
  model_config = ConfigDict(arbitrary_types_allowed=True, strict=False)

  @field_validator("*", mode="before")
  @classmethod
  def deserialize(cls, value, info: ValidationInfo):
    if not isinstance(value, (str, list, dict)):
      return value
    field_name = info.field_name
    field = cls.model_fields[field_name]
    return cls._deserialize(value, field.annotation)

  @classmethod
  def _deserialize(cls, value, annotation):
    origin = get_origin(annotation)

    if origin is list and isinstance(value, list):
      (inner,) = get_args(annotation)
      return [cls._deserialize(v, inner) for v in value]

    if origin is dict and isinstance(value, dict):
      key_t, val_t = get_args(annotation)
      if key_t is str:
        return {k: cls._deserialize(v, val_t) for k, v in value.items()}
      return value

    if (
      isinstance(value, str)
      and isinstance(annotation, type)
      and annotation not in _BUILTIN_SCALARS
    ):
      impl = load_class(value)
      return impl

    return value
