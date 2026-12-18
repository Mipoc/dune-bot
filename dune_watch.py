#!/usr/bin/env python3
"""
Стежить за розкладом Cinema City і повідомляє, щойно з'являться сеанси
«Дюна: Частина третя» у форматі IMAX 70mm на потрібну дату.

Лише стандартна бібліотека Python 3.8+. Нічого не купує сам: надсилає
сповіщення в Telegram (за бажанням), пищить і відкриває сторінку бронювання
у браузері, щоб ви встигли вибрати місця першими.

Найпростіше: двічі клацнути по цьому файлу (Windows, Python з python.org).

Приклади:
  python3 dune_watch.py --discover               # показати кінотеатри та їх ID
  python3 dune_watch.py --once                   # одна перевірка
  python3 dune_watch.py --loop 60 --open         # перевіряти щохвилини
"""
import argparse
import json
import os
import random
import sys
import time
import urllib.request
import webbrowser
from datetime import datetime

# ---- Налаштування (можна перевизначити аргументами або змінними середовища) ----
DOMAIN = os.getenv("CC_DOMAIN", "https://www.cinemacity.cz")
LANG = os.getenv("CC_LANG", "cs_CZ")
TENANT = os.getenv("CC_TENANT", "")           # порожньо = знайти автоматично
CINEMA_ID = os.getenv("CC_CINEMA_ID", "1052") # 1052 = Praha Flora (IMAX); порожньо = всі
DATE = os.getenv("CC_DATE", "2027-01-02")
TIME = os.getenv("CC_TIME", "15:40")         # час сеансу; порожньо = будь-який
FILM_WORDS = ["dune", "duna", "diuna", "дюна"]  # як фільм може називатися
TG_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "")
# Папка бота: поруч із .exe (якщо зібрано в exe) або поруч із .py
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(APP_DIR, "seen.json")

TENANT_CANDIDATES = ["10101", "10103", "10102"] + [str(n) for n in range(10100, 10112)]
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def api(tenant, path):
    return f"{DOMAIN}/{DOMAIN.rsplit('.', 1)[-1]}/data-api-service/v1/quickbook/{tenant}/{path}?attr=&lang={LANG}"


def cinemas(tenant):
    data = get_json(api(tenant, "cinemas/with-event/until/2027-12-31"))
    return data.get("body", {}).get("cinemas", [])


def find_tenant():
    for t in TENANT_CANDIDATES:
        try:
            if cinemas(t):
                return t
        except Exception:
            pass
    sys.exit(f"Не вдалося визначити tenant для {DOMAIN}. Вкажіть --tenant вручну.")


def events_for(tenant, cinema_id, date):
    data = get_json(api(tenant, f"film-events/in-cinema/{cinema_id}/at-date/{date}"))
    body = data.get("body", {})
    films = {f["id"]: f for f in body.get("films", [])}
    return films, body.get("events", [])


def is_target(film, event):
    """Повертає (це Дюна у IMAX, це сеанс 70mm). Cinema City позначає 70mm атрибутом '70-mm'."""
    name = (film.get("name") or "").lower()
    if not any(w in name for w in FILM_WORDS):
        return False, False
    attrs = [a.lower() for a in (event.get("attributeIds") or [])]
    blob = " ".join(attrs) + " " + name + " " + str(event.get("auditorium") or "").lower()
    is70 = any(a in ("70-mm", "70mm", "imax-70mm", "70-mm-film") for a in attrs) or "70mm" in blob.replace("-", "").replace(" ", "")
    imax = "imax" in blob or is70
    return imax, is70


def notify(text):
    """Пише в термінал і надсилає в Telegram кожному chat id зі списку (через кому)."""
    print("\a" + text, flush=True)
    if not TG_TOKEN:
        return
    for chat in [c.strip() for c in TG_CHAT.split(",") if c.strip()]:
        try:
            body = json.dumps({"chat_id": chat, "text": text}).encode()
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as e:
            print(f"[telegram] помилка надсилання: {e}", file=sys.stderr)


def show_chat_ids():
    """Показує chat id усіх, хто написав боту (або груп, куди його додали)."""
    if not TG_TOKEN:
        sys.exit("Спочатку вкажіть токен: --tg-token <ТОКЕН>")
    data = get_json(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates")
    chats = {}
    for u in data.get("result", []):
        m = u.get("message") or u.get("my_chat_member") or u.get("channel_post") or {}
        c = m.get("chat")
        if c:
            chats[c["id"]] = c.get("title") or " ".join(filter(None, [c.get("first_name"), c.get("last_name")])) or c.get("username")
    if not chats:
        print("Порожньо. Напишіть боту будь-що (кожен із вас) і запустіть знову.")
    for cid, name in chats.items():
        print(f"{cid:>15}  {name}")
    if chats:
        print("\nДалі: --tg-chat " + ",".join(str(c) for c in chats))


def load_seen():
    try:
        with open(STATE_FILE) as f:
            return set(json.load(f))
    except Exception:
        return set()


def save_seen(seen):
    with open(STATE_FILE, "w") as f:
        json.dump(sorted(seen), f)


def check(tenant, cinema_ids, date, args, seen):
    found = []
    other_times = set()
    for cid, cname in cinema_ids:
        try:
            films, events = events_for(tenant, cid, date)
        except Exception as e:
            print(f"[{now()}] {cname}: помилка запиту ({e})", file=sys.stderr)
            continue
        for ev in events:
            film = films.get(ev.get("filmId"), {})
            imax, is70 = is_target(film, ev)
            if args.verbose and (imax or is70 or any(w in (film.get("name") or "").lower() for w in FILM_WORDS)):
                print(f"  · {cname} {ev.get('eventDateTime')} {film.get('name')} attrs={ev.get('attributeIds')}")
            if imax and (is70 or args.any_imax):
                start = (ev.get("eventDateTime") or "")[11:16]
                if args.time and start not in [t.strip() for t in args.time.split(",")]:
                    other_times.add(start)
                    continue
                found.append((cname, film, ev))

    warn_key = f"other-times-{date}"
    if not found and other_times and warn_key not in seen:
        notify(f"⚠️ Сеанси 70mm на {date} з'явилися, але не о {args.time}.\n"
               f"Доступний час: {', '.join(sorted(other_times))}\n{DOMAIN}/films\n"
               f"Бот і далі стежить за {args.time}.")
        seen.add(warn_key)
        save_seen(seen)

    new = [x for x in found if x[2].get("id") not in seen]
    if not found:
        print(f"[{now()}] {date}: сеансів ще немає")
    for cname, film, ev in new:
        link = ev.get("bookingLink") or f"{DOMAIN}/films"
        sold = " (ПРОДАНО)" if ev.get("soldOut") else ""
        notify(f"🎬 З'явився сеанс!{sold}\n{film.get('name')}\n{cname}\n"
               f"{ev.get('eventDateTime')}\nАтрибути: {', '.join(ev.get('attributeIds') or [])}\n{link}")
        if args.open and not ev.get("soldOut"):
            webbrowser.open(link)
        seen.add(ev.get("id"))
    if new:
        save_seen(seen)
    return bool(found)


def now():
    return datetime.now().strftime("%H:%M:%S")


CONFIG_FILE = os.path.join(APP_DIR, "settings.json")


def load_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def get_chats():
    data = get_json(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates")
    chats = {}
    for u in data.get("result", []):
        m = u.get("message") or u.get("my_chat_member") or {}
        c = m.get("chat")
        if c:
            chats[str(c["id"])] = c.get("title") or " ".join(filter(None, [c.get("first_name"), c.get("last_name")])) or c.get("username") or "?"
    return chats


def wizard():
    """Покрокове налаштування Telegram при першому запуску. Зберігає все в settings.json."""
    global TG_TOKEN, TG_CHAT
    cfg = load_config()
    if cfg.get("tg_token") and cfg.get("tg_chat"):
        TG_TOKEN, TG_CHAT = cfg["tg_token"], cfg["tg_chat"]
        return
    print("=== Налаштування Telegram (лише перший раз) ===\n")
    token_file = os.path.join(APP_DIR, "token.txt")
    file_token = ""
    try:  # запасний варіант: токен у файлі token.txt поруч із ботом
        with open(token_file, encoding="utf-8-sig") as f:
            file_token = f.read().strip()
    except Exception:
        pass
    while True:
        if file_token:
            TG_TOKEN, file_token = file_token, ""
            print("Беру токен з token.txt")
        else:
            TG_TOKEN = input("1) У @BotFather натисніть Copy і вставте токен сюди\n"
                             "   (правою кнопкою миші у цьому вікні), потім Enter:\n> ").strip()
        try:
            me = get_json(f"https://api.telegram.org/bot{TG_TOKEN}/getMe")["result"]
            print(f"   Токен правильний, бот @{me.get('username')}\n")
            break
        except Exception:
            print("   Токен не підходить, спробуйте ще раз.\n")
    while True:
        input(f"2) Ви і друг: відкрийте в Telegram @{me.get('username')}, натисніть Start\n"
              "   і напишіть йому будь-що. Потім натисніть тут Enter.")
        chats = get_chats()
        for cid, name in chats.items():
            print(f"   знайдено: {name} ({cid})")
        if len(chats) >= 2 or (chats and input("   Знайдено лише одного. Продовжити так? (т/н) ").strip().lower() in ("т", "y", "так", "yes")):
            break
        print("   Ще не всі написали боту. Спробуємо ще раз.\n")
    TG_CHAT = ",".join(chats)
    notify("✅ Тест: бот Дюни підключено. Сюди прийде повідомлення, коли з'являться квитки.")
    print("\n3) Перевірте Telegram: вам обом мало прийти тестове повідомлення.")
    save_config({"tg_token": TG_TOKEN, "tg_chat": TG_CHAT})
    print("   Налаштування збережено в settings.json. Наступного разу питати не буду.\n")


def add_chats():
    """Додає нових людей і групи до розсилки, не чіпаючи тих, хто вже є."""
    global TG_TOKEN, TG_CHAT
    cfg = load_config()
    if not cfg.get("tg_token"):
        sys.exit("Спочатку зробіть звичайне налаштування: py dune_watch.py")
    TG_TOKEN = cfg["tg_token"]
    have = [c for c in cfg.get("tg_chat", "").split(",") if c]
    print(f"Зараз отримують повідомлення: {len(have)} чат(ів): {', '.join(have)}\n")
    input("Нова людина: відкриває бота в Telegram, натискає Start і пише будь-що.\n"
          "Група: додайте бота в групу (Додати учасника → знайдіть бота) і напишіть у групі\n"
          "/start\n"
          "Потім натисніть тут Enter.")
    new = {cid: name for cid, name in get_chats().items() if cid not in have}
    if not new:
        print("Нових не знайдено. Перевірте, що вони написали боту, і спробуйте ще раз.")
        return
    for cid, name in new.items():
        kind = "група" if cid.startswith("-") else "людина"
        print(f"   додано: {name} ({kind}, {cid})")
    TG_CHAT = ",".join(have + list(new))
    cfg["tg_chat"] = TG_CHAT
    save_config(cfg)
    TG_CHAT_ALL = TG_CHAT
    TG_CHAT = ",".join(new)
    notify("✅ Вас підключено до бота Дюни. Сюди прийде повідомлення, коли з'являться квитки.")
    TG_CHAT = TG_CHAT_ALL
    print("\nЗбережено. Бот, який уже працює, підхопить нових протягом хвилини.")


def main():
    global DOMAIN, LANG, TG_TOKEN, TG_CHAT
    try:  # щоб емодзі не ламали консоль Windows
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(description="Сповіщення про сеанси Дюни 3 IMAX 70mm у Cinema City")
    p.add_argument("--domain", default=DOMAIN)
    p.add_argument("--lang", default=LANG)
    p.add_argument("--tenant", default=TENANT)
    p.add_argument("--cinema", default=CINEMA_ID, help="ID кінотеатру (див. --discover)")
    p.add_argument("--date", default=DATE)
    p.add_argument("--discover", action="store_true", help="вивести кінотеатри та вийти")
    p.add_argument("--once", action="store_true", help="одна перевірка і вихід")
    p.add_argument("--loop", type=int, default=0, help="інтервал перевірок у секундах")
    p.add_argument("--open", action="store_true", help="відкрити посилання на бронювання в браузері")
    p.add_argument("--time", default=TIME, help="час сеансу, напр. 15:40 або 15:40,19:00; '' = будь-який")
    p.add_argument("--any-imax", action="store_true", help="сповіщати про будь-який IMAX, не лише 70mm")
    p.add_argument("--verbose", "-v", action="store_true", help="показувати всі сеанси Дюни та атрибути")
    p.add_argument("--test-notify", action="store_true", help="надіслати тестове сповіщення")
    p.add_argument("--tg-token", default=TG_TOKEN, help="токен Telegram-бота від @BotFather")
    p.add_argument("--tg-chat", default=TG_CHAT, help="chat id через кому: ваш і друга")
    p.add_argument("--chat-ids", action="store_true", help="показати chat id тих, хто написав боту")
    p.add_argument("--start", action="store_true", help="налаштування при першому запуску + стеження з відкриттям браузера")
    p.add_argument("--add", action="store_true", help="додати нових людей або групу до сповіщень")
    args = p.parse_args()
    DOMAIN, LANG = args.domain.rstrip("/"), args.lang
    cfg = load_config()
    TG_TOKEN = args.tg_token or cfg.get("tg_token", "")
    TG_CHAT = args.tg_chat or cfg.get("tg_chat", "")

    if args.add:
        add_chats()
        return

    if args.start:
        wizard()
        args.loop, args.open = args.loop or 60, True

    if args.chat_ids:
        show_chat_ids()
        return

    if args.test_notify:
        notify("✅ Тест: бот Дюни працює")
        return

    tenant = args.tenant or find_tenant()
    all_cinemas = cinemas(tenant)
    if args.discover:
        print(f"tenant = {tenant}")
        for c in all_cinemas:
            print(f"{c.get('id'):>6}  {c.get('displayName')}")
        return

    if args.cinema:
        ids = [(c["id"], c.get("displayName")) for c in all_cinemas if str(c["id"]) == str(args.cinema)]
        ids = ids or [(args.cinema, args.cinema)]
    else:  # за замовчуванням — кінотеатри, у назві яких є IMAX, інакше всі
        ids = [(c["id"], c.get("displayName")) for c in all_cinemas if "imax" in (c.get("displayName") or "").lower()]
        ids = ids or [(c["id"], c.get("displayName")) for c in all_cinemas]
    print(f"Стежу: {', '.join(n for _, n in ids)} | дата {args.date} | час {args.time or 'будь-який'} | tenant {tenant}")

    seen = load_seen()
    while True:
        if not args.tg_chat:  # підхопити людей, доданих через --add, без перезапуску
            TG_CHAT = load_config().get("tg_chat", TG_CHAT)
        check(tenant, ids, args.date, args, seen)
        if args.once or not args.loop:
            break
        time.sleep(args.loop + random.uniform(0, args.loop * 0.2))


if __name__ == "__main__":
    # Подвійне клацання по файлу (без параметрів) = налаштування + стеження.
    double_click = len(sys.argv) == 1
    if double_click:
        sys.argv.append("--start")
    try:
        main()
    except KeyboardInterrupt:
        print("\nЗупинено.")
    except SystemExit as e:
        if e.code not in (None, 0):
            print(e.code)
    except Exception as e:
        print(f"\nПомилка: {e}")
    finally:
        if double_click:
            try:
                input("\nНатисніть Enter, щоб закрити вікно...")
            except Exception:
                pass
