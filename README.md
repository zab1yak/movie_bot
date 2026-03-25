# movie_bot

# MovieMoodBot — жанры + Gemini

## Возможности

- **Выбрать по жанру** — inline-жанры, карточка фильма, стрелки ◀️ / ▶️, «К жанрам», «В меню».
- **Подбор по настроению** — один текст запроса; ответ **только через Google Gemini** из списка кандидатов (каталог). Случайный «запасной» фильм при ошибке API **не выдаётся** — пользователь видит сообщение об ошибке.
- Свободный текст вне режима «Подбор по настроению» не уходит в ИИ — бот просит нажать кнопку.

## База фильмов

Файл `data/movies_by_genre.json` генерируется так:

```bash
.\venv\Scripts\python scripts\generate_catalog.py
```

Списки правятся в `scripts/generate_catalog.py` (пулы `POOLS`), затем снова запускается скрипт.

## Установка

```bash
python -m venv venv
.\venv\Scripts\python -m pip install --upgrade pip
.\venv\Scripts\python -m pip install -r requirements.txt
```

## `.env`

Скопируй `.env.example` → `.env`.

Обязательно:

```text
BOT_TOKEN=токен_из_BotFather
```

Для «Подбор по настроению»:

```text
GEMINI_API_KEY=ключ_из_AI_Studio
```

Опционально — цепочка моделей (только имена через запятую, без префикса `GEMINI_MODEL=` в значении):

```text
GEMINI_MODEL=gemini-2.5-flash-lite,gemini-1.5-flash-002,gemini-1.5-flash
```

Пустой `GEMINI_MODEL` — используется цепочка по умолчанию из кода. Ключ: [Google AI Studio](https://aistudio.google.com/apikey). Лимиты: [rate limits](https://ai.google.dev/gemini-api/docs/rate-limits).

## Запуск

```bash
.\venv\Scripts\python bot.py
```

В консоли: `Bot started. Waiting for messages…`

## Деплой на [Railway](https://railway.app/)

1. Зарегистрируйся на Railway, **New Project** → **Deploy from GitHub repo** → выбери `zab1yak/movie_bot` (или подключи репозиторий).
2. После первого деплоя открой сервис → **Variables** и добавь:
   - `BOT_TOKEN` — токен от [@BotFather](https://t.me/BotFather)
   - `GEMINI_API_KEY` — ключ из [Google AI Studio](https://aistudio.google.com/apikey)
   - по желанию `GEMINI_MODEL` — как в `.env.example` (можно не задавать: сработает цепочка по умолчанию в коде)
3. **Settings** → убедись, что **Start Command** = `python bot.py` (уже задано в `railway.toml`).
4. Дождись зелёного деплоя. Бот слушает Telegram и на Railway поднимает лёгкий HTTP **/health** на переменной `PORT` (для проверки работоспособности).

Файл `.env` на Railway не нужен: всё задаётся через **Variables**. Локально по-прежнему удобнее `.env`.

## Зависимости

- `aiogram` — Telegram
- `aiohttp` — health check на Railway (`PORT` + `/health`)
- `httpx` — запросы к Gemini (в потоке через `asyncio.to_thread`)
- `python-dotenv` — `.env`
