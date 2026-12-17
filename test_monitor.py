"""Самоперевірка на збережених сторінках (17.12.2026), без жодного запиту до сайту: python test_monitor.py"""
from pathlib import Path

from termin_monitor import SERVICE_NAME, decide, letter, parse

T = Path(__file__).with_name("tests")
read = lambda name: (T / name).read_text(encoding="utf-8")

# Наша послуга, термінів немає.
assert parse(read("none.html")) == ("none", {})

# Сервер не зарахував послугу (перша невдала спроба): теж «Keine freien Termine», але це НЕ «немає».
assert parse(read("service_not_selected.html")) == ("unknown", {})
assert parse("") == ("unknown", {})
assert parse("<h1>Wartungsarbeiten</h1>") == ("unknown", {})

# Сторінка з термінами (знята з іншої послуги того ж сайту; підставляємо нашу назву в підсумок).
page = read("slots_other_service.html").replace(
    "Abholung fertiger Führerscheine /Fahrerkarten/Fahrerqualifizierungsnachweise", SERVICE_NAME)
status, slots = parse(page)
assert status == "slots", status
assert list(slots)[:2] == ["2026-12-18", "2026-12-21"], slots
assert slots["2026-12-18"][:2] == ["07:30", "10:20"], slots
assert "• Пт 18.12.2026: 07:30, 10:20" in letter(slots)[1]
# Та сама сторінка, але без підтвердженої послуги — не віримо.
assert parse(read("slots_other_service.html"))[0] == "unknown"
# Адреса: лише Führerscheinstelle Detmold, Felix-Fechenbach-Straße 5, 32756 Detmold, і лише одна локація.
assert parse(page.replace("Felix-Fechenbach-Straße 5", "Am Markt 1"))[0] == "unknown"
assert parse(page.replace("32756 Detmold", "32657 Lemgo"))[0] == "unknown"
second = '<li class="summary_container location"><p data-testid="location-name-2">Führerscheinstelle Lemgo</p></li>'
assert parse(page.replace('<li class="summary_container location"', second + '<li class="summary_container location"', 1))[0] == "unknown"
assert parse(read("none.html").replace("32756 Detmold", "32657 Lemgo"))[0] == "unknown"

# Стан. Прогін послідовності перевірок; година 6 UTC — без щоденного листа.
def run(seq, state=None):
    out = []
    for status, dates in seq:
        state, alerts = decide(state or {}, status, {d: [] for d in dates}, "2026-12-17", 6)
        out.append(alerts)
    return state, out

A, B, C = "2026-12-18", "2026-12-21", "2026-12-22"
# Лист при появі; ті самі дати — тиша; дата зникла — тиша; нова/повернулась дата — лист.
s, out = run([("slots", [A, B]), ("slots", [A, B]), ("slots", [B]), ("slots", [B, C]), ("slots", [A, B, C])])
assert out == [["slots"], [], [], ["slots"], ["slots"]], out
# Зникли всі → «немає»; знову з'явились → лист.
s, out = run([("slots", [A]), ("none", []), ("slots", [A])])
assert out == [["slots"], [], ["slots"]], out
# Разовий збій посеред «є» не дає повторного листа і не стирає дати.
s, out = run([("slots", [A]), ("unknown", []), ("slots", [A])])
assert out == [["slots"], [], []], out
# 3 «незрозуміло» поспіль → один лист собі, далі тиша, і стан не змінюється (немає зайвих комітів).
s, out = run([("none", [])] + [("unknown", [])] * 5)
assert out == [[], [], [], ["broken"], [], []], out
s2, _ = decide(s, "unknown", {}, "2026-12-17", 6)
assert s2 == s
s, out = run([("none", [])], s)
assert s["unknown"] == 0 and out == [[]]

# Щоденний лист «працюю»: не раніше 07:00 UTC, раз на добу, далі стан не змінюється.
s, a = decide({}, "none", {}, "2026-12-17", 6); assert a == []
s, a = decide(s, "none", {}, "2026-12-17", 7); assert a == ["heartbeat"]
s2, a = decide(s, "none", {}, "2026-12-17", 23); assert a == [] and s2 == s
s, a = decide(s, "none", {}, "2026-12-18", 7); assert a == ["heartbeat"]
s, a = decide(s, "slots", {A: []}, "2026-12-19", 9); assert a == ["slots", "heartbeat"]

print("OK")
