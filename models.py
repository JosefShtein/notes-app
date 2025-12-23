from datetime import datetime
from pydantic import BaseModel, Field, ConfigDict

class NoteBase(BaseModel):
    title: str = Field(..., min_length=1, max_length=200, description="Заголовок заметки")
    text: str | None = Field(default="", description="Текст заметки")

class NoteRead(NoteBase):
    """Схема для чтения (ответ API), включает ID и таймстамп."""
    id: int
    timestamp: datetime

    # Настройка для корректной работы с ORM объектами
    model_config = ConfigDict(from_attributes=True)