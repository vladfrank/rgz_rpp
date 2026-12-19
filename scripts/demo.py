"""Демонстрация доработки претензии и выплаты по двум заключениям."""

import json
from urllib.request import Request, urlopen

ROOT = "http://127.0.0.1:8000/api/v1/claims"


def post(path, role, actor, **fields):
    # Передаём имя и роль отдельно от изменяемых полей претензии.
    req = Request(
        ROOT + path,
        # urllib принимает тело запроса в байтах.
        data=json.dumps(fields).encode(),
        headers={
            "X-Role": role,
            "X-Actor": actor,
            "Content-Type": "application/json",
        },
    )
    # Менеджер контекста закрывает HTTP-ответ после чтения JSON.
    with urlopen(req, timeout=10) as response:
        return json.load(response)


def demo():
    claim = post(
        "",
        "client",
        "Anna",
        client="Анна",
        amount="1250.00",
        category="card",
        description="Двойное списание за покупку",
    )
    # Все действия выполняем с одним UUID, включая повторную отправку.
    key = "/" + claim["id"]
    print(claim["number"], claim["amount"], "RUB")
    # В кортеже указаны роль, имя, код действия и поля запроса.
    steps = [
        ("client", "Anna", "submit", {}),
        ("operator", "Ivan", "revise", {"comment": "Приложите выписку"}),
        ("client", "Anna", "submit", {"document": "Выписка № 15"}),
        ("operator", "Ivan", "accept", {}),
        ("lawyer", "Elena", "assess", {"result": True}),
        ("department", "Oleg", "verify", {"result": True}),
        ("system", "API", "approve", {}),
        ("operator", "Ivan", "settle", {}),
    ]
    # Распаковка **changes передаёт только поля конкретного шага.
    for role, actor, action, changes in steps:
        claim = post(key + "/actions/" + action, role, actor, **changes)
    # Проверяем сохранённые события независимо от ответов POST.
    with urlopen(ROOT + key + "/history", timeout=10) as response:
        history = json.load(response)
    # Ожидаем создание и каждое из действий в том же порядке.
    expected = ["create"] + [step[2] for step in steps]
    if (
        claim["status"] != "resolved"
        or [e["action"] for e in history] != expected
    ):
        raise RuntimeError("Нарушена последовательность действий")
    for event in history:
        # У create нет предыдущего статуса. Показываем его как в базе.
        before = event["from_status"] or "NULL"
        print(
            f"{event['actor_role']:12} {event['action']:9} "
            f"{before:10} -> {event['to_status']}"
        )


if __name__ == "__main__":
    demo()
