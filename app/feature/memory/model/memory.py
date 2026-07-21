from datetime import datetime

from pydantic import BaseModel


class Memory(BaseModel):
  id: str
  memory: str
  created_at: datetime
