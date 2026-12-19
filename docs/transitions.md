# Состояния претензии

| Код | Название | Описание |
| --- | --- | --- |
| draft | Черновик | Клиент заполняет или исправляет претензию. |
| submitted | Подана | Оператор проверяет наличие документа. |
| review | Экспертиза | Подразделение и юрист готовят заключения. |
| decision | Решение | Система сопоставляет два заключения. |
| approved | Одобрена | Оператор готовит возврат средств. |
| resolved | Удовлетворена | Оператор оформил возврат средств. |
| rejected | Отклонена | Банк отказал по итогам экспертизы. |
| expired | Срок истёк | Система закрыла дело по таймеру. |

Начальное состояние — draft. Конечные — resolved, rejected, expired.

## Переходы

| Состояние | Действие | Роль | Условие | Результат |
| --- | --- | --- | --- | --- |
| draft | submit | client | Клиент отправил данные | submitted |
| draft | expire | system | Таймер отправки (72 ч) | expired |
| submitted | expire | system | Таймер проверки (24 ч) | expired |
| submitted | revise | operator | Документа нет | draft |
| submitted | accept | operator | Документ приложен | review |
| review | verify | department | Оба поля пусты | review |
| review | assess | lawyer | Оба поля пусты | review |
| review | verify | department | Есть только lawful | decision |
| review | assess | lawyer | Есть только confirmed | decision |
| decision | approve | system | Два ответа «да» | approved |
| decision | reject | system | Есть ответ «нет» | rejected |
| approved | settle | operator | Возврат оформлен | resolved |

При создании (create, client) предыдущий статус равен NULL. При submit клиент может приложить document. Передача result обязательна для verify (поле confirmed) и assess (поле lawful). Значения false и true означают, что заключение уже получено. Повторный ответ той же роли запрещён. Таймеры в учебной модели запускает роль system действием expire без проверки времени.
