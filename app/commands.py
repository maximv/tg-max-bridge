# commands.py — команды бота
#
# /status — показать состояние моста (только в личке боту)

import time
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.types import LinkPreviewOptions
from dm import (
    create_invite,
    deeplink,
    ensure_commands_topic,
    ensure_peer_topic,
    get_bot_username,
    list_peers,
    peer_for_thread,
)
from formatter import format_tg_to_max
from max_sender import send_text_to_user
from tg_sender import get_queue_size

router = Router(name="commands")


async def _reply(message: types.Message, text: str, *, disable_preview: bool = False) -> None:
    """Ответ на команду. Случайная тема «/link» закрывается, текст уходит в «Команды»."""
    extra = {"link_preview_options": LinkPreviewOptions(is_disabled=True)} if disable_preview else {}
    user = message.from_user
    if not user:
        await message.answer(text, **extra)
        return
    cmd_thread = await ensure_commands_topic(message.bot, user.id)
    thread = message.message_thread_id
    peer = await peer_for_thread(user.id, thread) if thread else None
    if cmd_thread and thread and thread != cmd_thread and peer is None:
        await message.bot.send_message(
            message.chat.id,
            text,
            message_thread_id=cmd_thread,
            **extra,
        )
        try:
            await message.bot.delete_forum_topic(
                chat_id=message.chat.id,
                message_thread_id=thread,
            )
        except Exception as e:
            print(f"[DM] Тема команды не удалена: {e}")
        return
    await message.answer(text, **extra)

# Время запуска бота — запоминаем при импорте модуля
_start_time = time.time()


def format_uptime() -> str:
    """Посчитать сколько бот работает, вернуть красивую строку."""
    seconds = int(time.time() - _start_time)

    days = seconds // 86400
    hours = (seconds % 86400) // 3600
    minutes = (seconds % 3600) // 60

    parts = []
    if days:
        parts.append(f"{days}д")
    if hours:
        parts.append(f"{hours}ч")
    parts.append(f"{minutes}мин")

    return " ".join(parts)


@router.message(F.text == "/status", F.chat.type == "private")
async def cmd_status(message: types.Message) -> None:
    """Команда /status — показать состояние моста. Только в личке."""

    uptime = format_uptime()
    queue = await get_queue_size()

    text = (
        f"🟢 Мост TG ↔ MAX работает\n"
        f"⏱ Uptime: {uptime}\n"
        f"📤 Очередь в TG: {queue} сообщений"
    )

    await _reply(message, text)


@router.message(Command("start"), F.chat.type == "private")
async def cmd_start(message: types.Message) -> None:
    await _reply(
        message,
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
        "/disconnect разрывает связь групп.",
        disable_preview=True,
    )


@router.message(Command("link"), F.chat.type == "private")
async def cmd_link(message: types.Message) -> None:
    """Ссылка, по которой человек в MAX запускает бота и открывает личку."""
    if not message.from_user:
        return
    try:
        username = await get_bot_username()
        token = await create_invite(message.from_user.id)
    except Exception as e:
        await _reply(message, f"Не удалось создать ссылку: {e}")
        return
    await _reply(
        message,
        "Личная ссылка\n\n"
        "1. Отправьте её человеку.\n"
        "2. Он открывает ссылку в MAX и нажимает «Начать».\n"
        "3. Здесь появится отдельный чат с его именем. Пишите только в нём: из других чатов сообщения не уходят.\n\n"
        "Ссылка действует 24 часа. Если её не открыли, она удаляется.\n\n"
        f"{deeplink(username, token)}",
        disable_preview=True,
    )


@router.message(Command("contacts"), F.chat.type == "private")
async def cmd_contacts(message: types.Message) -> None:
    if not message.from_user:
        return
    peers = await list_peers(message.from_user.id)
    if not peers:
        await _reply(message, "Пока никого нет. Создайте ссылку командой /link")
        return
    lines = ["Кто открыл вашу ссылку. Пишите каждому только в его чате:"]
    for index, peer in enumerate(peers, start=1):
        lines.append(f"{index}. {peer.name}")
    lines.append("\n/talk <номер> — подсказка в чате этого человека.")
    await _reply(message, "\n".join(lines))


@router.message(Command("talk"), F.chat.type == "private")
async def cmd_talk(message: types.Message) -> None:
    if not message.from_user or not message.text:
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await _reply(message, "Использование: /talk <номер из /contacts>")
        return
    peers = await list_peers(message.from_user.id)
    raw = parts[1].strip()
    peer = None
    if raw.isdigit():
        index = int(raw)
        if 1 <= index <= len(peers):
            peer = await ensure_peer_topic(peers[index - 1])
    if not peer:
        await _reply(message, "Такого номера нет. Список: /contacts")
        return
    if not peer.tg_thread_id:
        await _reply(message, f"Чат с {peer.name} пока не открылся. Создайте новую ссылку и пусть он нажмёт «Начать».")
        return
    await message.bot.send_message(
        message.chat.id,
        f"Это чат с {peer.name}. Пишите здесь — сообщение уйдёт только ему.",
        message_thread_id=peer.tg_thread_id,
    )
    await _reply(
        message,
        f"Чат с {peer.name} в списке слева. Сообщения из других чатов ему не отправляются.",
    )


@router.message(F.chat.type == "private", F.text, ~F.text.startswith("/"))
async def private_text_to_max(message: types.Message) -> None:
    """Текст уходит в MAX только из темы конкретного человека."""
    if not message.from_user or not message.text:
        return
    thread = message.message_thread_id
    peer = await peer_for_thread(message.from_user.id, thread) if thread else None
    if peer is None:
        await message.answer(
            "Сообщение никому не отправлено. Откройте слева чат нужного человека и пишите там. "
            "Каждый в MAX получит только сообщения из своего чата."
        )
        return
    mid = await send_text_to_user(
        peer.max_user_id,
        format_tg_to_max(message.from_user, message.text),
    )
    if not mid:
        await message.answer(
            f"Не удалось отправить {peer.name}. Возможно, человек остановил бота в MAX."
        )
        return
    print(f"[DM TG→MAX] {message.from_user.id} → {peer.name}: {message.text[:50]}")
