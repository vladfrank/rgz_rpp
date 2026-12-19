"""Проверка входных данных и описание ответов FastAPI."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
)

# Один тип для документа при создании и при отправке.
Document = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Input(BaseModel):
    # Неизвестные ключи запрещены. Пробелы удаляем до проверки длины.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Звёздочка распространяет проверку на поля дочерних моделей.
    @field_validator("*", mode="before")
    @classmethod
    def reject_nul(cls, value):
        """PostgreSQL не принимает нулевой байт в текстовых столбцах."""
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("Недопустимый нулевой символ")
        return value


class NewClaim(Input):
    # Пустая строка после очистки не проходит min_length.
    client: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=1, max_length=2000)
    # Допускаем до 12 цифр перед запятой и до двух после неё.
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    # None позволяет создать черновик до получения выписки.
    document: Document | None = None


# Допустимый набор полей зависит от действия и проверяется в State.
class Action(Input):
    # Комментарий разрешён при любом действии и попадает в историю.
    comment: str | None = Field(default=None, min_length=1, max_length=1000)
    document: Document | None = None
    # StrictBool отклоняет строки и числа. Нужен JSON true или false.
    result: StrictBool | None = None


# Наследуем поля обращения и добавляем данные, созданные сервером.
class ClaimOut(NewClaim):
    # Читаем атрибуты объекта ORM без промежуточного словаря.
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    number: str
    status: str
    created_at: datetime
    updated_at: datetime
    # В ответе ключи присутствуют даже до экспертизы с JSON null.
    confirmed: bool | None
    lawful: bool | None


# total относится ко всей выборке, items содержит текущую страницу.
class Page(BaseModel):
    items: list[ClaimOut]
    total: int


# История возвращает и прежний статус, и результат действия.
class Event(BaseModel):
    # Читаем атрибуты объекта ORM без промежуточного словаря.
    model_config = ConfigDict(from_attributes=True)
    id: int
    # UUID связывает запись журнала с конкретной карточкой.
    claim_id: UUID
    action: str
    from_status: str | None
    to_status: str
    actor_role: str
    actor: str
    comment: str | None
    # Время события сериализуется с указанием часового пояса.
    occurred_at: datetime


# Оба поля обязательны для успешного ответа на /health.
class Health(BaseModel):
    status: str
    db: str


# Для ошибок HTTP и проверки данных используем общую схему.
class Error(BaseModel):
    error: str
    detail: str
