"""Монітор вільних термінів: Kreis Lippe, Führerscheinstelle, «Umtausch ausländischer Führerscheine».

Одна перевірка = 2 HTML-запити (сторінка вибору послуги + пошук). Слоти ніколи не натискаються:
клік по слоту на сайті одразу резервує час.

Листи: отримувачу (MAIL_TO, копія собі) — коли терміни з'явились або з'явилась нова дата;
собі — після 3 «незрозуміло» поспіль і щодня «монітор працює» зі станом.

Запуск:  python3 termin_monitor.py                        — перевірка + листи
         python3 termin_monitor.py --test-mail [--to-all] — лише тестовий лист, сайт не чіпає
Змінні середовища: GMAIL_USER, GMAIL_APP_PASSWORD, MAIL_TO.
"""
import html
import http.cookiejar
import json
import os
import re
import smtplib
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from email.message import EmailMessage
from pathlib import Path

BASE = "https://termine.kreislippe.de/m/kreis-lippe/extern/calendar/"
UID = "7bdbdedb-fa7a-486d-b21e-df828fcee7bf"
SERVICE = "911f3af9-d35e-40db-b5ac-bc50e94c538a"
SERVICE_NAME = "Umtausch ausländischer Führerscheine"
LOCATION = ("Führerscheinstelle Detmold", "Felix-Fechenbach-Straße 5", "32756 Detmold")
BOOK_URL = f"{BASE}?uid={UID}&lang=de"
STATE = Path(__file__).with_name("state.txt")
UNKNOWN_LIMIT = 3  # стільки «незрозуміло» поспіль — і лист лише собі
HEARTBEAT_HOUR_UTC = 7  # щоденний лист «працюю» — з першою перевіркою після 07:00 UTC (09:00 Київ, 08:00 Німеччина)
DEFAULT_STATE = {"last": "none", "unknown": 0, "dates": [], "heartbeat": ""}
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"]


def fetch():
    """Пройти крок «Anliegen» → «Termin» так само, як браузер. Повертає HTML сторінки результатів."""
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    op.addheaders = [("User-Agent", "Mozilla/5.0")]
    r = op.open(f"{BASE}?uid={UID}&lang=de&set_lang_ui=de", timeout=30)
    page = r.read().decode("utf-8")
    action = re.search(r'<form[^>]*_services"[^>]*action="([^"]+)"', page).group(1)
    token = re.search(r"name='__RequestVerificationToken' value='([^']+)'", page).group(1)
    # Тіло запиту — точна копія того, що шле браузер (знято з FormData 17.12.2026).
    # Зайві приховані поля ламають вибір: сервер тоді мовчки шукає «без послуги» і теж каже «Keine freien Termine».
    data = [("__RequestVerificationToken", token), ("action_type", "search"),
            ("steps", "servicessearch_resultsbookingfinish"), ("step_current", "services"),
            ("step_current_index", "0"), ("step_goto", "+1"), ("services", ""),
            ("services", SERVICE), (f"service_{SERVICE}_amount", "1")]
    url = urllib.parse.urljoin(r.geturl(), html.unescape(action))
    return op.open(url, urllib.parse.urlencode(data).encode(), timeout=30).read().decode("utf-8")


def parse(page):
    """→ ("none", {}) | ("slots", {"2026-12-18": ["07:30", ...]}) | ("unknown", {})."""
    step = re.search(r'name="step_current" value="([^"]+)"', page)
    summary = re.search(r'id="services-list">(.*?)</ul>', page, re.S)
    if not (step and step.group(1) == "search_results" and summary
            and SERVICE_NAME in html.unescape(summary.group(1))):
        return "unknown", {}  # не та сторінка або послугу не зараховано — довіряти не можна
    locations = re.findall(r'data-testid="location-name-\d+">(.*?)</p>', page, re.S)
    if len(locations) != 1 or not all(part in html.unescape(locations[0]) for part in LOCATION):
        return "unknown", {}  # інша адреса або кілька локацій — терміни можуть бути не в Detmold
    slots = {d: [] for d in re.findall(r"showTimeSlots\('(\d{4}-\d\d-\d\d)'\)", page)}
    for d, t in re.findall(r'data-slot-from="(\d{4}-\d\d-\d\d)T(\d\d:\d\d)', page):
        slots.setdefault(d, [])
        if t not in slots[d]:
            slots[d].append(t)
    no_marker = "Keine freien Termine" in page
    if slots and not no_marker:
        return "slots", slots
    if no_marker and not slots:
        return "none", {}
    return "unknown", {}


def decide(prev, status, slots, today, hour):
    """prev — стан із state.txt (dict). → (новий стан, список листів із "slots" | "broken" | "heartbeat").
    Стан змінюється лише при зміні ситуації і раз на добу (heartbeat) — тож і коміти state.txt рідкі."""
    s = {**DEFAULT_STATE, **prev}
    alerts = []
    if status == "slots":
        dates = sorted(slots)
        if s["last"] != "slots" or set(dates) - set(s["dates"]):  # з'явились або додалась нова дата
            alerts.append("slots")
        s.update(last="slots", unknown=0, dates=dates)
    elif status == "none":
        s.update(last="none", unknown=0, dates=[])
    else:  # unknown: останній певний стан і дати не чіпаємо
        # ponytail: лічильник упирається в стелю, щоб під час довгого збою state.txt не комітився щоразу
        n = min(s["unknown"] + 1, UNKNOWN_LIMIT)
        if n == UNKNOWN_LIMIT > s["unknown"]:
            alerts.append("broken")
        s["unknown"] = n
    if hour >= HEARTBEAT_HOUR_UTC and s["heartbeat"] != today:
        alerts.append("heartbeat")
        s["heartbeat"] = today
    return s, alerts


def slots_text(slots):
    lines = []
    for d in sorted(slots):
        y, m, dd = map(int, d.split("-"))
        times = ", ".join(sorted(slots[d]))
        lines.append(f"• {WEEKDAYS[date(y, m, dd).weekday()]} {dd:02}.{m:02}.{y}" + (f": {times}" if times else ""))
    return "\n".join(lines)


def letter(slots):
    return (
        "Є вільні терміни на заміну прав (Kreis Lippe)",
        "Привіт! На сайті Kreis Lippe з'явились вільні терміни на «Umtausch ausländischer Führerscheine» "
        "(Führerscheinstelle Detmold):\n"
        f"{slots_text(slots)}\n\n"
        f"Записатися: {BOOK_URL}\n"
        "(обрати «Umtausch ausländischer Führerscheine» → «Weiter» → дата → час)\n"
        "Місця швидко розбирають, краще бронювати одразу.\n"
        "— автоматичне повідомлення",
    )


def send(to, subject, body, cc=None):
    user = os.environ["GMAIL_USER"]
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = user, to, subject
    if cc:
        msg["Cc"] = cc
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
        s.login(user, os.environ["GMAIL_APP_PASSWORD"].replace(" ", ""))  # Google показує його з пробілами
        s.send_message(msg)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    me = os.environ.get("GMAIL_USER")
    if "--test-mail" in sys.argv:
        subject, body = letter({"2026-12-18": ["07:30", "10:20"], "2026-12-21": ["09:00"]})
        if "--to-all" in sys.argv:  # той самий шлях, що й справжній лист: To MAIL_TO, Cc собі
            send(os.environ["MAIL_TO"], "[ТЕСТ] " + subject,
                 "Це тестовий лист від монітора термінів: дати нижче вигадані, записуватися за ними не треба.\n"
                 "Справжній лист прийде, щойно на сайті з'являться вільні терміни.\n\n" + body, cc=me)
        else:
            send(me, "[ТЕСТ] " + subject, "Це тест: так виглядатиме лист отримувачу (дати вигадані).\n\n" + body)
        print("test mail sent")
        return
    prev = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    try:
        status, slots = parse(fetch())
    except Exception as e:  # мережа, 5xx, зміна розмітки — це «незрозуміло», а не «немає»
        print("fetch error:", type(e).__name__, e)
        status, slots = "unknown", {}
    now = datetime.now(timezone.utc)
    new, alerts = decide(prev, status, slots, now.date().isoformat(), now.hour)
    print("status:", status, "| alerts:", alerts, "| state:", new)
    if slots:
        print(slots_text(slots))
    actions = f"{os.environ.get('GITHUB_SERVER_URL', '')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions"
    stop = f"Вимкнути монітор: попросіть Claude або {actions} → termin-monitor → «…» → Disable workflow."
    for alert in alerts:
        if alert == "slots":
            send(os.environ["MAIL_TO"], *letter(slots), cc=me)
        elif alert == "broken":
            send(me, "Монітор термінів: сторінка незрозуміла",
                 f"{UNKNOWN_LIMIT} перевірки поспіль не вдалося прочитати сторінку термінів.\n"
                 f"Отримувачу нічого не надсилалось. Журнал запусків: {actions}\nСайт: {BOOK_URL}")
        else:
            if new["unknown"] >= UNKNOWN_LIMIT:
                now_text = f"⚠️ Сторінку не вдається прочитати {UNKNOWN_LIMIT}+ перевірок поспіль. Журнал: {actions}"
            elif status == "slots":
                now_text = "Зараз є вільні терміни:\n" + slots_text(slots)
            elif status == "none":
                now_text = "Вільних термінів немає."
            else:
                now_text = "Остання перевірка не вдалась (разовий збій, наступна спробує знову)."
            send(me, "Монітор термінів працює",
                 f"Перевірка о {now:%H:%M} UTC. {now_text}\n\n{stop}")
        print(alert, "mail sent")
    # після листів: якщо лист упав, стан не зберігається і наступний запуск спробує знову
    STATE.write_text(json.dumps(new, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
