"""Правила смены состояния одной претензии."""

from fastapi import HTTPException

from app.db import Claim
from app.schemas import Action


# Нарушение условия отличается от запрета по роли или статусу.
def require(condition, detail):
    # HTTPException прерывает обработку до добавления события.
    if not condition:
        raise HTTPException(422, detail)


class State:
    # По умолчанию переходов нет. Подклассы задают свои разрешения.
    roles = {}

    def __init__(self, claim: Claim):
        # Меняем тот же объект ORM, который загружен в транзакции API.
        self.claim = claim

    def available(self, role):
        # Условия проверим при выполнении, здесь отбираем только по роли.
        return [name for name, owner in self.roles.items() if owner == role]

    def apply(self, name: str, role: str, data: Action):
        # Сначала исключаем действия вне текущего состояния (409).
        if name not in self.roles:
            raise HTTPException(409, "В текущем состоянии действие недоступно")
        # Для допустимого действия проверяем исполнителя (403).
        if self.roles[name] != role:
            raise HTTPException(403, "Роль не может выполнить это действие")
        # Данные экспертизы нельзя передать одновременно с документом.
        fields = {
            "submit": {"document"},
            "verify": {"result"},
            "assess": {"result"},
        }
        require(
            # Вычитаем разрешённые поля из явно переданных, включая null.
            not (
                data.model_fields_set - {"comment"} - fields.get(name, set())
            ),
            "Переданы лишние поля для действия",
        )
        # Вызываем только метод из списка разрешённых действий состояния.
        self.claim.status = getattr(self, name)(data)

    # В учебной модели роль system передаёт событие таймера вручную.
    def expire(self, data):
        return "expired"


# До отправки работают две команды разных ролей.
class Draft(State):
    roles = {"submit": "client", "expire": "system"}

    def submit(self, data):
        # При отправке без вложения сохраняем ранее приложенный документ.
        if data.document is not None:
            # Меняем реквизиты в уже существующей строке claims.
            self.claim.document = data.document
        return "submitted"


# Проверка документа и системный таймер доступны в одном статусе.
class Submitted(State):
    roles = {"revise": "operator", "accept": "operator", "expire": "system"}

    # Возврат сохраняет номер и всю предыдущую историю.
    def revise(self, data):
        require(not self.claim.document, "Документ уже приложен")
        return "draft"

    # Принимаем обращение только с непустыми реквизитами.
    def accept(self, data):
        require(self.claim.document, "Для проверки нужен документ")
        return "review"


# Оба эксперта работают с одной карточкой в любом порядке.
class Review(State):
    roles = {"verify": "department", "assess": "lawyer"}

    # Подразделение подтверждает или опровергает факт списания.
    def verify(self, data):
        # Имя атрибута задаёт сервер, клиент передаёт только result.
        return self.record("confirmed", data.result)

    # Юрист даёт независимое заключение о праве на возврат.
    def assess(self, data):
        return self.record("lawful", data.result)

    def record(self, field, result):
        # False допустим. Отсутствие результата обозначено None.
        require(result is not None, "Передайте логическое значение result")
        # Имя поля выбрано методом роли. Повторный ответ запрещён.
        require(getattr(self.claim, field) is None, "Заключение уже записано")
        # Записываем ответ в соответствующий атрибут текущей претензии.
        setattr(self.claim, field, result)
        # Завершаем экспертизу, когда оба поля заполнены.
        if self.claim.confirmed is not None and self.claim.lawful is not None:
            # Теперь можно сравнить ответы, даже если оба отрицательные.
            return "decision"
        return "review"


# Выбор результата выполняет system отдельным запросом.
class Decision(State):
    roles = {"approve": "system", "reject": "system"}

    # Оба заключения уже получены. Для одобрения нужны два True.
    def approve(self, data):
        require(
            self.claim.confirmed and self.claim.lawful,
            "Нужны два положительных заключения",
        )
        return "approved"

    # Одного отрицательного заключения достаточно для отказа.
    def reject(self, data):
        require(
            self.claim.confirmed is False or self.claim.lawful is False,
            "Нет отрицательного заключения",
        )
        return "rejected"


class Approved(State):
    roles = {"settle": "operator"}

    # Одобрение и оформление возврата выполняют разные роли.
    def settle(self, data):
        return "resolved"


# У конечных состояний список действий пуст.
# Успешный исход фиксируется только после оформления возврата.
class Resolved(State):
    pass


# Отказ завершает дело до этапа выплаты.
class Rejected(State):
    pass


# Оба таймера приводят к одному конечному состоянию.
class Expired(State):
    pass


# Реестр хранит классы, а не общие экземпляры с данными клиентов.
STATES = {
    "draft": Draft,
    "submitted": Submitted,
    "review": Review,
    "decision": Decision,
    "approved": Approved,
    "resolved": Resolved,
    "rejected": Rejected,
    "expired": Expired,
}


def restore(claim):
    # По значению из БД создаём объект состояния на один запрос.
    return STATES[claim.status](claim)
