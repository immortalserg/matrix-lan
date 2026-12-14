# PostgreSQL: одна роль, одна база

Статус: **реализовано для чистой установки; миграция существующих SQLite-баз не выполняется.**

Matrix-LAN рассчитан на домашний сервер с домашними пользователями. Поэтому защита
на уровне базы данных не нужна: в PostgreSQL одна роль и одна база для всех сервисов.

## Схема

| Что | Где |
| --- | --- |
| Сервер | PostgreSQL 16, контейнер `db`, том `postgres` |
| Роль | `matrix_lan` (единственная, суперпользователь кластера) |
| База | `matrix_lan`, кодировка UTF8, локаль `C` (требование Synapse) |
| Synapse | схема `public` |
| Авторизация (`matrix_lan_*`) | схема `public` |
| Каждый мост | своя схема: `whatsapp`, `telegram`, `linkedin`, `signal`, `facebook`, `instagram`, `twitter`, `tiktok`, `email`, `threads`, `ok`, `vk`, `taobao`, `pinduoduo`, `imo`, `wechat` |
| IMO | внутри схемы моста дополнительно по одной схеме `imo_<hash>` на вход (учётную запись) |

Схема выбирается так:

- Go-мосты: параметр `search_path` в URI (`postgres://matrix_lan:…@db:5432/matrix_lan?sslmode=disable&search_path=whatsapp`).
- Python-мосты: переменная окружения `BRIDGE_DB_SCHEMA`, модуль `services/bridges/pg_schema.py` добавляет `-c search_path=…` к параметрам соединения.

Пароль один (`__SECRET_POSTGRES__`), он попадает в конфигурации мостов, `authorization.env` и
`unified/manager.env`. Эти файлы лежат в `runtime/state/` и не должны попадать в Git.

## Создание схем

`install.py` пишет идемпотентный `state/postgres-init.sql` (схемы мостов и таблицы авторизации).
Он выполняется:

1. автоматически при первом создании тома PostgreSQL (`docker-entrypoint-initdb.d`);
2. при каждом `start` командой `psql` внутри контейнера `db` (`ensure_database`). Это покрывает
   тома, созданные раньше, чем появилась новая схема.

## Что проверено

- `install.py prepare` в тестовом каталоге: все URI используют одну роль и одну базу, нет
  `__SECRET_DB_*`, у каждого моста своя схема (`tests/test_install_single_database.py`).
- Живой PostgreSQL 16 с локалью `C`: init-SQL применяется дважды без ошибок; хранилища
  Python-мостов (`DocumentStore`, `PostgresConnection`) не видят таблиц друг друга
  (`tests/test_bridge_postgres_integration.py`).

## Что не проверено

- Работа Go-мостов (mautrix-*, Matrimail, matrix-tiktok) со схемой через `search_path` в URI.
  Драйвер `lib/pq` по документации передаёт неизвестные параметры серверу как runtime-параметры,
  но запуск каждого моста на реальной базе не выполнялся. CI проверяет только сам драйвер
  (задание `go-search-path`).
- PostgreSQL-режим Facebook, Instagram, X, TikTok и Gmail: конфигурация переключается на
  PostgreSQL для чистой установки, поддержка в конкретных версиях образов не подтверждена.
- Synapse со всеми мостами на одной базе одновременно (полный `docker compose up`).

## Ограничения

- Существующие SQLite-файлы не мигрируют. `sql_storage.connect` намеренно падает, если при
  заданном PostgreSQL DSN рядом лежит старый SQLite-файл.
- Один пароль на все сервисы: компрометация любого моста даёт доступ ко всем данным. Для
  домашней установки это принятый компромисс.
- Медиафайлы, ключи, браузерные профили и сессии внешних сервисов остаются в файловой системе
  (`runtime/state/`) и в резервную копию PostgreSQL не входят.
- `docker compose down -v` и `reinstall --yes` удаляют том `postgres` вместе со всеми данными.

## Резервная копия

```bash
docker compose -f runtime/compose.yaml exec -T db pg_dump -U matrix_lan -d matrix_lan -Fc > matrix_lan.dump
```

Копируйте также `runtime/state/`. Восстановление проверяйте в отдельном проекте Compose.
