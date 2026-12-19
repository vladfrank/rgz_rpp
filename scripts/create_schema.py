"""Создание таблиц и защита истории при запуске migrate."""

from sqlalchemy import text

from app.db import Base, engine


def create_schema():
    # Таблицы, функция и триггер создаются в одной транзакции.
    with engine.begin() as conn:
        # При повторном запуске пропускаем существующие таблицы.
        Base.metadata.create_all(conn)
        # Исключение из функции прерывает попытку изменить историю.
        conn.execute(
            text("""
            CREATE OR REPLACE FUNCTION protect_history() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'History is append-only';
            END;
            $$ LANGUAGE plpgsql
        """)
        )
        # FOR EACH STATEMENT срабатывает на команду, даже для TRUNCATE.
        # INSERT разрешён, поэтому приложение может добавлять события.
        conn.execute(
            text("""
            CREATE OR REPLACE TRIGGER history_readonly
            BEFORE UPDATE OR DELETE OR TRUNCATE ON claim_history
            FOR EACH STATEMENT EXECUTE FUNCTION protect_history()
        """)
        )


# Импорт модуля не запускает миграцию.
if __name__ == "__main__":
    create_schema()
