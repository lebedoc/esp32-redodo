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
latest_state = None
last_offset = 0


def send_tg_message(text: str):
  keyboard = {
      "keyboard": [
          [{"text": "Повний статус"}, {"text": "Система 24V"}],
          [{"text": "Система 12V"}, {"text": "IP Веб-панелі"}],
      ],
      "resize_keyboard": True,
      "one_time_keyboard": False,
  }
  payload = {
      "chat_id": CHAT_ID,
      "text": text,
      "reply_markup": keyboard,
  }
  try:
    requests.post(f"{TG_API_URL}/sendMessage", json=payload, timeout=10)
  except Exception as exc:
    print(f"[TG] Помилка відправки: {exc}")


def format_battery(bat: dict) -> str:
  name = bat.get("name", "BAT")
  if not bat.get("has_data"):
    return (
        f"🔋 {name}\nСтатус: немає даних BLE (спроб:"
        f" {bat.get('polls', 0)}, збоїв: {bat.get('fails', 0)})\n"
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
      f"• Напруга: {bat.get('voltage', 0):.2f} В\n"
      f"• Струм: {cur:.2f} А\n"
      f"• Потужність: {bat.get('power', 0):.1f} Вт\n"
      f"• Залишок: {bat.get('rem_ah', 0):.1f} / {bat.get('full_ah', 105):.0f}"
      " Аг\n"
      f"• Режим: {mode}\n"
  )


def build_reply(command_text: str) -> str:
  text = (command_text or "").strip().lower()
  if not latest_state:
    if "ip" in text:
      return "Дані з ESP32 ще не надходили (IP невідомий)."
    return "Дані з ESP32 Redodo ще не надходили."

  bats = latest_state.get("batteries", [])
  if "ip" in text:
    return f"🌐 Веб-панель ESP32: http://{latest_state.get('ip', 'невідомо')}"

  if "24v" in text:
    out = "⚡ Система 24V (Паралель):\n\n"
    if len(bats) > 0:
      out += format_battery(bats[0]) + "\n"
    if len(bats) > 1:
      out += format_battery(bats[1])
    return out

  if "12v" in text:
    out = "🔌 Система 12V:\n\n"
    if len(bats) > 2:
      out += format_battery(bats[2])
    return out

  out = (
      "📊 Загальний стан Redodo\n"
      f"Оновлено: {latest_state.get('received_at')} | IP:"
      f" {latest_state.get('ip')}\n\n"
  )
  for bat in bats:
    out += format_battery(bat) + "\n"
  return out


@app.get("/")
def health():
  return jsonify({"ok": True, "has_state": latest_state is not None})


@app.post("/redodo/update")
def redodo_update():
  global latest_state
  data = request.get_json(silent=True) or {}
  if data.get("key") != REDODO_KEY:
    return jsonify({"ok": False, "error": "unauthorized"}), 401

  data["received_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
  latest_state = data

  alert = data.get("alert", "")
  if alert:
    send_tg_message(f"⚠️ {alert}")

  return jsonify({"ok": True})


def telegram_polling_loop():
  global last_offset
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
            send_tg_message(build_reply(text))
    except Exception as exc:
      print(f"[TG POLL] {exc}")
    time.sleep(2)


if __name__ == "__main__":
  threading.Thread(target=telegram_polling_loop, daemon=True).start()
  app.run(host="0.0.0.0", port=PORT, use_reloader=False)
