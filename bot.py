import os, re, json, time, threading
import requests
import duckdb
import telebot
from flask import Flask
from google.oauth2 import service_account
from google.auth.transport.requests import Request

# Render Environment Variables
BOT_TOKEN = os.environ.get("BOT_TOKEN", "8542124100:AAHrLvvHEqzW5l4NhRh97R-9ELTkV3x82to")
FOLDER_ID = os.environ.get("FOLDER_ID", "1CUNZBmiK7DuKrcyC_Fl_WMMcfg2KoMLB")
GOOGLE_CREDS_JSON = os.environ.get("GOOGLE_CREDS_JSON", "")

# Google Service Account Auth
creds_dict = json.loads(GOOGLE_CREDS_JSON)
creds = service_account.Credentials.from_service_account_info(
    creds_dict,
    scopes=["https://www.googleapis.com/auth/drive.readonly"]
)

def get_token():
    if not creds.valid:
        creds.refresh(Request())
    return creds.token

file_map = {}

def load_file_map():
    global file_map
    token = get_token()
    page_token = None
    temp_map = {}
    while True:
        params = {
            "q": f"'{FOLDER_ID}' in parents and trashed = false",
            "fields": "nextPageToken, files(id, name)",
            "pageSize": 1000
        }
        if page_token:
            params["pageToken"] = page_token
        r = requests.get(
            "https://www.googleapis.com/drive/v3/files",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=30
        ).json()
        for f in r.get("files", []):
            if f["name"].endswith(".parquet"):
                prefix = f["name"].replace(".parquet", "")
                temp_map[prefix] = f["id"]
        page_token = r.get("nextPageToken")
        if not page_token:
            break
    file_map = temp_map
    print(f"✅ Loaded {len(file_map)} parquet files from Google Drive.", flush=True)

# DuckDB Setup (Render 512MB RAM safe)
con = duckdb.connect()
con.execute("INSTALL httpfs; LOAD httpfs;")
con.execute("SET memory_limit='350MB';")
con.execute("SET threads=1;")
db_lock = threading.Lock()

bot = telebot.TeleBot(BOT_TOKEN, threaded=True)

def clean_val(v):
    if v is None or str(v).strip().lower() in ("none", "nan", ""):
        return "N/A"
    return re.sub(r'\.0$', '', str(v).strip())

@bot.message_handler(commands=['start', 'help'])
def send_welcome(message):
    bot.reply_to(
        message,
        "⚡ **24/7 Mobile Search Bot Ready!**\n\nKoi bhi 10-digit mobile number bhejein.",
        parse_mode="Markdown"
    )

@bot.message_handler(commands=['refresh'])
def refresh_files(message):
    load_file_map()
    bot.reply_to(message, f"🔄 Refreshed! Total files: {len(file_map)}")

@bot.message_handler(func=lambda m: True)
def handle_search(message):
    raw_text = (message.text or "").strip()
    clean_num = re.sub(r'\D', '', raw_text)
    if len(clean_num) == 12 and clean_num.startswith('91'):
        clean_num = clean_num[2:]

    if len(clean_num) != 10:
        bot.reply_to(message, "❌ Kripya sahi 10-digit mobile number bhejein.")
        return

    prefix = clean_num[:2]
    if prefix not in file_map:
        load_file_map()
        if prefix not in file_map:
            bot.reply_to(message, f"⚠️ Series {prefix} ka data abhi ready nahi hai.")
            return

    wait_msg = bot.reply_to(message, f"🔍 {clean_num} search ho raha hai...")
    t0 = time.time()

    try:
        file_id = file_map[prefix]
        token = get_token()
        url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"

        with db_lock:
            con.execute(f"""
                CREATE OR REPLACE SECRET gdrive_auth (
                    TYPE HTTP,
                    EXTRA_HTTP_HEADERS MAP {{'Authorization': 'Bearer {token}'}}
                );
            """)
            cur = con.execute(f"""
                SELECT *
                FROM read_parquet('{url}')
                WHERE CAST(mobile AS VARCHAR) IN ('{clean_num}', '{clean_num}.0', '91{clean_num}')
                LIMIT 1
            """)
            res = cur.fetchone()
            cols = [desc[0] for desc in cur.description] if cur.description else []

        elapsed = time.time() - t0
        if not res:
            bot.edit_message_text(f"❌ Koi record nahi mila!\n⏱ Time: {elapsed:.2f}s", message.chat.id, wait_msg.message_id)
            return

        row = dict(zip(cols, res))
        reply_text = (
            f"✅ Record mila! (⚡ {elapsed:.2f}s)\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📱 Mobile  : {clean_val(row.get('mobile'))}\n"
            f"👤 Name    : {clean_val(row.get('name'))}\n"
            f"👨 Father  : {clean_val(row.get('fname'))}\n"
            f"🏠 Address : {clean_val(row.get('address'))}\n"
            f"📞 Alt Num : {clean_val(row.get('alt'))}\n"
            f"🌐 Circle  : {clean_val(row.get('circle'))}\n"
            f"🆔 ID      : {clean_val(row.get('id'))}\n"
            f"📧 Email   : {clean_val(row.get('email'))}"
        )
        bot.edit_message_text(reply_text, message.chat.id, wait_msg.message_id)

    except Exception as e:
        bot.edit_message_text(f"⚠️ Error: {str(e)[:200]}", message.chat.id, wait_msg.message_id)

# Flask Keep-Alive Server
app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is Live!", 200

def run_bot():
    load_file_map()
    print("🤖 Telegram Bot Polling Started...", flush=True)
    bot.infinity_polling(timeout=60, long_polling_timeout=60)

if __name__ == "__main__":
    threading.Thread(target=run_bot, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
