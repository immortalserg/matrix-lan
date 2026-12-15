# Проверка на реальной машине

Что уже проверено в CI и что нет, смотри в `docs/postgresql-migration.md`. Здесь порядок
первой установки на тестовый ПК и что считать успехом. **Все данные тестовые:
`reset` удаляет тома PostgreSQL и каталог `runtime/`.**

## Требования

Linux x86-64 (образы Go-мостов собраны под musl, архитектура ARM не проверялась), Docker Engine,
Compose v2, доступ к `/var/run/docker.sock`, около 10 ГБ свободного места для сборки
`matrix-bridges` (Playwright, Chromium, FFmpeg), доступ к реестрам `dock.mau.dev`, `mcr.microsoft.com`,
Docker Hub.

## Порядок

```bash
git clone -b feature/single-database-simplification https://github.com/immortalserg/matrix-lan
cd matrix-lan

# 1. Конфигурация без запуска
bash docker-install.sh prepare --host localhost --bind 127.0.0.1 --port 18081

# 2. Сборка образа matrix-bridges и диагностика во временном контейнере.
#    Здесь проверяются бинарники, загрузчики musl и библиотеки (make-launchers.sh).
bash docker-install.sh unified-preflight

# 3. Запуск: db, synapse, затем остальное
bash docker-install.sh start

# 4. Автоматические проверки (только чтение)
sudo bash tools/verify-install.sh
```

Если шаг 2 или 3 упал, пришли последние 50 строк вывода и
`docker compose --project-directory runtime -f runtime/compose.yaml logs --tail 200 matrix-bridges`.

## Ручные проверки

1. Открыть `https://localhost:18081` (самоподписанный сертификат Caddy; корневой: `bash docker-install.sh ca`).
2. Зарегистрировать первого пользователя: он становится суперпользователем.
3. В админке создать приглашение, зарегистрировать второго пользователя в другом браузере.
4. В админке включить WhatsApp и подключить аккаунт по QR. В схеме `whatsapp` должны появиться таблицы:
   `docker compose ... exec db psql -U matrix_lan -d matrix_lan -c '\dt whatsapp.*'`.
5. Повторить для Telegram (нужны API ID и API Hash), затем для остальных мостов по одному.
6. Перезапуск: `docker compose ... restart matrix-bridges`, затем снова `sudo bash tools/verify-install.sh`.
7. Бэкап: `docker compose ... exec -T db pg_dump -U matrix_lan matrix_lan | gzip > matrix_lan.sql.gz`.

## Что считать успехом

- `tools/verify-install.sh` без `FAIL`. Предупреждения `WARN` допустимы для мостов, которые ещё не
  настроены (`configuration_required`, `stopped`) и для пустых схем таких мостов.
- Роль только `matrix_lan`, база `matrix_lan` с локалью `C`, 16 схем мостов.
- Каждый включённый мост пишет только в свою схему.

## Что вероятнее всего сломается

Это не проверялось нигде, кроме статического анализа:

- Сборка образа `matrix-bridges`: загрузчик и библиотеки Alpine-бинарников. Теперь ошибка должна
  проявиться при сборке (`make-launchers.sh`), а не при запуске.
- Facebook, Instagram, X, TikTok и Gmail на PostgreSQL: схемы этих мостов могут потребовать
  отдельных настроек в конфигурации (у `lib/pq` `search_path` в URI проверен в CI).
- WeChat Native (`wechat-native`): нативные зависимости.
- Привязка аккаунтов к владельцам сделана только для WhatsApp и Telegram.

## Сброс

```bash
sudo bash docker-install.sh reset --yes
```

Удаляет проект Compose, тома и `runtime/`, исходники остаются.
