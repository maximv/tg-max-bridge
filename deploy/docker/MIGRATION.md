# Переезд tg-max-bridge на другой сервер (Docker)

Этот каталог — самодостаточный пакет для переноса моста на новый хост.
На старом сервере (into) можно оставить всё как есть до финального cutover.

## Что переносится

| Что | Откуда | Куда |
|---|---|---|
| Код | git clone / archive репо | новый сервер |
| Секреты | `.env` (токены, WEBHOOK_SECRET) | `deploy/docker/.env` |
| Связки групп | `state/connectors.json` | `deploy/docker/state/connectors.json` |
| DNS webhook | A-запись домена | IP **нового** сервера |
| VPN до Telegram | если новый сервер в РФ | настроить на новом хосте |

Redis на новом сервере лучше начать с чистого тома (маппинги сообщений протухнут за 2ч сами). Старый Redis копировать не обязательно.

## Выбор схемы на новом сервере

**A. Только Docker + Caddy (проще)** — порты 80/443 свободны:

```bash
docker compose --profile with-caddy up -d --build
```

**B. Docker + свой nginx/Apache** — как на into:

```bash
docker compose up -d --build
# HTTPS на хосте → 127.0.0.1:8080
```

Для переезда обычно удобнее **вариант A**.

## Пошаговый переезд

### 1. На новом сервере — подготовка

```bash
# Docker + Compose plugin
curl -fsSL https://get.docker.com | sh
# или пакеты дистрибутива

git clone https://github.com/ВАШ_ЮЗЕР/tg-max-bridge.git
cd tg-max-bridge/deploy/docker
cp .env.example .env
mkdir -p state
```

### 2. Скопировать секреты и коннекторы со старого сервера

На **старом** (`into`):

```bash
# не светить в чат — только scp
cat /root/tg-max-bridge-my/.env
cat /root/tg-max-bridge-my/state/connectors.json
```

На **новый** (с вашей машины):

```bash
scp -P 1965 max@СТАРЫЙ_IP:/root/tg-max-bridge-my/.env ./deploy/docker/.env
scp -P 1965 max@СТАРЫЙ_IP:/root/tg-max-bridge-my/state/connectors.json ./deploy/docker/state/
# поправьте пути/порт SSH под себя
```

В `.env` на новом сервере проверьте:

```env
MAX_USE_WEBHOOK=1
MAX_WEBHOOK_PUBLIC_URL=https://ВАШ_ДОМЕН/max/webhook
MAX_WEBHOOK_LISTEN_HOST=0.0.0.0
MAX_WEBHOOK_LISTEN_PORT=8080
MAX_API_URL=https://platform-api2.max.ru
WEBHOOK_DOMAIN=ВАШ_ДОМЕН
WEBHOOK_SECRET=тот_же_или_новый
```

Если домен webhook тот же (`connector.into.spb.ru`) — на cutover просто переключите DNS.
Если новый домен — обновите `MAX_WEBHOOK_PUBLIC_URL` / `WEBHOOK_DOMAIN` и Caddyfile подхватит `WEBHOOK_DOMAIN` из `.env` (см. compose).

### 3. DNS (ещё не переключайте прод, если тестируете параллельно)

Для теста можно поднять на временном домене.
Для cutover:

```text
A  connector.…  →  IP_НОВОГО_СЕРВЕРА
```

Дождитесь распространения DNS (`dig +short connector.…`).

### 4. Telegram API с нового сервера

```bash
curl -4 --max-time 10 -I https://api.telegram.org
```

- **OK (HTTP ответ)** — можно сразу поднимать бота.
- **timeout** — сервер в зоне блокировки TG: нужен VPN/туннель на **хосте** (policy routing), как на into. Без этого бот не заработает.

MAX API (`platform-api2.max.ru`) обычно доступен из РФ; в образе уже есть CA Минцифры.

### 5. Подъём на новом сервере

```bash
cd tg-max-bridge/deploy/docker

# с Caddy:
docker compose --profile with-caddy up -d --build

# или без Caddy (прокси на хосте):
# docker compose up -d --build

docker compose ps
docker compose logs -f bot
```

Ожидаем в логе:

```text
[MAX WEBHOOK] Подписка зарегистрирована: https://…/max/webhook
```

Проверка webhook снаружи:

```bash
curl -i https://ВАШ_ДОМЕН/max/webhook -X POST \
  -H 'Content-Type: application/json' -d '{}'
# 400/403 — ок; 502 — бот не слушает; SSL error — DNS/Caddy
```

### 6. Cutover (когда новый сервер зелёный)

1. Переключить DNS webhook на новый IP (если ещё не).
2. На **новом**: `docker compose restart bot` — перерегистрация подписки MAX.
3. На **старом**: остановить бота, чтобы не было двух polling/webhook:

```bash
# старый into
cd /root/tg-max-bridge-my
docker compose down
```

4. Тест: сообщение в TG-группе → MAX и обратно.

### 7. Откат (если что-то пошло не так)

1. DNS обратно на старый IP.
2. На старом: `docker compose up -d`
3. На новом: `docker compose down`

## Чеклист

- [ ] Docker установлен на новом сервере
- [ ] Скопированы `.env` и `state/connectors.json`
- [ ] `curl api.telegram.org` с нового хоста работает (или настроен VPN)
- [ ] DNS webhook указывает на новый сервер
- [ ] `docker compose … up -d --build` — подписка MAX зарегистрирована
- [ ] Тест TG↔MAX в обе стороны
- [ ] Старый бот остановлен (`docker compose down`)

## После переезда

- Certbot/Apache на старом для `connector.…` можно не трогать, если DNS уже не на него.
- WG/VPN на старом для TG можно оставить для других сервисов или выключить, если больше не нужен.
- Бэкап: периодически копируйте `deploy/docker/state/connectors.json` и `.env` в сейф.
