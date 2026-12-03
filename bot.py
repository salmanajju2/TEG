import os
import re
import gc
import html
import time
import threading
from functools import lru_cache
from flask import Flask
import telebot
import duckdb

# --- CONFIG (Render Environment Variables) ---
BOT_TOKEN  = os.environ.get("BOT_TOKEN")
HF_TOKEN   = os.environ.get("HF_TOKEN")
HF_USER    = os.environ.get("HF_USER")
HF_TOKEN_2 = os.environ.get("HF_TOKEN_2")
HF_USER_2  = os.environ.get("HF_USER_2")
PORT       = int(os.environ.get("PORT", 10000))

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
os.makedirs("/tmp/duck_bot_tmp", exist_ok=True)
search_lock = threading.Lock()

# --- ONE-TIME EXTENSION INSTALL ON STARTUP ---
_boot_con = duckdb.connect(":memory:")
_boot_con.execute("INSTALL httpfs;")
_boot_con.close()
del _boot_con
gc.collect()

def query_parquet_low_ram(url: str, owner: str, token: str, clean_num: str):
    with search_lock:
        local_con = duckdb.connect(":memory:")
        try:
            local_con.execute("LOAD httpfs;")
            local_con.execute("SET memory_limit='150MB';")
            local_con.execute("SET temp_directory='/tmp/duck_bot_tmp';")
            local_con.execute("SET threads=1;")
            local_con.execute("SET preserve_insertion_order=false;")
            local_con.execute("SET enable_object_cache=false;")

            if token and owner:
                local_con.execute(f"""
                    CREATE SECRET hf_sec (
                        TYPE HUGGINGFACE,
                        TOKEN '{token}',
                        SCOPE 'hf://datasets/{owner}'
                    );
                """)

            cur = local_con.cursor()
            cur.execute(
                f"SELECT * FROM read_parquet('{url}') WHERE mobile IN (?, ?) LIMIT 5",
                [clean_num, "91" + clean_num]
            )
            cols = [desc[0] for desc in cur.description]
            rows = cur.fetchall()
            return cols, rows
        finally:
            local_con.close()
            gc.collect()

# --- LOW-RAM CACHED SEARCH ---
@lru_cache(maxsize=500)
def search_mobile(clean_num: str):
    d  = clean_num[0]
    p3 = clean_num[:3]
    p2 = clean_num[:2]

    is_acc2 = d in ("1", "2", "3", "4", "5", "9")
    owner   = HF_USER_2 if is_acc2 else HF_USER
    token   = HF_TOKEN_2 if is_acc2 else HF_TOKEN
    if not owner:
        raise RuntimeError(f"Render Environment mein {'HF_USER_2' if is_acc2 else 'HF_USER'} set nahi hai.")

    repo = f"hf://datasets/{owner}/db-{d}0s"
    last_error = None

    for prefix in (p3, p2):
        url = f"{repo}/{prefix}.parquet"
        try:
            cols, rows = query_parquet_low_ram(url, owner, token, clean_num)
            if rows:
                return tuple(tuple(dict(zip(cols, r)).items()) for r in rows)
            last_error = None
        except Exception as e:
            last_error = str(e)
            continue

    if last_error and ("401" in last_error or "403" in last_error):
        raise RuntimeError(f"HF Token invalid/expired hai ({owner}) — Render Environment update karein.")

    return ()

def clean_number(text: str):
    digits = re.sub(r"[^0-9]", "", text)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 10 and digits[0] in ("1", "2", "3", "4", "5", "6", "7", "8", "9"):
        return digits
    return None

def clean_val(val, is_address=False) -> str:
    s = str(val).strip()
    if is_address:
        s = re.sub(r"!+", ", ", s)
        s = re.sub(r"\s*,\s*", ", ", s).strip(", ")
    return html.escape(s)

def format_results(num: str, results: tuple, elapsed: float) -> str:
    FIELD_MAP = [
        ("mobile",  "📱 Mobile"),
        ("name",    "👤 Name"),
        ("fname",   "👨 Father's Name"),
        ("id",      "🆔 ID"),
        ("alt",     "📞 Alt Number"),
        ("email",   "📧 Email"),
        ("circle",  "📍 Circle"),
        ("address", "🏠 Address"),
    ]
    IGNORE_KEYS = {"_id", "p3", "prefix"}

    lines = [f"🔍 <b>Search Result:</b> <code>{num}</code> <i>({elapsed:.2f}s)</i>\n"]

    for idx, row_items in enumerate(results, 1):
        row = dict(row_items)
        lines.append(f"<b>━━━ Record #{idx} ━━━</b>")
        shown = set()

        for key, label in FIELD_MAP:
            val = row.get(key)
            if val is not None and str(val).strip() not in ("", "None", "nan", "NULL"):
                cval = clean_val(val, is_address=(key in ("address", "circle")))
                lines.append(f"• <b>{label}:</b> <code>{cval}</code>")
                shown.add(key)

        for k, v in row.items():
            if k in shown or k in IGNORE_KEYS:
                continue
            if v is not None and str(v).strip() not in ("", "None", "nan", "NULL"):
                lines.append(f"• <b>{html.escape(k.capitalize())}:</b> <code>{clean_val(v)}</code>")

        lines.append("")

    text = "\n".join(lines).strip()
    if len(text) > 4000:
        text = text[:3990] + "\n..."
    return text

# --- TELEGRAM HANDLERS ---
@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    bot.reply_to(
        message,
        "👋 <b>Welcome!</b>\nKoi bhi 10-digit mobile number bhejein (1 se 9 tak kisi bhi series ka)."
    )

@bot.message_handler(commands=["clearcache"])
def clear_cache(message):
    search_mobile.cache_clear()
    gc.collect()
    bot.reply_to(message, "✅ Cache aur memory clear ho gayi!")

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
            reply_text = f"❌ <code>{num}</code> ka koi record nahi mila <i>({elapsed:.2f}s)</i>."
        bot.edit_message_text(reply_text, chat_id=message.chat.id, message_id=wait_msg.message_id)
    except Exception as e:
        bot.edit_message_text(f"⚠️ {html.escape(str(e))}", chat_id=message.chat.id, message_id=wait_msg.message_id)

# --- FLASK KEEP-ALIVE ---
app = Flask(__name__)

@app.route("/")
def home():
    return "Bot is running!", 200

def run_web():
    app.run(host="0.0.0.0", port=PORT)

if __name__ == "__main__":
    threading.Thread(target=run_web, daemon=True).start()
    print("🤖 Low-RAM Bot started...", flush=True)
    bot.infinity_polling(timeout=30, long_polling_timeout=25)
