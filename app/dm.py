# dm.py — личные диалоги TG ↔ MAX через диплинк.
# Групповые коннекторы здесь не читаются и не меняются.

import json
import secrets
from dataclasses import dataclass

import httpx
import redis.asyncio as redis
from aiogram import Bot
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, LinkPreviewOptions
from config import MAX_API_URL, MAX_BOT_TOKEN, MAX_BOT_USERNAME, REDIS_URL
from mapping import is_processed
from max_sender import get_client, send_text_to_user
from tg_sender import enqueue_message

pool = redis.from_url(REDIS_URL, decode_responses=True)
_bot: Bot | None = None

INVITE_TTL = 24 * 3600
COMMANDS_INTRO = (
    "Два способа связи.\n\n"
    "Лично\n"
    "/link — ссылка для человека в MAX. Когда он нажмёт «Начать», слева появится его чат. "
    "Пишите только там: каждый получит только свои сообщения.\n\n"
    "Группа\n"
    "Добавьте бота в группу Telegram и сделайте администратором со всеми правами. Напишите:\n"
    "/connect romashka-lutik\n"
    "Секрет замените на свой, например названия двух компаний через дефис.\n\n"
    "В группе MAX администратор добавляет бота\n"
    "https://max.ru/id781432970135_bot\n"
    "делает его администратором и пишет ту же команду.\n\n"
    "/disconnect разрывает связь групп."
)
_bot_username: str | None = None


@dataclass
class Peer:
    max_user_id: int
    tg_user_id: int
    name: str
    chat_id: int | None = None
    tg_thread_id: int | None = None


def is_dialog(recipient: dict | None) -> bool:
    """Личный диалог с ботом. Групповой чат сюда не попадает."""
    if not recipient:
        return False
    chat_type = str(recipient.get("chat_type") or recipient.get("type") or "").lower()
    return chat_type == "dialog"


def _invite_key(token: str) -> str:
    return f"dm:invite:{token}"


def _peer_key(max_user_id: int) -> str:
    return f"dm:peer:{max_user_id}"


def _active_key(tg_user_id: int) -> str:
    return f"dm:active:{tg_user_id}"


def _peers_key(tg_user_id: int) -> str:
    return f"dm:peers:{tg_user_id}"


def _thread_key(tg_user_id: int, thread_id: int) -> str:
    return f"dm:thread:{tg_user_id}:{thread_id}"


def _commands_key(tg_user_id: int) -> str:
    return f"dm:cmdtopic:{tg_user_id}"


def set_bot(bot: Bot) -> None:
    global _bot
    _bot = bot


def _topic_name(name: str) -> str:
    cleaned = " ".join(name.replace("\n", " ").split()).strip()
    return (cleaned or "MAX")[:128]


async def configure_private_chats(bot: Bot) -> None:
    """Темы в личке включает бот. Пользовательские «/команда» чаты больше не плодятся.

    Настройка относится только к личным чатам бота. Форумы групп она не меняет.
    """
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                f"https://api.telegram.org/bot{bot.token}/setMySettings",
                json={
                    "has_topics_enabled": True,
                    "allows_users_to_create_topics": False,
                    "has_topic_sidebar": True,
                },
            )
        data = resp.json()
        if data.get("ok"):
            print("[DM] Личные темы: чат создаёт бот, отдельно на каждого человека")
        else:
            print(f"[DM] setMySettings: {data}")
    except Exception as e:
        print(f"[DM] setMySettings не выполнен: {e}")

    try:
        await bot.set_my_commands(
            [
                BotCommand(command="link", description="Ссылка для человека в MAX"),
                BotCommand(command="contacts", description="Кто уже открыл ссылку"),
                BotCommand(command="status", description="Состояние моста"),
            ],
            scope=BotCommandScopeAllPrivateChats(),
        )
    except Exception as e:
        print(f"[DM] Меню команд лички не обновлено: {e}")


async def create_invite(tg_user_id: int) -> str:
    token = secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:16]
    await pool.set(_invite_key(token), str(tg_user_id), ex=INVITE_TTL)
    return token


async def get_invite_owner(token: str) -> int | None:
    raw = await pool.get(_invite_key(token))
    return int(raw) if raw else None


async def save_peer(peer: Peer) -> None:
    payload = json.dumps({
        "tg_user_id": peer.tg_user_id,
        "name": peer.name,
        "chat_id": peer.chat_id,
        "tg_thread_id": peer.tg_thread_id,
    })
    await pool.set(_peer_key(peer.max_user_id), payload)
    await pool.sadd(_peers_key(peer.tg_user_id), str(peer.max_user_id))
    await pool.set(_active_key(peer.tg_user_id), str(peer.max_user_id))
    if peer.tg_thread_id:
        await pool.set(_thread_key(peer.tg_user_id, peer.tg_thread_id), str(peer.max_user_id))


async def get_peer(max_user_id: int) -> Peer | None:
    raw = await pool.get(_peer_key(max_user_id))
    if not raw:
        return None
    data = json.loads(raw)
    return Peer(
        max_user_id=max_user_id,
        tg_user_id=int(data["tg_user_id"]),
        name=data.get("name") or str(max_user_id),
        chat_id=data.get("chat_id"),
        tg_thread_id=int(data["tg_thread_id"]) if data.get("tg_thread_id") else None,
    )


async def get_active_peer(tg_user_id: int) -> Peer | None:
    raw = await pool.get(_active_key(tg_user_id))
    if not raw:
        peers = await list_peers(tg_user_id)
        if len(peers) == 1:
            await pool.set(_active_key(tg_user_id), str(peers[0].max_user_id))
            return peers[0]
        return None
    return await get_peer(int(raw))


async def set_active_peer(tg_user_id: int, max_user_id: int) -> Peer | None:
    peer = await get_peer(max_user_id)
    if not peer or peer.tg_user_id != tg_user_id:
        return None
    await pool.set(_active_key(tg_user_id), str(max_user_id))
    return peer


async def peer_for_thread(tg_user_id: int, thread_id: int) -> Peer | None:
    raw = await pool.get(_thread_key(tg_user_id, thread_id))
    if not raw:
        return None
    peer = await get_peer(int(raw))
    if not peer or peer.tg_user_id != tg_user_id or peer.tg_thread_id != thread_id:
        return None
    return peer


async def commands_thread_id(tg_user_id: int) -> int | None:
    raw = await pool.get(_commands_key(tg_user_id))
    return int(raw) if raw else None


def _intro_key(tg_user_id: int) -> str:
    return f"dm:cmdintro:{tg_user_id}"


async def post_commands_intro(bot: Bot, tg_user_id: int, thread_id: int) -> None:
    """Один раз написать в «Команды» про личные ссылки и связь групп."""
    if not await pool.set(_intro_key(tg_user_id), "1", nx=True):
        return
    try:
        await bot.send_message(
            tg_user_id,
            COMMANDS_INTRO,
            message_thread_id=thread_id,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except Exception as e:
        await pool.delete(_intro_key(tg_user_id))
        print(f"[DM] Не удалось написать в «Команды»: {e}")


async def announce_existing_command_chats(bot: Bot) -> None:
    async for key in pool.scan_iter("dm:cmdtopic:*"):
        raw_id = str(key).removeprefix("dm:cmdtopic:")
        thread = await pool.get(key)
        if not raw_id.isdigit() or not thread:
            continue
        await post_commands_intro(bot, int(raw_id), int(thread))


async def ensure_commands_topic(bot: Bot, tg_user_id: int) -> int | None:
    """Один постоянный чат для команд. Повторный вызов новый чат не создаёт."""
    existing = await commands_thread_id(tg_user_id)
    if existing:
        await post_commands_intro(bot, tg_user_id, existing)
        return existing
    try:
        topic = await bot.create_forum_topic(chat_id=tg_user_id, name="Команды")
    except Exception as e:
        print(f"[DM] Тема «Команды» не создана: {e}")
        return None
    thread_id = topic.message_thread_id
    await pool.set(_commands_key(tg_user_id), str(thread_id))
    await post_commands_intro(bot, tg_user_id, thread_id)
    return thread_id


async def ensure_peer_topic(peer: Peer) -> Peer:
    """Отдельный чат на человека. Если он уже есть, второй не создаётся."""
    if peer.tg_thread_id or _bot is None:
        return peer
    try:
        topic = await _bot.create_forum_topic(
            chat_id=peer.tg_user_id,
            name=_topic_name(peer.name),
        )
    except Exception as e:
        print(f"[DM] Тема для {peer.name} не создана: {e}")
        return peer
    peer.tg_thread_id = topic.message_thread_id
    await save_peer(peer)
    return peer


async def list_peers(tg_user_id: int) -> list[Peer]:
    ids = await pool.smembers(_peers_key(tg_user_id))
    peers: list[Peer] = []
    for raw_id in ids:
        peer = await get_peer(int(raw_id))
        if peer and peer.tg_user_id == tg_user_id:
            peers.append(peer)
    peers.sort(key=lambda item: item.name.lower())
    return peers


async def get_bot_username() -> str:
    global _bot_username
    if MAX_BOT_USERNAME:
        return MAX_BOT_USERNAME
    if _bot_username:
        return _bot_username
    http = await get_client()
    resp = await http.get(
        f"{MAX_API_URL}/me",
        headers={"Authorization": MAX_BOT_TOKEN},
    )
    resp.raise_for_status()
    username = (resp.json().get("username") or "").lstrip("@")
    if not username:
        raise RuntimeError("У MAX-бота нет username. Задайте MAX_BOT_USERNAME в .env")
    _bot_username = username
    return username


def deeplink(username: str, token: str) -> str:
    return f"https://max.ru/{username}?start={token}"


def _user_name(user: dict) -> str:
    name = (user.get("name") or "").strip()
    if name:
        return name
    parts = [user.get("first_name") or "", user.get("last_name") or ""]
    joined = " ".join(part for part in parts if part).strip()
    return joined or str(user.get("user_id") or "?")


async def on_bot_started(update: dict) -> None:
    """Пользователь MAX открыл диплинк и запустил бота."""
    user = update.get("user") or {}
    raw_id = user.get("user_id")
    token = (update.get("payload") or "").strip()
    if raw_id is None or not token:
        return
    try:
        max_user_id = int(raw_id)
    except (TypeError, ValueError):
        return

    tg_user_id = await get_invite_owner(token)
    if tg_user_id is None:
        chat_id = update.get("chat_id")
        if chat_id is not None:
            await send_text_to_user(
                max_user_id,
                "Ссылка недействительна или устарела. Попросите новую в Telegram.",
            )
        return

    name = _user_name(user)
    previous = await get_peer(max_user_id)
    chat_id = update.get("chat_id")
    try:
        chat_id_int = int(chat_id) if chat_id is not None else None
    except (TypeError, ValueError):
        chat_id_int = None

    kept_thread = previous.tg_thread_id if previous and previous.tg_user_id == tg_user_id else None
    if previous and previous.tg_user_id != tg_user_id and previous.tg_thread_id:
        await pool.delete(_thread_key(previous.tg_user_id, previous.tg_thread_id))

    peer = Peer(
        max_user_id=max_user_id,
        tg_user_id=tg_user_id,
        name=name,
        chat_id=chat_id_int,
        tg_thread_id=kept_thread,
    )
    await save_peer(peer)
    await pool.delete(_invite_key(token))
    peer = await ensure_peer_topic(peer)
    opened = (
        f"Диалог с {name} открыт. Пишите в этом чате — сообщение уйдёт в MAX."
        if peer.tg_thread_id
        else (
            f"{name} открыл ссылку в MAX.\n"
            "Пишите в этот чат — сообщение уйдёт ему в личку."
        )
    )
    await enqueue_message(
        chat_id=tg_user_id,
        text=opened,
        message_thread_id=peer.tg_thread_id,
    )
    if peer.tg_thread_id and _bot is not None:
        cmd_thread = await ensure_commands_topic(_bot, tg_user_id)
        if cmd_thread and cmd_thread != peer.tg_thread_id:
            await enqueue_message(
                chat_id=tg_user_id,
                text=f"{name} открыл ссылку. Для него создан отдельный чат.",
                message_thread_id=cmd_thread,
            )
    if previous and previous.tg_user_id != tg_user_id:
        await enqueue_message(
            chat_id=previous.tg_user_id,
            text=f"{name} открыл ссылку другого пользователя. Диалог с ним больше не ваш.",
            message_thread_id=previous.tg_thread_id,
        )
    await send_text_to_user(
        max_user_id,
        "Диалог подключён. Сообщения отсюда уйдут собеседнику в Telegram.",
    )
    print(f"[DM] Связь TG:{tg_user_id} ↔ MAX:{max_user_id} ({name})")


def _dialog_images(attachments: list) -> list[dict]:
    images = []
    for att in attachments:
        if att.get("type") != "image":
            continue
        payload = att.get("payload") or {}
        url = payload.get("url") or ""
        if url:
            images.append(url)
    return images


async def on_dialog_message(update: dict) -> None:
    """Сообщение из личного диалога MAX → в личку Telegram."""
    from media import MAX_FILE_LIMIT, format_size, get_max_media_info

    message = update.get("message") or {}
    sender = message.get("sender") or {}
    if sender.get("is_bot"):
        return
    body = message.get("body") or {}
    text = body.get("text") or ""
    attachments = body.get("attachments") or []
    media_info = get_max_media_info(attachments)
    if not text and not media_info:
        return
    if media_info and media_info["type"] == "audio":
        return
    raw_id = sender.get("user_id")
    if raw_id is None:
        return
    try:
        max_user_id = int(raw_id)
    except (TypeError, ValueError):
        return
    peer = await get_peer(max_user_id)
    if not peer:
        return
    mid = body.get("mid") or ""
    if mid and await is_processed(f"dm:{mid}", "dm"):
        return
    peer = await ensure_peer_topic(peer)
    body_text = text if peer.tg_thread_id else f"{peer.name}: {text}"
    images = _dialog_images(attachments)
    if len(images) > 1:
        await enqueue_message(
            chat_id=peer.tg_user_id,
            text=body_text,
            message_thread_id=peer.tg_thread_id,
            action="media_group",
            media_url=",".join(images),
        )
        print(f"[DM MAX→TG] альбом {peer.name}: {text[:50]}")
        return
    if media_info and media_info["type"] in ("image", "file", "video"):
        file_size = media_info.get("file_size") or 0
        file_url = media_info.get("url") or ""
        file_name = media_info.get("file_name") or "файл"
        if file_size > MAX_FILE_LIMIT:
            body_text = f"{body_text}\n📎 {file_name} ({format_size(file_size)})".strip()
            await enqueue_message(
                chat_id=peer.tg_user_id,
                text=body_text,
                message_thread_id=peer.tg_thread_id,
            )
        elif file_url:
            await enqueue_message(
                chat_id=peer.tg_user_id,
                text=body_text,
                message_thread_id=peer.tg_thread_id,
                action="media",
                media_url=file_url,
                media_type="photo" if media_info["type"] == "image" else "document",
                media_name=file_name,
            )
        else:
            await enqueue_message(
                chat_id=peer.tg_user_id,
                text=body_text,
                message_thread_id=peer.tg_thread_id,
            )
        print(f"[DM MAX→TG] {media_info['type']} {peer.name}: {text[:50]}")
        return
    await enqueue_message(
        chat_id=peer.tg_user_id,
        text=body_text,
        message_thread_id=peer.tg_thread_id,
    )
    print(f"[DM MAX→TG] {peer.name}: {text[:50]}")
