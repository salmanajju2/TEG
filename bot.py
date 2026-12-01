import os
import re
import time
import threading
from functools import lru_cache
from flask import Flask
import telebot
import duckdb

# --- CONFIG (Render Environment Variables se aayega) ---
BOT_TOKEN = os.environ.get("BOT_TOKEN")
HF_TOKEN  = os.environ.get("HF_TOKEN")
HF_USER   = os.environ.get("HF_USER", "ajju8756")
PORT      = int(os.environ.get("PORT", 10000))

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

# --- DUCKDB SETUP (1 baar initialize hoga) ---
con = duckdb.connect()
con.execute("INSTALL httpfs; LOAD httpfs;")
con.execute(f"CREATE OR REPLACE SECRET hf_secret (TYPE HUGGINGFACE, TOKEN '{HF_TOKEN}');")
con.execute("SET threads=2;")

# --- FAST CACHED SEARCH ---
@lru_cache(maxsize=2000)
def search_mobile(clean_num: str):
    d  = clean_num[0]      # '6', '7', '8', ya '9'
    p3 = clean_num[:3]     # 3-digit (e.g. '635')
    p2 = clean_num[:2]     # 2-digit fallback (e.g. '62')
    repo = f"hf://datasets/{HF_USER}/db-{d}0s"

    # Thread-safe cursor har request ke liye
    cur = con.cursor()
    for prefix in (p3, p2):
        url = f"{repo}/{prefix}.parquet"
        try:
            cur.execute(
                f"SELECT * FROM read_parquet('{url}') WHERE mobile = ? LIMIT 5",
                [clean_num]
            )
            cols = [desc[0] for desc in cur.description]
            rows = cur.fetchall()
            if rows:
                return [dict(zip(cols, r)) for r in rows]
        except Exception:
            continue
    return []

def clean_number(text: str):
    digits = re.sub(r"[^0-9]", "", text)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 10 and digits[0] in ("6", "7", "8", "9"):
        return digits
    return None

def format_results(num: str, results: list, elapsed: float) -> str:
    lines = [f"🔍 <b>Results for:</b> <code>{num}</code> ({elapsed:.2f}s)\n"]
    for idx, row in enumerate(results, 1):
        lines.append(f"<b>━━ Record #{idx} ━━</b>")
        for k, v in row.items():
            if v is not None and str(v).strip() not in ("", "None", "nan", "NULL"):
                lines.append(f"<b>{k.capitalize()}:</b> <code>{v}</code>")
        lines.append("")
    return "\n".join(lines)

# --- TELEGRAM HANDLERS ---
@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    bot.reply_to(
        message,
        "👋 <b>Welcome!</b>\nKoi bhi 10-digit Indian mobile number bhejein (6, 7, 8, ya 9 se shuru hone wala)."
    )

@bot.message_handler(commands=["clearcache"])
def clear_cache(message):
    search_mobile.cache_clear()
    bot.reply_to(message, "✅ Cache clear ho gaya!")

@bot.message_handler(func=lambda m: True)
def handle_search(message):
    num = clean_number(message.text or "")
    if not num:
        bot.reply_to(message, "⚠️ Sahi 10-digit mobile number bhejein.")
        return

    wait_msg = bot.reply_to(message, f"⏳ Searching <code>{num}</code>...")
    t0 = time.time()
    try:
        results = search_mobile(num)
        elapsed = time.time() - t0
        if results:
            reply_text = format_results(num, results, elapsed)
        else:
            reply_text = f"❌ <code>{num}</code> ka koi record nahi mila ({elapsed:.2f}s)."
        bot.edit_message_text(reply_text, chat_id=message.chat.id, message_id=wait_msg.message_id)
    except Exception as e:
        bot.edit_message_text(f"⚠️ Error: {e}", chat_id=message.chat.id, message_id=wait_msg.message_id)

# --- FLASK KEEP-ALIVE (Render Free Tier ke liye) ---
app = Flask(__name__)

@app.route("/")
def home():
    return "Bot is running!", 200

def run_web():
    app.run(host="0.0.0.0", port=PORT)

if __name__ == "__main__":
    threading.Thread(target=run_web, daemon=True).start()
    print("🤖 Bot started with Hugging Face + DuckDB...", flush=True)
    bot.infinity_polling(timeout=30, long_polling_timeout=25)
