"""HTTP-интерфейс банка. Переходы описаны в states.py."""

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException as HTTPError

from app.db import Claim, History, Session
from app.schemas import Action, ClaimOut, Error, Event, Health, NewClaim, Page
from app.states import STATES, require, restore

# Схемы ошибок видны в Swagger UI для всех маршрутов.
app = FastAPI(
    title="Претензии клиентов банка",
    version="1.0",
    responses={code: {"model": Error} for code in (403, 404, 409, 422, 503)},
)
# Базовый путь общий для списка, карточки и действий.
ROOT = "/api/v1/claims"
# Annotated связывает параметр функции с именем заголовка.
Role = Annotated[str, Header(alias="X-Role", pattern=r"^[a-z]+$")]
# Имя из одних пробелов не идентифицирует исполнителя.
Actor = Annotated[
    str, Header(alias="X-Actor", min_length=1, max_length=100, pattern=r"\S")
]


def error(code, detail):
    # Клиенты различают ошибки по коду без разбора текста.
    names = {
        403: "forbidden",
        404: "not_found",
        409: "invalid_transition",
        422: "validation_error",
        503: "db_unavailable",
        500: "internal_error",
    }
    # model_dump превращает объект Pydantic в словарь для JSON.
    return JSONResponse(
        Error(error=names.get(code, "http_error"), detail=detail).model_dump(),
        status_code=code,
    )


# Обрабатываем и ошибки маршрутизации Starlette, например 405.
@app.exception_handler(HTTPError)
async def http_error(request, exc):
    return error(exc.status_code, str(exc.detail))


# FastAPI может отклонить запрос ещё до вызова обработчика.
@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    # Путь loc содержит источник и имя поля, иногда индекс массива.
    issue = exc.errors()[0]
    return error(422, ".".join(map(str, issue["loc"])) + ": " + issue["msg"])


# Отделяем сбои подключения от ошибок в самом запросе SQL.
@app.exception_handler(OperationalError)
@app.exception_handler(PoolTimeout)
async def db_error(request, exc):
    return error(503, "База данных недоступна")


# Не передаём клиенту SQL или стек вызовов.
@app.exception_handler(Exception)
async def server_error(request, exc):
    return error(500, "Ошибка приложения")


# Этот маршрут используют проверка Docker и внешний smoke-тест.
@app.get("/health")
def health() -> Health:
    with Session() as db:
        # Выполняем запрос к БД. scalar_one ожидает одну строку.
        db.execute(text("SELECT 1")).scalar_one()
    return Health(status="ok", db="ok")


def find(db, id, lock=False):
    # SQLAlchemy передаёт UUID как параметр, без склейки строки SQL.
    stmt = select(Claim).where(Claim.id == id)
    # Если эксперты отвечают одновременно, второй прочитает
    # актуальные поля после фиксации первой транзакции.
    claim = db.scalar(stmt.with_for_update() if lock else stmt)
    # Для UUID без записи нужен 404, для неверного UUID — 422.
    if claim is None:
        raise HTTPException(404, "Претензия не найдена")
    return claim


def log(db, claim, action, previous, role, actor, comment=None):
    db.add(
        # Событие пишем в той же сессии, что и претензию.
        History(
            claim_id=claim.id,
            action=action,
            from_status=previous,
            to_status=claim.status,
            actor_role=role,
            actor=actor.strip(),
            comment=comment,
        )
    )


# Код 201 означает, что клиент получил новую карточку.
@app.post(ROOT, status_code=201)
def create(body: NewClaim, role: Role, actor: Actor) -> ClaimOut:
    # Создание предшествует первому состоянию и проверяется отдельно.
    if role != "client":
        raise HTTPException(403, "Только клиент создаёт претензию")
    with Session.begin() as db:
        # Распаковываем только поля, прошедшие проверку NewClaim.
        claim = Claim(**body.model_dump())
        db.add(claim)
        # INSERT назначает UUID до записи истории, без отдельного COMMIT.
        db.flush()
        # None превратится в SQL NULL в колонке from_status.
        log(db, claim, "create", None, role, actor)
        return ClaimOut.model_validate(claim)


# FastAPI преобразует параметр пути в UUID до выполнения SQL.
@app.get(ROOT + "/{id}")
def get_claim(id: UUID) -> ClaimOut:
    with Session() as db:
        # Читаем поля ORM до закрытия сессии.
        return ClaimOut.model_validate(find(db, id))


# Даты без часового пояса считаем UTC. Явное смещение сохраняем.
def utc(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@app.get(ROOT)
def claims(
    # Повторяющийся параметр status образует список альтернатив.
    status: Annotated[list[str] | None, Query()] = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    category: str | None = None,
    # FastAPI проверяет границы страницы до обращения к базе.
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> Page:
    # Накапливаем выражения SQLAlchemy. where объединит их через AND.
    filters = []
    if status:
        # Проверяем весь набор, чтобы не игнорировать опечатку.
        require(set(status) <= STATES.keys(), "Неизвестный статус")
        # Оператор IN принимает любой из запрошенных статусов.
        filters.append(Claim.status.in_(status))
    # Сравниваем даты с учётом часовых поясов. Обе границы включены.
    if created_from and created_to:
        require(
            utc(created_from) <= utc(created_to), "Начало периода позже конца"
        )
    if created_from:
        filters.append(Claim.created_at >= utc(created_from))
    if created_to:
        filters.append(Claim.created_at <= utc(created_to))
    if category is not None:
        require("\x00" not in category, "Недопустимый символ в категории")
        # Категория уточняет выборку вместе со статусом и периодом.
        filters.append(Claim.category == category)
    with Session() as db:
        # total считаем до применения limit и offset.
        total = db.scalar(
            select(func.count()).select_from(Claim).where(*filters)
        )
        # При одинаковом времени UUID задаёт устойчивый порядок.
        rows = db.scalars(
            select(Claim)
            .where(*filters)
            .order_by(Claim.created_at.desc(), Claim.id.desc())
            # Ограничение применяется к уже отсортированной выборке.
            .limit(limit)
            .offset(offset)
        )
        return Page(items=list(rows), total=total)


# Для чтения списка достаточно роли, запись в историю не нужна.
@app.get(ROOT + "/{id}/actions")
def actions(id: UUID, role: Role) -> list[str]:
    with Session() as db:
        # Запрос списка не меняет запись и не проверяет наличие документа.
        return restore(find(db, id)).available(role)


# Код действия берём из пути, изменяемые поля — из тела запроса.
@app.post(ROOT + "/{id}/actions/{action}")
def execute(
    id: UUID, action: str, data: Action, role: Role, actor: Actor
) -> ClaimOut:
    with Session.begin() as db:
        # Берём блокировку до проверки состояния.
        claim = find(db, id, lock=True)
        # Сохраняем исходный статус до вызова метода состояния.
        previous = claim.status
        # При исключении Session.begin откатит все изменения.
        restore(claim).apply(action, role, data)
        # Первое заключение меняет время даже без смены статуса.
        claim.updated_at = datetime.now(timezone.utc)
        # История и новые поля фиксируются вместе при выходе из with.
        log(db, claim, action, previous, role, actor, data.comment)
        return ClaimOut.model_validate(claim)


# Возвращаем события от создания до последнего успешного действия.
@app.get(ROOT + "/{id}/history")
def history(id: UUID) -> list[Event]:
    with Session() as db:
        # Отличаем неизвестный UUID от пустого журнала.
        find(db, id)
        # Последовательный ключ сохраняет порядок и при совпадении времени.
        return [
            Event.model_validate(row)
            for row in db.scalars(
                select(History)
                .where(History.claim_id == id)
                .order_by(History.id)
            )
        ]
