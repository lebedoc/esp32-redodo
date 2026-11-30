from datetime import datetime
import os
import threading
import time
from flask import Flask, jsonify, request
import requests

BOT_TOKEN = os.getenv("BOT_TOKEN", "8989870675:AAErA6gHpcHdIcPDlv_gAqGc9tAyBHefNuM")
CHAT_ID = os.getenv("CHAT_ID", "670132933")
REDODO_KEY = os.getenv("REDODO_KEY", "redodo_esp32_key")
PORT = int(os.getenv("PORT", "10000"))

TG_API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"

app = Flask(__name__)
state_lock = threading.Lock()

latest_meta = {
    "ip": None,
    "ssid": None,
    "received_at": None,
    "received_ts": None,
}
# Зберігаємо стан кожної батареї за mac або name, щоб не затирати валідні дані
batteries_cache: dict[str, dict] = {}
last_offset = 0
polling_started = False
polling_lock = threading.Lock()


def send_tg_message(chat_id: str, text: str):
  keyboard = {
      "keyboard": [
          [{"text": "Повний статус"}, {"text": "Система 24V"}],
          [{"text": "Система 12V"}, {"text": "IP Веб-панелі"}],
      ],
      "resize_keyboard": True,
      "one_time_keyboard": False,
  }
  payload = {
      "chat_id": chat_id,
      "text": text,
      "reply_markup": keyboard,
  }
  try:
    r = requests.post(f"{TG_API_URL}/sendMessage", json=payload, timeout=10)
    if r.status_code != 200:
      print(f"[TG] HTTP {r.status_code}: {r.text}")
  except Exception as exc:
    print(f"[TG] Помилка відправки: {exc}")


def format_age(ts: float | None) -> str:
  if not ts:
    return "невідомо"
  diff = max(0, int(time.time() - ts))
  if diff < 60:
    return f"{diff} с тому"
  mins = diff // 60
  secs = diff % 60
  return f"{mins} хв {secs} с тому"


def format_battery(bat: dict) -> str:
  name = bat.get("name", "BAT")
  updated_str = format_age(bat.get("_updated_ts"))

  if not bat.get("has_data"):
    return (
        f"🔋 {name}\n"
        f"• Статус: немає даних BLE (спроб: {bat.get('polls', 0)}, "
        f"збоїв: {bat.get('fails', 0)})\n"
        f"• Оновлено: {updated_str}\n"
    )

  cur = float(bat.get("current", 0.0))
  mode = "IDLE"
  if cur > 0.1:
    mode = "Зарядка (+)"
  elif cur < -0.1:
    mode = "Розряд (-)"

  return (
      f"🔋 {name}\n"
      f"• Заряд: {bat.get('soc', 0)}%\n"
      f"• Напруга: {float(bat.get('voltage', 0.0)):.2f} В\n"
      f"• Струм: {cur:.2f} А\n"
      f"• Потужність: {float(bat.get('power', 0.0)):.1f} Вт\n"
      f"• Залишок: {float(bat.get('rem_ah', 0.0)):.1f} / "
      f"{float(bat.get('full_ah', 105.0)):.0f} Аг\n"
      f"• Режим: {mode}\n"
      f"• Оновлено: {updated_str}\n"
  )


def get_ordered_batteries() -> list[dict]:
  order = {"BAT#1": 0, "BAT#2": 1, "BAT#3": 2}
  items = list(batteries_cache.values())
  items.sort(key=lambda b: order.get(b.get("name", ""), 99))
  return items


def build_reply(command_text: str) -> str:
  text = (command_text or "").strip().lower()

  with state_lock:
    ip = latest_meta.get("ip")
    received_at = latest_meta.get("received_at")
    received_ts = latest_meta.get("received_ts")
    bats = [dict(b) for b in get_ordered_batteries()]

  if not bats and not ip:
    if "ip" in text:
      return "Дані з ESP32 ще не надходили (IP невідомий)."
    return "Дані з ESP32 Redodo ще не надходили (очікуємо POST з контролера)."

  if "ip" in text:
    return f"🌐 Веб-панель ESP32: http://{ip or 'невідомо'}"

  if "24v" in text:
    out = f"⚡ Система 24V (Паралель) | {format_age(received_ts)}\n\n"
    if len(bats) > 0:
      out += format_battery(bats[0]) + "\n"
    if len(bats) > 1:
      out += format_battery(bats[1])
    return out

  if "12v" in text:
    out = f"🔌 Система 12V | {format_age(received_ts)}\n\n"
    if len(bats) > 2:
      out += format_battery(bats[2])
    return out

  out = (
      "📊 Загальний стан Redodo\n"
      f"Оновлено: {received_at or '—'} ({format_age(received_ts)}) | "
      f"IP: {ip or 'невідомо'}\n\n"
  )
  for bat in bats:
    out += format_battery(bat) + "\n"
  return out


@app.get("/")
def health():
  with state_lock:
    has_state = bool(batteries_cache or latest_meta.get("ip"))
    return jsonify({
        "ok": True,
        "has_state": has_state,
        "ip": latest_meta.get("ip"),
        "received_at": latest_meta.get("received_at"),
        "batteries_count": len(batteries_cache),
    })


@app.post("/redodo/update")
def redodo_update():
  data = request.get_json(silent=True) or {}
  if data.get("key") != REDODO_KEY:
    return jsonify({"ok": False, "error": "unauthorized"}), 401

  now_ts = time.time()
  now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
  alert_to_send = ""

  with state_lock:
    if data.get("ip"):
      latest_meta["ip"] = data.get("ip")
    if data.get("ssid"):
      latest_meta["ssid"] = data.get("ssid")
    latest_meta["received_at"] = now_str
    latest_meta["received_ts"] = now_ts

    for bat in data.get("batteries", []):
      key_id = bat.get("mac") or bat.get("name")
      if not key_id:
        continue

      prev = batteries_cache.get(key_id, {})
      merged = dict(prev)
      merged.update(bat)

      # Якщо в новому пакеті немає даних, але раніше вже були валідні дані —
      # зберігаємо попередні значення і фіксуємо збій, щоб не показувати порожню картку
      if bat.get("has_data"):
        merged["has_data"] = True
        merged["_updated_ts"] = now_ts
      elif prev.get("has_data"):
        merged["has_data"] = True
        merged["_stale_error"] = True
      else:
        merged["has_data"] = False

      batteries_cache[key_id] = merged

    alert = (data.get("alert") or "").strip()
    if alert:
      alert_to_send = f"⚠️ {alert}"

  if alert_to_send:
    threading.Thread(
        target=send_tg_message,
        args=(str(CHAT_ID), alert_to_send),
        daemon=True,
    ).start()

  return jsonify({"ok": True})


def telegram_polling_loop():
  global last_offset
  print("[TG POLL] Потік опитування Telegram запущено")
  while True:
    try:
      resp = requests.get(
          f"{TG_API_URL}/getUpdates",
          params={"offset": last_offset + 1, "timeout": 20},
          timeout=25,
      )
      if resp.status_code == 200:
        data = resp.json()
        for upd in data.get("result", []):
          last_offset = upd["update_id"]
          msg = upd.get("message") or {}
          chat_id = str((msg.get("chat") or {}).get("id", ""))
          text = msg.get("text", "")
          if chat_id == str(CHAT_ID) and text:
            reply = build_reply(text)
            send_tg_message(chat_id, reply)
      else:
        print(f"[TG POLL] HTTP {resp.status_code}: {resp.text}")
    except Exception as exc:
      print(f"[TG POLL] {exc}")
    time.sleep(2)


def ensure_polling_started():
  global polling_started
  with polling_lock:
    if not polling_started:
      threading.Thread(target=telegram_polling_loop, daemon=True).start()
      polling_started = True


ensure_polling_started()

if __name__ == "__main__":
  app.run(host="0.0.0.0", port=PORT, use_reloader=False)
