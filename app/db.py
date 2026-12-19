"""Настройки PostgreSQL и отображение таблиц на классы SQLAlchemy."""

import os
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    URL,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Numeric,
    create_engine,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

# URL.create сам экранирует специальные символы в пароле.
# Один Engine обслуживает все запросы процесса через пул соединений.
engine = create_engine(
    URL.create(
        # Диалект PostgreSQL использует драйвер psycopg версии 3.
        "postgresql+psycopg",
        username="bank",
        # Без пароля останавливаем запуск до первой попытки входа.
        password=os.environ["POSTGRES_PASSWORD"],
        # В Compose имя db разрешает встроенный DNS, в CI нужен localhost.
        host=os.getenv("POSTGRES_HOST", "localhost"),
        # Переменные окружения содержат строки. Порту нужен int.
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        database="bank",
    ),
    # Проверяем соединение после простоя или перезапуска PostgreSQL.
    pool_pre_ping=True,
    # Не оставляем /health ждать сетевого тайм-аута по умолчанию.
    connect_args={"connect_timeout": 3},
)
# Фабрика создаёт отдельную сессию для каждой операции API.
Session = sessionmaker(engine, expire_on_commit=False)


# Общая metadata позволяет создать обе таблицы одной командой.
class Base(DeclarativeBase):
    pass


class Claim(Base):
    # Имя таблицы явно задано для ссылок из истории.
    __tablename__ = "claims"
    # Ограничения сработают даже при записи напрямую через SQL.
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft','submitted','review','decision',"
            "'approved','resolved','rejected','expired')",
            name="valid_status",
        ),
        CheckConstraint("amount > 0", name="positive_amount"),
    )

    # Передаём функцию без скобок, чтобы UUID создавался для каждой строки.
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # Короткий номер клиент видит в обращении, связи строятся по UUID.
    number: Mapped[str] = mapped_column(
        # Пример номера — CL- и 12 шестнадцатеричных цифр.
        unique=True,
        default=lambda: "CL-" + uuid4().hex[:12].upper(),
    )
    # Индекс ускоряет отбор по статусу. Новая запись всегда черновик.
    status: Mapped[str] = mapped_column(index=True, default="draft")
    # Время задаёт сервер БД при INSERT. Далее updated_at меняет API.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Mapped без None создаёт NOT NULL. Тип str соответствует VARCHAR.
    client: Mapped[str]
    category: Mapped[str]
    description: Mapped[str]
    # Decimal хранит сумму без двоичной погрешности float.
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    # Документ можно приложить позже при повторной отправке.
    document: Mapped[str | None]
    # NULL — ответа нет. False — эксперт ответил отрицательно.
    # Подразделение проверяет сам факт ошибочного списания.
    confirmed: Mapped[bool | None]
    # Юрист независимо оценивает право на возврат.
    lawful: Mapped[bool | None]


class History(Base):
    __tablename__ = "claim_history"

    # Автонумерация задаёт порядок событий для одной претензии.
    id: Mapped[int] = mapped_column(primary_key=True)
    # Внешний ключ исключает события без претензии.
    claim_id: Mapped[UUID] = mapped_column(ForeignKey("claims.id"), index=True)
    action: Mapped[str]
    # У первого события create нет предыдущего статуса.
    from_status: Mapped[str | None]
    # После первого заключения оба статуса равны review.
    to_status: Mapped[str]
    # Роль определяет права, имя различает исполнителей одной роли.
    actor_role: Mapped[str]
    actor: Mapped[str]
    # Пояснение исполнителя не обязательно для перехода.
    comment: Mapped[str | None]
    # clock_timestamp фиксирует момент вставки, а не начало транзакции.
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )
