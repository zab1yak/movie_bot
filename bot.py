from __future__ import annotations

import asyncio
import json
import random
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message
from aiogram.types import ReplyKeyboardMarkup
from dotenv import load_dotenv
import os

BASE_DIR = Path(__file__).resolve().parent
DATA_CATALOG = BASE_DIR / "data" / "movies_by_genre.json"
LEGACY_MOVIES = BASE_DIR / "movies.json"

# Если в Telegram нет этой строки в /start — запущен другой (старый) bot.py без Gemini-only.
BUILD_ID = "gemini-only"


class AiPickError(Exception):
    """Ошибка подбора только через ИИ (без случайного фильма)."""


async def _bind_port_healthcheck() -> None:
    """Railway задаёт PORT и проверяет HTTP — поднимаем лёгкий /health (локально PORT нет)."""
    port_s = (os.getenv("PORT") or "").strip()
    if not port_s:
        return
    from aiohttp import web

    app = web.Application()

    async def ok(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    app.router.add_get("/", ok)
    app.router.add_get("/health", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port_s)).start()


def load_bot_token() -> str:
    load_dotenv(dotenv_path=BASE_DIR / ".env", override=True)
    token = (os.getenv("BOT_TOKEN") or "").strip()
    if not token or token.startswith("put_your_"):
        raise RuntimeError("BOT_TOKEN не задан. Скопируй .env.example → .env и вставь токен из @BotFather.")
    return token


def gemini_configured() -> bool:
    load_dotenv(dotenv_path=BASE_DIR / ".env", override=True)
    return bool((os.getenv("GEMINI_API_KEY") or "").strip())


@dataclass
class UserState:
    mode: Literal["main", "browse", "ai_wait"] = "main"
    genre: str | None = None
    idx: int = 0
    movies: list[dict[str, Any]] | None = None


USER_STATE: dict[int, UserState] = {}


def get_state(user_id: int) -> UserState:
    if user_id not in USER_STATE:
        USER_STATE[user_id] = UserState()
    return USER_STATE[user_id]


def reset_state(user_id: int) -> None:
    USER_STATE[user_id] = UserState()


def load_movies() -> dict[str, list[dict[str, Any]]]:
    if DATA_CATALOG.exists():
        return json.loads(DATA_CATALOG.read_text(encoding="utf-8"))
    if LEGACY_MOVIES.exists():
        return json.loads(LEGACY_MOVIES.read_text(encoding="utf-8"))
    return {}


def flatten_catalog(db: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for genre, items in db.items():
        for m in items:
            row = dict(m)
            row["genre"] = genre
            out.append(row)
    return out


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="🎬 Выбрать по жанру"),
                KeyboardButton(text="🤖 Подбор по настроению"),
            ],
            [KeyboardButton(text="📖 Инструкция")],
        ],
        resize_keyboard=True,
    )


def genres_from_db(movies_db: dict[str, list]) -> list[str]:
    return sorted(movies_db.keys(), key=lambda x: (x != "Комедии", x))


def genres_keyboard(genres: list[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for g in genres:
        row.append(InlineKeyboardButton(text=g, callback_data=f"genre:{g}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="🏠 В меню", callback_data="nav:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def nav_keyboard(has_prev: bool, has_next: bool) -> InlineKeyboardMarkup:
    row = [
        InlineKeyboardButton(text="◀️", callback_data="nav:prev" if has_prev else "nav:noop"),
        InlineKeyboardButton(text="▶️", callback_data="nav:next" if has_next else "nav:noop"),
    ]
    rows = [row, [InlineKeyboardButton(text="🔙 К жанрам", callback_data="nav:genres")]]
    rows.append([InlineKeyboardButton(text="🏠 В меню", callback_data="nav:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def format_movie(movie: dict[str, Any], idx: int, total: int) -> str:
    title = movie.get("title", "Без названия")
    year = movie.get("year")
    title_line = f"{title} ({year})" if year else str(title)
    rating = movie.get("rating", "—")
    desc = (movie.get("desc") or movie.get("reason") or "").strip()
    header = f"🎬 Фильм {idx}/{total}"
    extra = f"\n📝 {desc}" if desc else ""
    return f"{header}\n<b>{title_line}</b>\n⭐ Рейтинг: {rating}{extra}"


async def show_movie(bot: Bot, chat_id: int, user_id: int, genres: list[str], cb: CallbackQuery | None = None) -> None:
    st = get_state(user_id)
    if not st.movies:
        text = "В этом жанре пока нет фильмов."
        if cb:
            await cb.message.edit_text(text, reply_markup=genres_keyboard(genres))
        else:
            await bot.send_message(chat_id, text, reply_markup=genres_keyboard(genres))
        return

    st.idx = max(0, min(st.idx, len(st.movies) - 1))
    has_prev = st.idx > 0
    has_next = st.idx < len(st.movies) - 1
    text = format_movie(st.movies[st.idx], st.idx + 1, len(st.movies))
    kb = nav_keyboard(has_prev, has_next)

    if cb:
        await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    else:
        await bot.send_message(chat_id, text, reply_markup=kb, parse_mode="HTML")


def find_movie_by_title(candidates: list[dict[str, Any]], title: str) -> dict[str, Any] | None:
    t = title.strip().lower()
    for m in candidates:
        if str(m.get("title", "")).strip().lower() == t:
            return m
    for m in candidates:
        if t in str(m.get("title", "")).strip().lower() or str(m.get("title", "")).strip().lower() in t:
            return m
    return None


def dedupe_movies_by_title(flat: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Один раз на название — иначе «Эйс Вентура» из нескольких жанров засоряет выборку."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for m in flat:
        t = str(m.get("title", "")).strip().lower()
        if not t or t in seen:
            continue
        seen.add(t)
        out.append(m)
    return out


def random_candidate_sample(pool: list[dict[str, Any]], k: int = 45) -> list[dict[str, Any]]:
    """Каждый запрос — новый набор кандидатов (ответ по-прежнему только от ИИ из этого списка)."""
    if len(pool) <= k:
        sample = list(pool)
    else:
        sample = random.sample(pool, k)
    random.shuffle(sample)
    return sample


def _apply_ai_pick(raw: str, sample: list[dict[str, Any]]) -> str:
    from gemini_client import parse_pick_json

    try:
        data = parse_pick_json(raw)
    except Exception as e:
        raise AiPickError(f"Модель вернула не JSON. Фрагмент ответа: {raw[:180]}…") from e

    title = str(data.get("title", "")).strip()
    if not title:
        raise AiPickError("В ответе нет поля title.")

    picked = find_movie_by_title(sample, title)
    if not picked:
        raise AiPickError(
            f"Модель выбрала «{title}», но такого названия нет среди кандидатов. Попробуй переформулировать запрос."
        )

    rating = picked.get("rating", data.get("rating"))
    desc = (picked.get("desc") or picked.get("reason") or str(data.get("desc") or "")).strip()
    if not desc:
        desc = "коротко по делу"

    return (
        f"🎬 <b>{picked.get('title')}</b>\n"
        f"⭐ Рейтинг: {rating}\n"
        f"📝 {desc}"
    )


async def ai_pick_movie(user_text: str, flat: list[dict[str, Any]]) -> str:
    if not gemini_configured():
        raise AiPickError("В .env не задан GEMINI_API_KEY. Ключ: https://aistudio.google.com/apikey")

    pool = dedupe_movies_by_title(flat)
    if not pool:
        raise AiPickError("Каталог фильмов пуст.")
    k = min(45, len(pool))
    sample = random_candidate_sample(pool, k)
    block = "\n".join(f"{m['title']}|{m['rating']}" for m in sample)

    from gemini_client import gemini_pick_movie_json

    try:
        raw = await asyncio.to_thread(gemini_pick_movie_json, user_text, block)
    except Exception as e:
        raise AiPickError(str(e)) from e

    return _apply_ai_pick(raw, sample)


async def main() -> None:
    token = load_bot_token()
    bot = Bot(token)
    dp = Dispatcher()
    movies_db = load_movies()
    genres = genres_from_db(movies_db)
    flat = flatten_catalog(movies_db)

    @dp.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        reset_state(message.from_user.id)
        await message.answer(
            "Привет! Фильмы по жанру — из каталога; по настроению — только через <b>Google Gemini</b>.\n\n"
            "Нажми кнопку ниже.\n\n"
            f"<i>Версия: {BUILD_ID} (без случайного фильма при сбое ИИ)</i>",
            reply_markup=main_menu_keyboard(),
            parse_mode="HTML",
        )

    @dp.message(F.text == "📖 Инструкция")
    async def cmd_help(message: Message) -> None:
        ok = "ключ есть" if gemini_configured() else "нет GEMINI_API_KEY в .env"
        await message.answer(
            "📖 <b>Инструкция</b>\n\n"
            "• <b>🎬 Выбрать по жанру</b> — каталог, стрелки ◀️▶️.\n"
            "• <b>🤖 Подбор по настроению</b> — <b>Gemini</b> выбирает из случайной подвыборки каталога (~45 уникальных "
            f"названий за запрос); при ошибке API фильм не подставляется наугад. Сейчас: {ok}.\n\n"
            "Если ИИ выдаёт ошибку — в сообщении будет текст от API (проверь ключ, модель, интернет).",
            reply_markup=main_menu_keyboard(),
            parse_mode="HTML",
        )

    @dp.message(F.text == "🎬 Выбрать по жанру")
    async def choose_genre(message: Message) -> None:
        st = get_state(message.from_user.id)
        st.mode = "browse"
        st.movies = None
        if not genres:
            await message.answer("База фильмов пуста. Запусти: python scripts/generate_catalog.py")
            return
        await message.answer("Выбери жанр:", reply_markup=genres_keyboard(genres))

    @dp.message(F.text == "🤖 Подбор по настроению")
    async def ai_mode(message: Message) -> None:
        st = get_state(message.from_user.id)
        if not flat:
            await message.answer("База фильмов пуста.", reply_markup=main_menu_keyboard())
            return
        if not gemini_configured():
            await message.answer(
                "❌ Нужен <b>GEMINI_API_KEY</b> (в <code>.env</code> или в переменных окружения, например на Railway).\n"
                "Ключ: https://aistudio.google.com/apikey",
                reply_markup=main_menu_keyboard(),
                parse_mode="HTML",
            )
            return
        st.mode = "ai_wait"
        st.movies = None
        await message.answer(
            "Опиши настроение одним сообщением.\n"
            "Пример: «Хочу смешной ужас, без сложного сюжета».",
            reply_markup=main_menu_keyboard(),
        )

    @dp.callback_query(F.data.startswith("genre:"))
    async def on_genre(cb: CallbackQuery) -> None:
        await cb.answer()
        user_id = cb.from_user.id
        st = get_state(user_id)
        st.mode = "browse"
        genre = cb.data.split(":", 1)[1]
        st.genre = genre
        st.idx = 0
        st.movies = movies_db.get(genre, [])
        try:
            await cb.message.edit_text("⏳ Загружаю…", reply_markup=None)
        except Exception:
            pass
        await show_movie(bot, cb.message.chat.id, user_id, genres, cb)

    @dp.callback_query(F.data == "nav:prev")
    async def on_prev(cb: CallbackQuery) -> None:
        await cb.answer()
        st = get_state(cb.from_user.id)
        if st.movies:
            st.idx = max(0, st.idx - 1)
        await show_movie(bot, cb.message.chat.id, cb.from_user.id, genres, cb)

    @dp.callback_query(F.data == "nav:next")
    async def on_next(cb: CallbackQuery) -> None:
        await cb.answer()
        st = get_state(cb.from_user.id)
        if st.movies:
            st.idx = min(len(st.movies) - 1, st.idx + 1)
        await show_movie(bot, cb.message.chat.id, cb.from_user.id, genres, cb)

    @dp.callback_query(F.data == "nav:genres")
    async def back_to_genres(cb: CallbackQuery) -> None:
        await cb.answer()
        st = get_state(cb.from_user.id)
        st.mode = "browse"
        st.movies = None
        st.idx = 0
        await cb.message.edit_text("Выбери жанр:", reply_markup=genres_keyboard(genres))

    @dp.callback_query(F.data == "nav:main")
    async def back_to_main(cb: CallbackQuery) -> None:
        await cb.answer()
        reset_state(cb.from_user.id)
        await cb.message.edit_text("🏠 Главное меню.")
        await bot.send_message(cb.message.chat.id, "Выбери действие:", reply_markup=main_menu_keyboard())

    @dp.callback_query(F.data == "nav:noop")
    async def noop(cb: CallbackQuery) -> None:
        await cb.answer()

    @dp.message(F.text)
    async def on_text(message: Message) -> None:
        st = get_state(message.from_user.id)
        text = (message.text or "").strip()
        if not text:
            return

        if st.mode == "ai_wait":
            await message.answer("⏳ Запрос к Gemini…", reply_markup=main_menu_keyboard())
            try:
                reply = await ai_pick_movie(text, flat)
            except AiPickError as e:
                reply = f"❌ <b>ИИ не смог подобрать фильм</b>\n\n{str(e)}"
            except Exception as e:
                traceback.print_exc()
                reply = f"❌ <b>Сбой при обращении к ИИ</b>\n\n{type(e).__name__}: {e}"
            st.mode = "main"
            await message.answer(reply, parse_mode="HTML", reply_markup=main_menu_keyboard())
            return

        await message.answer(
            "Нажми <b>🤖 Подбор по настроению</b> или <b>🎬 Выбрать по жанру</b>.",
            reply_markup=main_menu_keyboard(),
            parse_mode="HTML",
        )

    await _bind_port_healthcheck()
    print(f"Bot started ({BUILD_ID}). Подбор по настроению — только Gemini; случайный фильм отключён.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
