"""Подбор фильма только через Google Gemini (AI Studio)."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import httpx
from dotenv import load_dotenv

BASE = "https://generativelanguage.googleapis.com/v1beta/models"

# Сначала лёгкие/1.5 с суффиксом версии; 2.0 в конце (у части free-ключей лимит 0).
# «-latest» часто даёт 404 на generativelanguage — не используем в цепочке по умолчанию.
_DEFAULT_MODEL_CHAIN = (
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-1.5-flash-002",
    "gemini-1.5-flash",
    "gemini-1.5-flash-001",
    "gemini-1.5-flash-8b",
    "gemini-2.0-flash-001",
    "gemini-2.0-flash",
)


def _normalize_model_token(token: str) -> str:
    """Убирает типичную ошибку: в .env вписали «GEMINI_MODEL=gemini-1.5-flash» в значение GEMINI_MODEL."""
    t = token.strip().strip('"').strip("'")
    if re.match(r"(?i)^gemini_model\s*=", t):
        t = t.split("=", 1)[1].strip().strip('"').strip("'")
    if t.startswith("models/"):
        t = t[7:].lstrip("/")
    return t.strip()


def _retry_after_seconds(error_body: str) -> float | None:
    m = re.search(r"(?:Please )?retry in ([\d.]+)\s*s", error_body, re.I)
    if not m:
        return None
    return min(float(m.group(1)), 90.0)


def _model_chain() -> list[str]:
    load_dotenv(override=True)
    raw = (os.getenv("GEMINI_MODEL") or "").strip()
    while re.match(r"(?i)^gemini_model\s*=", raw):
        raw = raw.split("=", 1)[1].strip()
    if raw:
        out: list[str] = []
        for part in raw.split(","):
            n = _normalize_model_token(part)
            if n and n not in out:
                out.append(n)
        return out if out else list(_DEFAULT_MODEL_CHAIN)
    return list(_DEFAULT_MODEL_CHAIN)


def parse_pick_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
    return json.loads(text)


def _safety() -> list[dict[str, str]]:
    """Меньше ложных блокировок на «ужасы», «зомби» и т.п."""
    cats = (
        "HARM_CATEGORY_HARASSMENT",
        "HARM_CATEGORY_HATE_SPEECH",
        "HARM_CATEGORY_SEXUALLY_EXPLICIT",
        "HARM_CATEGORY_DANGEROUS_CONTENT",
    )
    return [{"category": c, "threshold": "BLOCK_ONLY_HIGH"} for c in cats]


def gemini_pick_movie_json(user_text: str, candidates_block: str) -> str:
    load_dotenv(override=True)
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("В .env не задан GEMINI_API_KEY (ключ из https://aistudio.google.com/apikey )")

    system = (
        "Ты помощник по подбору фильма. Верни ТОЛЬКО JSON-объект без markdown.\n"
        'Схема: {"title":"строка","rating":число,"desc":"2-4 слова на русском"}\n'
        "Поле title должно ТОЧНО совпадать с названием фильма из списка кандидатов (часть до символа |).\n"
        "rating скопируй из той же строки кандидата.\n"
        "Выбери один фильм, который лучше всего соответствует запросу (жанр, настроение, тон). "
        "Не выбирай комедию по умолчанию, если пользователь просит другое. "
        "Не предпочитай один и тот же фильм без явной связи с формулировкой запроса."
    )
    user = f"Запрос:\n{user_text}\n\nКандидаты (Название | рейтинг):\n{candidates_block}"

    base_body: dict[str, Any] = {
        "contents": [{"parts": [{"text": system + "\n\n" + user}]}],
        "safetySettings": _safety(),
        "generationConfig": {
            "temperature": 0.55,
            "maxOutputTokens": 256,
            "responseMimeType": "application/json",
            # REST: responseJsonSchema + JSON Schema (нижний регистр), см. ai.google.dev/gemini-api/docs/structured-output
            "responseJsonSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "rating": {"type": "number"},
                    "desc": {"type": "string"},
                },
                "required": ["title", "rating", "desc"],
            },
        },
    }
    fallback_gen = dict(base_body["generationConfig"])
    fallback_gen.pop("responseJsonSchema", None)
    payload_fallback = {
        "contents": base_body["contents"],
        "safetySettings": base_body["safetySettings"],
        "generationConfig": fallback_gen,
    }

    errors: list[str] = []
    models = _model_chain()
    with httpx.Client(timeout=90.0) as client:
        for mi, model in enumerate(models):
            url = f"{BASE}/{model}:generateContent"

            def post(body: dict[str, Any]) -> httpx.Response:
                return client.post(url, params={"key": api_key}, json=body)

            r = post(base_body)
            if r.status_code == 404:
                errors.append(f"«{model}»: 404 (нет такой модели для ключа)")
                continue
            if r.status_code == 400:
                r = post(payload_fallback)
            if r.status_code == 429:
                wait = _retry_after_seconds(r.text)
                has_next = mi + 1 < len(models)
                if wait is not None and not has_next:
                    time.sleep(wait + 0.5)
                    r = post(base_body)
                    if r.status_code == 400:
                        r = post(payload_fallback)
                elif wait is not None and has_next:
                    # не ждём — пробуем следующую модель (часто 1.5 свободна, пока 2.0 в 429)
                    errors.append(f"«{model}»: 429 (квота), переключаюсь на другую модель…")
                    continue
                else:
                    errors.append(f"«{model}»: 429 — {r.text[:600]}")
                    continue
            if r.status_code >= 400:
                extra = ""
                if r.status_code == 400 and "unexpected model name" in r.text.lower():
                    extra = (
                        " Проверь .env: в GEMINI_MODEL должны быть только имена через запятую, "
                        "без префикса «GEMINI_MODEL=» (не копируй целую строку из подсказки)."
                    )
                errors.append(f"«{model}»: HTTP {r.status_code} — {r.text[:600]}{extra}")
                continue

            data = r.json()
            fb = data.get("promptFeedback")
            if fb and fb.get("blockReason"):
                errors.append(f"«{model}»: блокировка {fb}")
                continue

            cands = data.get("candidates") or []
            if not cands:
                errors.append(f"«{model}»: пустой candidates — {str(data)[:400]}")
                continue

            c0 = cands[0]
            reason = c0.get("finishReason")
            if reason and reason not in ("STOP", "MAX_TOKENS"):
                errors.append(f"«{model}»: finishReason={reason}")
                continue

            parts = (c0.get("content") or {}).get("parts") or []
            if not parts:
                errors.append(f"«{model}»: нет parts в ответе")
                continue

            text = parts[0].get("text")
            if not text:
                errors.append(f"«{model}»: пустой text")
                continue
            return str(text).strip()

    quota_hint = (
        "\n\nБесплатные лимиты задаёт Google (см. кабинет ключа). Если 429 с «limit: 0» — эта модель "
        "на free tier для твоего проекта недоступна; бот перебирает другие имена из цепочки.\n"
        "Пример строки в .env (только справа от =, без дубля «GEMINI_MODEL=»):\n"
        "GEMINI_MODEL=gemini-2.5-flash-lite,gemini-1.5-flash-002,gemini-1.5-flash\n"
        "https://ai.google.dev/gemini-api/docs/rate-limits"
    )
    raise RuntimeError("\n".join(errors) + quota_hint)
