import os
import re
import time
import random
import requests
from datetime import datetime, timezone, timedelta

# ============ НАСТРОЙКИ ============

BOT_TOKEN = os.environ.get("CHRONICLE_BOT_TOKEN", "ВАШ_ТОКЕН_БОТА")   # токен нового бота
CHANNEL = "@mister_nnnnn"                                             # канал, куда постить хронику
ANYMODEL_API_KEY = os.environ.get("ANYMODEL_API_KEY", "ВАШ_КЛЮЧ_ANYMODEL")
ADMIN_CHAT_ID = int(os.environ.get("ADMIN_CHAT_ID", "0"))
NOTIFY_ON_SUCCESS = True   # присылать в личку отчёт о каждом посте

MODEL = "cc/claude-haiku-5-5"

EVENTS_FILE = "posted_events.txt"   # журнал уже рассказанных событий

MOSCOW_TZ = timezone(timedelta(hours=3))

HEADERS = {"User-Agent": "TelegramChronicleBot/1.0"}

# ============ УВЕДОМЛЕНИЯ АДМИНУ ============

def notify_admin(message: str):
    if not ADMIN_CHAT_ID:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={
                "chat_id": ADMIN_CHAT_ID,
                "text": f"🤖 Бот, {datetime.now(MOSCOW_TZ):%d.%m %H:%M}:\n{message}",
            },
            timeout=15,
        )
    except Exception:
        pass  # уведомление — помощник, а не критичный путь

# ============ ЖУРНАЛ СОБЫТИЙ ============

def event_key(event_text: str) -> str:
    return event_text.strip()[:80]

def load_recent_events() -> list:
    try:
        with open(EVENTS_FILE, encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip()]
    except FileNotFoundError:
        return []

def save_event(event_text: str):
    with open(EVENTS_FILE, "a", encoding="utf-8") as f:
        f.write(event_key(event_text) + "\n")

# ============ ЭТОТ ДЕНЬ В ИСТОРИИ ============

def fetch_events(month: int, day: int) -> list:
    r = requests.get(
        f"https://api.wikimedia.org/feed/v1/wikipedia/ru/onthisday/events/{month:02d}/{day:02d}",
        headers=HEADERS,
        timeout=20,
    )
    if r.status_code == 404:
        return []
    if not r.ok:
        raise Exception(f"Wikimedia Feed API: код {r.status_code}")
    return r.json().get("events", [])

def choose_event(events: list) -> dict:
    used = load_recent_events()
    # предпочитаем события со статьями (у них есть картинка и обычно весомее факт)
    pool = [e for e in events if e.get("pages")] or events
    fresh = [e for e in pool if event_key(e["text"]) not in used]
    event = random.choice(fresh or pool)
    print(f"Событие {event.get('year', '?')} года: {event['text'][:100]}")
    return event

# ============ ПРОМПТ ============

def build_prompt(event_text: str, year) -> str:
    return (
        f"Ты — редактор Telegram-канала. Вот историческое событие {year} года: "
        f"«{event_text}». Напиши пост 600–900 символов: цепляющий заголовок "
        "с эмодзи в первой строке, живой рассказ — чем событие было важно "
        "и как отозвалось позже, в конце — вопрос читателям. "
        "Опирайся только на это событие и общеизвестные факты, ничего не выдумывай. "
        "НЕ меняй, не округляй и не переноси год события. "
        "Если событие связано с войной или трагедией — спокойный, уважительный тон. "
        "1–2 эмодзи, не больше. Не начинай со слов «Сегодня мы поговорим». "
        "В ответе — только готовый пост, без служебных комментариев и рассуждений."
    )

# ============ ГЕНЕРАЦИЯ ТЕКСТА ============

def chat_request(messages: list, max_tokens: int) -> str:
    r = requests.post(
        "https://anymodel.org/v1/chat/completions",
        headers={"Authorization": f"Bearer {ANYMODEL_API_KEY}"},
        json={
            "model": MODEL,
            "temperature": 0.8,
            "max_tokens": max_tokens,
            "messages": messages,
        },
        timeout=120,
    )
    data = r.json()
    if r.status_code != 200:
        raise Exception(f"Ошибка API {r.status_code}: {data}")
    content = data["choices"][0]["message"].get("content") or ""
    if not content.strip():
        raise Exception(f"Пустой ответ модели: {data['choices'][0].get('finish_reason')}")
    return content

def generate_post(event_text: str, year) -> str:
    last = None
    for attempt in range(1, 4):
        try:
            return chat_request([{"role": "user", "content": build_prompt(event_text, year)}], 6000)
        except Exception as e:
            last = e
            print(f"Попытка {attempt} не удалась: {e}")
            time.sleep(20 * attempt)   # пауза 20, 40, 60 секунд
    raise Exception(f"3 попытки не удались: {last}")

# ============ КАРТИНКИ ============

def download_image(url: str) -> bytes | None:
    if not url or url.lower().endswith(".svg"):
        return None
    try:
        img = requests.get(url, timeout=30, headers=HEADERS)
        ctype = img.headers.get("content-type", "")
        if img.ok and ctype.startswith("image") and "svg" not in ctype:
            return img.content
        print(f"Скачивание не удалось: {img.status_code} {ctype} — {url[:80]}")
    except Exception as e:
        print(f"Скачивание не удалось: {e} — {url[:80]}")
    return None

def get_event_image(event: dict) -> tuple | None:
    """Картинка из статей, привязанных к событию."""
    for page in event.get("pages", []):
        url = (page.get("originalimage") or {}).get("source") \
              or (page.get("thumbnail") or {}).get("source")
        if not url:
            continue
        content = download_image(url)
        if content:
            title = page.get("title", "Wikimedia Commons").replace("File:", "").replace("_", " ")
            return content, title
    return None

def search_wikimedia(keywords: str) -> tuple | None:
    r = requests.get(
        "https://commons.wikimedia.org/w/api.php",
        params={
            "action": "query", "format": "json", "generator": "search",
            "gsrsearch": keywords + " filetype:bitmap", "gsrnamespace": 6,
            "gsrlimit": 10, "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 1280,
        },
        headers=HEADERS, timeout=20,
    )
    if not r.ok:
        return None
    pages = r.json().get("query", {}).get("pages", {})
    for page in pages.values():
        info = page.get("imageinfo", [{}])[0]
        url = info.get("thumburl") or info.get("url")
        content = download_image(url)
        if content:
            title = page.get("title", "Wikimedia Commons").replace("File:", "")
            return content, title
    return None

def search_openverse(keywords: str) -> tuple | None:
    r = requests.get(
        "https://api.openverse.org/v1/images/",
        params={"q": keywords, "page_size": 10},
        timeout=20,
    )
    if not r.ok:
        return None
    for item in r.json().get("results", []):
        content = download_image(item.get("url", ""))
        if content:
            return content, item.get("title") or "Openverse"
    return None

def search_fallback_image(keywords: str) -> tuple | None:
    for fn in (search_wikimedia, search_openverse):
        try:
            result = fn(keywords)
            if result:
                return result
        except Exception as e:
            print("Источник недоступен:", e)
    return None

# ============ ОБРЕЗКА ПОД ЛИМИТ TELEGRAM ============

def fit_caption(text: str, limit: int = 1020) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in (". ", "! ", "? ", "\n"):
        idx = cut.rfind(sep)
        if idx > limit * 0.7:
            return cut[:idx + 1]
    return cut.rstrip() + "…"

# ============ ПУБЛИКАЦИЯ ============

def publish():
    now = datetime.now(MOSCOW_TZ)
    month, day = now.month, now.day

    # 1. События за сегодня
    try:
        events = fetch_events(month, day)
        # 29 февраля в невисокосный год — fallback на 28-е
        if not events and month == 2 and day == 29:
            events = fetch_events(2, 28)
    except Exception as e:
        print("Ошибка загрузки событий:", e)
        notify_admin(f"Не удалось получить события за {day}.{month}: {e}. Пост не вышел.")
        return
    if not events:
        print("События за сегодня не получены")
        notify_admin(f"Wikimedia Feed API не вернул события за {day}.{month}. Пост не вышел.")
        return

    event = choose_event(events)
    year = event.get("year", "")

    # 2. Текст поста (с ретраями)
    try:
        text = generate_post(event["text"], year)
        # Telegram понимает одинарные звёздочки, а модель пишет двойные
        text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
        # Первая строка — заголовок, делаем жирным, если модель не сделала это сама
        lines = text.split("\n")
        if lines and lines[0].strip():
            header = lines[0].strip()
            if not (header.startswith("*") and header.endswith("*")):
                lines[0] = f"*{header}*"
            text = "\n".join(lines)
        # Страховка: год должен быть в посте
        if str(year) not in text:
            text += f"\n\n🗓 {year} год"
    except Exception as e:
        print("Ошибка генерации текста:", e)
        notify_admin(f"Ошибка генерации текста ({year} год): {e}. Пост не вышел.")
        return

    # 3. Картинка: сначала своя, из статей события; иначе — поиск по теме
    image, image_note = None, ""
    result = get_event_image(event)
    if result:
        image, photo_title = result
        image_note = f"\n\n📸 Фото: Wikimedia Commons ({photo_title})"
        print("Найдено фото:", photo_title)
    else:
        # запасной запрос: первые слова из заголовка статьи события
        keywords = "history"
        if event.get("pages"):
            keywords = " ".join(event["pages"][0].get("title", "").replace("_", " ").split()[:3]) or keywords
        fallback = search_fallback_image(keywords)
        if fallback:
            image, photo_title = fallback
            image_note = f"\n\n📸 Фото: {photo_title}"
            print("Найдено фото по теме:", photo_title)
        else:
            print("Картинка не найдена, публикую только текст")
            notify_admin(f"Картинка не найдена (событие {year} года). Пост вышел текстом.")

    save_event(event["text"])

    # 4. Отправка в Telegram
    caption = fit_caption(text + image_note)
    if image:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
            data={"chat_id": CHANNEL, "caption": caption, "parse_mode": "Markdown"},
            files={"photo": ("image.jpg", image)},
        )
    else:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": CHANNEL, "text": caption, "parse_mode": "Markdown"},
        )
    if r.ok:
        print("Опубликовано")
        if NOTIFY_ON_SUCCESS:
            notify_admin(f"Пост опубликован. Событие {year} года: {event['text'][:80]}")
    else:
        print(f"Ошибка публикации: {r.text}")
        notify_admin(f"Telegram не принял пост: {r.text[:300]}")

# ============ ЗАПУСК: один пост и выход ============

publish()
