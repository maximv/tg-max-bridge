# Docker-сборка tg-max-bridge (отдельный пакет)

Самодостаточный запуск моста TG ↔ MAX в Docker: **bot + Redis**,
опционально **Caddy** с HTTPS для MAX webhook.

**Переезд на другой сервер:** пошаговый чеклист — [MIGRATION.md](MIGRATION.md).

Корень сборки: `deploy/docker/`  
Образ собирается из корневого `Dockerfile` репозитория (с CA Минцифры).

## Быстрый старт (есть Apache/nginx на хосте)

Как на `into`: HTTPS делает хост, контейнер слушает только `127.0.0.1:8080`.

```bash
cd deploy/docker
cp .env.example .env
nano .env   # токены + MAX_WEBHOOK_PUBLIC_URL=https://ваш-домен/max/webhook

mkdir -p state
docker compose up -d --build
docker compose logs -f bot
```

На хосте проксируйте `https://домен/max/webhook` → `http://127.0.0.1:8080/max/webhook`
(готовые vhost'ы: `../apache/`).

## Полный стек с Caddy (новый сервер, порты 80/443 свободны)

```bash
cd deploy/docker
cp .env.example .env
nano .env
# MAX_WEBHOOK_PUBLIC_URL=https://connector.example.com/max/webhook
# WEBHOOK_DOMAIN=connector.example.com

mkdir -p state
docker compose --profile with-caddy up -d --build
```

Caddy сам выпустит Let's Encrypt. DNS A-запись домена должна указывать на сервер **до** старта.

## Переменные `.env`

| Переменная | Обязательно | Описание |
|---|---|---|
| `TG_BOT_TOKEN` | да | токен Telegram-бота |
| `MAX_BOT_TOKEN` | да | токен MAX-бота |
| `MAX_USE_WEBHOOK` | да* | `1` для production |
| `MAX_WEBHOOK_PUBLIC_URL` | да* | полный HTTPS URL подписки |
| `WEBHOOK_SECRET` | рекомендуется | 5–256 символов `[a-zA-Z0-9_-]` |
| `WEBHOOK_DOMAIN` | для Caddy | тот же хост, что в URL |
| `ADMIN_IDS` | нет | TG user id для алертов |

\* с 11.05.2026 long polling у MAX жёстко ограничен — нужен webhook.

## Полезные команды

```bash
docker compose ps
docker compose logs -f bot
docker compose restart bot
docker compose down

# пересборка без кэша
docker compose build --no-cache bot
docker compose up -d
```

Состояние коннекторов: `deploy/docker/state/connectors.json` (создаётся при `/connect`).

## Важно про сеть до Telegram

Контейнер ходит в интернет через хост. Если сервер в РФ — на **хосте** нужен VPN/policy routing до `api.telegram.org` (см. корневой `DEPLOY_GUIDE.md`). Docker сам VPN не поднимает.

## Отличие от корневого `docker-compose.yml`

| | Корень репо | `deploy/docker/` |
|---|---|---|
| Назначение | текущий прод на into | переносимый пакет |
| Caddy | нет | опционально (`--profile with-caddy`) |
| `.env` | в корне репо | рядом с этим compose |
| state | `./state` в корне | `./state` здесь |
