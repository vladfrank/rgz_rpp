"""Проверка работающего HTTP-сервиса без импорта приложения."""

import json
import sys
import time
from urllib.request import Request, urlopen


def request(base, path, body=None):
    # Без тела Request отправляет GET, с JSON в байтах — POST.
    payload = None if body is None else json.dumps(body).encode()
    req = Request(
        base + path,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Role": "client",
            "X-Actor": "Smoke",
        },
    )
    # Ограничиваем ожидание одного ответа, чтобы CI не завис.
    with urlopen(req, timeout=5) as response:
        # Логируем только метод, путь и код, без персональных данных.
        print(req.get_method(), path, response.status)
        return response.status, json.load(response)


def smoke(base):
    # Compose запускает процесс до готовности HTTP-сервера.
    for _ in range(45):
        try:
            if request(base, "/health") == (200, {"status": "ok", "db": "ok"}):
                break
        # На старте возможны отказ соединения и ответ 503.
        except OSError:
            pass
        # Пауза отделяет попытки и не нагружает запускающийся API.
        time.sleep(2)
    else:
        # Блок else у цикла выполняется при исчерпании всех попыток.
        raise RuntimeError("API не ответил на /health")
    root = "/api/v1/claims"
    # Дальнейшие запросы не повторяем, чтобы не создать дубликаты.
    code, claim = request(
        base,
        root,
        dict(
            client="Demo",
            category="card",
            description="Double charge",
            amount="100.00",
        ),
    )
    if code != 201 or claim["status"] != "draft":
        raise RuntimeError("Ошибка создания")
    # Проверяем изменение именно той записи, которую создал запуск.
    code, sent = request(
        base, root + "/" + claim["id"] + "/actions/submit", {"document": "D-1"}
    )
    if (
        code != 200
        or sent["status"] != "submitted"
        or sent["id"] != claim["id"]
    ):
        raise RuntimeError("Ошибка отправки")
    print("OK: draft -> submitted")


# Первый аргумент позволяет указать адрес с другим портом.
if __name__ == "__main__":
    smoke(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000")
