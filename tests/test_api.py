"""Интеграционные проверки FastAPI на отдельной учебной базе PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError

from app import main
from app.db import Session

# TestClient вызывает обработчики без TCP. Запросы к БД реальные.
api = TestClient(main.app)
root = "/api/v1/claims"


# Имя фиксировано, в тестах меняем только права исполнителя.
def headers(role):
    return {"X-Role": role, "X-Actor": "Test"}


# Для каждой проверки возвращаем новый словарь исходных данных.
def payload():
    return dict(
        client="Анна",
        amount="150.10",
        category="card",
        description="Двойное списание",
    )


def create(**changes):
    # Правый словарь заменяет только поля текущего примера.
    response = api.post(
        root, json=payload() | changes, headers=headers("client")
    )
    assert response.status_code == 201, response.text
    # Сохраняем адрес созданной записи, чтобы тесты не зависели от порядка.
    return root + "/" + response.json()["id"]


# Параметр code позволяет проверять и успешные запросы, и отказы.
def act(url, role, name, code=200, **body):
    response = api.post(
        url + "/actions/" + name, json=body, headers=headers(role)
    )
    # При сбое pytest покажет тело ответа и причину отказа.
    assert response.status_code == code, response.text
    # Проверяем единый контракт для всех ожидаемых ошибок.
    if code != 200:
        assert set(response.json()) == {"error", "detail"}
    return response.json()


# Приводим новую претензию к общей точке старта проверок экспертов.
def review():
    url = create(document="Квитанция")
    act(url, "client", "submit")
    assert act(url, "operator", "accept")["status"] == "review"
    return url


# Проверяем не только HTTP-код, но и оба поля ответа.
def test_health():
    response = api.get("/health")
    assert response.status_code == 200 and response.json() == {
        "status": "ok",
        "db": "ok",
    }


def test_offline(monkeypatch):
    # Имитируем сбой соединения без остановки общей базы.
    def offline():
        raise OperationalError("SELECT 1", {}, Exception())

    # После теста pytest автоматически вернёт исходную фабрику.
    monkeypatch.setattr(main, "Session", offline)
    response = api.get("/health")
    assert (
        response.status_code == 503
        and response.json()["error"] == "db_unavailable"
    )


def test_create():
    url = create()
    claim = api.get(url).json()
    # Номер и начальный статус должен назначить сервер.
    assert claim["number"].startswith("CL-") and claim["status"] == "draft"
    # Распаковка одного элемента выявит лишнюю запись в истории.
    (event,) = api.get(url + "/history").json()
    assert event["from_status"] is None and event["to_status"] == "draft"
    assert event["actor_role"] == "client" and event["action"] == "create"


def test_revise():
    url = create()
    act(url, "client", "submit")
    # Оператор видит обе команды до проверки документа.
    choices = api.get(url + "/actions", headers=headers("operator")).json()
    assert set(choices) == {"accept", "revise"}
    act(url, "operator", "accept", 422)
    # Комментарий должен сохраниться в журнале после доработки.
    act(url, "operator", "revise", comment="Нужна выписка")
    act(url, "client", "submit", document="Выписка")
    act(url, "operator", "revise", 422)
    act(url, "operator", "accept")
    # Отказы с кодом 422 не должны попасть в историю.
    events = api.get(url + "/history").json()
    assert [row["action"] for row in events] == [
        "create",
        "submit",
        "revise",
        "submit",
        "accept",
    ]
    assert events[2]["comment"] == "Нужна выписка"


# Один тест охватывает оба источника таймера.
@pytest.mark.parametrize("submitted", [False, True])
def test_expire(submitted):
    url = create()
    # Сдвигаем таймер с ожидания клиента на проверку оператора.
    if submitted:
        act(url, "client", "submit")
    assert act(url, "system", "expire")["status"] == "expired"
    # Истёкшую претензию нельзя отправить повторно.
    act(url, "client", "submit", 409)


# Все сочетания результатов, включая два отказа.
@pytest.mark.parametrize(
    "fact,legal", [(True, True), (True, False), (False, True), (False, False)]
)
def test_outcome(fact, legal):
    url = review()
    act(url, "department", "verify", 422)
    # Первый ответ сохраняется, но не завершает экспертизу.
    first = act(url, "department", "verify", result=fact)
    assert first["status"] == "review" and first["lawful"] is None
    act(url, "department", "verify", 422, result=not fact)
    # До второго ответа действие ещё не разрешено.
    act(url, "system", "approve", 409)
    # Второй ответ открывает этап принятия решения.
    second = act(url, "lawyer", "assess", result=legal)
    assert second["status"] == "decision" and second["confirmed"] == fact
    # В каждой ветви сначала пробуем противоположное решение.
    if fact and legal:
        act(url, "system", "reject", 422)
        act(url, "system", "approve")
        assert act(url, "operator", "settle")["status"] == "resolved"
    else:
        act(url, "system", "approve", 422)
        assert act(url, "system", "reject")["status"] == "rejected"
    act(url, "system", "reject", 409)


# Меняем порядок ролей. Отрицательный ответ тоже завершает ветвь.
def test_lawyer_first():
    url = review()
    assert act(url, "lawyer", "assess", result=False)["status"] == "review"
    assert (
        act(url, "department", "verify", result=True)["status"] == "decision"
    )


def test_parallel():
    url = review()
    # Подаём два запроса из разных потоков к одной записи.
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(act, url, "department", "verify", result=False)
        b = pool.submit(act, url, "lawyer", "assess", result=True)
        # Порядок завершения не задан. Проверяем множество статусов.
        assert {a.result()["status"], b.result()["status"]} == {
            "review",
            "decision",
        }
    claim = api.get(url).json()
    assert claim["confirmed"] is False and claim["lawful"] is True


# Отличаем чужую роль, неверное действие, данные и неизвестный UUID.
def test_errors():
    url = create()
    act(url, "lawyer", "submit", 403)
    act(url, "operator", "accept", 409)
    act(url, "client", "submit", 422, result=True)
    act(root + "/" + str(uuid4()), "client", "submit", 404)
    assert api.get(url).json()["status"] == "draft"
    assert len(api.get(url + "/history").json()) == 1
    # Один формат ошибок нужен для пути, заголовков, тела и фильтров.
    for response in [
        api.post(root, json=payload()),
        api.get(root + "/invalid"),
        api.get(root + "?limit=101"),
        api.get(root + "?status=no"),
        api.post(
            root, json=payload() | {"amount": 0}, headers=headers("client")
        ),
    ]:
        assert response.status_code == 422 and set(response.json()) == {
            "error",
            "detail",
        }


def test_list():
    # Уникальная категория изолирует выборку без очистки истории.
    category = uuid4().hex
    old = create(category=category)
    act(old, "client", "submit")
    new = create(category=category)
    params = dict(category=category, status=["submitted", "draft"], limit=1)
    # При limit=1 видна одна карточка, но total должен равняться 2.
    page = api.get(root, params=params).json()
    assert page["total"] == 2 and new.endswith(page["items"][0]["id"])
    # Смещение на одну запись открывает более старую претензию.
    row = api.get(root, params=params | {"offset": 1}).json()["items"][0]
    assert old.endswith(row["id"])
    # Равные границы периода включают запись с точным временем.
    params.update(created_from=row["created_at"], created_to=row["created_at"])
    assert api.get(root, params=params).json()["total"] == 1


def test_database_constraints():
    url = create()
    key = url.split("/")[-1]
    # Выполняем SQL напрямую, минуя прикладную валидацию.
    with pytest.raises(IntegrityError), Session.begin() as db:
        db.execute(
            text("UPDATE claims SET status='bad' WHERE id=:id"), {"id": key}
        )
    # Каждый ожидаемый сбой вызывает откат отдельной транзакции.
    with pytest.raises(DBAPIError, match="append-only"), Session.begin() as db:
        db.execute(
            text("DELETE FROM claim_history WHERE claim_id=:id"), {"id": key}
        )
    assert len(api.get(url + "/history").json()) == 1


def test_rollback(monkeypatch):
    # Имитируем ошибку после записи полей, но до фиксации истории.
    def fail(db, *args):
        # Принудительно выполняем UPDATE до имитации ошибки журнала.
        db.flush()
        raise OperationalError("INSERT", {}, Exception())

    url = create()
    # Подменяем только запись истории уже созданной претензии.
    monkeypatch.setattr(main, "log", fail)
    act(url, "client", "submit", 503, document="D")
    claim = api.get(url).json()
    # Повторное чтение в новой сессии проверяет реальный откат.
    assert claim["status"] == "draft" and claim["document"] is None
    assert len(api.get(url + "/history").json()) == 1


def test_invalid_text():
    """Недопустимый для PostgreSQL символ даёт 422 до записи."""
    url = create()
    act(url, "client", "submit", 422, document="D\x00X")
    response = api.get(root, params={"category": "card\x00"})
    assert response.status_code == 422
    assert response.json()["error"] == "validation_error"
    assert api.get(url).json()["status"] == "draft"
    assert len(api.get(url + "/history").json()) == 1


def test_lawyer_cannot_replace_answer():
    """Повторный ответ не должен менять результат или историю."""
    url = review()
    # Строка не заменяет логическое значение в JSON.
    act(url, "lawyer", "assess", 422, result="false")
    act(url, "lawyer", "assess", result=False)
    act(url, "lawyer", "assess", 422, result=True)
    # GET показывает доступные команды без проверки полей претензии.
    choices = api.get(url + "/actions", headers=headers("lawyer"))
    assert choices.json() == ["assess"]
    claim = act(url, "department", "verify", result=True)
    assert claim["lawful"] is False
    assert claim["status"] == "decision"
    assert act(url, "system", "reject")["status"] == "rejected"
    events = api.get(url + "/history").json()
    assert [row["action"] for row in events].count("assess") == 1


def test_history_update():
    """Блокируем изменение существующей строки даже в обход API."""
    url = create()
    # Ограничиваем запрос одной записью текущего теста.
    query = text("UPDATE claim_history SET actor='X' WHERE claim_id=:id")
    with pytest.raises(DBAPIError, match="append-only"), Session.begin() as db:
        db.execute(query, {"id": url.split("/")[-1]})
    assert api.get(url + "/history").json()[0]["actor"] == "Test"


def test_invalid_period():
    """Перепутанные границы — ошибка запроса, а не пустая выдача."""
    date_range = {"created_from": "2026-03-02", "created_to": "2026-03-01"}
    response = api.get(root, params=date_range)
    assert response.status_code == 422
    assert response.json()["error"] == "validation_error"


def test_submit_history():
    """Проверяем автора и смену статуса при отправке претензии."""
    url = create()
    act(url, "client", "submit", document="D-25")
    # Читаем журнал отдельным запросом после завершения транзакции.
    created, sent = api.get(url + "/history").json()
    assert created["action"] == "create"
    assert sent["action"] == "submit"
    assert sent["actor_role"] == "client"
    assert sent["from_status"] == "draft"
    assert sent["to_status"] == "submitted"
