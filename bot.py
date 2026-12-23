import asyncio
import hmac
import io
import json
import logging
import os
import re
import sqlite3
import ssl
import time
import uuid
from contextlib import contextmanager, nullcontext, suppress
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Optional
from urllib.parse import quote, urlsplit, urlunsplit

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    CopyTextButton,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultPhoto,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    URLInputFile,
)
from aiohttp import web
from dotenv import load_dotenv

load_dotenv()

# ================= НАСТРОЙКИ И ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
PANEL_URL = os.getenv("PANEL_URL", "https://s-25174.de2.hopnode.icu/api").strip().rstrip("/")
PANEL_API_KEY = os.getenv("PANEL_API_KEY", "").strip()
MSK = timezone(timedelta(hours=3))


def utcnow():
    # Старые записи SQLite хранят UTC без суффикса часового пояса.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_date(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def local_date(value):
    if not value:
        return "—"
    try:
        dt = parse_date(value) if isinstance(value, str) else value
        return dt.replace(tzinfo=timezone.utc).astimezone(MSK).strftime("%d.%m.%Y %H:%M")
    except (TypeError, ValueError):
        return "—"


def unix_utc(dt):
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def https_url(value):
    try:
        u = urlsplit(value)
        return bool(u.scheme == "https" and u.hostname and not u.username and not any(c.isspace() for c in value))
    except ValueError:
        return False


GITHUB_RAW_BASE = (
    os.getenv(
        "GITHUB_RAW_BASE",
        "https://raw.githubusercontent.com/syetolog2011-sudo/123456/main",
    )
    .strip()
    .rstrip("/")
)

MENU_IMAGES = {
    "main_menu": "main_menu.jpg",
    "trial": "trial.jpg",
    "buy": "buy.jpg",
    "my_subs": "my_subs.jpg",
    "topup": "topup.jpg",
    "promo": "promo.jpg",
    "ref": "ref.jpg",
    "ref_share": "ref_share.jpg",
}

REQUIRED_CHANNEL = "@TerrierVpn"
REQUIRED_CHANNEL_URL = "https://t.me/TerrierVpn"
SUPPORT_URL = "https://t.me/Terriervpnhelp"

# Ссылки на оплату для СБП, Карты и Крипты (можно задать свои в переменных окружения BotHost)
SBP_PAY_URL = os.getenv("SBP_PAY_URL", "").strip()
CARD_PAY_URL = os.getenv("CARD_PAY_URL", "").strip()
CRYPTO_PAY_URL = os.getenv("CRYPTO_PAY_URL", "").strip()

PRIVACY_POLICY_URL = "https://teletype.in/@terriervpnhelp/vU8p96hYkmM"
TERMS_OF_USE_URL = "https://teletype.in/@terriervpnhelp/bEk_xxQ5_sO"

OWNER_ID = 1991878700
INITIAL_ADMINS = {OWNER_ID}

# Пробная подписка (лимит 10 ГБ)
TRIAL_DAYS = 2
REFERRAL_DAYS = 2
REFERRAL_PERCENT = 25
TRIAL_DEVICES = 3
TRIAL_GB = 10
TRIAL_LTE_MB = 500
TRIAL_LTE_GB = TRIAL_LTE_MB / 1024

# Тарифы при покупке и продлении подписки (0 ГБ = безлимит)
TARIFFS = {
    "1m": {"title": "1 месяц", "days": 30, "price": 149, "devices": 3, "gb": 0},
    "3m": {"title": "3 месяца", "days": 90, "price": 399, "devices": 3, "gb": 0},
    "6m": {"title": "6 месяцев", "days": 180, "price": 699, "devices": 3, "gb": 0},
    "12m": {"title": "1 год", "days": 365, "price": 1199, "devices": 3, "gb": 0},
}

# Пакеты докупки устройств и гигабайт
ADD_DEVICES_PACKS = {
    "dev_1": {"label": "+1 устройство — 49₽", "devices": 1, "price": 49},
    "dev_3": {"label": "+3 устройства — 119₽", "devices": 3, "price": 119},
}
BS_INCLUDED_GB = 30
BS_PRICE_PER_GB = 4
# H1 panel API: bs_limit_gb on POST /create or POST /clients/{name}/h1cli.
# GET returns aggregate bs_used_bytes and bs_limit_bytes on the primary panel.
GIB = 1024**3
PAID_DESCRIPTION = "• Обычные серверы: безлимитный трафик\n• 3 устройства\n• LTE-подписка: 30 ГБ\n• Доп. трафик LTE-подписки: 4 ₽/ГБ"
ADD_GB_PACKS = {
    f"bs_{n}": {"label": f"+{n} ГБ LTE — {n * BS_PRICE_PER_GB} ₽", "gb": n, "price": n*BS_PRICE_PER_GB}
    for n in (1, 5, 10, 25, 50)
}

DB_DIR = os.getenv("DATA_DIR", "").strip() or "data"
DB_PATH = os.path.join(DB_DIR, "database.db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

router = Router()
PROCESSING_USERS: set[int] = set()


# ================= УНИВЕРСАЛЬНАЯ ОТПРАВКА ЭКРАНА С КАРТИНКОЙ С GITHUB =================
async def send_screen(
    target_msg: Message,
    image_key: str,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    fallback_image_key: Optional[str] = None,
):
    keys_to_try = [image_key]
    if fallback_image_key:
        keys_to_try.append(fallback_image_key)

    for key in keys_to_try:
        filename = MENU_IMAGES.get(key, "")
        if not filename:
            continue
        if os.path.exists(filename):
            try:
                await target_msg.answer_photo(
                    photo=FSInputFile(filename),
                    caption=text,
                    reply_markup=reply_markup,
                )
                return
            except Exception as e:
                logging.warning(f"Local photo send failed ({filename}): {e}")

        if GITHUB_RAW_BASE.startswith("http"):
            url = f"{GITHUB_RAW_BASE}/{filename}"
            try:
                await target_msg.answer_photo(
                    photo=URLInputFile(url, filename=filename),
                    caption=text,
                    reply_markup=reply_markup,
                )
                return
            except Exception as e:
                logging.warning(f"GitHub photo send failed ({url}): {e}")

    await target_msg.answer(text, reply_markup=reply_markup)


# ================= БАЗА ДАННЫХ И НАСТРОЙКИ =================
@contextmanager
def db_conn():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    os.makedirs(DB_DIR, exist_ok=True)
    with db_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                balance REAL DEFAULT 0,
                vpn_key TEXT,
                vpn_uuid TEXT,
                panel_name TEXT,
                sub_end TEXT,
                trial_used INTEGER DEFAULT 0,
                referrer_id INTEGER,
                ref_rewarded INTEGER DEFAULT 0,
                created_at TEXT
            )
            """
        )
        existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        migrations = {
            "username": "TEXT",
            "full_name": "TEXT",
            "balance": "REAL DEFAULT 0",
            "vpn_key": "TEXT",
            "vpn_uuid": "TEXT",
            "panel_name": "TEXT",
            "sub_end": "TEXT",
            "trial_used": "INTEGER DEFAULT 0",
            "referrer_id": "INTEGER",
            "ref_rewarded": "INTEGER DEFAULT 0",
            "created_at": "TEXT",
        }
        for col, col_type in migrations.items():
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} {col_type}")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                panel_name TEXT NOT NULL,
                vpn_uuid TEXT NOT NULL,
                sub_url TEXT NOT NULL,
                device_limit INTEGER DEFAULT 3,
                traffic_limit_gb INTEGER DEFAULT 0,
                sub_end TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                added_by INTEGER,
                added_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS promocodes (
                code TEXT PRIMARY KEY,
                amount REAL NOT NULL,
                uses_left INTEGER NOT NULL,
                created_at TEXT
            )
            """
        )
        promo_cols = {row["name"] for row in conn.execute("PRAGMA table_info(promocodes)").fetchall()}
        if "created_at" not in promo_cols:
            conn.execute("ALTER TABLE promocodes ADD COLUMN created_at TEXT")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS promo_uses (
                user_id INTEGER,
                code TEXT,
                PRIMARY KEY (user_id, code)
            )
            """
        )

        old_users = conn.execute(
            "SELECT user_id, vpn_key, vpn_uuid, panel_name, sub_end FROM users WHERE vpn_key IS NOT NULL AND vpn_key != ''"
        ).fetchall()
        for u in old_users:
            exists = conn.execute(
                "SELECT 1 FROM subscriptions WHERE user_id = ? AND sub_url = ?",
                (u["user_id"], u["vpn_key"]),
            ).fetchone()
            if not exists and u["sub_end"]:
                conn.execute(
                    """
                    INSERT INTO subscriptions (user_id, title, panel_name, vpn_uuid, sub_url, device_limit, traffic_limit_gb, sub_end, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        u["user_id"],
                        "⚡ VPN - №1",
                        u["panel_name"] or f"tg_{u['user_id']}",
                        u["vpn_uuid"] or str(uuid.uuid4()),
                        u["vpn_key"],
                        5,
                        0,
                        u["sub_end"],
                        utcnow().isoformat(),
                    ),
                )

        # Добавляем только недостающие столбцы. Существующие балансы и ключи остаются.
        for table, fields in {
            "users": {
                "last_seen": "TEXT",
                "last_action": "TEXT",
                "starts": "INTEGER DEFAULT 0",
                "had_sub": "INTEGER DEFAULT 0",
            },
            "subscriptions": {"kind": "TEXT DEFAULT 'legacy'"},
        }.items():
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            for name, declaration in fields.items():
                if name not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        conn.executescript("""
            CREATE INDEX IF NOT EXISTS idx_subs_uid ON subscriptions(user_id, sub_end);
            CREATE INDEX IF NOT EXISTS idx_subs_end ON subscriptions(sub_end);
            CREATE INDEX IF NOT EXISTS idx_join ON users(created_at);
            CREATE TABLE IF NOT EXISTS operations (
                id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL, delta INTEGER NOT NULL,
                sub_id INTEGER, actor INTEGER, stamp TEXT NOT NULL, receipt TEXT UNIQUE);
            CREATE INDEX IF NOT EXISTS idx_ops_user ON operations(user_id,id);
            CREATE INDEX IF NOT EXISTS idx_ops_time ON operations(stamp);
            CREATE TABLE IF NOT EXISTS offers (
                user_id INTEGER PRIMARY KEY, sub_id INTEGER, until TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS deliveries (
                tag TEXT PRIMARY KEY, state TEXT NOT NULL, retry TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS quotes (
                token TEXT PRIMARY KEY, user_id INTEGER, kind TEXT, sub_id INTEGER, item TEXT,
                price INTEGER, until TEXT, state TEXT DEFAULT 'open');
            CREATE UNIQUE INDEX IF NOT EXISTS idx_reserve ON quotes(user_id) WHERE state='reserved';
            CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, user_id INTEGER, method TEXT, amount INTEGER, stamp TEXT);
            CREATE TABLE IF NOT EXISTS sbp (
                id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, amount INTEGER NOT NULL, payload TEXT UNIQUE,
                stamp TEXT, status TEXT, next_check TEXT);
            CREATE INDEX IF NOT EXISTS idx_sbp ON sbp(status, next_check);
        """)
        conn.execute("UPDATE subscriptions SET kind='trial' WHERE kind='legacy' AND title LIKE '%Пробная%'")
        conn.execute(
            "UPDATE subscriptions SET kind='ref_day' WHERE kind='legacy' AND title LIKE '%Бонус за друга%'"
        )
        conn.execute(
            "UPDATE users SET had_sub=1 WHERE had_sub=0 AND (trial_used=1 OR EXISTS "
            "(SELECT 1 FROM subscriptions s WHERE s.user_id=users.user_id))"
        )

        defaults = {
            "global_discount": "0",
            "maintenance_mode": "0",
            "trial_enabled": "1",
            "reminders": "1",
            "offers": "1",
            "installed_at": utcnow().isoformat(),
            **{f"notify_{key}": ("0" if key == "visit" else "1") for key in ALERTS},
        }
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

        for admin_id in INITIAL_ADMINS:
            conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by, added_at) VALUES (?, ?, ?)",
                (admin_id, 0, utcnow().isoformat()),
            )
        conn.commit()
        upgrade_db(conn)


METHOD_NAMES = {"sbp": "🏦 СБП", "card": "💳 Банковская карта", "crypto": "🪙 Криптовалюта"}
METHOD_CODES = {"sbp": 2, "card": 11, "crypto": 13}
SALES = ("buy", "present", "renew", "device", "gb")
HEALTH_URL = os.getenv("SUBSCRIPTION_HEALTH_URL", "").strip()
BACKUP_ORIGIN = os.getenv("SUBSCRIPTION_BACKUP_ORIGIN", "").strip().rstrip("/")
PRIMARY_ORIGIN = os.getenv("SUBSCRIPTION_PRIMARY_ORIGIN", "").strip().rstrip("/")
DEFAULT_TARIFFS = {k: dict(v) for k, v in TARIFFS.items()}


def upgrade_db(db):
    fields = {
        "users": {"banned": "INTEGER DEFAULT 0", "campaign": "TEXT", "cart": "TEXT"},
        "subscriptions": {
            "auto_key": "TEXT",
            "auto_limit": "INTEGER",
            "auto_days": "INTEGER",
            "auto_last": "TEXT",
            "bs_limit_gb": "INTEGER",
        },
        "promocodes": {"kind": "TEXT DEFAULT 'cash'", "expires": "TEXT", "new_only": "INTEGER DEFAULT 0"},
        "quotes": {"params": "TEXT", "discount": "INTEGER DEFAULT 0", "gateway": "TEXT", "source_end": "TEXT"},
        "sbp": {"method": "TEXT DEFAULT 'sbp'", "order_token": "TEXT", "link": "TEXT"},
        "operations": {"discount": "INTEGER DEFAULT 0"},
    }
    for table, cols in fields.items():
        old = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols.items():
            if name not in old:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS gifts(token TEXT PRIMARY KEY, buyer INTEGER, params TEXT, status TEXT, receiver INTEGER, stamp TEXT);
    CREATE TABLE IF NOT EXISTS coupons(uid INTEGER PRIMARY KEY,percent INTEGER);
    CREATE TABLE IF NOT EXISTS campaigns(token TEXT PRIMARY KEY,name TEXT,cost INTEGER,stamp TEXT);
    CREATE TABLE IF NOT EXISTS visits(day TEXT,uid INTEGER,first_seen TEXT,PRIMARY KEY(day,uid));
    CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, actor INTEGER,action TEXT,stamp TEXT);
    CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY, uid INTEGER, detail TEXT, stamp TEXT);
    CREATE TABLE IF NOT EXISTS ended(sid INTEGER,stamp TEXT,PRIMARY KEY(sid,stamp));
    CREATE TABLE IF NOT EXISTS reports(day TEXT,uid INTEGER,PRIMARY KEY(day,uid));
    CREATE TABLE IF NOT EXISTS tariffs(code TEXT PRIMARY KEY,params TEXT);
    CREATE TABLE IF NOT EXISTS vouchers(code TEXT,uid INTEGER,status TEXT,stamp TEXT,PRIMARY KEY(code,uid));
    CREATE TRIGGER IF NOT EXISTS remember_end BEFORE UPDATE OF sub_end ON subscriptions
    WHEN OLD.sub_end <= strftime('%Y-%m-%dT%H:%M:%f','now') AND NEW.sub_end != OLD.sub_end
    BEGIN INSERT OR IGNORE INTO ended VALUES(OLD.id,OLD.sub_end); END;
    CREATE TRIGGER IF NOT EXISTS remember_removed BEFORE DELETE ON subscriptions
    WHEN OLD.sub_end <= strftime('%Y-%m-%dT%H:%M:%f','now')
    BEGIN INSERT OR IGNORE INTO ended VALUES(OLD.id,OLD.sub_end); END;
    CREATE INDEX IF NOT EXISTS orders_pending ON quotes(state,until);
    CREATE INDEX IF NOT EXISTS sub_auto ON subscriptions(auto_key,sub_end);
    CREATE INDEX IF NOT EXISTS gift_buyer ON gifts(buyer,status);
    CREATE INDEX IF NOT EXISTS users_recent ON users(last_seen);
    CREATE INDEX IF NOT EXISTS users_ads ON users(campaign);
    CREATE INDEX IF NOT EXISTS sbp_token ON sbp(order_token);
    """)
    rp_schema(db)
    # При рестарте ссылка для счетов без ответа ещё не отправлена. Позднюю оплату учтём как пополнение.
    db.execute("""UPDATE quotes SET state='open',gateway=NULL WHERE state='invoice' AND EXISTS (
        SELECT 1 FROM rp_invoices i WHERE i.token=quotes.token AND i.uid=quotes.user_id
        AND i.method=quotes.gateway AND i.status='creating' AND i.pid IS NULL)""")
    db.execute("UPDATE rp_invoices SET status='canceled' WHERE status='creating' AND pid IS NULL")
    TARIFFS.clear()
    TARIFFS.update({k: dict(v) for k, v in DEFAULT_TARIFFS.items()})
    for row in db.execute("SELECT * FROM tariffs"):
        if row["code"] in TARIFFS:
            saved = json.loads(row["params"])
            price = saved.get("price")
            if isinstance(price, int) and 3 <= price <= 25000:
                TARIFFS[row["code"]]["price"] = price
    db.execute("UPDATE subscriptions SET auto_key=NULL,auto_limit=NULL,auto_days=NULL,auto_last=NULL")
    # Keep paid or already funded orders for reconciliation; obsolete unpaid offers
    # are rejected by current_quote rather than deleting payment records.
    db.execute("INSERT OR IGNORE INTO settings VALUES('v2_since',?)", (utcnow().isoformat(),))
    db.execute("UPDATE quotes SET state='failed' WHERE params IS NULL AND state='open'")
    db.commit()


def one(sql, args=()):
    with db_conn() as db:
        return db.execute(sql, args).fetchone()


def many(sql, args=()):
    with db_conn() as db:
        return db.execute(sql, args).fetchall()


def change(sql, args=()):
    with db_conn() as db:
        return db.execute(sql, args).rowcount


def blocked(uid):
    return bool(one("SELECT 1 FROM users WHERE user_id=? AND banned=1", (uid,))) and not is_admin(uid)


def record_activity(uid):
    now = utcnow()
    change(
        "INSERT OR IGNORE INTO visits VALUES(?,?,?)",
        ((now + timedelta(hours=3)).date().isoformat(), uid, now.isoformat()),
    )


def audit(actor, action):
    change("INSERT INTO audit(actor,action,stamp) VALUES(?,?,?)", (actor, action, utcnow().isoformat()))


def incident(uid, detail):
    change("INSERT INTO incidents(uid,detail,stamp) VALUES(?,?,?)", (uid, detail, utcnow().isoformat()))


def btn(label, action):
    return InlineKeyboardButton(text=label, callback_data=action)


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def replace_menu_screen(message, image_key, text, reply_markup):
    await send_screen(message, image_key, text, reply_markup=reply_markup)
    with suppress(TelegramBadRequest):
        await message.delete()


async def screen(call, text, rows, image_key=None):
    kb = keyboard(rows)
    if image_key:
        return await replace_menu_screen(call.message, image_key, text, kb)
    if not call.message.photo:
        try:
            return await call.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest as exc:
            if "not modified" in str(exc):
                return
    else:
        with suppress(TelegramBadRequest):
            await call.message.delete()
    return await call.message.answer(text, reply_markup=kb)


async def tell_purchase(bot, uid, text, reply_markup):
    class PurchaseMessage:
        async def answer_photo(self, **kwargs):
            return await bot.send_photo(chat_id=uid, **kwargs)

        async def answer(self, text, **kwargs):
            return await bot.send_message(chat_id=uid, text=text, **kwargs)

    try:
        await send_screen(PurchaseMessage(), "buy", text, reply_markup=reply_markup)
    except Exception as exc:
        logging.warning("Не доставлено подтверждение покупки %s: %s", uid, type(exc).__name__)
        return False
    return True


async def tell(bot, uid, text, **kwargs):
    try:
        await bot.send_message(uid, text, **kwargs)
        return True
    except Exception as e:
        logging.warning("Не доставлено %s: %s", uid, type(e).__name__)
        return False


def admin_ids():
    return INITIAL_ADMINS | {OWNER_ID} | {r[0] for r in many("SELECT user_id FROM admins")}


def get_setting(key: str, default: str = "") -> str:
    with db_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str):
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))
        conn.commit()


ALERTS = {
    "join": "Регистрации",
    "visit": "Возвращение в бот (пауза от 30 мин)",
    "trial": "Пробный доступ",
    "money": "Пополнения",
    "sale": "Покупки и продления",
    "promo": "Промокоды",
    "admin": "Действия администраторов",
    "error": "Ошибки выдачи и оплаты",
}
LABELS = {
    "rp_return": "Возврат RollyPay",
    "present": "Подарок другу",
    "claimed": "Получен подарок",
    "card": "Карта",
    "crypto": "Криптовалюта",
    "promosub": "Промокод на дни",
    "buy": "Покупка",
    "renew": "Продление",
    "device": "Устройства",
    "gb": "Трафик",
    "stars": "Stars",
    "sbp": "СБП",
    "promo": "Промокод",
    "ref": "Реферальное начисление",
    "trial": "Пробный период",
    "admin": "Баланс вручную",
    "mass": "Общий бонус",
    "gift": "Выдача админом",
    "extension": "Компенсация",
    "ref_day": "Дни за друга",
    "removed": "Подписка снята",
}
DELAY = timedelta(hours=3)
LIFETIME = timedelta(hours=6)
PLATEGA_MERCHANT_ID = os.getenv("PLATEGA_MERCHANT_ID", "").strip()
PLATEGA_SECRET = os.getenv("PLATEGA_SECRET", "").strip()
PLATEGA_API = "https://api.payplatform.cc"
if os.getenv("PLATEGA_EU") == "1":
    PLATEGA_API = "https://api.eu.payplatform.cc"


def money(raw):
    if not re.fullmatch(r"[+-]?[0-9]{1,8}([.,][0-9]{1,2})?", raw):
        raise ValueError("Неверная сумма")
    return float(Decimal(raw.replace(",", ".")))


def post(conn, uid, amount, kind, sub_id=None, actor=None, receipt=None):
    """Пишет операцию и изменение баланса в одной транзакции. delta в копейках."""
    cents = int(round(Decimal(str(amount)) * 100))
    if receipt and conn.execute("SELECT 1 FROM operations WHERE receipt=?", (receipt,)).fetchone():
        return False
    if not conn.execute(
        """UPDATE users SET balance=ROUND(COALESCE(balance,0)+?,2)
        WHERE user_id=? AND ROUND(COALESCE(balance,0)*100)+?>=0""",
        (cents / 100, uid, cents),
    ).rowcount:
        if kind == "admin":
            return False
        raise ValueError("Пользователь не найден или недостаточно средств")
    log_op(conn, uid, cents, kind, sub_id, actor, receipt)
    return True


def log_op(conn, uid, cents, kind, sub_id=None, actor=None, receipt=None):
    conn.execute(
        "INSERT INTO operations(user_id,kind,delta,sub_id,actor,stamp,receipt) VALUES(?,?,?,?,?,?,?)",
        (uid, kind, cents, sub_id, actor, utcnow().isoformat(), receipt),
    )

    if receipt and receipt.startswith("order:"):
        conn.execute(
            "UPDATE operations SET discount=COALESCE((SELECT discount FROM quotes WHERE token=?),0) WHERE receipt=?",
            (receipt[6:], receipt),
        )
    if actor is not None and kind not in ("mass", "extension"):
        conn.execute(
            "INSERT INTO audit(actor,action,stamp) VALUES(?,?,?)",
            (actor, f"{LABELS.get(kind, kind)} · {uid} · {cents / 100:+.2f} ₽", utcnow().isoformat()),
        )


def get_tariff_price(base_price, uid=None):
    try:
        disc = min(90, max(0, int(get_setting("global_discount", "0"))))
    except ValueError:
        disc = 0
    if uid is not None:
        with db_conn() as db:
            if db.execute(
                "SELECT 1 FROM offers WHERE user_id=? AND until>?", (uid, utcnow().isoformat())
            ).fetchone():
                disc = max(disc, 20)
            coupon = db.execute("SELECT percent FROM coupons WHERE uid=?", (uid,)).fetchone()
            if coupon:
                disc = max(disc, coupon[0])
    return max(1, round(base_price * (100 - disc) / 100)), disc


def owned(uid, sub_id):
    sub = get_subscription_by_id(sub_id)
    return sub if sub and sub["user_id"] == uid else None


def device_token(key):
    return uuid.uuid5(uuid.NAMESPACE_URL, str(key)).hex[:20]


async def alert(bot, event, uid, text):
    if get_setting("notify_" + event, "1") != "1":
        return
    try:
        await bot.send_message(
            OWNER_ID,
            f"🔔 {text}\nID <code>{uid}</code> · {local_date(utcnow())} МСК",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="Карточка участника", callback_data=f"adm_user_card:{uid}:0")]
                ]
            ),
        )
    except Exception as exc:
        logging.warning("Не доставлено уведомление владельцу: %s", type(exc).__name__)


ACTIONS = {
    "buy_menu": "Тарифы",
    "my_subs": "Мои подписки",
    "sub_view": "Просмотр подписки",
    "main_menu": "Главное меню",
    "topup_menu": "Пополнение",
    "sub_devs": "Устройства",
    "ref_menu": "Реферальная программа",
    "promo_enter": "Промокод",
    "topup_method": "Выбор оплаты",
    "buy_confirm": "Выбор тарифа",
    "pay": "Оформление",
    "sub_renew": "Продление",
    "get_trial": "Активация пробного периода",
    "check_sub": "Проверка канала",
    "sub_qr": "QR-код",
}


async def activity(handler, event, data):
    user = event.from_user
    if not user:
        return await handler(event, data)
    callback = isinstance(event, CallbackQuery)
    if blocked(user.id) and not (
        not callback and (event.successful_payment or (event.text or "").startswith("/paysupport"))
    ):
        return await event.answer("Доступ к боту ограничен. Поддержка @Terriervpnhelp")
    if not getattr(event, "successful_payment", None):
        record_activity(user.id)

    if callback:
        if not event.message or event.message.chat.type != "private":
            return await event.answer("Откройте личный чат с ботом.")
        prefix = (event.data or "").split(":")[0]
        action = ACTIONS.get(prefix, "Кнопка меню")
        if is_maintenance_blocked(user.id) and prefix not in ("check_sub", "main_menu", "sbp_check", "rp"):
            return await event.answer("🛠 Идут технические работы.", show_alert=True)
        if prefix == "pay" and not await check_channel_subscription(event.bot, user.id):
            return await event.answer("Подпишитесь на канал.", show_alert=True)
        if prefix in {
            "finance",
            "ledger",
            "adm_stats",
            "adm_users",
            "adm_user_card",
            "adm_promos",
            "adm_find_user",
            "topup_menu",
            "topup_method",
            "sub_add_dev",
            "sub_renew",
            "buy_confirm",
            "my_subs",
            "ref_menu",
            "promo_enter",
            "docs_menu",
            "about_service",
        }:
            with suppress(TelegramBadRequest):
                await event.answer()
    else:
        if event.chat.type != "private" and not event.successful_payment:
            return
        action = "Оплата Stars" if event.successful_payment else "Сообщение"
        if event.text and event.text.startswith("/start"):
            action = "Запуск /start"
    with db_conn() as db:
        last = db.execute("SELECT last_seen FROM users WHERE user_id=?", (user.id,)).fetchone()
        db.execute(
            "UPDATE users SET last_seen=?,last_action=?,username=?,full_name=? WHERE user_id=?",
            (utcnow().isoformat(), action, user.username or "", user.full_name or "", user.id),
        )
    if (
        last
        and last[0]
        and user.id != OWNER_ID
        and not getattr(event, "successful_payment", None)
        and last[0] <= (utcnow() - timedelta(minutes=30)).isoformat()
    ):
        await alert(event.bot, "visit", user.id, "Снова в боте · " + action)
    return await handler(event, data)


router.callback_query.outer_middleware(activity)
router.message.outer_middleware(activity)


def ensure_user(user_id: int, username: str = "", full_name: str = "", referrer_id: Optional[int] = None):
    with db_conn() as conn:
        row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            ref = referrer_id if referrer_id and referrer_id != user_id else None
            if ref and not conn.execute("SELECT 1 FROM users WHERE user_id=?", (ref,)).fetchone():
                ref = None
            conn.execute(
                """
                INSERT INTO users (user_id, username, full_name, balance, trial_used, referrer_id, ref_rewarded, created_at)
                VALUES (?, ?, ?, 0, 0, ?, 0, ?)
                """,
                (user_id, username or "", full_name or "", ref, utcnow().isoformat()),
            )
        else:
            conn.execute(
                "UPDATE users SET username = ?, full_name = ? WHERE user_id = ?",
                (username or "", full_name or "", user_id),
            )
        conn.commit()
        return not bool(row)


def get_user(user_id: int) -> Optional[dict]:
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def is_owner(user_id: int) -> bool:
    return user_id == OWNER_ID


def is_admin(user_id: int) -> bool:
    if is_owner(user_id) or user_id in INITIAL_ADMINS:
        return True
    with db_conn() as conn:
        row = conn.execute("SELECT user_id FROM admins WHERE user_id = ?", (user_id,)).fetchone()
        return row is not None


def grant_admin(user_id: int, added_by: int):
    with db_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO admins (user_id, added_by, added_at) VALUES (?, ?, ?)",
            (user_id, added_by, utcnow().isoformat()),
        )
        conn.commit()
    audit(added_by, f"Назначен администратор {user_id}")


def revoke_admin(user_id: int) -> bool:
    if is_owner(user_id) or user_id in INITIAL_ADMINS:
        return False
    with db_conn() as conn:
        conn.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))
        conn.commit()
    return True


def update_balance(user_id, delta, actor=None):
    with db_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return post(conn, user_id, delta, "admin", actor=actor)


def get_user_subscriptions(user_id: int) -> list[dict]:
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM subscriptions WHERE user_id = ? ORDER BY id ASC",
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_subscription_by_id(sub_id: int) -> Optional[dict]:
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
        return dict(row) if row else None


def save_new_subscription(
    user_id: int,
    panel_name: str,
    vpn_uuid: str,
    sub_url: str,
    days: int,
    device_limit: int,
    traffic_limit_gb: int,
    mark_trial: bool = False,
    custom_title: Optional[str] = None,
    source: str = "gift",
    conn=None,
    bs_limit_gb=None,
) -> dict:
    existing = get_user_subscriptions(user_id)
    num = len(existing) + 1
    title = custom_title or (f"🎁 Пробная - №{num}" if mark_trial else f"⚡ VPN - №{num}")
    now = utcnow()
    end_iso = (now + timedelta(days=days)).isoformat()

    with db_conn() if conn is None else nullcontext(conn) as conn:
        cur = conn.execute(
            """
            INSERT INTO subscriptions (user_id, title, panel_name, vpn_uuid, sub_url, device_limit, traffic_limit_gb, sub_end, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                title,
                panel_name,
                vpn_uuid,
                sub_url,
                device_limit,
                traffic_limit_gb,
                end_iso,
                now.isoformat(),
            ),
        )
        sub_id = cur.lastrowid
        conn.execute("UPDATE subscriptions SET kind=?,bs_limit_gb=? WHERE id=?", ("trial" if mark_trial else source, (bs_limit_gb or 0) if mark_trial else (0 if source in ("ref_day","promosub","gift") else bs_limit_gb), sub_id))
        conn.execute("UPDATE users SET had_sub=1 WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM offers WHERE user_id=?", (user_id,))
        if source != "paid":
            post(conn, user_id, 0, "trial" if mark_trial else source, sub_id)

        if mark_trial:
            conn.execute(
                "UPDATE users SET trial_used = 1, vpn_key = ?, sub_end = ? WHERE user_id = ?",
                (sub_url, end_iso, user_id),
            )
        else:
            conn.execute(
                "UPDATE users SET vpn_key = ?, sub_end = ? WHERE user_id = ?",
                (sub_url, end_iso, user_id),
            )
        return dict(conn.execute("SELECT * FROM subscriptions WHERE id=?", (sub_id,)).fetchone())


def delete_subscription_record(sub_id: int, user_id: int):
    with db_conn() as conn:
        conn.execute("DELETE FROM subscriptions WHERE id = ? AND user_id = ?", (sub_id, user_id))
        post(conn, user_id, 0, "removed", sub_id)
        conn.execute("DELETE FROM offers WHERE user_id=? AND sub_id=?", (user_id, sub_id))
        rem = conn.execute(
            "SELECT sub_url, sub_end FROM subscriptions WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if rem:
            conn.execute(
                "UPDATE users SET vpn_key = ?, sub_end = ? WHERE user_id = ?",
                (rem["sub_url"], rem["sub_end"], user_id),
            )
        else:
            conn.execute(
                "UPDATE users SET vpn_key = NULL, sub_end = NULL WHERE user_id = ?",
                (user_id,),
            )
        conn.commit()


# ================= РАБОТА С API ПАНЕЛИ Panel =================
def _fmt_gb(val_bytes_or_gb) -> float:
    try:
        v = float(val_bytes_or_gb or 0)
        if v > 100_000:
            return round(v / (1024**3), 2)
        return round(v, 2)
    except (ValueError, TypeError):
        return 0.0


def h1_fed_list(data, key):
    """Normalize documented API list shapes without hiding API errors."""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict) or data.get("ok") is False:
        raise ValueError(f"Нет списка {key}")
    if isinstance(data.get(key), list):
        return data[key]
    nested = data.get("data")
    if isinstance(nested, (dict, list)):
        return h1_fed_list(nested, key)
    raise ValueError(f"Нет списка {key}")


def h1_fed_client(data):
    if not isinstance(data, dict) or data.get("ok") is False:
        return None
    if isinstance(data.get("client"), dict):
        return data["client"]
    if isinstance(data.get("data"), dict):
        return h1_fed_client(data["data"])
    return data if isinstance(data.get("uuid"), str) else None


def h1_fed_same_client(data, client_uuid):
    client = h1_fed_client(data)
    try:
        return bool(client and uuid.UUID(str(client.get("uuid"))) == uuid.UUID(client_uuid))
    except (ValueError, TypeError, AttributeError):
        return False


def h1_fed_get_id(entry, *fields):
    if not isinstance(entry, dict):
        raise ValueError("Неизвестный формат записи панели")
    for key in fields:
        value = entry.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            value = str(value)
            if len(value) > 160 or any(c.isspace() or c in "/?#\\" for c in value) or value in {".", ".."}:
                raise ValueError("Некорректный ID панели")
            return value
    raise ValueError("Панель не вернула ID")


def h1_is_bs_inbound(item):
    flags = ("bs", "is_bs", "lte", "is_lte", "whitelist", "is_whitelist", "white_list")
    if any(item.get(k) is True or str(item.get(k, "")).lower() in ("1","true","yes","on") for k in flags):
        return True
    desc = " ".join(str(item.get(k, "")) for k in ("name","remark","label","tag","channel","channels","type","mode","description","security")).lower()
    return bool(re.search(r"бел[а-яё]*\s+спис|(?:^|[^\w])(?:бс|bs|lte|wscdn)(?:$|[^\w])|white[ _-]?list|cdn", desc))


def h1_fed_active_inbounds(data, allow_bs=True):
    result = []
    for item in h1_fed_list(data, "inbounds"):
        if not isinstance(item, dict):
            raise ValueError("Неизвестный формат инбаунда")
        flags = [item.get(k) for k in ("enable", "enabled", "is_enabled", "active", "status")]
        if any(v is False or v == 0 or isinstance(v, str) and v.lower() in {"0", "false", "off", "disabled", "inactive", "stopped", "выкл"} for v in flags):
            continue
        if not allow_bs and h1_is_bs_inbound(item):
            continue
        if not allow_bs and not any(item.get(k) for k in ("name","remark","label","tag","channel","channels","description")):
            # Unknown classification: never issue a possibly restricted inbound.
            logging.warning("H1: skipped inbound without descriptive metadata")
            continue
        inbound_id = h1_fed_get_id(item, "id", "inbound_id", "uuid")
        if inbound_id not in result:
            result.append(inbound_id)
    return result


async def h1_fed_request(session, method, url, headers, payload=None):
    try:
        options = {"headers": headers, "timeout": 15, "allow_redirects": False}
        if payload is not None:
            options["json"] = payload
        async with session.request(method, url, **options) as response:
            try:
                data = await response.json(content_type=None)
            except Exception:
                data = None
            return response.status, data
    except Exception as exc:
        logging.warning("H1 federation request %s: %s", method, type(exc).__name__)
        return 0, None


async def h1_fed_bases(session, headers):
    """Primary and all linked locations; no inbounds requested for revocation."""
    base = PANEL_URL.rstrip("/")
    status, data = await h1_fed_request(session, "GET", base + "/fed/lagg", headers)
    if status != 200:
        logging.warning("H1 federation: discovery HTTP=%d", status)
        raise RuntimeError("Не удалось получить связку серверов")
    nodes = h1_fed_list(data, "nodes")
    bases = [base]
    seen = set()
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("Неизвестный формат локации")
        # The primary panel is already handled directly. Do not duplicate it.
        if any(node.get(k) is True for k in ("local", "is_local", "self", "is_self")) or str(node.get("role", "")).lower() in ("local", "self"):
            continue
        node_id = h1_fed_get_id(node, "node_id", "id")
        if node_id.lower() in ("local", "self", "primary", "master") or node_id in seen:
            continue
        seen.add(node_id)
        bases.append(base + "/fed/lproxy/" + quote(node_id, safe=""))
    return bases


async def h1_fed_targets(session, headers, allow_bs=True):
    """Resolve each location's own enabled inbound IDs before provisioning."""
    bases = await h1_fed_bases(session, headers)
    # Preflight every location BEFORE provisioning any client. Failure cannot silently
    # turn a multi-location purchase into a single-location subscription.
    responses = await asyncio.gather(*(h1_fed_request(session, "GET", url + "/inbounds", headers) for url in bases))
    targets = []
    for location_no, (url, (code, body)) in enumerate(zip(bases, responses), 1):
        if code != 200:
            logging.warning("H1 federation: inbounds location=%d HTTP=%d", location_no, code)
            raise RuntimeError("Не удалось получить инбаунды одной из локаций")
        targets.append((url, h1_fed_active_inbounds(body, allow_bs=allow_bs)))
    return targets


async def h1_fed_rollback(session, headers, attempted, panel_name, client_uuid):
    """Remove only records proven to belong to this failed issuance."""
    safe_name = quote(panel_name, safe="")
    clean = True
    for url in reversed(attempted):
        endpoint = url + "/clients/" + safe_name
        status, data = await h1_fed_request(session, "GET", endpoint, headers)
        if status == 404:
            continue
        if status != 200:
            clean = False
            continue
        if not h1_fed_same_client(data, client_uuid):
            # Never delete a record with another UUID.
            if not h1_fed_client(data):
                clean = False
            continue
        code, result = await h1_fed_request(session, "DELETE", endpoint, headers)
        if code not in (200, 204, 404) or isinstance(result, dict) and result.get("ok") is False:
            clean = False
        else:
            check, check_data = await h1_fed_request(session, "GET", endpoint, headers)
            if check != 404 and not (check == 200 and h1_fed_client(check_data) and not h1_fed_same_client(check_data, client_uuid)):
                clean = False
    return clean


async def h1_create_client(
    user_id: int,
    days: int,
    device_limit: int,
    traffic_limit_gb: int,
    *,
    allow_bs: bool = False,
    trial_lte: bool = False,
) -> tuple[bool, str, str, str]:
    trial_lte = bool(trial_lte and days == TRIAL_DAYS)
    allow_bs = bool(trial_lte or (allow_bs and days >= 30))
    lte_quota_gb = TRIAL_LTE_GB if trial_lte else BS_INCLUDED_GB
    existing = get_user_subscriptions(user_id)
    idx = len(existing) + 1
    # Never reuse the first subscription name after a revocation. A previous
    # record can remain on a linked location even when the DB row is gone.
    panel_name = f"tg_{user_id}_{idx}_{uuid.uuid4().hex[:8]}"
    client_uuid = str(uuid.uuid4())
    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    expire_ts = unix_utc(utcnow() + timedelta(days=days))
    # The expiry and UUID are identical on every server. These are documented H1
    # API names, not the differently named fields of the legacy 3x-ui API.
    payload = {
        "name": panel_name,
        "uuid": client_uuid,
        "days": days,
        "expires_at": expire_ts,
        "device_limit": device_limit,
        "traffic_limit_gb": traffic_limit_gb,
        "manual": True,
        "channels": ["main", "reality", "bs", "wscdn"] if allow_bs else ["main", "reality"],
    }
    attempted = []
    safe_name = quote(panel_name, safe="")
    stage = "discovery"
    try:
        async with aiohttp.ClientSession() as session:
            try:
                targets = await h1_fed_targets(session, headers, allow_bs=allow_bs)
                if not any(ids for _,ids in targets):
                    raise RuntimeError("Нет разрешённых подключений")
                # A rare collision is resolved by generating another new name,
                # before creating anything. Never adopt/delete someone else's record.
                stage = "name-preflight"
                for attempt in range(3):
                    checks = await asyncio.gather(*(h1_fed_request(session, "GET", url + "/clients/" + safe_name, headers) for url, _ in targets))
                    collision = False
                    for location_no, (status, data) in enumerate(checks, 1):
                        if status == 404:
                            continue
                        if status == 200 and h1_fed_client(data):
                            if not h1_fed_same_client(data, client_uuid):
                                logging.warning("H1 federation: name collision user=%s location=%d", user_id, location_no)
                                collision = True
                            continue
                        logging.warning("H1 federation: preflight user=%s location=%d HTTP=%d", user_id, location_no, status)
                        raise RuntimeError("Не удалось проверить имя на одной из локаций")
                    if not collision:
                        break
                    panel_name = f"tg_{user_id}_{idx}_{uuid.uuid4().hex[:8]}"
                    safe_name = quote(panel_name, safe="")
                    payload["name"] = panel_name
                else:
                    raise RuntimeError("Не удалось подобрать свободное имя клиента")
                for location_no, (url, inbound_ids) in enumerate(targets, 1):
                    stage = f"create-location-{location_no}"
                    endpoint = url + "/clients/" + safe_name
                    attempted.append(url)
                    status, data = await h1_fed_request(session, "POST", url + "/create", headers, {
                        **payload, "inbound_ids": inbound_ids,
                        **({"bs_limit_gb": lte_quota_gb} if allow_bs and location_no == 1 else {}),
                    })
                    # Even after timeout/conflict, check the exact UUID before deciding
                    # whether creation succeeded. Never adopt another person's record.
                    verify_status, verify_data = await h1_fed_request(session, "GET", endpoint, headers)
                    if verify_status != 200 or not h1_fed_same_client(verify_data, client_uuid):
                        logging.warning("H1 federation: create user=%s location=%d POST=%d GET=%d", user_id, location_no, status, verify_status)
                        raise RuntimeError(f"Локация не подтвердила выдачу (HTTP {status})")
                    verified_client = h1_fed_client(verify_data)
                    membership = verified_client.get("inbound_ids")
                    missing = isinstance(membership, list) and all(isinstance(x, (str, int)) for x in membership) and set(inbound_ids) != {str(x) for x in membership}
                    if missing or status not in (200, 201) or isinstance(data, dict) and data.get("ok") is False:
                        # A conflicting/ambiguous result can be a federation replication.
                        # PATCH only this verified UUID's local inbound membership.
                        patch_status, patch_data = await h1_fed_request(session, "PATCH", endpoint, headers, {"inbound_ids": inbound_ids, "channels": payload["channels"]})
                        if patch_status not in (200, 201, 204) or isinstance(patch_data, dict) and patch_data.get("ok") is False:
                            logging.warning("H1 federation: membership user=%s location=%d PATCH=%d", user_id, location_no, patch_status)
                            raise RuntimeError("Не удалось подтвердить подключения на локации")
                        check_code, check_data = await h1_fed_request(session, "GET", endpoint, headers)
                        if check_code != 200 or not h1_fed_same_client(check_data, client_uuid):
                            raise RuntimeError("Локация не подтвердила клиента после настройки")
                        membership = h1_fed_client(check_data).get("inbound_ids")
                        verified_client = h1_fed_client(check_data)
                    if isinstance(membership, list) and all(isinstance(x, (str, int)) for x in membership) and set(inbound_ids) != {str(x) for x in membership}:
                        raise RuntimeError("Набор инбаундов не подтверждён")
                # Read the single aggregated URL only AFTER all locations succeeded.
                stage = "final-subscription"
                final_status, final_data = await h1_fed_request(session, "GET", targets[0][0] + "/clients/" + safe_name, headers)
                if final_status != 200 or not h1_fed_same_client(final_data, client_uuid):
                    raise RuntimeError("Основная панель не подтвердила подписку")
                c_obj = h1_fed_client(final_data)
                # The primary panel is authoritative for the aggregate BS quota.
                if allow_bs and panel_bs_limit(c_obj) != lte_quota_gb:
                    # A replication conflict or default quota may have changed it.
                    # Only use the dedicated endpoint, never PATCH a BS limit.
                    if panel_bs_limit(c_obj) is None:
                        raise RuntimeError("В H1 не включён отдельный учёт трафика LTE")
                    if not await h1_set_bs_limit(session,headers,targets[0][0]+"/clients/"+safe_name,client_uuid,lte_quota_gb):
                        raise RuntimeError("Панель не подтвердила лимит LTE")
                sub_url = c_obj.get("sub_url") or c_obj.get("subscription_url") or final_data.get("sub_url") or final_data.get("subscription_url")
                if not isinstance(sub_url, str) or not https_url(sub_url):
                    raise RuntimeError("Основная панель не вернула рабочий адрес подписки")
                return True, sub_url, client_uuid, panel_name
            except Exception as exc:
                logging.warning("H1 federation provisioning failed user=%s stage=%s error=%s", user_id, stage, type(exc).__name__)
                if attempted and not await h1_fed_rollback(session, headers, attempted, panel_name, client_uuid):
                    logging.error("H1 federation: не подтверждён откат частичной выдачи для %s", panel_name)
                    return False, "Не все локации подтвердили выдачу. Обратитесь в поддержку для проверки подписки.", client_uuid, panel_name
                return False, "Не удалось выдать подписку на всех локациях. Попробуйте позже.", client_uuid, panel_name
    except Exception as exc:
        logging.warning("H1 federation session: %s", type(exc).__name__)
        return False, "Нет связи с панелью.", client_uuid, panel_name


def panel_bs_limit(info):
    if not isinstance(info,dict):
        return None
    v = info.get("bs_limit_bytes")
    try:
        n = int(v)
        return n / GIB if 0 <= n < 2**53 else None
    except (ValueError,TypeError,OverflowError):
        return None


def panel_bs_used(info):
    try:
        n = int(info["bs_used_bytes"])
        return n / GIB if 0 <= n < 2**53 else None
    except (ValueError,TypeError,KeyError,OverflowError):
        return None


async def h1_set_bs_limit(session,headers,endpoint,client_uuid,bs_limit):
    # The H1 docs specify that this operation applies across the entire federation.
    await h1_fed_request(session,"POST",endpoint+"/h1cli",headers,{"bs_limit_gb":bs_limit})
    code, data = await h1_fed_request(session,"GET",endpoint,headers)
    return bool(code==200 and h1_fed_same_client(data,client_uuid)
                and panel_bs_limit(h1_fed_client(data)) == bs_limit)


async def h1_paid_update(sub, end, devices, gb, bs_limit, enable_membership=False):
    """Set an absolute aggregate quota on the primary panel, verify readback.
    On an uncertain write, raise instead of refunding an already applied benefit."""
    if bs_limit < 1:
        return False
    headers = {"Authorization": f"Bearer {PANEL_API_KEY}", "Content-Type":"application/json","Accept":"application/json"}
    name = quote(sub["panel_name"],safe="")
    primary = PANEL_URL.rstrip("/") + "/clients/" + name
    async with aiohttp.ClientSession() as session:
        try:
            code, data = await h1_fed_request(session,"GET",primary,headers)
            if code != 200 or not h1_fed_same_client(data,sub["vpn_uuid"]) or panel_bs_limit(h1_fed_client(data)) is None:
                return False
            if enable_membership:
                targets = await h1_fed_targets(session,headers,allow_bs=True)
                for base, ids in targets:
                    code, data = await h1_fed_request(session,"GET",base+"/clients/"+name,headers)
                    if code != 200 or not h1_fed_same_client(data,sub["vpn_uuid"]):
                        return False
        except Exception:
            return False
        # Apply the quota BEFORE adding BS membership, to avoid unlimited access.
        if not await h1_set_bs_limit(session,headers,primary,sub["vpn_uuid"],bs_limit):
            raise RuntimeError("Не подтверждён лимит LTE после h1cli")
        if enable_membership:
            for base, ids in targets:
                endpoint = base+"/clients/"+name
                payload = {"expires_at":unix_utc(parse_date(end)),"device_limit":devices,
                           "traffic_limit_gb":gb,"enable":True,
                           "inbound_ids":ids,"channels":["main","reality","bs","wscdn"]}
                status, result = await h1_fed_request(session,"PATCH",endpoint,headers,payload)
                code, check = await h1_fed_request(session,"GET",endpoint,headers)
                client = h1_fed_client(check)
                if code != 200 or not h1_fed_same_client(check,sub["vpn_uuid"]):
                    raise RuntimeError("Не подтверждён клиент после продления")
                membership = client.get("inbound_ids")
                if isinstance(membership,list):
                    if set(map(str,membership))!=set(ids):
                        raise RuntimeError("Не подтверждены подключения при продлении")
                elif status not in (200,201,204) or isinstance(result,dict) and result.get("ok") is False:
                    raise RuntimeError("Не подтверждены подключения при продлении")
                if client.get("expires_at") != payload["expires_at"] or client.get("device_limit") != devices or client.get("traffic_limit_gb") != gb:
                    raise RuntimeError("Не подтверждены срок/лимиты при продлении")
            code, check = await h1_fed_request(session,"GET",primary,headers)
            if code != 200 or not h1_fed_same_client(check,sub["vpn_uuid"]) or panel_bs_limit(h1_fed_client(check))!=bs_limit:
                raise RuntimeError("Не подтверждён итоговый лимит LTE")
    return True


async def h1_patch_client(
    panel_name: str,
    new_end_iso: str,
    device_limit: int,
    traffic_limit_gb: int,
    add_days: int = 0,
) -> bool:
    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    expire_ts = unix_utc(parse_date(new_end_iso))
    payload = {
        "expires_at": expire_ts,
        "device_limit": device_limit,
        "traffic_limit_gb": traffic_limit_gb,
        "enable": True,
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.patch(
                f"{PANEL_URL}/clients/{panel_name}",
                json=payload,
                headers=headers,
                timeout=15,
            ) as resp:
                return resp.status in (200, 201, 204)
    except Exception as e:
        logging.warning(f"Panel patch error ({panel_name}): {e}")
        return False


async def h1_delete_or_disable_client(panel_name: str, client_uuid: str) -> bool:
    """Revoke one known subscription on every linked location; keep DB row on uncertainty."""
    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        uuid.UUID(str(client_uuid))
        async with aiohttp.ClientSession() as session:
            bases = await h1_fed_bases(session, headers)
            safe_name = quote(panel_name, safe="")
            endpoints = [url + "/clients/" + safe_name for url in bases]
            checks = await asyncio.gather(*(h1_fed_request(session, "GET", endpoint, headers) for endpoint in endpoints))
            for i, (status, data) in enumerate(checks, 1):
                if status == 404:
                    continue
                if status != 200 or not h1_fed_same_client(data, client_uuid):
                    logging.warning("H1 revocation preflight location=%d HTTP=%d", i, status)
                    return False
            # Remove remote copies before primary. Federation may already have
            # removed a copy after a preceding deletion; 404 is expected then.
            for endpoint in reversed(endpoints):
                status, data = await h1_fed_request(session, "GET", endpoint, headers)
                if status == 404:
                    continue
                if status != 200 or not h1_fed_same_client(data, client_uuid):
                    return False
                code, result = await h1_fed_request(session, "DELETE", endpoint, headers)
                if code not in (200, 204, 404) or isinstance(result, dict) and result.get("ok") is False:
                    # Ambiguous DELETE: verify before deciding whether to stop.
                    verify, _ = await h1_fed_request(session, "GET", endpoint, headers)
                    if verify != 404:
                        logging.warning("H1 revocation DELETE=%d verify=%d", code, verify)
                        return False
            verified = await asyncio.gather(*(h1_fed_request(session, "GET", endpoint, headers) for endpoint in endpoints))
            return all(status == 404 for status, _ in verified)
    except Exception as exc:
        logging.warning("H1 federation revocation error: %s", type(exc).__name__)
        return False


async def h1_get_client_info(panel_name: str) -> Optional[dict]:
    headers = {"Authorization": f"Bearer {PANEL_API_KEY}", "Accept": "application/json"}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{PANEL_URL}/clients/{panel_name}", headers=headers, timeout=10) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("client") or data.get("data") or data
    except Exception as e:
        logging.warning(f"Panel get_client error ({panel_name}): {e}")
    return None


async def h1_remove_single_device(panel_name: str, device_key: str) -> tuple[bool, str]:
    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    enc_key = quote(str(device_key), safe="")
    endpoints = [
        ("DELETE", f"{PANEL_URL}/clients/{panel_name}/devices/{enc_key}", None),
        (
            "POST",
            f"{PANEL_URL}/clients/{panel_name}/devices/delete",
            {"device": device_key, "ip": device_key, "id": device_key},
        ),
        (
            "POST",
            f"{PANEL_URL}/clients/{panel_name}/remove-device",
            {"device": device_key, "ip": device_key, "id": device_key},
        ),
        ("PATCH", f"{PANEL_URL}/clients/{panel_name}", {"remove_device": device_key}),
    ]
    try:
        async with aiohttp.ClientSession() as session:
            for method, url, payload in endpoints:
                kwargs = {"headers": headers, "timeout": 10}
                if payload is not None:
                    kwargs["json"] = payload
                async with session.request(method, url, **kwargs) as resp:
                    if resp.status in (200, 204):
                        return True, f"Устройство {device_key} удалено!"
    except Exception as e:
        return False, f"Ошибка связи с панелью: {e}"
    return False, "Не удалось удалить конкретное устройство (попробуйте полную очистку)."


async def h1_reset_devices(panel_name: str) -> tuple[bool, str]:
    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    endpoints = [
        ("POST", f"{PANEL_URL}/clients/{panel_name}/reset-devices", {}),
        ("POST", f"{PANEL_URL}/clients/{panel_name}/devices/reset", {}),
        ("DELETE", f"{PANEL_URL}/clients/{panel_name}/devices", None),
        ("PATCH", f"{PANEL_URL}/clients/{panel_name}", {"reset_devices": True, "devices": []}),
    ]
    try:
        async with aiohttp.ClientSession() as session:
            for method, url, payload in endpoints:
                kwargs = {"headers": headers, "timeout": 10}
                if payload is not None:
                    kwargs["json"] = payload
                async with session.request(method, url, **kwargs) as resp:
                    if resp.status in (200, 204):
                        return True, "Все устройства успешно очищены!"
    except Exception as e:
        return False, f"Ошибка связи с панелью: {e}"
    return False, "Панель не подтвердила сброс устройств."


# ================= ПРОВЕРКА ПОДПИСКИ НА КАНАЛ И РЕФЕРАЛЬНЫЙ БОНУС =================
async def check_channel_subscription(bot: Bot, user_id: int) -> bool:
    if is_admin(user_id):
        return True
    try:
        member = await bot.get_chat_member(chat_id=REQUIRED_CHANNEL, user_id=user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception as e:
        logging.warning(f"Ошибка проверки подписки на {REQUIRED_CHANNEL}: {e}")
        return False


async def referral_bonus_target(user_id):
    """Prefer a current paid LTE subscription, not a trial or expired plan."""
    active = [s for s in get_user_subscriptions(user_id) if _is_sub_active(s["sub_end"])]
    active.sort(key=lambda s: (parse_date(s["sub_end"]), s["id"]), reverse=True)
    paid = [s for s in active if s["kind"] in ("paid", "claimed", "legacy")]
    for sub in paid:
        if (sub.get("bs_limit_gb") or 0) > 0:
            return sub, True
    unverified = False
    for sub in paid:
        if sub.get("bs_limit_gb") is not None:
            continue
        # Older paid plans may not have a quota stored locally.
        limit = panel_bs_limit(await h1_get_client_info(sub["panel_name"]))
        if limit is None:
            unverified = True
        elif limit > 0:
            return sub, True
    if unverified:
        raise RuntimeError("Не удалось определить наличие LTE у активной подписки")
    # The trial can have its own small LTE allowance; never extend it with a
    # no-LTE referral reward. Reuse an existing ordinary bonus, if possible.
    for sub in active:
        if sub["kind"] == "ref_day" and sub.get("bs_limit_gb") == 0:
            return sub, False
    return None, False


async def h1_extend_referral_subscription(sub, end):
    """Extend expiry only, preserving existing LTE membership, quota and limits."""
    headers = {"Authorization": f"Bearer {PANEL_API_KEY}", "Content-Type": "application/json",
               "Accept": "application/json"}
    name = quote(sub["panel_name"], safe="")
    expires = unix_utc(parse_date(end))
    try:
        async with aiohttp.ClientSession() as session:
            bases = await h1_fed_bases(session, headers)
            endpoints = []
            for i, base in enumerate(bases):
                endpoint = base + "/clients/" + name
                status, body = await h1_fed_request(session, "GET", endpoint, headers)
                if i > 0 and status == 404:
                    continue  # Older clients may not exist on a newly added location.
                if status != 200 or not h1_fed_same_client(body, sub["vpn_uuid"]):
                    return False
                current = h1_fed_client(body).get("expires_at")
                if isinstance(current, int) and current > expires:
                    return False  # Never shorten a client changed outside the bot.
                endpoints.append(endpoint)
            for endpoint in endpoints:
                await h1_fed_request(session, "PATCH", endpoint, headers, {"expires_at": expires})
                status, body = await h1_fed_request(session, "GET", endpoint, headers)
                if (status != 200 or not h1_fed_same_client(body, sub["vpn_uuid"])
                        or h1_fed_client(body).get("expires_at") != expires):
                    return False
            return bool(endpoints)
    except Exception as exc:
        logging.warning("H1 referral extension: %s", type(exc).__name__)
        return False


async def process_referral_signup_reward(bot, invited_user_id):
    user = get_user(invited_user_id)
    if not user or user["ref_rewarded"] or not user["referrer_id"]:
        return
    ref = user["referrer_id"]
    if ref == invited_user_id or not get_user(ref) or ref in PROCESSING_USERS:
        return
    PROCESSING_USERS.add(ref)
    try:
        try:
            sub, with_lte = await referral_bonus_target(ref)
            if sub:
                end = (parse_date(sub["sub_end"]) + timedelta(days=REFERRAL_DAYS)).isoformat()
                ok = await h1_extend_referral_subscription(sub, end)
            else:
                ok, url, key, name = await h1_create_client(
                    ref, REFERRAL_DAYS, TRIAL_DEVICES, 0, allow_bs=False, trial_lte=False
                )
        except Exception:
            logging.exception("Ошибка начисления бонуса за приглашение")
            ok = False
        if not ok:
            incident(ref, "Бонус за приглашение")
            await alert(bot, "error", ref, "Бонус за друга не выдан. Повтор при следующем запуске приглашённым.")
            return
        with db_conn() as db:
            if not db.execute(
                "UPDATE users SET ref_rewarded=1 WHERE user_id=? AND ref_rewarded=0", (invited_user_id,)
            ).rowcount:
                return
            if sub:
                db.execute("UPDATE subscriptions SET sub_end=? WHERE id=?", (end, sub["id"]))
                db.execute("UPDATE users SET sub_end=? WHERE user_id=? AND vpn_key=?",
                           (end, ref, sub["sub_url"]))
                post(db, ref, 0, "ref_day", sub["id"])
            else:
                save_new_subscription(
                    ref, name, key, url, REFERRAL_DAYS, TRIAL_DEVICES, 0,
                    custom_title="🎁 Бонус за друга", source="ref_day", conn=db, bs_limit_gb=0
                )
        if with_lte:
            details = "Ваша подписка с LTE продлена; лимит LTE-трафика не изменён."
        elif sub:
            details = "Бонусная подписка без LTE продлена."
        else:
            details = "Создана отдельная бонусная подписка без LTE. Откройте «Мои подписки»."
        with suppress(Exception):
            await bot.send_message(ref, f"🎉 За приглашение друга начислено +{REFERRAL_DAYS} дня!\n{details}")
    finally:
        PROCESSING_USERS.discard(ref)


def is_maintenance_blocked(user_id: int) -> bool:
    if is_admin(user_id):
        return False
    return get_setting("maintenance_mode", "0") == "1"


def sub_gate_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📢 Подписаться на @TerrierVpn", url=REQUIRED_CHANNEL_URL)],
            [InlineKeyboardButton(text="✅ Я подписался", callback_data="check_sub")],
        ]
    )


def back_kb(target: str = "main_menu") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩️ Назад", callback_data=target)]])


# ================= FSM СОСТОЯНИЯ =================
class ExtraStates(StatesGroup):
    tariff = State()
    ad = State()
    promo = State()
    broadcast = State()
    mass = State()


class UserStates(StatesGroup):
    waiting_promo = State()
    waiting_stars_amount = State()
    waiting_fiat_amount = State()


class AdminStates(StatesGroup):
    waiting_balance_input = State()
    waiting_user_balance_delta = State()
    waiting_user_sub_days = State()
    waiting_new_promo = State()
    waiting_broadcast = State()
    waiting_new_admin = State()
    waiting_user_search = State()
    waiting_global_discount = State()
    waiting_mass_bonus = State()
    waiting_mass_extend_days = State()


# ================= ГЛАВНОЕ МЕНЮ =================
def main_menu_kb(user_id: int) -> InlineKeyboardMarkup:
    user = get_user(user_id)
    trial_enabled = get_setting("trial_enabled", "1") == "1"

    rows = []
    if trial_enabled and user and not user.get("trial_used"):
        rows.append([InlineKeyboardButton(text="🎁 Пробная подписка", callback_data="trial_menu")])
    rows.extend(
        [
            [InlineKeyboardButton(text="🚀 Купить подписку", callback_data="buy_menu")],
            [InlineKeyboardButton(text="🔐 Мои подписки", callback_data="my_subs")],
            [
                InlineKeyboardButton(text="💰 Пополнить", callback_data="topup_menu"),
                InlineKeyboardButton(text="🎟 Промокод", callback_data="promo_enter"),
            ],
            [InlineKeyboardButton(text="👥 Пригласить друга", callback_data="ref_menu")],
            [
                InlineKeyboardButton(text="📄 Документы", callback_data="docs_menu"),
                InlineKeyboardButton(text="ℹ️ О сервисе", callback_data="about_service"),
            ],
        ]
    )
    if is_admin(user_id):
        rows.append([InlineKeyboardButton(text="⚙️ Админ-панель", callback_data="admin_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _is_sub_active(sub_end_iso: str, now: Optional[datetime] = None) -> bool:
    try:
        return parse_date(sub_end_iso) > (now or utcnow())
    except ValueError:
        return False


async def send_main_menu(message: Message, user_id: int, fallback_name: str = "Пользователь"):
    if is_maintenance_blocked(user_id):
        await message.answer(
            "🛠 <b>В сервисе Terrier VPN сейчас проводятся плановые технические работы.</b>\n"
            "Уже запущенные VPN-подключения работают в штатном режиме. Попробуйте зайти чуть позже!"
        )
        return

    user = get_user(user_id) or {}
    balance = user.get("balance", 0)
    display_name = user.get("full_name") or fallback_name

    now = utcnow()
    subs = get_user_subscriptions(user_id)
    active_count = sum(1 for s in subs if _is_sub_active(s["sub_end"], now))

    text = (
        f"👤 <b>Профиль:</b>\n"
        f"<blockquote>📝 Имя: {escape(display_name)}\n"
        f"🆔 ID: <code>{user_id}</code>\n"
        f"💰 Баланс: {balance} ₽</blockquote>\n"
        f"🔑 Активных подписок: <b>{active_count}</b>"
    )
    await send_screen(message, "main_menu", text, reply_markup=main_menu_kb(user_id))


# RollyPay. Все суммы в таблице счетов хранятся в целых рублях.
RP_KEY = os.getenv("ROLLYPAY_API_KEY", "").strip()
RP_SECRET = os.getenv("ROLLYPAY_SIGNING_SECRET", "").strip()
RP_METHODS = {m.strip().lower() for m in os.getenv("ROLLYPAY_METHODS", "sbp,crypto").split(",")} & set(
    METHOD_NAMES
)
# У текущей кассы карты обслуживаются через СБП. Старые счета читаем с исходным методом.
if "card" in RP_METHODS:
    RP_METHODS.discard("card")
    RP_METHODS.add("sbp")
RP_TEST = os.getenv("ROLLYPAY_TEST", "0").strip() != "0"
RP_PATH = "/webhooks/rollypay"
RP_ENDPOINT = "https://rollypay.io/api/v1/payments"
RP_ACTIVE = ("creating", "created", "processing")
RP_REVERSED = ("refunded", "chargeback")


def rp_schema(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS rp_invoices (
            oid TEXT PRIMARY KEY, pid TEXT UNIQUE, uid INTEGER NOT NULL,
            method TEXT NOT NULL, rub INTEGER NOT NULL CHECK(rub>0), token TEXT,
            sandbox INTEGER NOT NULL, status TEXT NOT NULL, stamp TEXT NOT NULL,
            next_poll TEXT NOT NULL, link TEXT, outcome TEXT, needs_review INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS rp_queue ON rp_invoices(status,next_poll);
        CREATE INDEX IF NOT EXISTS rp_quote ON rp_invoices(token,uid);
        CREATE TABLE IF NOT EXISTS rp_notices (
            oid TEXT NOT NULL, kind TEXT NOT NULL, sent INTEGER DEFAULT 0,
            PRIMARY KEY(oid,kind)
        );
    """)


def rp_ready():
    return bool(RP_KEY and RP_SECRET)


def gateway_methods():
    # Новые платежи в подключённых методах RollyPay имеют приоритет.
    legacy = os.getenv("PLATEGA_METHODS", "" if RP_KEY or RP_SECRET else "sbp,card,crypto")
    selected = {v.strip().lower() for v in legacy.split(",")} if platega_ready() else set()
    if RP_KEY or RP_SECRET:
        selected -= RP_METHODS
    if rp_ready():
        selected |= RP_METHODS
        if "sbp" in RP_METHODS:
            selected.discard("card")
    return [k for k in METHOD_NAMES if k in selected]


def enabled_methods():
    return [
        k
        for k in METHOD_NAMES
        if checkout_method(k) == k
        and (
            k in gateway_methods()
            or (https_url(PAY_METHODS_INFO[k]["url"]) and not ((RP_KEY or RP_SECRET) and k in RP_METHODS))
        )
    ]


def checkout_method(method):
    if method == "card" and rp_ready() and "sbp" in RP_METHODS:
        return "sbp"
    return method


def checkout_label(method):
    if method == "sbp" and "card" not in enabled_methods():
        return "💳 Банковская карта / СБП"
    return METHOD_NAMES[method]


def payment_buttons(token=None):
    rows = []
    for m in enabled_methods():
        target = ("via:" + m + ":" + token) if token else "topup_method:" + m
        name = checkout_label(m) + (" · вручную" if m not in gateway_methods() else "")
        rows.append(btn(name, target))
    return rows


@router.callback_query(F.data.startswith("card_help:"))
async def card_help(call: CallbackQuery, state: FSMContext):
    """Старые сообщения с кнопкой карты теперь ведут в тот же сценарий СБП."""
    token = call.data.split(":", 1)[1]
    if token == "topup":
        return await cb_topup_method(call.model_copy(update={"data": "topup_method:sbp"}), state)
    return await direct_invoice(call.model_copy(update={"data": "via:sbp:" + token}))


class RollyError(Exception):
    pass


async def rp_api(method, pid=None, body=None):
    if not RP_KEY:
        raise RollyError("config")
    url = RP_ENDPOINT if pid is None else RP_ENDPOINT + "/" + quote(pid, safe="")
    headers = {"X-API-Key": RP_KEY, "X-Nonce": str(uuid.uuid4()), "Accept": "application/json"}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.request(method, url, json=body, headers=headers, allow_redirects=False) as response:
            if response.status not in (200, 201):
                raise RollyError(str(response.status))
            obj = await response.json(content_type=None, loads=lambda s: json.loads(s, parse_float=Decimal))
            if not isinstance(obj, dict):
                raise RollyError("bad response")
            return obj


def rp_matches(row, data, callback=False):
    if not row or data.get("order_id") != row["oid"]:
        return False
    pid = data.get("payment_id")
    if (
        not isinstance(pid, str)
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", pid)
        or (row["pid"] and pid != row["pid"])
    ):
        return False
    try:
        amount = Decimal(str(data.get("amount")))
        if not amount.is_finite() or amount != row["rub"]:
            return False
    except (InvalidOperation, ValueError, TypeError):
        return False
    if data.get("currency" if callback else "payment_currency") != "RUB":
        return False
    test = data.get("test", False)
    if type(test) is not bool or test != bool(row["sandbox"]):
        return False
    if (str(data.get("environment", "")).lower() == "sandbox") and not test:
        return False
    return True


def rp_notice(db, oid, event):
    db.execute("INSERT OR IGNORE INTO rp_notices(oid,kind) VALUES(?,?)", (oid, event))


def rp_apply(oid, data, callback=False):
    """Единый путь для вебхука, кнопки и фоновой сверки. В транзакции нет сетевых вызовов."""
    status = data.get("status")
    if status not in (*RP_ACTIVE[1:], "expired", "canceled", "paid", *RP_REVERSED):
        return "invalid"
    with db_conn() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM rp_invoices WHERE oid=?", (oid,)).fetchone()
        if not rp_matches(row, data, callback):
            return "invalid"
        old = row["status"]
        if old in RP_REVERSED or (old == "paid" and status not in RP_REVERSED):
            return old
        if old in ("expired", "canceled") and status in RP_ACTIVE:
            return old
        if old == "processing" and status == "created":
            return old
        uid, amount, pid, token = row["uid"], row["rub"], data["payment_id"], row["token"]
        if db.execute("SELECT 1 FROM rp_invoices WHERE pid=? AND oid!=?", (pid, oid)).fetchone():
            return "invalid"
        outcome = row["outcome"]
        review = 0
        if status == "paid":
            if row["sandbox"]:
                outcome = "test"
            else:
                # После истечения или отмены старый счёт не должен автоматически оплатить новый заказ.
                valid_order = (
                    token
                    and old not in ("expired", "canceled")
                    and db.execute(
                        "SELECT 1 FROM quotes WHERE token=? AND user_id=? AND gateway=? AND price=? AND state='invoice'",
                        (token, uid, row["method"], amount),
                    ).fetchone()
                )
                if not credit_payment(
                    db, uid, amount, row["method"], "rolly:" + pid, token if valid_order else None
                ):
                    raise RuntimeError("Нарушена привязка платежа к заказу")
                outcome = "order" if valid_order else "balance"
            rp_notice(db, oid, outcome)
        elif status in RP_REVERSED:
            if old == "paid" and not row["sandbox"]:
                current = db.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
                if outcome == "balance" and current and current[0] >= amount:
                    post(db, uid, -amount, "rp_return", receipt="rolly-return:" + pid)
                    outcome = "reversed"
                elif (
                    outcome == "order"
                    and db.execute(
                        "UPDATE quotes SET state='failed' WHERE token=? AND state='funded'", (token,)
                    ).rowcount
                ):
                    log_op(db, uid, -amount * 100, "rp_return", receipt="rolly-return:" + pid)
                    outcome = "reversed"
                else:
                    # Уже выданная услуга или потраченные деньги требуют сверки владельцем.
                    outcome = "review"
                    review = 1
                rp_notice(db, oid, outcome)
        elif status in ("expired", "canceled") and old in RP_ACTIVE and token:
            db.execute(
                "UPDATE quotes SET state='open',gateway=NULL WHERE token=? AND user_id=? AND state='invoice' AND gateway=?",
                (token, uid, row["method"]),
            )
        if status == "processing" and data.get("event_type") == "payment.underpaid":
            rp_notice(db, oid, "partial")
        delay = 20 if parse_date(row["stamp"]) > utcnow() - timedelta(hours=1) else 300
        db.execute(
            """UPDATE rp_invoices SET pid=?,status=?,outcome=?,needs_review=?,next_poll=?,
                   link=CASE WHEN ? IN ('created','processing') THEN link ELSE NULL END WHERE oid=?""",
            (pid, status, outcome, review, (utcnow() + timedelta(seconds=delay)).isoformat(), status, oid),
        )
        return status


async def rp_webhook(request):
    raw = await request.read()
    ts = request.headers.get("X-Timestamp", "")
    sig = request.headers.get("X-Signature", "")
    if not RP_SECRET or not re.fullmatch(r"[0-9]{10,11}", ts) or abs(time.time() - int(ts)) > 300:
        return web.Response(status=403)
    expected = hmac.new(RP_SECRET.encode(), ts.encode() + b"." + raw, "sha256").hexdigest()
    if not re.fullmatch("[0-9a-fA-F]{64}", sig) or not hmac.compare_digest(expected, sig.lower()):
        return web.Response(status=403)
    try:
        obj = json.loads(raw, parse_float=Decimal)
    except (ValueError, UnicodeDecodeError):
        return web.Response(status=400)
    if not isinstance(obj, dict):
        return web.Response(status=400)
    event = obj.get("event_type")
    statuses = {
        "payment." + s: s
        for s in ("created", "paid", "expired", "canceled", "refunded", "chargeback", "processing")
    }
    statuses.update({"payment.underpaid": "processing", "refund_request.completed": "refunded"})
    if not isinstance(event, str) or event not in statuses:
        return web.Response(status=204)
    if (
        type(obj.get("test")) is not bool
        or obj.get("status") != statuses[event]
        or (request.headers.get("X-Test-Mode", "").lower() == "true" and obj.get("test") is not True)
    ):
        return web.Response(status=400)
    oid = obj.get("order_id")
    if not isinstance(oid, str) or not re.fullmatch(r"tv_[a-f0-9]{32}", oid):
        return web.Response(status=204)
    if not one("SELECT 1 FROM rp_invoices WHERE oid=?", (oid,)):
        return web.Response(status=404)
    result = rp_apply(oid, obj, callback=True)
    if result == "invalid":
        logging.warning("RollyPay: не совпадают данные по %s", oid)
        return web.Response(status=400)
    if obj.get("test"):
        logging.info("RollyPay sandbox webhook OK · %s · %s", oid, result)
    return web.Response(text="OK")


async def rp_health(request):
    return web.Response(text="ok")


def rp_app():
    app = web.Application(client_max_size=128 * 1024)
    app.router.add_post(RP_PATH, rp_webhook)
    app.router.add_get("/healthz", rp_health)
    return app


async def rp_start():
    if RP_KEY and RP_SECRET and RP_TEST:
        logging.warning("RollyPay работает в тестовом режиме. Баланс не пополняется.")
    if not RP_SECRET:
        if RP_KEY:
            logging.warning("Нет ROLLYPAY_SIGNING_SECRET. Создание счетов RollyPay отключено.")
        return None
    port = int(os.getenv("ROLLYPAY_PORT") or os.getenv("PORT") or "8080")
    runner = web.AppRunner(rp_app(), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except Exception:
        await runner.cleanup()
        raise
    if rp_ready() and not RP_TEST:
        logging.info("RollyPay — реальные платежи")
    logging.info("RollyPay: порт %d, путь %s", port, RP_PATH)
    return runner


async def rp_show(message, row):
    if not row["link"]:
        return await message.answer("Счёт уже обрабатывается. Проверьте историю платежей.")
    extra = "Покупка оформится автоматически." if row["token"] else "Оплата поступит на ваш баланс в боте."
    if row["method"] == "sbp":
        extra = "Оплата через СБП в приложении банка. Вводить номер карты не нужно.\n" + extra
    if row["sandbox"]:
        extra = "ТЕСТ. Деньги и подписка не начисляются."
    text = (
        f"🧾 <b>{'Покупка' if row['token'] else 'Пополнение'} · {row['rub']} ₽</b>\n{extra}"
    )
    kb = keyboard(
            [
                [InlineKeyboardButton(text=METHOD_NAMES[row["method"]] + f" · {row['rub']} ₽", url=row["link"])],
                [btn("Проверить оплату", "rp:" + row["oid"])],
                [btn("↩️ В меню", "main_menu")],
            ]
    )
    if row["token"]:
        await send_screen(message, "buy", text, reply_markup=kb)
    else:
        await message.answer(text, reply_markup=kb)


async def rp_create(message, uid, amount, method, token=None):
    if not rp_ready() or method not in RP_METHODS or (RP_TEST and (uid != OWNER_ID or token)):
        if token:
            reset_checkout(token)
        return await message.answer("Касса в тестовом режиме. Владелец может проверить её через «Пополнить».")
    oid = "tv_" + uuid.uuid4().hex
    now = utcnow()
    body = {
        "amount": f"{amount:.2f}",
        "order_id": oid,
        "payment_currency": "RUB",
        "payment_method": method,
        "description": "Terrier VPN · " + ("подписка" if token else "пополнение баланса"),
    }
    if RP_TEST:
        body["test"] = True
    change(
        """INSERT INTO rp_invoices(oid,uid,method,rub,token,sandbox,status,stamp,next_poll)
              VALUES(?,?,?,?,?,?,'creating',?,?)""",
        (
            oid,
            uid,
            method,
            amount,
            token,
            int(RP_TEST),
            now.isoformat(),
            (now + timedelta(seconds=15)).isoformat(),
        ),
    )
    try:
        data = await rp_api("POST", body=body)
        row = one("SELECT * FROM rp_invoices WHERE oid=?", (oid,))
        if not rp_matches(row, data) or not isinstance(data.get("pay_url"), str) or not https_url(data["pay_url"]):
            raise RollyError("unexpected invoice")
        if rp_apply(oid, data) == "invalid":
            raise RollyError("invalid invoice")
        change(
            "UPDATE rp_invoices SET link=? WHERE oid=? AND status IN ('created','processing')",
            (data["pay_url"], oid),
        )
    except (RollyError, aiohttp.ClientError, asyncio.TimeoutError, TypeError, ValueError, sqlite3.Error) as exc:
        logging.warning("RollyPay: создание %s · %s", oid, type(exc).__name__)
        if change("UPDATE rp_invoices SET status='canceled' WHERE oid=? AND status='creating'", (oid,)) and token:
            reset_checkout(token)
        await alert(
            message.bot,
            "error",
            uid,
            f"Не удалось получить счёт RollyPay · {oid} · {str(exc) if isinstance(exc, RollyError) else type(exc).__name__}",
        )
        return await message.answer(
            "Не удалось получить ссылку. Проверьте статус перед повторной оплатой.",
            reply_markup=back_kb("main_menu"),
        )
    await rp_show(message, one("SELECT * FROM rp_invoices WHERE oid=?", (oid,)))


async def rp_refresh(oid, uid=None):
    row = one("SELECT * FROM rp_invoices WHERE oid=?", (oid,))
    if not row or (uid is not None and row["uid"] != uid):
        return "unknown"
    if row["status"] in RP_REVERSED or (row["status"] == "paid" and uid is None) or not row["pid"]:
        return row["status"]
    change("UPDATE rp_invoices SET next_poll=? WHERE oid=?", ((utcnow() + timedelta(seconds=60)).isoformat(), oid))
    try:
        data = await rp_api("GET", pid=row["pid"])
        result = rp_apply(oid, data)
        if result == "invalid":
            logging.warning("RollyPay: не совпадают данные при сверке %s", oid)
        return result
    except (RollyError, aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return row["status"] if row["status"] == "paid" else "retry"


@router.callback_query(F.data.startswith("rp:"))
async def rp_check(call: CallbackQuery):
    await call.answer()
    oid = call.data[3:]
    uid = call.from_user.id
    status = await rp_refresh(oid, uid)
    text = {
        "created": "Ожидаем оплату.",
        "processing": "Платёж в обработке.",
        "expired": "Срок счёта истёк.",
        "canceled": "Счёт отменён.",
        "retry": "Нет ответа от кассы. Проверка повторится.",
        "chargeback": "Платёж отозван. /paysupport",
        "refunded": "Оформлен возврат. /paysupport",
    }.get(status, "Платёж не подтверждён. /paysupport")
    if status == "paid":
        row = one("SELECT * FROM rp_invoices WHERE oid=? AND uid=?", (oid, uid))
        text = {
            "balance": f"✅ Зачислено {row['rub']} ₽. Баланс {get_user(uid)['balance']:.2f} ₽.",
            "order": "✅ Платёж подтверждён. Проверьте подписки или подарки.",
            "test": "Тест подтверждён. Баланс не изменён.",
        }.get(row["outcome"], "Платёж получен.")
        if row["outcome"] == "order":
            q = one("SELECT state FROM quotes WHERE token=? AND user_id=?", (row["token"], uid))
            if q and q[0] in ("reserved", "funded"):
                text = "Оплата получена. Заказ в обработке, повторно платить не нужно."
    await call.message.answer(text)


async def rp_notify(bot):
    for row in many("""SELECT n.kind,i.* FROM rp_notices n JOIN rp_invoices i USING(oid)
                          WHERE n.sent=0 ORDER BY n.rowid LIMIT 20"""):
        uid, oid, kind = row["uid"], row["oid"], row["kind"]
        if kind == "balance" and row["status"] == "paid":
            await payment_notice(bot, uid, row["rub"], "RollyPay")
        elif kind == "order" and row["status"] == "paid":
            await finish_external(bot, uid, row["token"])
        elif kind == "test":
            await tell(bot, uid, "✅ Тестовый платёж RollyPay принят. Баланс не менялся.")
        elif kind == "partial" and row["status"] == "processing":
            await tell(bot, uid, "Получена часть суммы. Откройте прежний счёт, чтобы проверить остаток к оплате.")
        elif kind in ("review", "reversed"):
            await alert(
                bot,
                "error",
                uid,
                f"Возврат RollyPay · {oid} · {row['rub']} ₽. "
                + ("Требуется ручная сверка." if kind == "review" else "Сумма учтена."),
            )
            await tell(bot, uid, "Касса сообщила о возврате или отзыве оплаты. /paysupport")
        change("UPDATE rp_notices SET sent=1 WHERE oid=? AND kind=?", (oid, kind))


async def rp_loop(bot):
    while True:
        try:
            await rp_notify(bot)
            if RP_KEY:
                due = many(
                    """SELECT oid FROM rp_invoices WHERE status IN ('created','processing') AND pid IS NOT NULL
                      AND next_poll<=? ORDER BY next_poll LIMIT 10""",
                    (utcnow().isoformat(),),
                )
                for row in due:
                    await rp_refresh(row[0])
                    await rp_notify(bot)
                    await asyncio.sleep(0.2)
        except Exception as exc:
            logging.warning("RollyPay: сбой фоновой сверки · %s", type(exc).__name__)
        await asyncio.sleep(3)


def method_matches(name, method):
    names = {
        "sbp": ("SBPQR", "SBP"),
        "card": ("CARD", "CARDS", "BANKCARD", "CARDRUB", "CARD_RUB", "RUBCARD"),
        "crypto": ("CRYPTO", "CRYPTOCURRENCY", "CRYPTOTRANSFER"),
    }
    return str(name).upper() in (*names[method], str(METHOD_CODES[method]))


def open_quote(uid, token):
    return one(
        "SELECT * FROM quotes WHERE token=? AND user_id=? AND state='open' AND until>?",
        (token, uid, utcnow().isoformat()),
    )


def reset_checkout(token):
    change("UPDATE quotes SET state='open',gateway=NULL WHERE token=? AND state='invoice'", (token,))


async def resume_cart(bot, uid):
    user = get_user(uid)
    if user and user["cart"] and (q := open_quote(uid, user["cart"])) and current_quote(q):
        await tell(
            bot,
            uid,
            "🛒 Вернуться к выбранной подписке?",
            reply_markup=keyboard([[btn("Продолжить покупку", "choose:" + user["cart"])]]),
        )


async def invoice_screen(message, tid, url, amount, method, token):
    rows = [
        [InlineKeyboardButton(text=f"{METHOD_NAMES[method]} · {amount} ₽", url=url)],
        [btn("Проверить оплату", "sbp_check:" + tid)],
        [btn("↩️ В меню", "main_menu")],
    ]
    text = (
        "После подтверждения заказ оформится автоматически."
        if token
        else "После подтверждения деньги зачислятся на баланс."
    )
    caption = f"🧾 <b>Счёт на {amount} ₽</b>\n{text}"
    if token:
        await send_screen(message, "buy", caption, reply_markup=keyboard(rows))
    else:
        await message.answer(caption, reply_markup=keyboard(rows))


@router.callback_query(F.data.startswith("via:"))
async def direct_invoice(call: CallbackQuery):
    _, method, token = call.data.split(":")
    method = checkout_method(method)
    uid = call.from_user.id
    if method not in ["stars", *enabled_methods()]:
        return await call.answer("Метод недоступен", show_alert=True)
    if not await check_channel_subscription(call.bot, uid):
        return await call.answer("Сначала подпишитесь на канал.", show_alert=True)
    q = open_quote(uid, token)
    if not q:
        pending = one(
            "SELECT * FROM rp_invoices WHERE token=? AND uid=? AND status IN ('created','processing')",
            (token, uid),
        )
        if pending:
            await call.answer()
            return await rp_show(call.message, pending)
        prev = one("SELECT * FROM sbp WHERE order_token=? AND user_id=? AND status='PENDING'", (token, uid))
        if prev:
            await call.answer()
            return await invoice_screen(
                call.message, prev["id"], prev["link"], prev["amount"], prev["method"], token
            )
        return await call.answer("Счёт уже выставлен или устарел.", show_alert=True)
    if not current_quote(q):
        return await call.answer("Тариф изменился. Выберите его заново.", show_alert=True)
    await call.answer()
    amount = q["price"]
    if method != "stars" and method not in gateway_methods():
        ref = uuid.uuid4().hex[:12]
        change("INSERT INTO requests VALUES(?,?,?,?,?)", (ref, uid, method, amount, utcnow().isoformat()))
        await alert(call.bot, "money", uid, f"Заявка {method} #{ref} на {amount} ₽. Требуется сверка.")
        return await send_screen(
            call.message, "buy",
            f"Заявка #{ref} · {amount} ₽. После оплаты отправьте номер в @Terriervpnhelp. "
            "После ручного пополнения вернитесь к заказу и оплатите с баланса.",
            reply_markup=keyboard(
                [
                    [InlineKeyboardButton(text=METHOD_NAMES[method], url=PAY_METHODS_INFO[method]["url"])],
                    [btn("Вернуться к заказу", "choose:" + token)],
                ]
            ),
        )
    if not change("UPDATE quotes SET state='invoice',gateway=? WHERE token=? AND state='open'", (method, token)):
        return
    if method != "stars":
        return await create_sbp(call.message, amount, method, token, uid)
    try:
        await call.message.answer_invoice(
            title="Terrier VPN · " + LABELS[q["kind"]],
            description=f"{snapshot(q)['days']} дн. · {amount} ⭐",
            payload="direct:" + token,
            currency="XTR",
            provider_token="",
            prices=[LabeledPrice(label="Terrier VPN", amount=amount)],
        )
    except Exception:
        reset_checkout(token)
        await call.message.answer("Не удалось отправить счёт. Повторите выбор способа оплаты.")


def valid_direct(p, uid, paid=False):
    q = one("SELECT * FROM quotes WHERE user_id=? AND token=? AND gateway='stars'", (uid, p.invoice_payload[7:]))
    return bool(
        q
        and p.currency == "XTR"
        and p.total_amount == q["price"]
        and (paid or (q["state"] == "invoice" and q["until"] > utcnow().isoformat()))
    )


async def direct_stars(message):
    p = message.successful_payment
    uid = message.from_user.id
    token = p.invoice_payload[7:]
    if not p.telegram_payment_charge_id or not valid_direct(p, uid, True):
        return await alert(message.bot, "error", uid, "Требуется сверка платежа Stars")
    receipt = "stars:" + p.telegram_payment_charge_id
    with db_conn() as db:
        db.execute("BEGIN IMMEDIATE")
        if not credit_payment(db, uid, p.total_amount, "stars", receipt, token):
            return
    await finish_external(message.bot, uid, token)


def credit_payment(db, uid, amount, method, receipt, token):
    if not post(db, uid, amount, method, receipt=receipt):
        return False
    if (
        token
        and db.execute(
            """UPDATE quotes SET state='funded' WHERE user_id=? AND token=? AND gateway=?
            AND price=? AND state='invoice'""",
            (uid, token, method, amount),
        ).rowcount
    ):
        db.execute("UPDATE users SET balance=ROUND(balance-?,2) WHERE user_id=?", (amount, uid))
    return True


async def finish_external(bot, uid, token):
    if uid in PROCESSING_USERS:
        return
    q = one("SELECT * FROM quotes WHERE token=? AND user_id=? AND state='funded'", (token, uid))
    if not q or one("SELECT 1 FROM quotes WHERE user_id=? AND state='reserved'", (uid,)):
        return
    if not change("UPDATE quotes SET state='reserved' WHERE token=? AND state='funded'", (token,)):
        return
    PROCESSING_USERS.add(uid)
    try:
        if blocked(uid) or (q["sub_id"] and not owned(uid, q["sub_id"])):
            released = release_order(q)
            return await tell(
                bot,
                uid,
                "Заказ недоступен. Деньги зачислены на баланс. /paysupport"
                if released
                else "Оплата отозвана или уже обработана. /paysupport",
            )
        await run_order(bot, dict(q))
    finally:
        PROCESSING_USERS.discard(uid)


def stars_valid(p, uid):
    if p.invoice_payload.startswith("direct:"):
        return valid_direct(p, uid)
    return (
        p.currency == "XTR"
        and 3 <= p.total_amount <= 25000
        and (p.invoice_payload == f"stars_topup:{uid}:{p.total_amount}")
    )


@router.pre_checkout_query()
async def on_pre_checkout_query(pre_checkout_query: PreCheckoutQuery):
    q = pre_checkout_query
    if blocked(q.from_user.id):
        return await q.answer(ok=False, error_message="Оплата недоступна.")
    if stars_valid(q, q.from_user.id) and get_user(q.from_user.id):
        await q.answer(ok=True)
    else:
        await q.answer(ok=False, error_message="Счёт не совпадает. Запросите новый в личном чате.")


@router.message(F.successful_payment)
async def on_successful_payment(message: Message):
    p, uid = message.successful_payment, message.from_user.id
    if p.invoice_payload.startswith("direct:"):
        return await direct_stars(message)
    if not stars_valid(p, uid) or not p.telegram_payment_charge_id or not get_user(uid):
        await alert(message.bot, "error", uid, "Платёж Stars требует ручной сверки")
        await message.answer("Платёж требует проверки. Обратитесь в /paysupport.")
        return
    with db_conn() as db:
        db.execute("BEGIN IMMEDIATE")
        if not post(db, uid, p.total_amount, "stars", receipt="stars:" + p.telegram_payment_charge_id):
            return
    await payment_notice(message.bot, uid, p.total_amount, "Stars")


@router.message(Command("paysupport"))
async def pay_support(message: Message):
    await message.answer(
        "Поддержка по оплате",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🆘 Поддержка", url=SUPPORT_URL)]]
        ),
    )


async def payment_notice(bot, uid, amount, source):
    await resume_cart(bot, uid)
    await alert(bot, "money", uid, f"Зачислено {amount} ₽ · {source}")
    with suppress(Exception):
        await bot.send_message(
            uid,
            f"✅ Зачислено <b>{amount} ₽</b> · {source}\n💳 Баланс: <b>{get_user(uid)['balance']:.2f} ₽</b>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🚀 Купить подписку", callback_data="buy_menu")],
                    [InlineKeyboardButton(text="🏠 В главное меню", callback_data="main_menu")],
                ]
            ),
        )


def platega_ready():
    return bool(PLATEGA_MERCHANT_ID and PLATEGA_SECRET)


async def platega(method, path, body=None):
    if not platega_ready():
        raise ValueError("Нет настроек Platega")
    headers = {"X-MerchantId": PLATEGA_MERCHANT_ID, "X-Secret": PLATEGA_SECRET}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
        async with session.request(
            method, PLATEGA_API + path, json=body, headers=headers, allow_redirects=False
        ) as response:
            data = await response.json(content_type=None)
            if not isinstance(data, dict) or response.status not in (200, 201):
                logging.warning(
                    "Platega HTTP %s, trace=%s",
                    response.status,
                    data.get("traceId") if isinstance(data, dict) else "-",
                )
                raise ValueError("Ошибка запроса Platega")
            return data


async def create_sbp(message, amount, method="sbp", token=None, buyer=None):
    uid = buyer or message.from_user.id
    if rp_ready() and method in RP_METHODS:
        return await rp_create(message, uid, amount, method, token)
    payload = uuid.uuid4().hex
    try:
        back = "https://t.me/" + (await message.bot.get_me()).username
        response = await platega(
            "POST",
            "/transaction/process",
            {
                "paymentMethod": METHOD_CODES[method],
                "paymentDetails": {"amount": amount, "currency": "RUB"},
                "description": "Terrier VPN · подписка" if token else "Terrier VPN · пополнение баланса",
                "payload": payload,
                "return": back,
                "failedUrl": back,
                "metadata": {"userId": str(uid), "user_email": f"{uid}@telegram.org"},
            },
        )
        tid = str(uuid.UUID(response["transactionId"]))
        url = response["redirect"]
        if not https_url(url) or response.get("status") not in {"PENDING", "CONFIRMED"}:
            raise ValueError("Недоступная форма")
        now = utcnow().isoformat()
        with db_conn() as db:
            db.execute(
                "INSERT INTO sbp(id,user_id,amount,payload,stamp,status,next_check,method,order_token,link) VALUES (?,?,?,?,?,'PENDING',?,?,?,?)",
                (tid, uid, amount, payload, now, now, method, token, url),
            )
    except Exception as exc:
        if token:
            reset_checkout(token)
        logging.warning("Platega create: %s", type(exc).__name__)
        await alert(message.bot, "error", uid, "Не удалось сформировать счёт")
        await message.answer("Не удалось получить счёт. Попробуйте позже.", reply_markup=back_kb("topup_menu"))
        return
    await invoice_screen(message, tid, url, amount, method, token)


async def reconcile_sbp(bot, tid, uid=None):
    with db_conn() as db:
        row = db.execute("SELECT * FROM sbp WHERE id=?", (tid,)).fetchone()
        if not row or (uid is not None and row["user_id"] != uid):
            return "Счёт не найден"
        if row["status"] != "PENDING":
            return row["status"]
        now = utcnow()
        age = now - parse_date(row["stamp"])
        interval = 20 if age < timedelta(hours=1) else (600 if age < timedelta(days=1) else 21600)
        db.execute(
            "UPDATE sbp SET next_check=? WHERE id=?", ((now + timedelta(seconds=interval)).isoformat(), tid)
        )
    uid, amount = row["user_id"], row["amount"]
    try:
        data = await platega("GET", "/transaction/" + tid)
        status = data["status"]
        if str(uuid.UUID(data["id"])) != tid:
            return "REVIEW"
        if status == "PENDING":
            return status
        if status == "CONFIRMED":
            details = data.get("paymentDetails") or {}
            merchant = data.get("merchantId") or data.get("mechantId")
            if not (
                isinstance(details, dict)
                and details.get("currency") == "RUB"
                and Decimal(str(details.get("amount", -1))) == amount
                and data.get("payload") == row["payload"]
                and str(merchant).lower() == PLATEGA_MERCHANT_ID.lower()
                and method_matches(data.get("paymentMethod"), row["method"])
            ):
                status = "REVIEW"
        elif status not in {"CANCELED", "CANCELLED", "EXPIRED", "CHARGEBACKED", "DISPUTED", "PARTIALLY_REFUNDED"}:
            return "PENDING"
    except (
        aiohttp.ClientError,
        asyncio.TimeoutError,
        ValueError,
        KeyError,
        TypeError,
        InvalidOperation,
        AttributeError,
    ):
        logging.warning("Не удалось проверить статус оплаты %s", tid)
        return "RETRY"
    with db_conn() as db:
        if not db.execute("UPDATE sbp SET status=? WHERE id=? AND status='PENDING'", (status, tid)).rowcount:
            return db.execute("SELECT status FROM sbp WHERE id=?", (tid,)).fetchone()[0]
        if status == "CONFIRMED":
            credit_payment(db, uid, amount, row["method"], "sbp:" + tid, row["order_token"])
        elif row["order_token"] and status in {"CANCELED", "CANCELLED", "EXPIRED"}:
            db.execute("UPDATE quotes SET state='open' WHERE token=? AND state='invoice'", (row["order_token"],))
    if status == "CONFIRMED":
        if row["order_token"]:
            await finish_external(bot, uid, row["order_token"])
        else:
            await payment_notice(bot, uid, amount, METHOD_NAMES[row["method"]])
    elif status not in {"CANCELED", "CANCELLED", "EXPIRED"}:
        await alert(bot, "error", uid, f"Проверьте платёж <code>{tid}</code> · {status}")
    return status


@router.callback_query(F.data.startswith("sbp_check:"))
async def check_sbp(call: CallbackQuery):
    await call.answer()
    status = await reconcile_sbp(call.bot, call.data.split(":", 1)[1], call.from_user.id)
    text = {
        "PENDING": "Ожидаем оплату.",
        "RETRY": "Сервис недоступен. Проверка повторится.",
        "CONFIRMED": "✅ Оплата подтверждена.",
        "CANCELED": "Счёт отменён.",
        "EXPIRED": "Срок счёта истёк.",
    }.get(status, "Зачисление не подтверждено. /paysupport")
    await call.message.answer(text)


async def sbp_loop(bot):
    while True:
        try:
            if platega_ready():
                with db_conn() as db:
                    rows = db.execute(
                        "SELECT id FROM sbp WHERE status='PENDING' AND next_check<=? ORDER BY next_check LIMIT 40",
                        (utcnow().isoformat(),),
                    ).fetchall()
                for row in rows:
                    await reconcile_sbp(bot, row[0])
                    await asyncio.sleep(0.2)
        except Exception:
            logging.exception("Сбой проверки Platega")
        await asyncio.sleep(10)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    args = message.text.split(maxsplit=1)
    ref_id = int(args[1]) if len(args) > 1 and re.fullmatch(r"[0-9]{1,18}", args[1]) else None

    created = ensure_user(
        user_id=message.from_user.id,
        username=message.from_user.username or "",
        full_name=message.from_user.full_name or "",
        referrer_id=ref_id,
    )

    with db_conn() as conn:
        conn.execute(
            "UPDATE users SET starts=starts+1, last_seen=?, last_action='Запуск /start' WHERE user_id=?",
            (utcnow().isoformat(), message.from_user.id),
        )
    arg = args[1] if len(args) > 1 else ""
    if arg.startswith("ad_") and created:
        with db_conn() as db:
            db.execute(
                "UPDATE users SET campaign=? WHERE user_id=? AND EXISTS(SELECT 1 FROM campaigns WHERE token=?)",
                (arg[3:], message.from_user.id, arg[3:]),
            )
    if re.fullmatch(r"gift_[a-f0-9]{32}", arg):
        await state.update_data(gift=arg[5:])
    if created:
        await alert(message.bot, "join", message.from_user.id, "Новый участник")

    if not await check_channel_subscription(message.bot, message.from_user.id):
        await message.answer(
            "👋 <b>Для доступа к Terrier VPN подпишитесь на наш официальный канал!</b>\n\n"
            "После подписки нажмите кнопку <b>«✅ Я подписался»</b>.",
            reply_markup=sub_gate_kb(),
        )
        return

    await process_referral_signup_reward(message.bot, message.from_user.id)
    if arg.startswith("gift_"):
        await state.clear()
        return await gift_prompt(message, message.from_user.id, arg[5:])
    await send_main_menu(message, message.from_user.id, message.from_user.full_name or "Пользователь")


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(call: CallbackQuery, state: FSMContext):
    if await check_channel_subscription(call.bot, call.from_user.id):
        await call.answer("✅ Подписка подтверждена!")
        await process_referral_signup_reward(call.bot, call.from_user.id)
        try:
            await call.message.delete()
        except Exception:
            pass
        gift = (await state.get_data()).get("gift")
        if gift:
            await state.clear()
            return await gift_prompt(call.message, call.from_user.id, gift)
        await send_main_menu(call.message, call.from_user.id, call.from_user.full_name or "Пользователь")
    else:
        await call.answer("❌ Вы ещё не подписались на @TerrierVpn!", show_alert=True)


@router.callback_query(F.data == "main_menu")
async def cb_main_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    if not await check_channel_subscription(call.bot, call.from_user.id):
        await call.answer("❌ Сначала подпишитесь на канал @TerrierVpn!", show_alert=True)
        return
    try:
        await call.message.delete()
    except Exception:
        pass
    await send_main_menu(call.message, call.from_user.id, call.from_user.full_name or "Пользователь")


# ================= ПРОБНАЯ ПОДПИСКА =================
def subscription_page_url(link: str, sub=None, info=None) -> str:
    if not https_url(link):
        return link
    url = "https://terriervpn.aclclouds.online/#sub=" + quote(link, safe="")
    if not sub:
        return url
    info = info or {}
    meta = {"title": str(sub["title"])[:120],
            "expire": unix_utc(parse_date(sub["sub_end"])),
            "as_of": unix_utc(utcnow())}
    if isinstance(info.get("expires_at"),int) and 0 <= info["expires_at"] < 253402300800:
        meta["expire"] = info["expires_at"]
    try:
        total = float(info.get("traffic_limit_gb",sub["traffic_limit_gb"]))
        if 0 <= total <= 1000000:
            meta["total"] = round(total*1024**3)
    except (ValueError,TypeError,OverflowError):
        pass
    try:
        used = info.get("traffic_used_bytes")
        if used is None and info.get("traffic_used_gb") is not None:
            used = float(info["traffic_used_gb"])*1024**3
        if used is not None and 0 <= float(used) < 2**53:
            meta["used"] = round(float(used))
    except (ValueError,TypeError,OverflowError):
        pass
    if isinstance(info.get("enable"),bool):
        meta["enabled"]=info["enable"]
    return url + "&meta=" + quote(json.dumps(meta,ensure_ascii=False,separators=(",",":")),safe="")


async def post_purchase_kb(sub_url: str, sub_id: int) -> InlineKeyboardMarkup:
    rows = []
    sub = get_subscription_by_id(sub_id)
    info = await h1_get_client_info(sub["panel_name"]) if sub else None
    if sub_url.startswith("http"):
        rows.append([InlineKeyboardButton(text="🔗 Подключиться", url=subscription_page_url(sub_url,sub,info))])
    rows.append([InlineKeyboardButton(text="🔐 Открыть подписку", callback_data=f"sub_view:{sub_id}")])
    rows.append([InlineKeyboardButton(text="В меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "trial_menu")
async def cb_trial_menu(call: CallbackQuery):
    uid = call.from_user.id
    if is_maintenance_blocked(uid):
        await call.answer("🛠 Идут технические работы.", show_alert=True)
        return
    if get_setting("trial_enabled", "1") != "1":
        await call.answer("⚠️ Выдача пробных подписок временно отключена.", show_alert=True)
        return
    if not await check_channel_subscription(call.bot, uid):
        await call.answer("❌ Сначала подпишитесь на канал @TerrierVpn!", show_alert=True)
        return

    user = get_user(uid)
    if user and user.get("trial_used"):
        await call.answer("❌ Вы уже использовали пробную подписку!", show_alert=True)
        return

    try:
        await call.message.delete()
    except Exception:
        pass

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Активировать пробную подписку", callback_data="get_trial")],
            [InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")],
        ]
    )
    await send_screen(
        call.message,
        "trial",
        f"🎁 <b>Пробная подписка Terrier VPN</b>\n\n"
        f"• Срок действия: <b>{TRIAL_DAYS} дня</b>\n"
        f"• Трафик: <b>{TRIAL_GB} ГБ</b>\n"
        f"• Лимит устройств: <b>{TRIAL_DEVICES}</b>\n"
        f"• LTE-подписка: <b>{TRIAL_LTE_MB} МБ</b>\n"
        f"• Стоимость: <b>Бесплатно (0₽)</b>\n\n"
        f"Нажмите кнопку ниже для активации:",
        reply_markup=kb,
    )


@router.callback_query(F.data == "get_trial")
async def cb_get_trial(call: CallbackQuery):
    uid = call.from_user.id
    if is_maintenance_blocked(uid):
        await call.answer("🛠 Идут технические работы.", show_alert=True)
        return
    if get_setting("trial_enabled", "1") != "1":
        await call.answer("⚠️ Выдача пробных подписок временно отключена.", show_alert=True)
        return
    if not await check_channel_subscription(call.bot, uid):
        await call.answer("❌ Сначала подпишитесь на канал @TerrierVpn!", show_alert=True)
        return
    if uid in PROCESSING_USERS:
        await call.answer("⏳ Запрос уже обрабатывается...", show_alert=False)
        return

    PROCESSING_USERS.add(uid)
    try:
        user = get_user(uid)
        if user and user.get("trial_used"):
            await call.answer("❌ Вы уже использовали пробную подписку!", show_alert=True)
            return

        await call.answer("⏳ Создаём пробную подписку...")
        ok, res_or_err, vpn_uuid, panel_name = await h1_create_client(
            user_id=uid,
            days=TRIAL_DAYS,
            device_limit=TRIAL_DEVICES,
            traffic_limit_gb=TRIAL_GB,
            trial_lte=True,
        )
        if not ok:
            incident(uid, "Ошибка выдачи пробной подписки")
            await alert(call.bot, "error", uid, "Панель не выдала пробную подписку")
            await call.message.answer(f"❌ {res_or_err}", reply_markup=back_kb("main_menu"))
            return

        sub = save_new_subscription(
            user_id=uid,
            panel_name=panel_name,
            vpn_uuid=vpn_uuid,
            sub_url=res_or_err,
            days=TRIAL_DAYS,
            device_limit=TRIAL_DEVICES,
            traffic_limit_gb=TRIAL_GB,
            mark_trial=True,
            bs_limit_gb=TRIAL_LTE_GB,
        )

        await alert(call.bot, "trial", uid, "Активирован пробный период")
        try:
            await call.message.delete()
        except Exception:
            pass

        await call.message.answer(
            f"<blockquote>✅ Подписка на {TRIAL_DAYS} дн. создана!\n📶 LTE-подписка: {TRIAL_LTE_MB} МБ\n💰 Списано: 0₽</blockquote>",
            reply_markup=await post_purchase_kb(res_or_err, sub["id"]),
        )
    finally:
        PROCESSING_USERS.discard(uid)


# ================= ПОКУПКА ПОДПИСКИ =================
@router.callback_query(F.data == "buy_menu")
async def cb_buy_menu(call: CallbackQuery):
    uid = call.from_user.id

    if is_maintenance_blocked(uid):
        await call.answer("🛠 Идут технические работы.", show_alert=True)
        return
    if not await check_channel_subscription(call.bot, uid):
        await call.answer("❌ Сначала подпишитесь на канал @TerrierVpn!", show_alert=True)
        return

    await call.answer()
    rows = []
    for key,t in TARIFFS.items():
        price,_ = get_tariff_price(t["price"],uid)
        rows.append([btn(f"{t['title']} — {price} ₽",f"plan:buy:{key}")])
    cart = get_user(uid)["cart"]
    if cart and (cart_quote := open_quote(uid, cart)) and current_quote(cart_quote):
        rows.append([btn("🛒 Продолжить покупку", "choose:" + cart)])
    rows.append([btn("💰 Пополнить баланс", "topup_menu")])
    rows.append([btn("↩️ Назад", "main_menu")])
    with suppress(TelegramBadRequest):
        await call.message.delete()
    await send_screen(call.message, "buy", "🚀 <b>Купить подписку</b>\n\n" + PAID_DESCRIPTION + f"\n\nБаланс {get_user(uid)['balance']:.2f} ₽", reply_markup=keyboard(rows))


@router.callback_query(F.data.startswith("plans:"))
async def plans(call: CallbackQuery):
    await call.answer()
    kind = call.data.split(":")[1]
    if kind != "buy":
        return
    uid = call.from_user.id
    rows = []
    for key, t in TARIFFS.items():
        price, disc = get_tariff_price(t["price"], uid)
        rows.append([btn(f"{t['title']} — {price} ₽", f"plan:{kind}:{key}")])
    rows.extend([[btn("💰 Пополнить баланс", "topup_menu")], [btn("↩️ Назад", "buy_menu")]])
    txt = (
        "🎁 <b>Подарок другу</b>\nСрок начнётся после активации одноразовой ссылки."
        if kind == "present"
        else "🚀 <b>Выберите тариф</b>\n\n" + PAID_DESCRIPTION
    )
    if disc:
        txt += f"\n🏷 Скидка {disc}% уже учтена."
    await screen(call, txt + f"\nБаланс {get_user(uid)['balance']:.2f} ₽", rows, image_key="buy")


@router.callback_query(
    F.data.startswith("plan:") | F.data.startswith("buy_confirm:") | F.data.startswith("choose:")
)
async def checkout(call: CallbackQuery):
    uid = call.from_user.id
    fields = call.data.split(":")
    if fields[0] == "choose":
        token = fields[1]
    else:
        kind = fields[1] if len(fields) == 3 else "buy"
        key = fields[-1]
        if kind != "buy" or key not in TARIFFS:
            return
        token = make_quote(uid, kind, 0, key, get_tariff_price(TARIFFS[key]["price"], uid)[0])
    q = open_quote(uid, token)
    if not q or not current_quote(q):
        return await call.message.answer("Заказ устарел. Выберите тариф заново.", reply_markup=back_kb("buy_menu"))
    if fields[0] != "buy_confirm":
        await call.answer()
    t = snapshot(q)
    change("UPDATE users SET cart=? WHERE user_id=?", (token, uid))
    rows = [[btn(f"💰 С баланса · {get_user(uid)['balance']:.2f} ₽", "pay:" + token)]]
    if q["price"] <= 25000:
        rows.append([btn(f"⭐ Telegram Stars · {q['price']}", "via:stars:" + token)])
    rows.extend([[button] for button in payment_buttons(token)])
    rows.append([btn("↩️ Назад", f"sub_renew:{q['sub_id']}" if q["kind"] == "renew" else "plans:" + q["kind"])])
    title = {"renew": "Продление", "buy": "Подписка себе", "present": "Подарок другу"}[q["kind"]]
    await screen(
        call,
        f"🧾 <b>{title}</b>\n{t['title']} · {t['days']} дн.\n\n{PAID_DESCRIPTION}\n\n"
        f"К оплате <b>{q['price']} ₽</b>\n\nВыберите способ оплаты.",
        rows,
        image_key="buy",
    )


def make_quote(uid, kind, sub_id, item, price):
    token = uuid.uuid4().hex
    params = TARIFFS.get(item) or ADD_DEVICES_PACKS.get(item) or ADD_GB_PACKS[item]
    disc = get_tariff_price(params["price"], uid)[1] if item in TARIFFS else 0
    sub = owned(uid, sub_id) if sub_id else None
    with db_conn() as db:
        db.execute(
            """INSERT INTO quotes(token,user_id,kind,sub_id,item,price,until,params,discount,source_end)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                token,
                uid,
                kind,
                sub_id,
                item,
                price,
                (utcnow() + timedelta(minutes=30)).isoformat(),
                json.dumps(params),
                disc,
                sub["sub_end"] if sub else None,
            ),
        )
    return token


def snapshot(q):
    return json.loads(q["params"])


def current_quote(q):
    if q["kind"] == "present":
        return False
    t = TARIFFS.get(q["item"]) or ADD_DEVICES_PACKS.get(q["item"]) or ADD_GB_PACKS.get(q["item"])
    if not t or not q["params"]:
        return False
    saved = snapshot(q)
    if q["kind"] == "gb" and q["item"].startswith("bs_"):
        # A renamed LTE button is not a changed purchase. Compare every field
        # except the presentation-only label, retaining price and quota checks.
        if {k:v for k,v in t.items() if k != "label"} != {k:v for k,v in saved.items() if k != "label"}:
            return False
    elif t != saved:
        return False
    if q["item"] in TARIFFS and get_tariff_price(t["price"], q["user_id"])[0] != q["price"]:
        return False
    if q["discount"] > int(get_setting("global_discount", "0")) and one(
        """SELECT 1 FROM quotes WHERE user_id=? AND token!=? AND discount>0
        AND (state IN ('funded','reserved') OR (state='invoice' AND until>?))""",
        (q["user_id"], q["token"], utcnow().isoformat()),
    ):
        return False
    if q["sub_id"]:
        s = owned(q["user_id"], q["sub_id"])
        return s and s["sub_end"] == q["source_end"]
    return True


def consume_discount(db, q):
    uid = q["user_id"]
    db.execute("UPDATE users SET cart=NULL WHERE user_id=? AND cart=?", (uid, q["token"]))
    if q["kind"] in ("buy", "renew", "present"):
        db.execute("DELETE FROM coupons WHERE uid=? AND percent<=?", (uid, q["discount"]))
        db.execute("DELETE FROM offers WHERE user_id=?", (uid,))


def issue_gift(q):
    code = uuid.uuid4().hex
    with db_conn() as db:
        if not db.execute(
            "UPDATE quotes SET state='done' WHERE token=? AND state='reserved'", (q["token"],)
        ).rowcount:
            raise RuntimeError("Заказ уже обработан")
        db.execute(
            "INSERT INTO gifts VALUES(?,?,?,'ready',NULL,?)",
            (code, q["user_id"], q["params"], utcnow().isoformat()),
        )
        consume_discount(db, q)
        log_op(db, q["user_id"], -q["price"] * 100, "present", receipt="order:" + q["token"])
    return {"gift": code}, None, 0


def reserve(uid, token):
    with db_conn() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM quotes WHERE token=? AND user_id=?", (token, uid)).fetchone()
        if not row or row["state"] != "open" or row["until"] <= utcnow().isoformat():
            return None, "Заказ уже обработан или устарел. Откройте раздел заново."
        if db.execute("SELECT 1 FROM quotes WHERE state='reserved' AND user_id=?", (uid,)).fetchone():
            return None, "Предыдущая оплата ещё обрабатывается."
        kind, price = row["kind"], row["price"]
        if not current_quote(row):
            db.execute("UPDATE quotes SET state='failed' WHERE token=?", (token,))
            return None, "Цена или тариф изменились. Выберите тариф заново."
        if kind not in ("buy", "present"):
            sub = owned(uid, row["sub_id"])
            if not sub:
                return None, "Подписка не найдена."
            if kind != "renew" and not _is_sub_active(sub["sub_end"]):
                return None, "Сначала продлите подписку."
            if kind == "gb" and (sub["kind"] not in ("paid","claimed","legacy") or sub.get("bs_limit_gb")==0):
                return None, "Докупка трафика LTE доступна только для платной подписки с подтверждённым лимитом."
        if not db.execute(
            "UPDATE users SET balance=ROUND(balance-?,2) WHERE user_id=? AND balance>=?", (price, uid, price)
        ).rowcount:
            balance = db.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
            missing = price - (balance[0] if balance else 0)
            return None, f"Недостаточно средств. Не хватает {missing:.2f} ₽."
        db.execute("UPDATE quotes SET state='reserved' WHERE token=?", (token,))
        return dict(row), ""


def release_order(q):
    with db_conn() as db:
        if db.execute(
            "UPDATE quotes SET state='failed' WHERE token=? AND state='reserved'", (q["token"],)
        ).rowcount:
            reversed_payment = db.execute(
                "SELECT 1 FROM rp_invoices WHERE token=? AND outcome='review' AND status IN ('refunded','chargeback')",
                (q["token"],),
            ).fetchone()
            if not reversed_payment:
                db.execute(
                    "UPDATE users SET balance=ROUND(balance+?,2) WHERE user_id=?", (q["price"], q["user_id"])
                )
                db.execute(
                    "UPDATE rp_invoices SET outcome='balance' WHERE token=? AND status='paid' AND outcome='order'",
                    (q["token"],),
                )
            else:
                return False
            return True


async def fulfill(q):
    uid, item, kind, price = q["user_id"], q["item"], q["kind"], q["price"]
    tariff = snapshot(q)
    if kind == "present":
        return issue_gift(q)
    if kind == "buy":
        ok, url, key, name = await h1_create_client(uid, tariff["days"], tariff["devices"], tariff["gb"], allow_bs=True)
    else:
        sub = owned(uid, q["sub_id"])
        if not sub:
            return None
        devices, gb, end = sub["device_limit"], sub["traffic_limit_gb"], sub["sub_end"]
        days = 0
        bs_limit = sub.get("bs_limit_gb")
        if kind == "renew":
            days = tariff["days"]
            end = (max(utcnow(), parse_date(end)) + timedelta(days=days)).isoformat()
            devices = max(tariff["devices"], devices)
            gb = tariff["gb"]
            info = await h1_get_client_info(sub["panel_name"])
            old_bs = panel_bs_limit(info)
            if not info:
                return None
            # Preserve purchased remaining traffic. Each paid renewal grants another 30 GB.
            if days < 30:
                # Honour previously funded shorter orders without granting new BS.
                ok = await h1_patch_client(sub["panel_name"],end,devices,gb)
            else:
                if old_bs is None:
                    return None
                # A legacy unlimited BS subscription receives 30 GB additional
                # from its present usage, rather than being instantly exhausted.
                old_used = panel_bs_used(info)
                if old_bs == 0 and old_used is None:
                    return None
                had_bs = sub.get("bs_limit_gb") != 0 and sub["kind"] not in ("trial","ref_day","promosub","gift")
                base_bs = max(old_bs,bs_limit or 0) if had_bs and old_bs > 0 else (old_used or 0)
                bs_limit = base_bs + BS_INCLUDED_GB
                ok = await h1_paid_update(sub,end,devices,gb,bs_limit,enable_membership=True)
        elif kind == "device":
            devices += tariff["devices"]
            ok = await h1_patch_client(sub["panel_name"], end, devices, gb)
        elif kind == "gb" and item.startswith("gb_"):
            gb += tariff["gb"]
            ok = await h1_patch_client(sub["panel_name"], end, devices, gb)
        elif kind == "gb":
            if sub["kind"] not in ("paid","claimed","legacy") or sub.get("bs_limit_gb")==0 or not _is_sub_active(end):
                return None
            old_bs = panel_bs_limit(await h1_get_client_info(sub["panel_name"]))
            if old_bs is None or old_bs <= 0:
                return None
            bs_limit = old_bs + tariff["gb"]
            ok = await h1_paid_update(sub,end,devices,gb,bs_limit)
        else:
            return None
    if not ok:
        return None
    ref, bonus = None, 0
    with db_conn() as db:
        if not db.execute(
            "UPDATE quotes SET state='done' WHERE token=? AND state='reserved'", (q["token"],)
        ).rowcount:
            raise RuntimeError("Заказ не зарезервирован")
        if kind == "buy":
            sub = save_new_subscription(
                uid, name, key, url, tariff["days"], tariff["devices"], tariff["gb"], source="paid", conn=db, bs_limit_gb=BS_INCLUDED_GB if tariff["days"]>=30 else 0
            )
        else:
            title, source = sub["title"], sub["kind"]
            if kind == "renew":
                source = "paid"
                if sub["kind"] in ("trial", "ref_day"):
                    title = f"⚡ VPN - №{sub['id']}"
            if not db.execute(
                """UPDATE subscriptions SET device_limit=?,traffic_limit_gb=?,sub_end=?,title=?,kind=?,bs_limit_gb=?
                WHERE id=? AND user_id=? AND sub_end=?""",
                (devices, gb, end, title, source, bs_limit, sub["id"], uid, sub["sub_end"]),
            ).rowcount:
                raise RuntimeError("Подписка изменилась во время операции")
            db.execute("UPDATE users SET sub_end=? WHERE user_id=? AND vpn_key=?", (end, uid, sub["sub_url"]))
        consume_discount(db, q)
        log_op(db, uid, -price * 100, kind, sub["id"], receipt="order:" + q["token"])
        if kind in ("buy", "renew"):
            db.execute("DELETE FROM offers WHERE user_id=?", (uid,))
            ref = db.execute("SELECT referrer_id FROM users WHERE user_id=?", (uid,)).fetchone()[0]
            if ref and ref != uid and db.execute("SELECT 1 FROM users WHERE user_id=?", (ref,)).fetchone():
                bonus = price * REFERRAL_PERCENT / 100
                post(db, ref, bonus, "ref", receipt="ref:" + q["token"])
    return sub, ref, bonus


async def run_order(bot, q, call=None):
    uid, token = q["user_id"], q["token"]
    try:
        result = await fulfill(q)
    except Exception:
        logging.exception("Проверьте заказ %s", token)
        incident(uid, "Заказ требует проверки")
        await alert(bot, "error", uid, f"Требуется сверка. Резерв {q['price']} ₽, заказ <code>{token}</code>")
        await tell(bot, uid, "Заказ на проверке, повторно не оплачивайте. /paysupport")
        return False
    if not result:
        released = release_order(q)
        incident(uid, "Отказ при оформлении")
        await alert(bot, "error", uid, f"Заказ <code>{token}</code> не подтверждён. Резерв снят.")
        await tell(
            bot,
            uid,
            "❌ Не удалось завершить заказ. Деньги возвращены на баланс."
            if released
            else "Платёж отозван или уже обработан. /paysupport",
            reply_markup=back_kb("main_menu"),
        )
        return False
    sub, ref, bonus = result
    if q["kind"] == "present":
        await send_present(bot, uid, sub["gift"])
    elif call and q["kind"] != "buy":
        await cb_sub_view(call, sub_id=sub["id"])
    else:
        bought = snapshot(q)
        description = (f"{bought['days']} дн." if "days" in bought else
                       f"+{bought['devices']} устр." if "devices" in bought else
                       f"+{bought['gb']} ГБ LTE")
        text = f"✅ {LABELS[q['kind']]} · {description}\n💰 Оплачено {q['price']} ₽"
        kb = await post_purchase_kb(sub["sub_url"], sub["id"])
        if call:
            try:
                if call.message.photo:
                    await call.message.edit_caption(caption=text, reply_markup=kb)
                else:
                    await replace_menu_screen(call.message, "buy", text, kb)
            except TelegramBadRequest:
                await send_screen(call.message, "buy", text, reply_markup=kb)
        else:
            await tell_purchase(bot, uid, text, kb)
    if bonus:
        await tell(bot, ref, f"🎉 Начислено {bonus:.2f} ₽ за оплату друга ({REFERRAL_PERCENT}%).")
    await alert(bot, "sale", uid, f"{LABELS[q['kind']]} · {q['price']} ₽")
    return True


@router.callback_query(F.data.startswith("pay:"))
async def cb_process_buy(call: CallbackQuery):
    uid = call.from_user.id
    if uid in PROCESSING_USERS:
        return await call.answer("Запрос уже обрабатывается.")
    PROCESSING_USERS.add(uid)
    try:
        q, error = reserve(uid, call.data.split(":")[1])
        if error:
            await call.answer(error, show_alert=True)
            if error.startswith("Недостаточно"):
                await call.message.answer(
                    error,
                    reply_markup=keyboard(
                        [[btn("💰 Пополнить баланс", "topup_menu")], [btn("↩️ В меню", "main_menu")]]
                    ),
                )
            return
        with suppress(Exception):
            await call.answer("⏳ Обработка заказа…")
        await run_order(call.bot, q, call)
    finally:
        PROCESSING_USERS.discard(uid)


async def send_present(bot, uid, token):
    url = f"https://t.me/{(await bot.get_me()).username}?start=gift_{token}"
    await tell(
        bot,
        uid,
        f"🎁 <b>Подписка в подарок</b>\nПередайте эту одноразовую ссылку другу. Срок начнётся после активации.\n<code>{url}</code>",
        reply_markup=keyboard(
            [
                [InlineKeyboardButton(text="📋 Скопировать подарок", copy_text=CopyTextButton(text=url))],
                [
                    InlineKeyboardButton(
                        text="Отправить другу", url="https://t.me/share/url?url=" + quote(url, safe="")
                    )
                ],
                [btn("В меню", "main_menu")],
            ]
        ),
    )


@router.callback_query(F.data.startswith("gifts:"))
async def my_gifts(call: CallbackQuery):
    await call.answer()
    uid = call.from_user.id
    page = int(call.data.split(":")[1])
    items = many("SELECT * FROM gifts WHERE buyer=? ORDER BY stamp DESC LIMIT 9 OFFSET ?", (uid, 8 * page))
    rows = []
    for g in items[:8]:
        status = {"ready": "Скопировать", "claiming": "Активация", "claimed": "Получен"}[g["status"]]
        rows.append(
            [
                btn(
                    f"{local_date(g['stamp'])} · {json.loads(g['params'])['days']} дн. · {status}",
                    "giftshow:" + g["token"],
                )
            ]
        )
    rows += pagination("gifts", page, len(items) > 8) + [[btn("↩️ Назад", "buy_menu")]]
    await screen(call, "🎁 Мои подарки", rows)


@router.callback_query(F.data.startswith("giftshow:"))
async def show_present(call: CallbackQuery):
    token = call.data.split(":")[1]
    if not one("SELECT 1 FROM gifts WHERE buyer=? AND token=? AND status='ready'", (call.from_user.id, token)):
        return await call.answer("Подарок уже активирован или обрабатывается.")
    await call.answer()
    await send_present(call.bot, call.from_user.id, token)


async def gift_prompt(message, uid, token):
    g = one("SELECT * FROM gifts WHERE token=? AND status='ready'", (token,))
    if not g or g["buyer"] == uid:
        return await message.answer(
            "Эта ссылка доступна только другу и действует один раз.", reply_markup=back_kb("main_menu")
        )
    await message.answer(
        f"🎁 Вам подарили подписку на {json.loads(g['params'])['days']} дн.",
        reply_markup=keyboard([[btn("🎁 Активировать", "claim:" + token)], [btn("В меню", "main_menu")]]),
    )


@router.callback_query(F.data.startswith("claim:"))
async def claim(call: CallbackQuery):
    uid = call.from_user.id
    token = call.data.split(":")[1]
    if not await check_channel_subscription(call.bot, uid):
        return await call.answer("Сначала подпишитесь на канал.", show_alert=True)
    if uid in PROCESSING_USERS or not get_user(uid):
        return await call.answer("Повторите позже.")
    if not change(
        "UPDATE gifts SET status='claiming',receiver=? WHERE token=? AND status='ready' AND buyer!=?",
        (uid, token, uid),
    ):
        return await call.answer("Подарок уже активирован или недоступен.")
    PROCESSING_USERS.add(uid)
    try:
        with suppress(TelegramBadRequest):
            await call.answer("Активируем подарок…")
        g = one("SELECT * FROM gifts WHERE token=?", (token,))
        t = json.loads(g["params"])
        ok, url, key, name = await h1_create_client(uid, t["days"], t["devices"], t["gb"], allow_bs=t["days"]>=30)
        if not ok:
            change("UPDATE gifts SET status='ready',receiver=NULL WHERE token=?", (token,))
            incident(uid, "Выдача подарка")
            return await call.message.answer("Не удалось активировать подарок. Попробуйте ещё раз позже.")
        with db_conn() as db:
            db.execute("UPDATE gifts SET status='claimed' WHERE token=?", (token,))
            sub = save_new_subscription(
                uid, name, key, url, t["days"], t["devices"], t["gb"], source="claimed", conn=db, bs_limit_gb=BS_INCLUDED_GB if t["days"]>=30 else 0
            )
        await call.message.edit_text("🎁 Подарок активирован!", reply_markup=await post_purchase_kb(url, sub["id"]))
        await tell(call.bot, g["buyer"], "🎁 Друг активировал ваш подарок!")
    finally:
        PROCESSING_USERS.discard(uid)


@router.callback_query(F.data.startswith(("tariff_", "do_renew:", "buy_dev:", "buy_gb:")))
async def legacy_button(call: CallbackQuery):
    await call.answer("Обновите меню через /start и снова выберите тариф.", show_alert=True)


# ================= ПОПОЛНЕНИЕ БАЛАНСА (СБП, КАРТА, КРИПТА, TELEGRAM STARS) =================
PAY_METHODS_INFO = {
    "sbp": {
        "title": "СБП (Система быстрых платежей)",
        "btn": "🏦 Оплатить по СБП",
        "url": SBP_PAY_URL,
    },
    "card": {
        "title": "Банковская карта",
        "btn": "💳 Оплатить картой",
        "url": CARD_PAY_URL,
    },
    "crypto": {
        "title": "Криптовалюта",
        "btn": "🪙 Оплатить криптовалютой",
        "url": CRYPTO_PAY_URL,
    },
}


def topup_methods_kb():
    buttons = payment_buttons()
    buttons.append(btn("⭐ Telegram Stars", "topup_method:stars"))
    rows = []
    if buttons[0].callback_data == "topup_method:sbp" and "card" not in enabled_methods():
        rows.append([buttons.pop(0)])
    return keyboard(
        rows
        + [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
        + [[btn("📜 История платежей", "mine:0")], [btn("↩️ Назад", "main_menu")]]
    )


@router.callback_query(F.data == "topup_menu")
async def cb_topup_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await call.message.delete()
    except Exception:
        pass
    await send_screen(
        call.message,
        "topup",
        "💰 <b>Пополнение баланса Terrier VPN</b>\n\nВыберите удобный способ пополнения баланса:",
        reply_markup=topup_methods_kb(),
    )


@router.callback_query(F.data.startswith("topup_method:"))
async def cb_topup_method(call: CallbackQuery, state: FSMContext):
    method = checkout_method(call.data.split(":", 1)[1])
    await call.answer()
    try:
        await call.message.delete()
    except Exception:
        pass

    if method == "stars":
        await state.set_state(UserStates.waiting_stars_amount)
        await call.message.answer(
            "⭐️ <b>Пополнение через Telegram Stars</b>\n\n"
            "Курс: <b>1 звезда = 1 ₽</b> (например: спишется 3 звезды — придёт 3₽ на баланс).\n"
            "Введите количество звёзд (минимум <code>3</code>):",
            reply_markup=back_kb("topup_menu"),
        )
        return

    info = PAY_METHODS_INFO.get(method)
    if method not in enabled_methods():
        return await call.message.answer("Способ оплаты недоступен.", reply_markup=back_kb("topup_menu"))
    if not info:
        return

    if method in gateway_methods():
        await state.set_state(UserStates.waiting_fiat_amount)
        await state.update_data(pay_method=method)
        await call.message.answer(
            f"<b>{checkout_label(method)}</b>\nВведите сумму пополнения в рублях (от 3 ₽):",
            reply_markup=back_kb("topup_menu"),
        )
        return
    if not https_url(info["url"]):
        await state.clear()
        await call.message.answer(
            "Этот способ временно недоступен. Выберите другой способ оплаты.", reply_markup=back_kb("topup_menu")
        )
        return
    await state.set_state(UserStates.waiting_fiat_amount)
    await state.update_data(pay_method=method)
    await call.message.answer(
        f"💳 <b>Пополнение через {info['title']}</b>\n\n"
        f"Введите сумму пополнения в рублях (минимум <code>3</code> ₽):",
        reply_markup=back_kb("topup_menu"),
    )


@router.message(UserStates.waiting_stars_amount, F.text)
async def msg_stars_amount(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().isdecimal():
        await message.answer("⚠️ Введите целое число звёзд (минимум 3).")
        return
    stars_amount = int(message.text.strip())
    if stars_amount < 3 or stars_amount > 25000:
        await message.answer("⚠️ Минимум 3 звезды (максимум 25 000).")
        return

    await state.clear()
    prices = [LabeledPrice(label=f"Пополнение баланса на {stars_amount}₽", amount=stars_amount)]
    await message.answer_invoice(
        title="Пополнение баланса Terrier VPN",
        description=f"Спишется {stars_amount} звёзд — придёт {stars_amount}₽ на баланс",
        payload=f"stars_topup:{message.from_user.id}:{stars_amount}",
        currency="XTR",
        prices=prices,
        provider_token="",
    )


@router.message(UserStates.waiting_fiat_amount, F.text)
async def msg_fiat_amount(message: Message, state: FSMContext):
    if not message.text or len(message.text.strip()) > 6 or not message.text.strip().isdecimal():
        await message.answer("⚠️ Введите целую сумму в рублях (минимум 3₽).")
        return
    amount = int(message.text.strip())
    if amount < 3 or amount > 100000:
        await message.answer("⚠️ Минимальная сумма пополнения — 3₽ (максимум 100 000₽).")
        return

    data = await state.get_data()
    method = checkout_method(data.get("pay_method", "sbp"))
    info = PAY_METHODS_INFO.get(method, PAY_METHODS_INFO["sbp"])
    await state.clear()

    if method in gateway_methods():
        return await create_sbp(message, amount, method)
    if not https_url(info["url"]):
        await message.answer("Способ временно недоступен.", reply_markup=back_kb("topup_menu"))
        return
    order_id = uuid.uuid4().hex[:8].upper()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO requests VALUES(?,?,?,?,?)",
            (order_id, message.from_user.id, method, amount, utcnow().isoformat()),
        )
    await alert(
        message.bot,
        "money",
        message.from_user.id,
        f"Заявка {method} #{order_id} на {amount} ₽. Оплата не подтверждена.",
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"{info['btn']} ({amount}₽)", url=info["url"])],
            [InlineKeyboardButton(text="↩️ К способам оплаты", callback_data="topup_menu")],
        ]
    )
    await message.answer(
        f"🧾 <b>Счёт на оплату #{order_id}</b>\n\n"
        f"• Способ: <b>{info['title']}</b>\n"
        f"• Сумма к оплате: <b>{amount} ₽</b>\n"
        f"• Ваш ID: <code>{message.from_user.id}</code>\n\n"
        f"Зачисление вручную. После оплаты отправьте номер счёта в поддержку @Terriervpnhelp.",
        reply_markup=kb,
    )


# ================= МОИ ПОДПИСКИ =================
@router.callback_query(F.data == "my_subs")
async def cb_my_subs(call: CallbackQuery):
    subs = get_user_subscriptions(call.from_user.id)
    try:
        await call.message.delete()
    except Exception:
        pass

    if not subs:
        await send_screen(
            call.message,
            "my_subs",
            "🔐 У вас пока нет подписок.\nОформите пробный период или выберите тариф в главном меню!",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🚀 Купить подписку", callback_data="buy_menu")],
                    [InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")],
                ]
            ),
        )
        return

    rows = []
    for s in subs:
        try:
            dt_str = local_date(s["sub_end"]) + " МСК"
        except ValueError:
            dt_str = s["sub_end"]
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{s['title']} - До {dt_str}",
                    callback_data=f"sub_view:{s['id']}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")])

    await send_screen(
        call.message,
        "my_subs",
        "<b>Ваши подписки:</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("sub_view:"))
async def cb_sub_view(call: CallbackQuery, sub_id=None):
    sub_id = sub_id or int(call.data.split(":")[1])
    sub = get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != call.from_user.id:
        await call.answer("❌ Подписка не найдена.", show_alert=True)
        return

    try:
        dt_str = local_date(sub["sub_end"]) + " МСК"
    except ValueError:
        dt_str = sub["sub_end"]

    info = await h1_get_client_info(sub["panel_name"])
    dev_limit = sub["device_limit"]
    local_gb_limit = sub["traffic_limit_gb"]
    is_unlimited = local_gb_limit <= 0
    gb_text = "∞" if is_unlimited else f"{local_gb_limit} ГБ"

    if info:
        dev_limit = info.get("device_limit") or info.get("max_devices") or dev_limit
        panel_limit_gb = _fmt_gb(
            info.get("traffic_limit_gb", info.get("traffic_limit",info.get("total_gb",local_gb_limit)))
        )
        used_gb = _fmt_gb(info.get("traffic_used_gb",info.get("traffic_used") or info.get("used_gb") or 0))
        if panel_limit_gb <= 0:
            is_unlimited = True
            gb_text = f"∞ (потрачено {used_gb} ГБ)"
        else:
            is_unlimited = False
            left_gb = max(0.0, round(panel_limit_gb - used_gb, 2))
            gb_text = f"{left_gb} ГБ из {panel_limit_gb} ГБ"

    rows = []
    if sub["sub_url"].startswith("http"):
        rows.append([InlineKeyboardButton(text="🔗 Подключиться", url=subscription_page_url(sub["sub_url"],sub,info))])
        link = sub["sub_url"]
        if len(link) <= 256:
            rows.append([InlineKeyboardButton(text="📋 Скопировать ссылку", copy_text=CopyTextButton(text=link))])
        else:
            rows.append([btn("📋 Показать ссылку", f"copy:{sub_id}")])
        alt = alternative(link)
        if alt:
            rows.append([InlineKeyboardButton(text="🌐 Резервная страница", url=alt)])
    rows.append([InlineKeyboardButton(text="📱 Текущие устройства", callback_data=f"sub_devs:{sub_id}")])
    rows.append([InlineKeyboardButton(text="➕ Докупить устройства", callback_data=f"sub_add_dev:{sub_id}")])
    bs_limit = panel_bs_limit(info)
    paid_bs = sub["kind"] in ("paid","claimed","legacy") and sub.get("bs_limit_gb") != 0 and bs_limit is not None and bs_limit > 0
    if paid_bs:
        rows.append([InlineKeyboardButton(text="📶 Докупить LTE-трафик (4 ₽/ГБ)", callback_data=f"sub_add_gb:{sub_id}")])
    bs_text = f"{bs_limit:g} ГБ" if paid_bs else ("не включена" if sub.get("bs_limit_gb")==0 or sub["kind"] in ("trial","ref_day","promosub") else ("без отдельного лимита" if bs_limit == 0 else "нет подтверждённых данных"))
    used_bs = panel_bs_used(info)
    if paid_bs and used_bs is not None:
        bs_text = f"{max(0,bs_limit-used_bs):.2f} ГБ из {bs_limit:g} ГБ"
    if sub["kind"] == "trial" and (sub.get("bs_limit_gb") or 0) > 0:
        # Show small trial allowances in MB; the panel is authoritative for usage.
        trial_limit = sub["bs_limit_gb"] * 1024
        if bs_limit is not None and bs_limit > 0 and used_bs is not None:
            bs_text = f"{max(0, (bs_limit-used_bs)*1024):.1f} МБ из {bs_limit*1024:g} МБ"
        else:
            bs_text = f"{trial_limit:g} МБ (остаток не подтверждён)"
    rows.append([InlineKeyboardButton(text="🔄 Продлить подписку", callback_data=f"sub_renew:{sub_id}")])
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="my_subs")])

    text = (
        f"<b>{sub['title']}</b>\n"
        f"<blockquote>📅 Действует до: {dt_str}\n"
        f"🖥 Лимит устройств: {dev_limit}\n"
        f"📶 Обычный трафик: {gb_text}\n"
        f"📶 LTE-подписка: {bs_text}</blockquote>"
    )

    await screen(call, text, rows, image_key="my_subs")


@router.callback_query(F.data.startswith("sub_qr:"))
async def subscription_qr(call: CallbackQuery):
    return await cb_sub_view(call,int(call.data.split(":")[1]))


def _extract_devices_list(info: Optional[dict]) -> list[tuple[str, str]]:
    if not info:
        return []
    raw_devices = info.get("devices") or info.get("online_devices") or info.get("ips") or []
    result = []
    if isinstance(raw_devices, list):
        for idx, d in enumerate(raw_devices[:15], 1):
            if isinstance(d, dict):
                identity = d.get("id") or d.get("hwid") or d.get("ip") or d.get("device_name")
                if not identity:
                    continue
                dev_key = str(identity)
                name = (
                    d.get("device_name")
                    or d.get("model")
                    or d.get("user_agent")
                    or d.get("ip")
                    or f"Устройство #{idx}"
                )
                ip = d.get("ip")
                label = f"{name} ({ip})" if ip and ip != name else str(name)
                result.append((dev_key, label))
            else:
                result.append((str(d), str(d)))
    return result


async def _render_sub_devices_view(message: Message, sub: dict, removed_key: Optional[str] = None):
    info = await h1_get_client_info(sub["panel_name"])
    dev_limit = (info.get("device_limit") if info else None) or sub["device_limit"]
    devices = _extract_devices_list(info)

    if removed_key is not None:
        devices = [(k, lbl) for (k, lbl) in devices if k != removed_key]

    kb_rows = []
    if devices:
        dev_lines = [f"{i}. <code>{escape(label)}</code>" + (" — старый запрос сайта, можно удалить" if "Terrier VPN subscription metadata" in label else "") for i, (_, label) in enumerate(devices, 1)]
        for idx, (_, label) in enumerate(devices):
            short_label = (label[:24] + "…") if len(label) > 25 else label
            kb_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🗑 Удалить: {short_label}",
                        callback_data=f"del_one_dev:{sub['id']}:{device_token(devices[idx][0])}",
                    )
                ]
            )
        kb_rows.append(
            [InlineKeyboardButton(text="🧹 Очистить все устройства", callback_data=f"sub_devs_clear:{sub['id']}")]
        )
    else:
        dev_lines = ["• Активных устройств пока не зафиксировано"]

    kb_rows.append([InlineKeyboardButton(text="🔄 Обновить список", callback_data=f"sub_devs:{sub['id']}")])
    kb_rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub['id']}")])

    new_text = (
        f"📱 <b>Текущие устройства ({len(devices)}/{dev_limit})</b>\n"
        f"Подписка: <b>{sub['title']}</b>\n\n"
        f"<blockquote>" + "\n".join(dev_lines) + "</blockquote>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)

    try:
        await message.edit_text(new_text, reply_markup=kb)
    except Exception:
        try:
            await message.delete()
        except Exception:
            pass
        await message.answer(new_text, reply_markup=kb)


@router.callback_query(F.data.startswith("sub_devs:"))
async def cb_sub_devs(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    sub = get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != call.from_user.id:
        return
    await _render_sub_devices_view(call.message, sub)


@router.callback_query(F.data.startswith("del_one_dev:"))
async def cb_del_one_dev(call: CallbackQuery):
    _, sub_id_str, idx_str = call.data.split(":")
    sub_id = int(sub_id_str)

    sub = get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != call.from_user.id:
        return

    info = await h1_get_client_info(sub["panel_name"])
    devices = _extract_devices_list(info)
    matches = [key for key, _ in devices if device_token(key) == idx_str]
    if len(matches) != 1:
        await call.answer("⚠️ Список устройств обновился.", show_alert=False)
        await _render_sub_devices_view(call.message, sub)
        return

    dev_key = matches[0]
    ok, msg = await h1_remove_single_device(sub["panel_name"], dev_key)
    await call.answer(("✅ " if ok else "⚠️ ") + msg, show_alert=not ok)
    await asyncio.sleep(0.5)
    await _render_sub_devices_view(call.message, sub, removed_key=dev_key if ok else None)


@router.callback_query(F.data.startswith("sub_devs_clear:"))
async def cb_sub_devs_clear(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    sub = get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != call.from_user.id:
        return

    ok, msg = await h1_reset_devices(sub["panel_name"])
    await call.answer(("✅ " if ok else "⚠️ ") + msg, show_alert=not ok)
    await asyncio.sleep(0.5)
    if ok:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Обновить список", callback_data=f"sub_devs:{sub_id}")],
                [InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub_id}")],
            ]
        )
        try:
            await call.message.edit_text(
                f"📱 <b>Текущие устройства (0/{sub['device_limit']})</b>\n"
                f"Подписка: <b>{sub['title']}</b>\n\n"
                f"<blockquote>• Активных устройств пока не зафиксировано</blockquote>",
                reply_markup=kb,
            )
            return
        except Exception:
            pass
    await _render_sub_devices_view(call.message, sub)


# ================= ДОКУПКА УСТРОЙСТВ, ГБ И ПРОДЛЕНИЕ =================
@router.callback_query(F.data.startswith("sub_add_dev:"))
async def cb_sub_add_dev(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    if not owned(call.from_user.id, sub_id):
        await call.answer("Подписка не найдена.", show_alert=True)
        return
    rows = [
        [
            InlineKeyboardButton(
                text=p["label"],
                callback_data="pay:" + make_quote(call.from_user.id, "device", sub_id, k, p["price"]),
            )
        ]
        for k, p in ADD_DEVICES_PACKS.items()
    ]
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub_id}")])
    await screen(
        call,
        "➕ <b>Докупка лимита устройств</b>\nВыберите пакет для увеличения лимита:",
        rows,
        image_key="buy",
    )


@router.callback_query(F.data.startswith("sub_add_gb:"))
async def cb_sub_add_gb(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    if not owned(call.from_user.id, sub_id):
        await call.answer("Подписка не найдена.", show_alert=True)
        return
    sub = get_subscription_by_id(sub_id)
    if not sub or sub["kind"] not in ("paid","claimed","legacy") or sub.get("bs_limit_gb")==0 or not _is_sub_active(sub["sub_end"]):
        await call.answer("Докупка трафика LTE доступна для активной платной подписки.",show_alert=True)
        return
    limit = panel_bs_limit(await h1_get_client_info(sub["panel_name"]))
    if limit is None or limit <= 0:
        await call.answer("Панель не подтвердила лимит LTE. Обратитесь в поддержку.",show_alert=True)
        return

    rows = [
        [
            InlineKeyboardButton(
                text=p["label"], callback_data="pay:" + make_quote(call.from_user.id, "gb", sub_id, k, p["price"])
            )
        ]
        for k, p in ADD_GB_PACKS.items()
    ]
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub_id}")])
    await screen(
        call,
        "📶 <b>Докупка трафика LTE-подписки</b>\n1 ГБ = 4 ₽. Дополнительный трафик добавляется к текущему лимиту.",
        rows,
        image_key="buy",
    )


@router.callback_query(F.data.startswith("sub_renew:"))
async def cb_sub_renew(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    if not owned(call.from_user.id, sub_id):
        await call.answer("Подписка не найдена.", show_alert=True)
        return
    rows = []
    for k, t in TARIFFS.items():
        price, _ = get_tariff_price(t["price"], call.from_user.id)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{t['title']} — {price}₽",
                    callback_data="choose:" + make_quote(call.from_user.id, "renew", sub_id, k, price),
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub_id}")])
    await screen(
        call,
        "🔄 <b>Продление подписки</b>\nВыберите срок продления.\n\n" + PAID_DESCRIPTION + "\nЛимит устройств не уменьшится; к лимиту LTE добавится 30 ГБ.",
        rows,
        image_key="buy",
    )


# ================= ПРОМОКОДЫ, РЕФЕРАЛЫ, ДОКУМЕНТЫ, О СЕРВИСЕ =================
@router.callback_query(F.data == "promo_enter")
async def cb_promo_enter(call: CallbackQuery, state: FSMContext):
    try:
        await call.message.delete()
    except Exception:
        pass
    await state.set_state(UserStates.waiting_promo)
    await send_screen(
        call.message,
        "promo",
        "🎟 <b>Активация промокода</b>\n\nВведите промокод ответным сообщением:",
        reply_markup=back_kb("main_menu"),
    )


PROMO_TYPES = {
    "cash": "Баланс ₽",
    "days": "Дни",
    "discount": "Скидка %",
    "devices": "Устройства",
    "gb": "Гигабайты",
}


def voucher_reserve(uid, code, sub):
    with db_conn() as db:
        db.execute("BEGIN IMMEDIATE")
        p = db.execute("SELECT * FROM promocodes WHERE code=?", (code,)).fetchone()
        if (
            not p
            or p["uses_left"] <= 0
            or p["amount"] <= 0
            or (p["expires"] and p["expires"] <= utcnow().isoformat())
        ):
            return None, "Промокод недоступен или истёк."
        user = db.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
        if p["new_only"] and (
            user["had_sub"]
            or db.execute("SELECT 1 FROM operations WHERE user_id=? AND delta<0", (uid,)).fetchone()
        ):
            return None, "Код доступен только до первой подписки или покупки."
        if db.execute("SELECT 1 FROM promo_uses WHERE user_id=? AND code=?", (uid, code)).fetchone():
            return None, "Этот код уже использован."
        kind = p["kind"]
        if kind in ("gb", "devices") and (
            not sub or not _is_sub_active(sub["sub_end"]) or (kind == "gb" and sub["traffic_limit_gb"] <= 0)
        ):
            return None, "Нужна активная подписка с подходящим лимитом."
        if kind == "discount" and db.execute("SELECT 1 FROM coupons WHERE uid=?", (uid,)).fetchone():
            return None, "Сначала используйте действующую скидку."
        db.execute("INSERT INTO promo_uses(user_id,code) VALUES(?,?)", (uid, code))
        db.execute("UPDATE promocodes SET uses_left=uses_left-1 WHERE code=?", (code,))
        if kind == "cash":
            post(db, uid, p["amount"], "promo")
        elif kind == "discount":
            db.execute("INSERT INTO coupons VALUES(?,?)", (uid, int(p["amount"])))
            log_op(db, uid, 0, "promo")
        else:
            db.execute(
                "INSERT OR REPLACE INTO vouchers VALUES(?,?,'pending',?)", (code, uid, utcnow().isoformat())
            )
        return dict(p), ""


async def redeem(message, uid, code, sid):
    if uid in PROCESSING_USERS:
        return await message.answer("Запрос уже обрабатывается.")
    sub = owned(uid, sid) if sid else None
    if sid and not sub:
        return await message.answer("Подписка не найдена.")
    PROCESSING_USERS.add(uid)
    try:
        p, error = voucher_reserve(uid, code, sub)
        if not p:
            return await message.answer(error, reply_markup=back_kb("main_menu"))
        kind, n = p["kind"], int(p["amount"])
        if kind not in ("cash", "discount"):
            if sub:
                end, devices, gb = sub["sub_end"], sub["device_limit"], sub["traffic_limit_gb"]
                if kind == "days":
                    end = (max(parse_date(end), utcnow()) + timedelta(days=n)).isoformat()
                elif kind == "devices":
                    devices += n
                else:
                    gb += n
                ok = await h1_patch_client(
                    sub["panel_name"], end, devices, gb, add_days=n if kind == "days" else 0
                )
            else:
                ok, url, key, name = await h1_create_client(uid, n, 3, 0)
            with db_conn() as db:
                if not ok:
                    db.execute("DELETE FROM promo_uses WHERE user_id=? AND code=?", (uid, code))
                    db.execute("UPDATE promocodes SET uses_left=uses_left+1 WHERE code=?", (code,))
                    db.execute("DELETE FROM vouchers WHERE code=? AND uid=?", (code, uid))
                else:
                    db.execute("UPDATE vouchers SET status='done' WHERE uid=? AND code=?", (uid, code))
                    if sub:
                        db.execute(
                            "UPDATE subscriptions SET sub_end=?,device_limit=?,traffic_limit_gb=? WHERE id=?",
                            (end, devices, gb, sid),
                        )
                        db.execute(
                            "UPDATE users SET sub_end=? WHERE user_id=? AND vpn_key=?", (end, uid, sub["sub_url"])
                        )
                        log_op(db, uid, 0, "promo", sid)
                    else:
                        save_new_subscription(uid, name, key, url, n, 3, 0, source="promosub", conn=db)
            if not ok:
                incident(uid, "Ошибка промокода")
                return await message.answer("Не удалось применить промокод. Активация сохранена, повторите позже.")
        await alert(
            message.bot, "promo", uid, f"Активирован код {escape(code)} · {PROMO_TYPES[kind]} {p['amount']:g}"
        )
        await message.answer(
            f"✅ Промокод применён · {PROMO_TYPES[kind]} +{p['amount']:g}"
            + (" на следующий заказ. Скидки не складываются." if kind == "discount" else ""),
            reply_markup=back_kb("main_menu"),
        )
    finally:
        PROCESSING_USERS.discard(uid)


@router.message(UserStates.waiting_promo, F.text)
async def msg_promo_activate(message: Message, state: FSMContext):
    code = message.text.strip().upper()
    uid = message.from_user.id
    p = one("SELECT rowid AS num,* FROM promocodes WHERE code=?", (code,))
    await state.clear()
    if p and p["kind"] in ("days", "devices", "gb"):
        rows = [[btn(s["title"], f"usecode:{p['num']}:{s['id']}")] for s in get_user_subscriptions(uid)]
        if rows:
            return await message.answer(
                "Выберите подписку", reply_markup=keyboard(rows + [[btn("Отмена", "main_menu")]])
            )
    return await redeem(message, uid, code, 0)


@router.callback_query(F.data.startswith("usecode:"))
async def apply_code(call: CallbackQuery):
    _, num, sid = call.data.split(":")
    await call.answer()
    p = one("SELECT code FROM promocodes WHERE rowid=?", (num,))
    if p:
        await redeem(call.message, call.from_user.id, p[0], int(sid))


def _build_ref_invite_text(ref_link: str) -> str:
    return (
        "🐕 <b>Terrier VPN — быстрый и стабильный интернет без ограничений!</b>\n\n"
        "⚡ Высокая скорость, обход блокировок и подключение в 1 клик.\n"
        "🎁 По моей ссылке доступен бесплатный пробный период!\n\n"
        f"👇 <b>Забирай доступ здесь:</b>\n{ref_link}"
    )


@router.callback_query(F.data == "ref_menu")
async def cb_ref_menu(call: CallbackQuery):
    uid = call.from_user.id
    me = await call.bot.get_me()
    ref_link = f"https://t.me/{me.username}?start={uid}"
    with db_conn() as conn:
        total_refs = conn.execute("SELECT COUNT(*) FROM users WHERE referrer_id = ?", (uid,)).fetchone()[0]
        active_refs = conn.execute(
            "SELECT COUNT(*) FROM users WHERE referrer_id = ? AND ref_rewarded = 1",
            (uid,),
        ).fetchone()[0]

    try:
        await call.message.delete()
    except Exception:
        pass

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📤 Отправить другу", switch_inline_query=f"invite_{uid}")],
            [InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")],
        ]
    )

    await send_screen(
        call.message,
        "ref",
        f"👥 <b>Партнёрская программа Terrier VPN</b>\n\n"
        f"Приглашайте друзей по своей ссылке и получайте:\n"
        f"• <b>+{REFERRAL_DAYS} дня подписки</b> после того, как новый друг подпишется на канал @TerrierVpn;\n"
        f"• <b>{REFERRAL_PERCENT}% на баланс</b> с покупки и продления подписки друга!\n\n"
        "Если у вас есть активная платная подписка с LTE, продлим её без изменения лимита трафика. "
        "Если её нет или у вас пробный период — начислим бонусные дни без LTE.\n\n"
        f"👤 Всего перешло: <b>{total_refs}</b> (подтвердили подписку: <b>{active_refs}</b>)\n"
        f"🔗 Ваша реферальная ссылка:\n<code>{ref_link}</code>",
        reply_markup=kb,
    )


@router.inline_query()
async def inline_ref_share(query: InlineQuery):
    uid = query.from_user.id
    me = await query.bot.get_me()
    ref_link = f"https://t.me/{me.username}?start={uid}"
    photo_url = f"{GITHUB_RAW_BASE}/ref_share.jpg"
    thumb_url = f"{GITHUB_RAW_BASE}/ref.jpg"

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Подключить Terrier VPN", url=ref_link)],
        ]
    )

    result = InlineQueryResultPhoto(
        id=f"invite_{uid}",
        photo_url=photo_url,
        thumbnail_url=thumb_url,
        title="🐕 Пригласить друга в Terrier VPN",
        description="Отправить карточку с картинкой и вашей реферальной ссылкой",
        caption=_build_ref_invite_text(ref_link),
        reply_markup=kb,
    )
    await query.answer([result], cache_time=5, is_personal=True)


@router.callback_query(F.data == "docs_menu")
async def cb_docs_menu(call: CallbackQuery):
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        "📄 <b>Документы сервиса Terrier VPN</b>\n\nОзнакомьтесь с правовой информацией по кнопкам ниже:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔒 Политика конфиденциальности", url=PRIVACY_POLICY_URL)],
                [InlineKeyboardButton(text="📜 Пользовательское соглашение", url=TERMS_OF_USE_URL)],
                [InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")],
            ]
        ),
    )


@router.callback_query(F.data == "about_service")
async def cb_about_service(call: CallbackQuery):
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        "ℹ️ <b>О сервисе Terrier VPN</b>\n\n"
        "• Современный протокол VLESS Reality для высокой скорости и стабильности\n"
        "• Подключение в 1 клик через Happ, INCY, v2rayN / v2rayNG\n"
        "• Следите за новостями в нашем канале или задайте вопрос поддержке:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📢 Наш канал", url=REQUIRED_CHANNEL_URL)],
                [InlineKeyboardButton(text="🆘 Поддержка", url=SUPPORT_URL)],
                [InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")],
            ]
        ),
    )


def alternative(link):
    if not all(https_url(x) for x in (link, PRIMARY_ORIGIN, BACKUP_ORIGIN)):
        return None
    original = urlsplit(link)
    backup = urlsplit(BACKUP_ORIGIN)
    if original.netloc.lower() != urlsplit(PRIMARY_ORIGIN).netloc.lower():
        return None
    return urlunsplit(("https", backup.netloc, original.path, original.query, original.fragment))


def pagination(prefix, page, more):
    nav = []
    if page > 0:
        nav.append(btn("⬅️", f"{prefix}:{page - 1}"))
    if more:
        nav.append(btn("➡️", f"{prefix}:{page + 1}"))
    return [nav] if nav else []


@router.callback_query(F.data.startswith("mine:"))
async def my_history(call: CallbackQuery):
    await call.answer()
    page = int(call.data.split(":")[1])
    items = many(
        "SELECT * FROM operations WHERE user_id=? ORDER BY id DESC LIMIT 11 OFFSET ?",
        (call.from_user.id, 10 * page),
    )
    text = ["📜 <b>Мои операции · МСК</b>"]
    for row in items[:10]:
        text.append(
            f"{local_date(row['stamp'])} · {LABELS.get(row['kind'], 'Операция')} · {row['delta'] / 100:+.2f} ₽"
        )
    if not items:
        text.append("Операций пока нет.")
    await screen(
        call, "\n\n".join(text), pagination("mine", page, len(items) > 10) + [[btn("↩️ Назад", "topup_menu")]]
    )


GUIDES = {
    "android": ("Android", "В Happ или v2rayNG выберите добавление профиля по ссылке из буфера обмена."),
    "ios": (
        "iPhone и iPad",
        "В Happ добавьте подписку из буфера обмена. При первом подключении разрешите добавление VPN-конфигурации.",
    ),
    "win": (
        "Windows",
        "В v2rayN добавьте группу подписок, вставьте адрес в поле URL и обновите подписки. Выберите сервер и включите системный прокси.",
    ),
    "mac": (
        "macOS",
        "Откройте совместимый клиент, добавьте профиль по URL из буфера обмена и подтвердите создание VPN-конфигурации.",
    ),
    "tv": (
        "Телевизор",
        "Если клиент поддерживает ввод URL, откройте добавление подписки и введите адрес. Если есть импорт с телефона, используйте функцию сопряжения клиента. Не публикуйте ссылку.",
    ),
}


@router.callback_query(F.data.startswith(("how:", "auto:", "autoset:", "copy:")))
async def sub_options(call: CallbackQuery):
    action, sid, *extra = call.data.split(":")
    uid = call.from_user.id
    sub = owned(uid, int(sid))
    if not sub:
        return await call.answer("Подписка не найдена.")
    await call.answer()
    back = [btn("↩️ К подписке", "sub_view:" + sid)]
    if action == "copy":
        return await call.message.answer(f"<code>{escape(sub['sub_url'])}</code>", protect_content=True)
    # Old keyboards cannot activate autopay or reopen removed instructions.
    if action in ("auto","autoset"):
        change("UPDATE subscriptions SET auto_key=NULL,auto_limit=NULL,auto_days=NULL,auto_last=NULL WHERE id=? AND user_id=?",(sid,uid))
    return await cb_sub_view(call,int(sid))


async def renew_due(bot):
    # Automatic charges disabled; manual renewal remains available.
    return


async def renewal_loop(bot):
    while True:
        try:
            for r in many("SELECT token,user_id FROM quotes WHERE state='funded'"):
                await finish_external(bot, r["user_id"], r["token"])
            await renew_due(bot)
        except Exception:
            logging.exception("Ошибка фоновой обработки заказов")
        await asyncio.sleep(20)


def due_events(now):
    """События привязаны к конкретной дате окончания, продление меняет ключ."""
    installed = parse_date(get_setting("installed_at"))
    allow = get_setting("offers") == "1"
    remind = get_setting("reminders") == "1"
    with db_conn() as db:
        db.execute("DELETE FROM offers WHERE until<=?", (now.isoformat(),))
        db.execute(
            "DELETE FROM quotes WHERE state IN ('open','failed','done') AND until<?",
            ((now - timedelta(days=1)).isoformat(),),
        )
        db.execute("DELETE FROM deliveries WHERE retry<?", ((now - timedelta(days=10)).isoformat(),))
        subs = db.execute(
            """SELECT * FROM subscriptions WHERE sub_end BETWEEN ? AND ?""",
            ((now - DELAY - LIFETIME).isoformat(), (now + timedelta(days=3)).isoformat()),
        ).fetchall()
        leads = (
            db.execute(
                """SELECT user_id,created_at FROM users WHERE created_at BETWEEN ? AND ?
             AND had_sub=0 AND trial_used=0 AND NOT EXISTS
             (SELECT 1 FROM operations o WHERE o.user_id=users.user_id AND o.kind IN ('stars','sbp','card','crypto','buy','present','renew'))""",
                (max(installed, now - DELAY - LIFETIME).isoformat(), (now - DELAY).isoformat()),
            ).fetchall()
            if allow
            else []
        )
        db.execute(
            "INSERT OR IGNORE INTO ended SELECT id,sub_end FROM subscriptions WHERE sub_end BETWEEN ? AND ?",
            ((now - timedelta(days=2)).isoformat(), now.isoformat()),
        )
    for s in subs:
        try:
            end = parse_date(s["sub_end"])
        except (ValueError, TypeError):
            continue
        uid, sid = s["user_id"], s["id"]
        if blocked(uid) or (
            s["auto_key"]
            and parse_date(s["sub_end"]) <= now
            and now - parse_date(s["sub_end"]) < timedelta(minutes=3)
        ):
            continue
        left = (end - now).total_seconds()
        title = escape(s["title"])
        tag = f"{sid}:{s['sub_end']}"
        if left > 0:
            # При подключении старой базы не шлём задним числом все три предупреждения.
            hours = 1 if left <= 3600 else (24 if left <= 86400 else 72)
            due = end - timedelta(hours=hours)
            if remind and due >= installed and (not s["created_at"] or s["created_at"] < due.isoformat()):
                yield (
                    f"rem:{tag}:{hours}",
                    uid,
                    sid,
                    s["sub_end"],
                    None,
                    f"⏳ {title} действует до <b>{local_date(end)} МСК</b>.",
                )
            continue
        if end < installed:
            continue
        trial = s["kind"] == "trial"
        offer_at = end + (DELAY if trial else timedelta())
        if allow and s["kind"] in ("paid", "legacy", "trial", "claimed") and offer_at <= now < offer_at + LIFETIME:
            with db_conn() as db:
                other = db.execute(
                    "SELECT 1 FROM subscriptions WHERE user_id=? AND (sub_end>? OR (sub_end=? AND id>?))",
                    (uid, s["sub_end"], s["sub_end"], sid),
                ).fetchone()
            if not other:
                yield (
                    f"offer:{tag}",
                    uid,
                    sid,
                    s["sub_end"],
                    offer_at + LIFETIME,
                    f"Срок подписки «{title}» закончился.",
                )
                continue
        if remind and left > -3600:
            yield (f"end:{tag}", uid, sid, s["sub_end"], None, f"Срок подписки «{title}» закончился.")
    for lead in leads:
        until = parse_date(lead["created_at"]) + DELAY + LIFETIME
        if until > now:
            yield (
                f"new:{lead['user_id']}",
                lead["user_id"],
                None,
                None,
                until,
                "Попробуйте Terrier VPN со скидкой на первую покупку.",
            )


async def deliver(bot, event, now):
    if blocked(event[1]):
        return
    tag, uid, sid, end, until, text = event
    if (
        uid in PROCESSING_USERS
        or (until and until <= now)
        or (end and tag.startswith("rem:") and parse_date(end) <= now)
    ):
        return
    if get_setting("offers" if until else "reminders") != "1":
        return
    with db_conn() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT state,retry FROM deliveries WHERE tag=?", (tag,)).fetchone()
        if row and (row[0] == "done" or row[1] > now.isoformat()):
            return
        if sid:
            if not db.execute(
                "SELECT 1 FROM subscriptions WHERE id=? AND user_id=? AND sub_end=?", (sid, uid, end)
            ).fetchone():
                return
            if (
                until
                and db.execute("SELECT 1 FROM subscriptions WHERE user_id=? AND sub_end>?", (uid, end)).fetchone()
            ):
                return
        elif not db.execute(
            """SELECT 1 FROM users WHERE user_id=? AND had_sub=0 AND NOT EXISTS
            (SELECT 1 FROM operations WHERE user_id=? AND kind IN ('stars','sbp','card','crypto','buy','present','renew'))""",
            (uid, uid),
        ).fetchone():
            return
        if until:
            db.execute("INSERT OR REPLACE INTO offers VALUES(?,?,?)", (uid, sid, until.isoformat()))
            text += (
                f"\n🎁 <b>Скидка 20%</b> на одну покупку или продление до {local_date(until)} МСК."
                "\nЕсли общая скидка больше, применим её. Скидки не складываются."
            )
        db.execute(
            "INSERT OR REPLACE INTO deliveries VALUES(?, 'sending', ?)",
            (tag, (now + timedelta(minutes=3)).isoformat()),
        )
    delay = 0
    try:
        btn = (
            InlineKeyboardButton(text="🔄 Продлить подписку", callback_data=f"sub_renew:{sid}")
            if sid
            else InlineKeyboardButton(text="🚀 Купить подписку", callback_data="buy_menu")
        )
        await bot.send_message(uid, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[btn]]))
    except TelegramRetryAfter as e:
        delay = e.retry_after + 1
    except (TelegramForbiddenError, TelegramBadRequest):
        pass
    except Exception as exc:
        logging.warning("Напоминание %s: %s", uid, type(exc).__name__)
        delay = 180
    with db_conn() as db:
        db.execute(
            "UPDATE deliveries SET state=?,retry=? WHERE tag=?",
            ("retry" if delay else "done", (now + timedelta(seconds=delay)).isoformat(), tag),
        )
    await asyncio.sleep(0.06)


async def notifications_loop(bot):
    with db_conn() as db:
        pending = db.execute("SELECT * FROM quotes WHERE state='reserved'").fetchall()
    for q in pending:
        await alert(
            bot, "error", q["user_id"], f"Сверьте с Панель незавершённый заказ {q['token']} · {q['price']} ₽"
        )
    for row in many("SELECT receiver FROM gifts WHERE status='claiming'"):
        await alert(bot, "error", row[0], "Не завершена выдача подарка, проверьте подписку.")
    for row in many("SELECT uid FROM vouchers WHERE status='pending'"):
        await alert(bot, "error", row[0], "Не завершено применение промокода, требуется сверка.")
    while True:
        try:
            if get_setting("maintenance_mode") != "1":
                for event in due_events(utcnow()):
                    await deliver(bot, event, utcnow())
                    await asyncio.sleep(0)
        except Exception:
            logging.exception("Ошибка отправки уведомлений")
        await asyncio.sleep(30)


def day_start(now):
    return (now + timedelta(hours=3)).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(hours=3)


def report_text(cutoff):
    start = day_start(cutoff)
    day = (start + timedelta(hours=3)).date().isoformat()
    a, b = start.isoformat(), cutoff.isoformat()
    prev = ((start - timedelta(days=1)).isoformat(), (cutoff - timedelta(days=1)).isoformat())

    def count(query, params=(a, b)):
        return one(query, params)[0]

    def sales(window):
        return (
            count(
                "SELECT COALESCE(-SUM(delta),0) FROM operations WHERE kind IN ('buy','present','renew','gb','device') AND stamp>=? AND stamp<?",
                window,
            )
            / 100
        )

    new = count("SELECT COUNT(*) FROM users WHERE created_at>=? AND created_at<?")
    active = count("SELECT COUNT(*) FROM visits WHERE day=? AND first_seen<?", (day, b))
    trial = count("SELECT COUNT(*) FROM operations WHERE kind='trial' AND stamp>=? AND stamp<?")
    buys = count("SELECT COUNT(*) FROM operations WHERE kind IN ('buy','present') AND stamp>=? AND stamp<?")
    renew = count("SELECT COUNT(*) FROM operations WHERE kind='renew' AND stamp>=? AND stamp<?")
    expired = count(
        "SELECT COUNT(*) FROM (SELECT id,sub_end FROM subscriptions WHERE sub_end>=? AND sub_end<? UNION SELECT sid,stamp FROM ended WHERE stamp>=? AND stamp<?)",
        (a, b, a, b),
    )
    discount = count("SELECT COUNT(*) FROM operations WHERE discount=20 AND delta<0 AND stamp>=? AND stamp<?")
    errors = count("SELECT COUNT(*) FROM incidents WHERE stamp>=? AND stamp<?")
    current, old = sales((a, b)), sales(prev)
    diff = f"{(current / old - 1) * 100:+.1f}%" if old else ("0%" if not current else "вчера не было продаж")
    return (
        f"🐕 <b>Terrier VPN — отчёт за сегодня</b>\n{local_date(cutoff)} МСК\n\n"
        f"👥 Новых пользователей — {new}\n🟢 Активных сегодня — {active}\n"
        f"🎁 Активировали пробную — {trial}\n💳 Купили подписку — {buys}\n"
        f"🔄 Продлили подписку — {renew}\n❌ Закончились подписки — {expired}\n"
        f"🏷 Использовали скидку 20% — {discount}\n💰 Сумма покупок — {current:,.2f} ₽\n"
        f"📈 К тому же времени вчера — {diff}\n⚠️ Ошибок выдачи — {errors}"
    ).replace(",", " ")


async def send_reports(bot, now):
    cutoff = day_start(now) + timedelta(hours=22)
    if now < cutoff:
        return
    day = cutoff.date().isoformat()
    recipients = admin_ids() - {r[0] for r in many("SELECT uid FROM reports WHERE day=?", (day,))}
    if not recipients:
        return
    text = report_text(cutoff)
    for uid in recipients:
        if is_admin(uid) and await tell(bot, uid, text):
            change("INSERT OR IGNORE INTO reports VALUES(?,?)", (day, uid))
        await asyncio.sleep(0.06)


async def report_loop(bot):
    while True:
        try:
            await send_reports(bot, utcnow())
        except Exception:
            logging.exception("Сбой ежедневного отчёта")
        await asyncio.sleep(30)


def chart():
    from PIL import Image, ImageDraw, ImageFont

    start = day_start(utcnow()) - timedelta(days=29)
    values = {
        r[0]: r[1] / 100
        for r in many(
            """SELECT date(stamp,'+3 hours'),-SUM(delta) FROM operations
        WHERE kind IN ('buy','present','renew','gb','device') AND stamp>=? GROUP BY 1""",
            (start.isoformat(),),
        )
    }
    days = [(start + timedelta(days=i, hours=3)).date() for i in range(30)]
    amounts = [values.get(d.isoformat(), 0) for d in days]
    peak = max(max(amounts), 1)
    image = Image.new("RGB", (1200, 600), "#101e33")
    draw = ImageDraw.Draw(image)

    def label(x, y, t, size, color="#e1ecff"):
        draw.text((x, y), t, font=ImageFont.load_default(size=size), fill=color)

    label(45, 28, "Terrier VPN   /   30 days", 32)
    label(45, 82, f"{sum(amounts):,.2f} RUB", 40, "#60e3bd")
    for n in range(5):
        y = 498 - 82 * n
        draw.line((130, y, 1150, y), fill="#2e435e")
        label(12, y - 11, f"{peak * n / 4:,.0f}", 17)
    for i, (day, val) in enumerate(zip(days, amounts)):
        x = 136 + i * 34
        if val:
            draw.rectangle((x, 498 - 328 * val / peak, x + 22, 498), fill="#60e3bd" if val == peak else "#73a9ff")
        if i % 4 == 0 or i == 29 and i % 4 != 1:
            label(x - 8, 518, day.strftime("%d.%m"), 17)
    label(950, 555, "MSK  /  RUB", 18)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


@router.callback_query(F.data.startswith("x:"))
async def admin_extra(call: CallbackQuery, state: FSMContext):
    actor = call.from_user.id
    if not is_admin(actor):
        return await call.answer("Нет доступа.")
    await call.answer()
    await state.clear()
    _, key, *args = call.data.split(":")
    back = [btn("↩️ В админку", "admin_menu")]
    if key in ("active", "banned", "audit", "ads"):
        page = int(args[0])
        rows = []
        text = []
        if key in ("active", "banned"):
            where = "banned=1" if key == "banned" else "last_seen>=? AND banned=0"
            params = [] if key == "banned" else [(utcnow() - timedelta(minutes=5)).isoformat()]
            people = many(
                f"SELECT * FROM users WHERE {where} ORDER BY last_seen DESC LIMIT 11 OFFSET ?",
                (*params, page * 10),
            )
            text.append("🚫 Заблокированы" if key == "banned" else "🟢 Действия за последние 5 минут")
            for r in people[:10]:
                name = "@" + r["username"] if r["username"] else r["full_name"] or r["user_id"]
                rows.append([btn(f"{name} · {r['last_action'] or '—'}", f"adm_user_card:{r['user_id']}:0")])
            more = len(people) > 10
            if not people:
                text.append("Список пуст.")
        elif key == "ads":
            items = many("SELECT * FROM campaigns ORDER BY stamp DESC LIMIT 11 OFFSET ?", (page * 10,))
            text.append("📢 <b>Рекламные ссылки</b>\nУчитывается первая регистрация по ссылке.")
            rows = [[btn("➕ Новая кампания", "x:newad")]] + [
                [btn(r["name"], "x:ad:" + r["token"])] for r in items[:10]
            ]
            more = len(items) > 10
        else:
            events = many("SELECT * FROM audit ORDER BY id DESC LIMIT 11 OFFSET ?", (page * 10,))
            text.append("📋 Журнал действий · МСК")
            text.extend(
                f"{local_date(e['stamp'])} · {e['actor']}\n{escape(e['action'][:155])}" for e in events[:10]
            )
            more = len(events) > 10
        return await screen(call, "\n\n".join(text), rows + pagination("x:" + key, page, more) + [back])
    if key == "newad":
        await state.set_state(ExtraStates.ad)
        return await screen(
            call,
            "Введите стоимость в рублях и название кампании. Например <code>1200 Канал о путешествиях</code>.",
            [back],
        )
    if key == "ad":
        code = args[0]
        ad = one("SELECT * FROM campaigns WHERE token=?", (code,))
        if not ad:
            return
        total, trials = one("SELECT COUNT(*),COALESCE(SUM(trial_used),0) FROM users WHERE campaign=?", (code,))
        buyers, cents = one(
            """SELECT COUNT(DISTINCT o.user_id),COALESCE(-SUM(delta),0) FROM operations o
                 JOIN users u ON o.user_id=u.user_id WHERE u.campaign=? AND o.kind IN ('buy','renew','present')""",
            (code,),
        )
        link = f"https://t.me/{(await call.bot.get_me()).username}?start=ad_{code}"
        price = f"{ad['cost'] / 100 / buyers:.2f} ₽" if buyers else "—"
        return await screen(
            call,
            f"📢 <b>{escape(ad['name'])}</b>\nРасходы {ad['cost'] / 100:.2f} ₽\nРегистрации {total} · триалы {trials}\n"
            f"Покупатели {buyers} · покупки {cents / 100:.2f} ₽\nСтоимость покупателя {price}\n<code>{link}</code>",
            [
                [InlineKeyboardButton(text="Скопировать", copy_text=CopyTextButton(text=link))],
                [btn("К кампаниям", "x:ads:0")],
            ],
        )
    if key == "ban":
        uid, value = map(int, args)
        if is_admin(uid) or value not in (0, 1):
            return await call.message.answer("Администраторов заблокировать нельзя.")
        change("UPDATE users SET banned=? WHERE user_id=?", (value, uid))
        if value:
            change("UPDATE subscriptions SET auto_key=NULL WHERE user_id=?", (uid,))
        audit(actor, f"{'Блокировка' if value else 'Разблокировка'} участника {uid}")
        return await _render_admin_user_card(call, uid)
    if key == "remove":
        uid, sid, page = map(int, args)
        return await screen(
            call,
            f"Удалить подписку №{sid} пользователя {uid}? Доступ будет отключён.",
            [
                [btn("Да, удалить", f"adm_u_rem_sub_exec:{uid}:{sid}:{page}")],
                [btn("Отмена", f"adm_user_card:{uid}:{page}")],
            ],
        )
    if key == "prices":
        return await screen(
            call,
            "🏷 <b>Редактор тарифов</b>",
            [
                [btn(f"{t['days']} дней · {t['price']} ₽", "x:edit:" + k)]
                for k, t in TARIFFS.items()
            ]
            + [back],
        )
    if key == "edit" and args[0] in TARIFFS:
        await state.set_state(ExtraStates.tariff)
        await state.set_data({"item": args[0]})
        t = TARIFFS[args[0]]
        return await screen(
            call,
            f"Тариф {t['days']} дней · 3 устройства · LTE-подписка: 30 ГБ.\nВведите новую цену в рублях. Сейчас: <code>{t['price']}</code>\nИзменение применяется к новым заказам.",
            [back],
        )
    if key == "report":
        return await screen(call, report_text(utcnow()), [[btn("📈 Продажи за 30 дней", "x:chart")], back])
    if key == "chart":
        photo = BufferedInputFile(await asyncio.to_thread(chart), filename="sales.png")
        return await call.message.answer_photo(
            photo, caption="Покупки за 30 дней в рублях. Зелёным отмечен максимум. Включены списания бонусов."
        )
    if key == "health":
        pending = one(
            """SELECT (SELECT COUNT(*) FROM sbp WHERE status='PENDING' AND stamp<?1)
            + (SELECT COUNT(*) FROM rp_invoices WHERE sandbox=0 AND status IN ('creating','created','processing') AND stamp<?1)""",
            ((utcnow() - timedelta(minutes=30)).isoformat(),),
        )[0]
        reserved = one("SELECT COUNT(*) FROM quotes WHERE state IN ('funded','reserved')")[0]
        return await screen(
            call,
            "🧰 <b>Состояние сервиса</b>\n"
            + escape(get_setting("health", "Первая проверка ещё не завершена"))
            + f"\nПлатежи дольше 30 мин. · {pending}\nЗаказы в обработке · {reserved}\nКопия базы · {escape(get_setting('backup_date', '—'))}",
            [[btn("🔎 Повторить сверку", "x:recheck")], back],
        )
    if key == "recheck":
        set_setting("check_now", "1")
        return await screen(call, "Проверка поставлена в очередь.", [[btn("Обновить", "x:health")], back])


@router.message(ExtraStates.ad, F.text)
async def add_ad(message: Message, state: FSMContext):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    try:
        raw, name = message.text.strip().split(maxsplit=1)
        cost = money(raw)
        if not 0 <= cost <= 10000000 or len(name) > 70:
            raise ValueError
    except ValueError:
        return await message.answer("Укажите сумму и короткое название кампании.")
    token = uuid.uuid4().hex[:16]
    change("INSERT INTO campaigns VALUES(?,?,?,?)", (token, name, round(cost * 100), utcnow().isoformat()))
    audit(uid, "Создана кампания " + name)
    await state.clear()
    await message.answer(
        "Кампания создана.", reply_markup=keyboard([[btn("Ссылка и статистика", "x:ad:" + token)]])
    )


@router.message(ExtraStates.tariff, F.text)
async def edit_plan(message: Message, state: FSMContext):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    try:
        price = int(message.text.strip())
        if not (3 <= price <= 25000):
            raise ValueError
    except ValueError:
        return await message.answer("Введите цену целым числом от 3 до 25 000 ₽.")
    key = (await state.get_data())["item"]
    if key not in DEFAULT_TARIFFS:
        return await message.answer("Тариф больше не доступен.")
    t = dict(DEFAULT_TARIFFS[key],price=price)
    change("INSERT OR REPLACE INTO tariffs VALUES(?,?)", (key, json.dumps(t)))
    TARIFFS[key] = t
    audit(uid, f"Тариф {key} · {price} ₽ · {t['days']} дн. · 3 устр.")
    await state.clear()
    await message.answer("✅ Тариф сохранён.", reply_markup=back_kb("x:prices"))


def daily_backup(now):
    folder = os.path.join(DB_DIR, "backups")
    os.makedirs(folder, exist_ok=True, mode=0o700)
    day = (now + timedelta(hours=3)).date().isoformat()
    dest = os.path.join(folder, day + ".sqlite")
    if not os.path.exists(dest):
        with db_conn() as db:
            backup = sqlite3.connect(dest + ".tmp")
            try:
                db.backup(backup, pages=128)
                if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("Проверка резервной копии не пройдена")
            finally:
                backup.close()
        os.chmod(dest + ".tmp", 0o600)
        os.replace(dest + ".tmp", dest)
    copies = sorted(x for x in os.listdir(folder) if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.sqlite", x))
    for file in copies[:-7]:
        os.remove(os.path.join(folder, file))
    set_setting("backup_date", day)


async def site_status():
    if not https_url(HEALTH_URL):
        return "Не задан адрес проверки сайта", None
    url = urlsplit(HEALTH_URL)
    writer = None
    try:
        # Только настроенный владельцем публичный адрес, без ключей подписок.
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(
                url.hostname, url.port or 443, ssl=ssl.create_default_context(), server_hostname=url.hostname
            ),
            timeout=7,
        )
        cert = writer.get_extra_info("ssl_object").getpeercert()
        days = int((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) / 86400)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            async with session.get(HEALTH_URL, allow_redirects=False) as response:
                return (
                    f"Сайт HTTP {response.status} · сертификат {days} дн.",
                    200 <= response.status < 400 and days > 7,
                )
    except Exception as e:
        return f"Сайт недоступен · {type(e).__name__}", False
    finally:
        if writer:
            writer.close()


async def service_check(bot):
    info, healthy = await site_status()
    # Read-only comparison in rotating batches, no overwrite on panel disagreement.
    cursor = int(get_setting("sync_cursor", "0"))
    sql = "SELECT * FROM subscriptions WHERE id>? AND sub_end>? ORDER BY id LIMIT 15"
    rows = many(sql, (cursor, utcnow().isoformat()))
    if not rows:
        rows = many(sql, (0, utcnow().isoformat()))
    ok = 0
    mismatches = []
    unknown = []
    for s in rows:
        data = await h1_get_client_info(s["panel_name"])
        if not isinstance(data, dict):
            unknown.append(s["id"])
            if not ok and len(unknown) >= 3:
                break
            continue
        ok += 1
        limit = data.get("device_limit")
        exp = data.get("expire")
        diff = limit is not None and str(limit) != str(s["device_limit"])
        if isinstance(exp, (float, int)) and exp > 0:
            stamp = exp / 1000 if exp > 10**11 else exp
            diff |= abs(stamp - unix_utc(parse_date(s["sub_end"]))) > 180
        if data.get("enable") is False or diff:
            mismatches.append(s["id"])
        await asyncio.sleep(0.2)
    if rows:
        set_setting("sync_cursor", str(rows[ok + len(unknown) - 1]["id"]))
    panel = "Нет активных подписок для проверки" if not rows else f"Панель ответила · {ok} из {ok + len(unknown)}"
    status = f"{local_date(utcnow())} МСК\n{info}\n{panel}"
    if mismatches:
        status += f"\nПроверьте сроки и лимиты № {', '.join(map(str, mismatches))}"
    if unknown:
        status += f"\nНет данных № {', '.join(map(str, unknown))}"
    set_setting("health", status)
    for key, value, label in [
        ("web_ok", healthy, "Сайт и сертификат"),
        ("panel_ok", bool(ok) if rows else None, "Панель"),
    ]:
        if value is None:
            continue
        previous = get_setting(key, "1")
        current = "1" if value else "0"
        if current != previous:
            await alert(
                bot,
                "error",
                OWNER_ID,
                label + (" · восстановлено" if value else " · проверьте доступность") + "\n" + escape(status),
            )
        set_setting(key, current)
    if mismatches and get_setting("last_mismatch") != str(mismatches):
        await alert(bot, "error", OWNER_ID, escape(status))
    set_setting("last_mismatch", str(mismatches))


async def maintenance_loop(bot):
    last = 0
    while True:
        try:
            now = utcnow()
            if get_setting("backup_date") != (now + timedelta(hours=3)).date().isoformat():
                await asyncio.to_thread(daily_backup, now)
            if time.monotonic() >= last or get_setting("check_now") == "1":
                set_setting("check_now", "0")
                last = time.monotonic() + 300
                await service_check(bot)
                change("DELETE FROM visits WHERE day<?", ((now - timedelta(days=60)).date().isoformat(),))
                change("UPDATE sbp SET link=NULL WHERE status!='PENDING' AND link IS NOT NULL")
                change(
                    "DELETE FROM quotes WHERE state='invoice' AND gateway='stars' AND until<?",
                    ((now - timedelta(days=30)).isoformat(),),
                )
                for r in many(
                    """SELECT id,user_id FROM sbp WHERE status='PENDING' AND stamp<?1 UNION ALL
                    SELECT oid,uid FROM rp_invoices WHERE sandbox=0 AND status IN ('creating','created','processing') AND stamp<?1 LIMIT 100""",
                    ((now - timedelta(minutes=30)).isoformat(),),
                ):
                    if change(
                        "INSERT OR IGNORE INTO deliveries VALUES(?,'done',?)",
                        ("stuck:" + r["id"], now.isoformat()),
                    ):
                        await alert(bot, "error", r["user_id"], "Более 30 минут без подтверждения · " + r["id"])
        except Exception as exc:
            logging.warning("Фоновые проверки: %s", type(exc).__name__)
        await asyncio.sleep(30)


# ================= ПРОДВИНУТАЯ АДМИН-ПАНЕЛЬ =================
def admin_kb() -> InlineKeyboardMarkup:
    _, disc = get_tariff_price(TARIFFS["1m"]["price"])
    maint = get_setting("maintenance_mode", "0") == "1"
    trial_on = get_setting("trial_enabled", "1") == "1"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [btn("🟢 Активны сейчас", "x:active:0"), btn("📊 Отчёт и график", "x:report")],
            [btn("📢 Реклама", "x:ads:0"), btn("🏷 Редактор тарифов", "x:prices")],
            [btn("🧰 Состояние сервиса", "x:health"), btn("📋 Журнал", "x:audit:0")],
            [btn("🚫 Чёрный список", "x:banned:0")],
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="adm_stats"),
                InlineKeyboardButton(text="👥 Участники", callback_data="adm_users:0"),
            ],
            [
                InlineKeyboardButton(text="📈 Финансы", callback_data="finance"),
                InlineKeyboardButton(text="📜 Операции", callback_data="ledger:0:0"),
            ],
            [
                InlineKeyboardButton(text="🔔 Уведомления и скидки", callback_data="alerts"),
            ],
            [
                InlineKeyboardButton(text="🔍 Поиск по ID или @нику", callback_data="adm_find_user"),
                InlineKeyboardButton(text="💰 Баланс по ID", callback_data="adm_add_bal"),
            ],
            [
                InlineKeyboardButton(text=f"🏷 Глобальная скидка ({disc}%)", callback_data="adm_discount"),
                InlineKeyboardButton(text="🎟 Промокоды", callback_data="adm_promos"),
            ],
            [
                InlineKeyboardButton(text="🎁 Бонус всем юзерам", callback_data="adm_mass_bonus"),
                InlineKeyboardButton(text="⏳ Продлить всем (+дни)", callback_data="adm_mass_extend"),
            ],
            [
                InlineKeyboardButton(
                    text=f"🛠 Техработы: {'ВКЛ 🔴' if maint else 'ВЫКЛ 🟢'}",
                    callback_data="adm_toggle_maint",
                ),
                InlineKeyboardButton(
                    text=f"🆓 Триал: {'ВКЛ 🟢' if trial_on else 'ВЫКЛ 🔴'}",
                    callback_data="adm_toggle_trial",
                ),
            ],
            [
                InlineKeyboardButton(text="📢 Рассылка", callback_data="adm_broadcast"),
                InlineKeyboardButton(text="👮‍♂️ Админы", callback_data="adm_admins"),
            ],
            [
                InlineKeyboardButton(text="📥 Экспорт базы (.txt)", callback_data="adm_export_users"),
                InlineKeyboardButton(text="↩️ В меню", callback_data="main_menu"),
            ],
        ]
    )


def periods():
    now = utcnow() + timedelta(hours=3)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return [
        (label, (start - timedelta(hours=3)).isoformat())
        for label, start in (
            ("Сегодня", today),
            ("7 дней", today - timedelta(days=6)),
            ("С начала месяца", today.replace(day=1)),
            ("За всё время учёта", datetime(1970, 1, 1)),
        )
    ]


def user_details(user):
    uid = user["user_id"]
    with db_conn() as db:
        stats = db.execute(
            """SELECT COALESCE(SUM(CASE WHEN kind IN ('buy','present','renew','gb','device') THEN -delta END),0),
            COALESCE(SUM(CASE WHEN kind IN ('stars','sbp','card','crypto') THEN delta END),0),
            COALESCE(SUM(CASE WHEN kind='ref' THEN delta END),0)
            FROM operations WHERE user_id=?""",
            (uid,),
        ).fetchone()
        refs = db.execute("SELECT COUNT(*) FROM users WHERE referrer_id=?", (uid,)).fetchone()[0]
        offer = db.execute(
            "SELECT until FROM offers WHERE user_id=? AND until>?", (uid, utcnow().isoformat())
        ).fetchone()
        active = db.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE user_id=? AND sub_end>?", (uid, utcnow().isoformat())
        ).fetchone()[0]
    return (
        f"📅 Регистрация: {local_date(user['created_at'])} МСК\n"
        f"🕒 Последнее действие: {local_date(user['last_seen'])} МСК · {escape(user['last_action'] or '—')}\n"
        f"🚀 Запусков /start: {user['starts']} · активных подписок: {active}\n"
        f"💳 Пополнения: {stats[1] / 100:.2f} ₽ · потрачено: {stats[0] / 100:.2f} ₽\n"
        f"👥 Приглашено: {refs} · бонусы: {stats[2] / 100:.2f} ₽ · пригласил: {user['referrer_id'] or '—'}\n"
        + (f"🏷 Скидка 20% до {local_date(offer[0])} МСК\n" if offer else "")
        + "<i>Действия и суммы с момента обновления.</i>"
    )


@router.callback_query(F.data == "finance")
async def finance(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    lines = ["📈 <b>Финансы · МСК</b>", f"Учёт с {local_date(get_setting('installed_at'))}"]
    with db_conn() as db:
        for label, stamp in periods():
            totals = {
                r[0]: (r[1], r[2] / 100)
                for r in db.execute(
                    "SELECT kind,COUNT(*),SUM(delta) FROM operations WHERE stamp>=? GROUP BY kind", (stamp,)
                )
            }
            n, sales = (
                sum(totals.get(k, (0, 0))[i] for k in ("buy", "present", "renew", "device", "gb"))
                for i in range(2)
            )
            stars = totals.get("stars", (0, 0))[1]
            other = sum(totals.get(k, (0, 0))[1] for k in ("card", "crypto"))
            sbp = totals.get("sbp", (0, 0))[1]
            lines.append(
                f"\n<b>{label}</b>\nПополнения: {sbp:.2f} ₽ СБП · {other:.2f} ₽ карты и крипта · {stars:.0f} ⭐\n"
                f"Возвраты RollyPay: {-totals.get('rp_return', (0, 0))[1]:.2f} ₽\n"
                f"Покупок: {n} · списано {-sales:.2f} ₽ · средний чек {(-sales / n if n else 0):.2f} ₽"
            )
        reserved = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(price),0) FROM quotes WHERE state='reserved'"
        ).fetchone()
        pending = db.execute("SELECT COUNT(*) FROM sbp WHERE status='PENDING'").fetchone()[0]
        pending += db.execute(
            "SELECT COUNT(*) FROM rp_invoices WHERE sandbox=0 AND status IN ('creating','created','processing')"
        ).fetchone()[0]
        review = db.execute("SELECT COUNT(*) FROM rp_invoices WHERE needs_review=1").fetchone()[0]
    lines.append(
        f"\nОжидают оплаты: {pending} · RollyPay на сверке: {review} · резервы: {reserved[0]} на {reserved[1]} ₽"
        "\n<i>Списания с баланса включают бонусы. Пополнения показаны до комиссий и возвратов.</i>"
    )
    await call.message.edit_text("\n".join(lines), reply_markup=back_kb("admin_menu"))


@router.callback_query(F.data.startswith("ledger:"))
async def ledger(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    _, who, index = call.data.split(":")
    uid, page = int(who), max(0, int(index))
    query = (
        "SELECT * FROM operations" + (" WHERE user_id=?" if uid else "") + " ORDER BY id DESC LIMIT 11 OFFSET ?"
    )
    with db_conn() as db:
        rows = db.execute(query, (uid, page * 10) if uid else (page * 10,)).fetchall()
    lines = [f"📜 <b>Операции · {uid or 'все'} · МСК</b>\nСтраница {page + 1}"]
    for row in rows[:10]:
        sub = f" · #{row['sub_id']}" if row["sub_id"] else ""
        actor = f" · админ {row['actor']}" if row["actor"] else ""
        lines.append(
            f"{local_date(row['stamp'])} · <code>{row['user_id']}</code>\n"
            f"{LABELS.get(row['kind'], 'Операция')}{sub} · {row['delta'] / 100:+.2f} ₽{actor}"
        )
    if not rows:
        lines.append("С момента обновления операций пока нет.")
    nav = []
    if page:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"ledger:{uid}:{page - 1}"))
    if len(rows) > 10:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"ledger:{uid}:{page + 1}"))
    kb = [nav] if nav else []
    kb.append(
        [InlineKeyboardButton(text="↩️ Назад", callback_data=f"adm_user_card:{uid}:0" if uid else "admin_menu")]
    )
    await call.message.edit_text("\n\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@router.callback_query((F.data == "alerts") | F.data.startswith("switch:"))
async def alerts_panel(call: CallbackQuery):
    if not is_owner(call.from_user.id):
        return await call.answer("Настройки доступны только владельцу.", show_alert=True)
    options = {"notify_" + k: v for k, v in ALERTS.items()}
    options.update(reminders="Напоминания клиентам", offers="Предложения −20%")
    with suppress(TelegramBadRequest):
        await call.answer()
    if call.data.startswith("switch:"):
        key = call.data.split(":", 1)[1]
        if key not in options:
            return
        set_setting(key, "0" if get_setting(key) == "1" else "1")
        audit(call.from_user.id, f"Уведомления · {options[key]} · {get_setting(key)}")
    rows = [
        [InlineKeyboardButton(text=("🟢 " if get_setting(k) == "1" else "⚪ ") + v, callback_data="switch:" + k)]
        for k, v in options.items()
    ]
    rows.append([InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")])
    await call.message.edit_text(
        "🔔 <b>Уведомления владельцу</b>\nВсе пункты, кроме двух нижних, управляют личными уведомлениями.\n\n"
        "Для клиентов — напоминания за 3 дня, сутки, час и при окончании. "
        "Скидка 20% на 6 часов после платной подписки, через 3 часа после пробной или регистрации без оплаты. "
        "Уже выданные скидки сохраняются до истечения срока.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data == "admin_menu")
async def cb_admin_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    if not is_admin(call.from_user.id):
        await call.answer("⛔ Нет доступа", show_alert=True)
        return
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer("⚙️ <b>Панель администратора Terrier VPN</b>", reply_markup=admin_kb())


@router.callback_query(F.data == "adm_stats")
async def cb_adm_stats(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    now_iso = utcnow().isoformat()
    price_1m, disc = get_tariff_price(TARIFFS["1m"]["price"])
    with db_conn() as conn:
        total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        active_subs = conn.execute("SELECT COUNT(*) FROM subscriptions WHERE sub_end > ?", (now_iso,)).fetchone()[
            0
        ]
        total_subs = conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0]
        trials = conn.execute("SELECT COUNT(*) FROM users WHERE trial_used = 1").fetchone()[0]
        total_bal = conn.execute("SELECT COALESCE(SUM(balance), 0) FROM users").fetchone()[0]
        active_promos = conn.execute("SELECT COUNT(*) FROM promocodes WHERE uses_left > 0").fetchone()[0]
        seen = conn.execute(
            "SELECT COUNT(*) FROM users WHERE last_seen>=?", ((utcnow() - timedelta(minutes=5)).isoformat(),)
        ).fetchone()[0]
        today = conn.execute("SELECT COUNT(*) FROM users WHERE last_seen>=?", (periods()[0][1],)).fetchone()[0]

    await call.message.edit_text(
        f"📊 <b>Статистика Terrier VPN</b>\n\n"
        f"👤 Всего пользователей: <b>{total_users}</b>\n"
        f"✅ Активных подписок: <b>{active_subs}</b> (всего: {total_subs})\n"
        f"🕒 Активны за 5 минут: <b>{seen}</b> • сегодня: <b>{today}</b>\n"
        f"🎁 Выдано триалов: <b>{trials}</b>\n"
        f"🎟 Активных промокодов: <b>{active_promos}</b>\n"
        f"🏷 Цена за 1 мес.: <b>{price_1m} ₽</b> (скидка {disc}%)\n"
        f"💰 Суммарный баланс юзеров: <b>{round(total_bal, 2)} ₽</b>",
        reply_markup=back_kb("admin_menu"),
    )


@router.callback_query(F.data == "adm_toggle_maint")
async def cb_adm_toggle_maint(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    cur = get_setting("maintenance_mode", "0")
    new_val = "0" if cur == "1" else "1"
    set_setting("maintenance_mode", new_val)
    audit(call.from_user.id, "Техработы · " + new_val)
    await call.answer(f"🛠 Режим техработ {'включён' if new_val == '1' else 'выключен'}!")
    await call.message.edit_reply_markup(reply_markup=admin_kb())


@router.callback_query(F.data == "adm_toggle_trial")
async def cb_adm_toggle_trial(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    cur = get_setting("trial_enabled", "1")
    new_val = "0" if cur == "1" else "1"
    set_setting("trial_enabled", new_val)
    audit(call.from_user.id, "Пробный доступ · " + new_val)
    await call.answer(f"🆓 Пробный период {'включён' if new_val == '1' else 'отключён'}!")
    await call.message.edit_reply_markup(reply_markup=admin_kb())


@router.callback_query(F.data == "adm_discount")
async def cb_adm_discount(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    price_1m, disc = get_tariff_price(TARIFFS["1m"]["price"])
    await state.set_state(AdminStates.waiting_global_discount)
    await call.message.edit_text(
        f"🏷 <b>Глобальная скидка на все тарифы</b>\n\n"
        f"Текущая скидка: <b>{disc}%</b> (1 мес. стоит <b>{price_1m} ₽</b> вместо {TARIFFS['1m']['price']} ₽)\n\n"
        f"Введите новый процент скидки от <code>0</code> до <code>90</code> (например: <code>25</code>, или <code>0</code> чтобы убрать скидку):",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="❌ Сбросить скидку (0%)", callback_data="adm_discount_reset")],
                [InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")],
            ]
        ),
    )


@router.callback_query(F.data == "adm_discount_reset")
async def cb_adm_discount_reset(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.clear()
    set_setting("global_discount", "0")
    audit(call.from_user.id, "Сброс общей скидки")
    await call.answer("✅ Глобальная скидка сброшена (0%)!", show_alert=True)
    await call.message.edit_text("⚙️ <b>Панель администратора Terrier VPN</b>", reply_markup=admin_kb())


@router.message(AdminStates.waiting_global_discount)
async def msg_adm_global_discount(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdecimal():
        await message.answer("⚠️ Введите целое число от 0 до 90.")
        return
    val = int(message.text.strip())
    if val < 0 or val > 90:
        await message.answer("⚠️ Процент скидки должен быть от 0 до 90.")
        return
    set_setting("global_discount", str(val))
    audit(message.from_user.id, f"Общая скидка {val}%")
    await state.clear()
    price_1m, _ = get_tariff_price(TARIFFS["1m"]["price"])
    await message.answer(
        f"✅ Глобальная скидка установлена: <b>{val}%</b>\nЦена тарифа 1 месяц теперь: <b>{price_1m} ₽</b>.",
        reply_markup=back_kb("admin_menu"),
    )


@router.callback_query(F.data == "adm_mass_bonus")
async def cb_adm_mass_bonus(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_mass_bonus)
    await call.message.edit_text(
        "🎁 <b>Массовое начисление баланса всем участникам</b>\n\n"
        "Введите сумму в рублях, которая будет зачислена каждому пользователю бота (например: <code>50</code>):",
        reply_markup=back_kb("admin_menu"),
    )


@router.message(AdminStates.waiting_mass_bonus)
async def msg_adm_mass_bonus(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    try:
        amount = money(message.text.strip())
    except ValueError:
        await message.answer("⚠️ Введите число (например: 50).")
        return
    if amount <= 0 or amount > 10000:
        await message.answer("⚠️ Сумма должна быть от 1 до 10000₽.")
        return

    return await mass_preview(message, state, "bonus", amount)


async def apply_bonus(message, state, amount):
    await state.clear()
    with db_conn() as conn:
        users = [r["user_id"] for r in conn.execute("SELECT user_id FROM users").fetchall()]
        for uid in users:
            post(conn, uid, amount, "mass", actor=message.from_user.id)
    await alert(
        message.bot, "admin", message.from_user.id, f"Массовый бонус +{amount} ₽ для {len(users)} участников"
    )

    notified = 0
    for uid in users:
        try:
            await message.bot.send_message(uid, f"💰 Вам зачислено <b>{amount} рублей</b> на баланс!")
            notified += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass

    await message.answer(
        f"✅ Бонус <b>+{amount}₽</b> начислен <b>{len(users)}</b> пользователям (уведомлено: {notified}).",
        reply_markup=back_kb("admin_menu"),
    )


@router.callback_query(F.data == "adm_mass_extend")
async def cb_adm_mass_extend(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_mass_extend_days)
    await call.message.edit_text(
        "⏳ <b>Массовое продление активных подписок</b>\n\n"
        "Введите количество дней, которое нужно прибавить ко всем активным подпискам (например: <code>3</code>):",
        reply_markup=back_kb("admin_menu"),
    )


@router.message(AdminStates.waiting_mass_extend_days)
async def msg_adm_mass_extend_days(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdecimal():
        await message.answer("⚠️ Введите целое число дней (например: 3).")
        return
    add_days = int(message.text.strip())
    if add_days <= 0 or add_days > 365:
        await message.answer("⚠️ Количество дней должно быть от 1 до 365.")
        return

    return await mass_preview(message, state, "extend", add_days)


async def apply_extend(message, state, add_days):
    await state.clear()
    now_iso = utcnow().isoformat()
    with db_conn() as conn:
        subs = conn.execute("SELECT * FROM subscriptions WHERE sub_end > ?", (now_iso,)).fetchall()

    updated = 0
    for s in subs:
        if s["user_id"] in PROCESSING_USERS:
            continue
        current = get_subscription_by_id(s["id"])
        if not current or current["sub_end"] != s["sub_end"]:
            continue
        new_end = (parse_date(s["sub_end"]) + timedelta(days=add_days)).isoformat()
        PROCESSING_USERS.add(s["user_id"])
        try:
            ok = await h1_patch_client(
                current["panel_name"],
                new_end,
                current["device_limit"],
                current["traffic_limit_gb"],
                add_days=add_days,
            )
        finally:
            PROCESSING_USERS.discard(s["user_id"])
        if ok:
            with db_conn() as conn:
                post(conn, s["user_id"], 0, "extension", s["id"], message.from_user.id)
                conn.execute("UPDATE subscriptions SET sub_end = ? WHERE id = ?", (new_end, s["id"]))
                conn.commit()
            updated += 1

    await alert(
        message.bot, "admin", message.from_user.id, f"Массовое продление на {add_days} дн. · {updated} подписок"
    )
    await message.answer(
        f"✅ Продлено активных подписок: <b>{updated}</b> из <b>{len(subs)}</b> на <b>+{add_days} дн.</b>",
        reply_markup=back_kb("admin_menu"),
    )


@router.callback_query(F.data.startswith("adm_users:"))
async def cb_adm_users(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    page = int(call.data.split(":")[1])
    per_page = 8
    offset = page * per_page

    with db_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        rows = conn.execute(
            "SELECT user_id, username, full_name, balance FROM users ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (per_page, offset),
        ).fetchall()

    total_pages = max(1, (total + per_page - 1) // per_page)
    lines = [
        f"👥 <b>Участники бота</b> (всего: {total} | стр. {page + 1}/{total_pages})\n"
        f"<i>Нажмите на пользователя, чтобы управлять балансом, подпиской или правами админа:</i>\n"
    ]
    kb_rows = []
    now_iso = utcnow().isoformat()

    with db_conn() as conn:
        for r in rows:
            uid = r["user_id"]
            uname = f"@{r['username']}" if r["username"] else (r["full_name"] or f"ID {uid}")
            cnt = conn.execute(
                "SELECT COUNT(*) FROM subscriptions WHERE user_id = ? AND sub_end > ?",
                (uid, now_iso),
            ).fetchone()[0]
            role_badge = "👑 " if is_owner(uid) else ("👮‍♂️ " if is_admin(uid) else "")
            icon = "✅" if cnt > 0 else "❌"
            lines.append(f"{icon} {role_badge}<code>{uid}</code> — {escape(uname)} | <b>{r['balance']}₽</b>")
            kb_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"{icon} {role_badge}{uname} ({r['balance']}₽)",
                        callback_data=f"adm_user_card:{uid}:{page}",
                    )
                ]
            )

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Пред. стр.", callback_data=f"adm_users:{page - 1}"))
    if offset + per_page < total:
        nav.append(InlineKeyboardButton(text="След. стр. ➡️", callback_data=f"adm_users:{page + 1}"))
    if nav:
        kb_rows.append(nav)

    kb_rows.append([InlineKeyboardButton(text="🔍 Найти по ID или @нику", callback_data="adm_find_user")])
    kb_rows.append([InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")])

    await call.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


async def _render_admin_user_card(target_msg_or_call, uid: int, back_page: int = 0, is_edit: bool = True):
    user = get_user(uid)
    if not user:
        text = "❌ Пользователь не найден."
        if is_edit:
            await target_msg_or_call.message.edit_text(text, reply_markup=back_kb("admin_menu"))
        else:
            await target_msg_or_call.answer(text, reply_markup=back_kb("admin_menu"))
        return

    subs = get_user_subscriptions(uid)
    details = user_details(user)
    sub_lines = []
    for s in subs:
        try:
            dt = local_date(s["sub_end"]) + " МСК"
        except ValueError:
            dt = s["sub_end"]
        sub_lines.append(f"• {escape(s['title'])} ({escape(s['panel_name'])}) — до {dt}")
    subs_block = "\n".join(sub_lines) if sub_lines else "• Подписок нет"

    if is_owner(uid):
        role_str = "👑 Владелец бота (защищён)"
    elif is_admin(uid):
        role_str = "👮‍♂️ Администратор"
    else:
        role_str = "👤 Пользователь"

    text = (
        f"👤 <b>Карточка участника</b>\n\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"📝 Имя: {escape(user.get('full_name') or '—')} (@{user.get('username') or '—'})\n"
        f"🛡 Роль: <b>{role_str}</b>\n"
        f"💰 Баланс: <b>{user.get('balance', 0)} ₽</b>\n"
        f"{details}\n"
        f"🎁 Триал использован: {'Да' if user.get('trial_used') else 'Нет'}\n\n"
        f"<b>Подписки:</b>\n{subs_block}"
    )

    kb_rows = [
        [
            btn(
                "✅ Разблокировать" if user["banned"] else "🚫 Заблокировать",
                f"x:ban:{uid}:{int(not user['banned'])}",
            )
        ],
        [InlineKeyboardButton(text="📜 История операций", callback_data=f"ledger:{uid}:0")],
        [
            InlineKeyboardButton(text="➕ Выдать баланс", callback_data=f"adm_u_bal_add:{uid}"),
            InlineKeyboardButton(text="➖ Забрать баланс", callback_data=f"adm_u_bal_sub:{uid}"),
        ],
        [
            InlineKeyboardButton(text="🧹 Обнулить баланс", callback_data=f"adm_u_bal_zero:{uid}:{back_page}"),
        ],
        [
            InlineKeyboardButton(text="🎁 Выдать подписку (30 дн.)", callback_data=f"adm_u_give_sub:{uid}:30"),
            InlineKeyboardButton(text="📅 Свой срок", callback_data=f"adm_u_sub_custom:{uid}"),
        ],
    ]

    if subs:
        kb_rows.append(
            [
                InlineKeyboardButton(
                    text="🗑 Снять подписку у юзера", callback_data=f"adm_u_rem_sub_list:{uid}:{back_page}"
                )
            ]
        )

    if is_owner(uid):
        kb_rows.append(
            [InlineKeyboardButton(text="👑 Владелец (права защищены)", callback_data="adm_owner_protected")]
        )
    elif is_admin(uid):
        kb_rows.append(
            [InlineKeyboardButton(text="🚫 Снять админку", callback_data=f"adm_u_toggle_adm:{uid}:{back_page}")]
        )
    else:
        kb_rows.append(
            [InlineKeyboardButton(text="👮‍♂️ Выдать админку", callback_data=f"adm_u_toggle_adm:{uid}:{back_page}")]
        )

    kb_rows.append([InlineKeyboardButton(text="↩️ К списку участников", callback_data=f"adm_users:{back_page}")])

    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    if is_edit:
        await target_msg_or_call.message.edit_text(text, reply_markup=kb)
    else:
        await target_msg_or_call.answer(text, reply_markup=kb)


@router.callback_query(F.data == "adm_owner_protected")
async def cb_adm_owner_protected(call: CallbackQuery):
    await call.answer("👑 Это владелец бота. У него нельзя забрать админку или изменить права.", show_alert=True)


@router.callback_query(F.data.startswith("adm_user_card:"))
async def cb_adm_user_card(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    parts = call.data.split(":")
    uid = int(parts[1])
    page = int(parts[2]) if len(parts) > 2 else 0
    await _render_admin_user_card(call, uid, back_page=page, is_edit=True)


@router.callback_query(F.data.startswith("adm_u_toggle_adm:"))
async def cb_adm_u_toggle_adm(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    _, uid_str, page_str = call.data.split(":")
    uid = int(uid_str)
    page = int(page_str)

    if is_owner(uid):
        await call.answer("⛔ Нельзя забрать админку у владельца бота!", show_alert=True)
        return

    if is_admin(uid):
        revoke_admin(uid)
        audit(call.from_user.id, f"Сняты права администратора {uid}")
        await call.answer(f"🚫 Админка снята с пользователя {uid}.", show_alert=True)
        try:
            await call.bot.send_message(uid, "ℹ️ Ваши права администратора в боте Terrier VPN были сняты.")
        except Exception:
            pass
    else:
        grant_admin(uid, call.from_user.id)
        await call.answer(f"👮‍♂️ Пользователю {uid} выдана админка!", show_alert=True)
        try:
            await call.bot.send_message(
                uid,
                "👮‍♂️ <b>Вам выданы права администратора в Terrier VPN!</b>\n"
                "Нажмите /start, чтобы открыть кнопку <b>«⚙️ Админ-панель»</b> в главном меню.",
            )
        except Exception:
            pass

    await alert(
        call.bot,
        "admin",
        uid,
        f"Администратор {call.from_user.id} изменил права. Админ: {'да' if is_admin(uid) else 'нет'}",
    )
    await _render_admin_user_card(call, uid, back_page=page, is_edit=True)


@router.callback_query(F.data.startswith("adm_u_rem_sub_list:"))
async def cb_adm_u_rem_sub_list(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    _, uid_str, page_str = call.data.split(":")
    uid = int(uid_str)
    page = int(page_str)
    subs = get_user_subscriptions(uid)

    if not subs:
        await call.answer("У пользователя нет активных подписок.", show_alert=True)
        await _render_admin_user_card(call, uid, back_page=page, is_edit=True)
        return

    rows = []
    for s in subs:
        try:
            dt = parse_date(s["sub_end"]).strftime("%d.%m.%Y")
        except ValueError:
            dt = s["sub_end"]
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Снять: {s['title']} (до {dt})",
                    callback_data=f"x:remove:{uid}:{s['id']}:{page}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="↩️ Назад в карточку", callback_data=f"adm_user_card:{uid}:{page}")])

    await call.message.edit_text(
        f"🗑 <b>Выберите подписку пользователя <code>{uid}</code> для снятия:</b>\n"
        f"<i>Подписка будет удалена из бота и отключена в панели.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("adm_u_rem_sub_exec:"))
async def cb_adm_u_rem_sub_exec(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    _, uid_str, sub_id_str, page_str = call.data.split(":")
    uid = int(uid_str)
    sub_id = int(sub_id_str)
    page = int(page_str)

    sub = get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != uid:
        await call.answer("❌ Подписка уже удалена.", show_alert=True)
        await _render_admin_user_card(call, uid, back_page=page, is_edit=True)
        return

    audit(call.from_user.id, f"Запрошено снятие подписки {sub_id} у {uid}")
    await call.answer("⏳ Снимаем подписку...")
    if uid in PROCESSING_USERS:
        return await call.message.answer("Пользователь выполняет операцию. Повторите позже.")
    PROCESSING_USERS.add(uid)
    try:
        if not await h1_delete_or_disable_client(sub["panel_name"], sub["vpn_uuid"]):
            await call.message.answer("⚠️ Отключение не подтверждено. Запись сохранена, повторите позже.")
            await alert(call.bot, "error", uid, "Не подтверждено отключение подписки")
            return
        delete_subscription_record(sub_id, uid)
    finally:
        PROCESSING_USERS.discard(uid)

    try:
        await call.bot.send_message(uid, f"ℹ️ Администратор аннулировал вашу подписку <b>{sub['title']}</b>.")
    except Exception:
        pass

    await call.message.answer("✅ Подписка отключена.")
    await alert(call.bot, "admin", uid, f"Администратор {call.from_user.id} снял подписку #{sub_id}")
    await _render_admin_user_card(call, uid, back_page=page, is_edit=True)
    audit(call.from_user.id, f"Снята подписка {sub_id} у {uid}")


@router.callback_query(F.data.startswith("adm_u_bal_zero:"))
async def cb_adm_u_bal_zero(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    _, uid_str, page_str = call.data.split(":")
    uid = int(uid_str)
    page = int(page_str)
    if is_owner(uid) and call.from_user.id != OWNER_ID:
        await call.answer("⛔ Нельзя изменять баланс владельца бота.", show_alert=True)
        return
    with db_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
        if row:
            post(conn, uid, -row[0], "admin", actor=call.from_user.id)
    await alert(call.bot, "admin", uid, f"Администратор {call.from_user.id} обнулил баланс")
    await call.answer("🧹 Баланс пользователя обнулён!", show_alert=True)
    await _render_admin_user_card(call, uid, back_page=page, is_edit=True)


@router.callback_query(F.data.startswith("adm_u_bal_add:"))
async def cb_adm_u_bal_add(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    uid = int(call.data.split(":")[1])
    await state.set_state(AdminStates.waiting_user_balance_delta)
    await state.update_data(target_uid=uid, mode="add")
    await call.message.edit_text(
        f"➕ <b>Выдача баланса пользователю <code>{uid}</code></b>\n\nВведите сумму в рублях (например: <code>200</code>):",
        reply_markup=back_kb(f"adm_user_card:{uid}:0"),
    )


@router.callback_query(F.data.startswith("adm_u_bal_sub:"))
async def cb_adm_u_bal_sub(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    uid = int(call.data.split(":")[1])
    if is_owner(uid) and call.from_user.id != OWNER_ID:
        await call.answer("⛔ Нельзя забирать баланс у владельца бота.", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_user_balance_delta)
    await state.update_data(target_uid=uid, mode="sub")
    await call.message.edit_text(
        f"➖ <b>Списание баланса у пользователя <code>{uid}</code></b>\n\nВведите сумму, которую нужно забрать (например: <code>100</code>):",
        reply_markup=back_kb(f"adm_user_card:{uid}:0"),
    )


@router.message(AdminStates.waiting_user_balance_delta)
async def msg_adm_user_balance_delta(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    try:
        amount = money(message.text.strip())
    except ValueError:
        await message.answer("⚠️ Введите положительное число (например: 150).")
        return
    if amount <= 0:
        await message.answer("⚠️ Сумма должна быть больше 0.")
        return

    data = await state.get_data()
    uid = data["target_uid"]
    mode = data["mode"]
    await state.clear()

    if mode == "add":
        if not update_balance(uid, amount, message.from_user.id):
            await message.answer("Недостаточно средств или пользователь не найден.")
            return
        await alert(
            message.bot, "admin", uid, f"Администратор {message.from_user.id} изменил баланс на {amount:+} ₽"
        )
        try:
            await message.bot.send_message(uid, f"💰 Вам зачислено <b>{amount} рублей</b> на баланс!")
        except Exception:
            pass
        await message.answer(f"✅ Пользователю <code>{uid}</code> зачислено <b>{amount} рублей</b>.")
    else:
        if is_owner(uid) and message.from_user.id != OWNER_ID:
            await message.answer("⛔ Нельзя забирать баланс у владельца бота.")
            return
        if not update_balance(uid, -amount, message.from_user.id):
            await message.answer("Недостаточно средств или пользователь не найден.")
            return
        await alert(
            message.bot, "admin", uid, f"Администратор {message.from_user.id} изменил баланс на {-amount:+} ₽"
        )
        await message.answer(f"✅ У пользователя <code>{uid}</code> списано <b>{amount} рублей</b>.")

    await _render_admin_user_card(message, uid, back_page=0, is_edit=False)


@router.callback_query(F.data.startswith("adm_u_give_sub:"))
async def cb_adm_u_give_sub(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    _, uid_str, days_str = call.data.split(":")
    uid = int(uid_str)
    days = int(days_str)

    await call.answer("⏳ Создаём подписку для пользователя...")
    ok, res_or_err, vpn_uuid, panel_name = await h1_create_client(
        user_id=uid,
        days=days,
        device_limit=TARIFFS["1m"]["devices"],
        traffic_limit_gb=TARIFFS["1m"]["gb"],
    )
    if not ok:
        incident(uid, "Ошибка ручной выдачи")
        await call.message.answer(f"❌ Ошибка панели: {res_or_err}")
        return

    save_new_subscription(
        user_id=uid,
        panel_name=panel_name,
        vpn_uuid=vpn_uuid,
        sub_url=res_or_err,
        days=days,
        device_limit=TARIFFS["1m"]["devices"],
        traffic_limit_gb=TARIFFS["1m"]["gb"],
    )
    audit(call.from_user.id, f"Выдана подписка · {uid} · {days} дн.")
    try:
        await call.bot.send_message(
            uid,
            f"🎁 Администратор выдал вам подписку <b>Terrier VPN</b> на <b>{days} дн.</b>!\n"
            f"Она уже доступна в разделе <b>«🔐 Мои подписки»</b>.",
        )
    except Exception:
        pass

    await call.message.answer(f"✅ Подписка на {days} дн. выдана!")
    await alert(call.bot, "admin", uid, f"Выдана подписка на {days} дн. администратором {call.from_user.id}")
    await _render_admin_user_card(call, uid, back_page=0, is_edit=True)


@router.callback_query(F.data.startswith("adm_u_sub_custom:"))
async def cb_adm_u_sub_custom(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    uid = int(call.data.split(":")[1])
    await state.set_state(AdminStates.waiting_user_sub_days)
    await state.update_data(target_uid=uid)
    await call.message.edit_text(
        f"📅 <b>Выдача подписки пользователю <code>{uid}</code></b>\n\nВведите количество дней (например: <code>14</code>):",
        reply_markup=back_kb(f"adm_user_card:{uid}:0"),
    )


@router.message(AdminStates.waiting_user_sub_days)
async def msg_adm_user_sub_days(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdecimal():
        await message.answer("⚠️ Введите целое число дней.")
        return
    days = int(message.text.strip())
    if days <= 0 or days > 3650:
        await message.answer("⚠️ Срок должен быть от 1 до 3650 дней.")
        return

    data = await state.get_data()
    uid = data["target_uid"]
    await state.clear()

    ok, res_or_err, vpn_uuid, panel_name = await h1_create_client(
        user_id=uid,
        days=days,
        device_limit=TARIFFS["1m"]["devices"],
        traffic_limit_gb=TARIFFS["1m"]["gb"],
    )
    if not ok:
        incident(uid, "Ошибка ручной выдачи")
        await message.answer(f"❌ Ошибка панели: {res_or_err}", reply_markup=back_kb("admin_menu"))
        return

    save_new_subscription(
        user_id=uid,
        panel_name=panel_name,
        vpn_uuid=vpn_uuid,
        sub_url=res_or_err,
        days=days,
        device_limit=TARIFFS["1m"]["devices"],
        traffic_limit_gb=TARIFFS["1m"]["gb"],
    )
    audit(message.from_user.id, f"Выдана подписка · {uid} · {days} дн.")
    try:
        await message.bot.send_message(
            uid,
            f"🎁 Администратор выдал вам подписку <b>Terrier VPN</b> на <b>{days} дн.</b>!\n"
            f"Откройте <b>«🔐 Мои подписки»</b> для подключения.",
        )
    except Exception:
        pass

    await alert(message.bot, "admin", uid, f"Выдана подписка на {days} дн. администратором {message.from_user.id}")
    await message.answer(f"✅ Подписка на <b>{days} дн.</b> успешно выдана пользователю <code>{uid}</code>.")
    await _render_admin_user_card(message, uid, back_page=0, is_edit=False)


@router.callback_query(F.data == "adm_find_user")
async def cb_adm_find_user(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_user_search)
    await call.message.edit_text(
        "🔍 <b>Поиск пользователя</b>\n\nОтправьте Telegram ID или @username:",
        reply_markup=back_kb("admin_menu"),
    )


@router.message(AdminStates.waiting_user_search)
async def msg_adm_find_user(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    name = message.text.strip().lstrip("@")
    if re.fullmatch("[0-9]{1,18}", name):
        uid = int(name)
    else:
        row = one(
            "SELECT user_id FROM users WHERE username=? COLLATE NOCASE AND username!='' ORDER BY last_seen DESC LIMIT 1",
            (name,),
        )
        if not row:
            return await message.answer("Пользователь не найден. Попробуйте ID.")
        uid = row[0]
    await state.clear()
    await _render_admin_user_card(message, uid, back_page=0, is_edit=False)


@router.callback_query(F.data == "adm_add_bal")
async def cb_adm_add_bal(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_balance_input)
    await call.message.edit_text(
        "💰 <b>Выдача / списание баланса по ID</b>\n\n"
        "Отправьте ID пользователя и сумму через пробел:\n"
        "Пример: <code>1991878700 500</code> (или <code>1991878700 -100</code> чтобы забрать баланс)",
        reply_markup=back_kb("admin_menu"),
    )


@router.message(AdminStates.waiting_balance_input)
async def msg_adm_add_bal(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    parts = message.text.strip().split()
    if len(parts) != 2 or not re.fullmatch(r"[0-9]{1,18}", parts[0]):
        await message.answer("⚠️ Формат: <code>ID СУММА</code> (например: <code>1991878700 300</code>)")
        return
    try:
        uid = int(parts[0])
        amount = money(parts[1])
    except ValueError:
        await message.answer("⚠️ Неверная сумма.")
        return

    user = get_user(uid)
    if not user:
        await message.answer("❌ Пользователь с таким ID ещё не запускал бота.")
        return

    if amount < 0 and is_owner(uid) and message.from_user.id != OWNER_ID:
        await message.answer("⛔ Нельзя забирать баланс у владельца бота.")
        return

    if not update_balance(uid, amount, message.from_user.id):
        await message.answer("Недостаточно средств или пользователь не найден.")
        return
    await alert(message.bot, "admin", uid, f"Администратор {message.from_user.id} изменил баланс на {amount:+} ₽")
    await state.clear()
    await message.answer(
        f"✅ Баланс пользователя <code>{uid}</code> изменён на <b>{amount:+}₽</b>.",
        reply_markup=back_kb("admin_menu"),
    )
    if amount > 0:
        try:
            await message.bot.send_message(uid, f"💰 Вам зачислено <b>{amount} рублей</b> на баланс!")
        except Exception:
            pass


@router.callback_query((F.data == "adm_promos") | F.data.startswith("codes:"))
async def cb_adm_promos(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.clear()
    page = int(call.data.split(":")[1]) if ":" in call.data else 0
    if page or call.data.startswith("codes:"):
        await call.answer()
    promos = many("SELECT rowid AS num,* FROM promocodes ORDER BY rowid DESC LIMIT 9 OFFSET ?", (8 * page,))
    rows = [[btn("➕ Создать промокод", "adm_new_promo")]]
    lines = ["🎟 <b>Промокоды</b>"]
    for p in promos[:8]:
        expiry = local_date(p["expires"]) if p["expires"] else "без срока"
        lines.append(
            f"<code>{escape(p['code'])}</code> · {PROMO_TYPES[p['kind']]} {p['amount']:g} · осталось {p['uses_left']} · {expiry}"
        )
        rows.append([btn("🗑 " + p["code"], f"pc:del:{p['num']}")])
    await screen(
        call,
        "\n".join(lines),
        rows + pagination("codes", page, len(promos) > 8) + [[btn("↩️ В админку", "admin_menu")]],
    )


@router.callback_query((F.data == "adm_new_promo") | F.data.startswith("pc:"))
async def promo_builder(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    uid = call.from_user.id
    await call.answer()
    cancel = [btn("Отмена", "adm_promos")]
    if call.data == "adm_new_promo":
        await state.clear()
        await state.set_state(ExtraStates.promo)
        return await screen(
            call,
            "🎟 Выберите тип промокода",
            [[btn(label, "pc:type:" + key)] for key, label in PROMO_TYPES.items()] + [cancel],
        )
    _, step, value = call.data.split(":")
    if step in ("del", "yes"):
        p = one("SELECT code FROM promocodes WHERE rowid=?", (value,))
        if not p:
            return
        if step == "del":
            return await screen(
                call, "Удалить код " + escape(p[0]) + "?", [[btn("Удалить", "pc:yes:" + value)], cancel]
            )
        if one("SELECT 1 FROM vouchers WHERE code=? AND status='pending'", (p[0],)):
            return await call.message.answer("Код обрабатывается. Повторите позже.")
        with db_conn() as db:
            db.execute("DELETE FROM promocodes WHERE code=?", (p[0],))
            db.execute("DELETE FROM promo_uses WHERE code=?", (p[0],))
        audit(uid, "Удалён код " + p[0])
        return await screen(call, "Код удалён.", [[btn("Промокоды", "adm_promos")]])
    if await state.get_state() != ExtraStates.promo.state:
        return await call.message.answer("Откройте создание промокода заново.")
    d = await state.get_data()
    if step == "type" and value in PROMO_TYPES:
        await state.set_data({"kind": value, "stage": "amount"})
        values = {
            "cash": [50, 100, 150, 300],
            "days": [1, 3, 7, 30],
            "gb": [5, 10, 25, 100],
            "discount": [5, 10, 15, 20, 30, 50],
            "devices": [1, 2, 3, 5],
        }[value]
        return await screen(
            call,
            PROMO_TYPES[value] + " · выберите размер или отправьте число",
            [
                [btn(str(n), f"pc:amount:{n}") for n in values[:3]],
                [btn(str(n), f"pc:amount:{n}") for n in values[3:]],
                cancel,
            ],
        )
    if d.get("stage") != step:
        return await call.message.answer("Шаг устарел. Используйте последнее сообщение.")
    if step in ("amount", "count"):
        return await promo_number(call.message, state, d, value)
    if step == "life" and value in ("0", "1", "7", "30"):
        await state.update_data(life=int(value), stage="audience")
        return await screen(
            call,
            "Кому доступен код?",
            [[btn("Всем", "pc:audience:0"), btn("Только новым", "pc:audience:1")], cancel],
        )
    if step == "audience":
        await state.update_data(audience=int(value), stage="name")
        return await screen(
            call,
            "Пришлите название кода или создайте автоматически.",
            [[btn("Сгенерировать", "pc:name:auto")], cancel],
        )
    if step == "name":
        return await preview_code(call.message, state, d, "TV" + uuid.uuid4().hex[:8].upper())
    if step == "save":
        until = (utcnow() + timedelta(days=d["life"])).isoformat() if d["life"] else None
        if not change(
            "INSERT OR IGNORE INTO promocodes(code,amount,uses_left,created_at,kind,expires,new_only) VALUES(?,?,?,?,?,?,?)",
            (d["code"], d["amount"], d["count"], utcnow().isoformat(), d["kind"], until, d["audience"]),
        ):
            await state.update_data(stage="name")
            return await call.message.answer("Такой код уже есть. Отправьте другое название.")
        audit(uid, "Создан промокод " + d["code"])
        await state.clear()
        await screen(call, f"✅ Код <code>{d['code']}</code> создан.", [[btn("К списку", "adm_promos")]])


async def promo_number(message, state, d, value):
    field = d["stage"]
    maximum = (
        100000
        if field == "count"
        else {"days": 3650, "cash": 100000, "discount": 90, "gb": 10000, "devices": 100}[d["kind"]]
    )
    if not re.fullmatch("[0-9]{1,6}", value) or not 1 <= int(value) <= maximum:
        return await message.answer(f"Введите целое число от 1 до {maximum}.")
    if field == "amount":
        await state.update_data(amount=int(value), stage="count")
        text = "Выберите число активаций или отправьте своё значение."
        rows = [[btn(str(n), f"pc:count:{n}") for n in (1, 5, 10, 50, 100)]]
    else:
        await state.update_data(count=int(value), stage="life")
        text = "Сколько действует сам код?"
        rows = [[btn(f"{n} дн.", f"pc:life:{n}") for n in (1, 7, 30)], [btn("Без срока", "pc:life:0")]]
    await message.answer(text, reply_markup=keyboard(rows + [[btn("Отмена", "adm_promos")]]))


async def preview_code(message, state, d, code):
    if not re.fullmatch("[А-ЯЁA-Z0-9_-]{1,24}", code):
        return await message.answer("Код должен содержать от 1 до 24 букв, цифр, _ или дефисов.")
    await state.update_data(code=code, stage="save")
    await message.answer(
        f"<code>{code}</code> · {PROMO_TYPES[d['kind']]} +{d['amount']} · {d['count']} активаций\n"
        f"Срок в днях — {d['life'] or 'без ограничения'} · {'новым' if d['audience'] else 'всем'}",
        reply_markup=keyboard([[btn("✅ Создать", "pc:save:yes"), btn("Отмена", "adm_promos")]]),
    )


@router.message(ExtraStates.promo, F.text)
async def code_text(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        d = await state.get_data()
        if d.get("stage") in ("amount", "count"):
            await promo_number(message, state, d, message.text.strip())
        elif d.get("stage") == "name":
            await preview_code(message, state, d, message.text.strip().upper())


GROUPS = {
    "all": "Все",
    "paid": "Покупатели",
    "new": "Без подписок",
    "ex": "Ушедшие",
    "trial": "Активный триал",
    "active": "Активная подписка",
}


def audience(group):
    active = "EXISTS(SELECT 1 FROM subscriptions s WHERE s.user_id=u.user_id AND s.sub_end>?)"
    sql = {
        "all": "1",
        "paid": "EXISTS(SELECT 1 FROM operations o WHERE o.user_id=u.user_id AND o.kind IN ('buy','renew','present'))",
        "new": "had_sub=0",
        "active": active,
        "ex": "had_sub=1 AND NOT " + active,
        "trial": "EXISTS(SELECT 1 FROM subscriptions s WHERE s.user_id=u.user_id AND s.kind='trial' AND s.sub_end>?)",
    }[group]
    return [
        r[0]
        for r in many(
            "SELECT user_id FROM users u WHERE banned=0 AND " + sql, (utcnow().isoformat(),) if "?" in sql else ()
        )
    ]


@router.callback_query((F.data == "adm_broadcast") | F.data.startswith("cast:"))
async def broadcast(call: CallbackQuery, state: FSMContext):
    uid = call.from_user.id
    if not is_admin(uid):
        return
    await call.answer()
    if call.data == "adm_broadcast":
        await state.clear()
        return await screen(
            call,
            "📢 Выберите получателей",
            [[btn(text, "cast:" + key)] for key, text in GROUPS.items()] + [[btn("Отмена", "admin_menu")]],
        )
    key = call.data.split(":")[1]
    if key in GROUPS:
        await state.set_state(ExtraStates.broadcast)
        await state.set_data({"group": key})
        return await screen(
            call,
            f"Получатели · {GROUPS[key]}. Отправьте текст или фото для предпросмотра.",
            [[btn("Отмена", "admin_menu")]],
        )
    d = await state.get_data()
    if key != d.get("confirm") or not d.get("mid"):
        return await call.message.answer("Рассылка уже запущена или отменена.")
    await state.clear()
    users = d["recipients"]
    sent = 0
    audit(uid, f"Запущена рассылка · {GROUPS[d['group']]} · {len(users)} чел.")
    for user in users:
        if blocked(user):
            continue
        try:
            await call.bot.copy_message(chat_id=user, from_chat_id=uid, message_id=d["mid"])
            sent += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
            with suppress(Exception):
                await call.bot.copy_message(chat_id=user, from_chat_id=uid, message_id=d["mid"])
                sent += 1
        except Exception:
            pass
        await asyncio.sleep(0.06)
    await call.message.answer(f"Доставлено {sent} из {len(users)}.", reply_markup=back_kb("admin_menu"))


@router.message(ExtraStates.broadcast)
async def cast_preview(message: Message, state: FSMContext):
    uid = message.from_user.id
    if not is_admin(uid) or not (message.text or message.photo):
        return
    group = (await state.get_data())["group"]
    ids = audience(group)
    nonce = uuid.uuid4().hex[:12]
    copied = await message.copy_to(uid)
    await state.update_data(recipients=ids, mid=copied.message_id, confirm=nonce)
    await message.answer(
        f"Предпросмотр выше. Получатели · {GROUPS[group]} · {len(ids)} чел.",
        reply_markup=keyboard([[btn("📢 Отправить", "cast:" + nonce), btn("Отмена", "admin_menu")]]),
    )


async def mass_preview(message, state, kind, n):
    nonce = uuid.uuid4().hex[:12]
    await state.set_state(ExtraStates.mass)
    await state.set_data({"nonce": nonce, "kind": kind, "n": n, "mid": message.message_id})
    if kind == "bonus":
        total = one("SELECT COUNT(*) FROM users")[0]
        text = f"Начислить {n} ₽ каждому из {total} участников? Всего {total * n:.2f} ₽."
    else:
        total = one("SELECT COUNT(*) FROM subscriptions WHERE sub_end>?", (utcnow().isoformat(),))[0]
        text = f"Продлить все активные подписки ({total}) на {n} дн.?"
    await message.answer(
        text, reply_markup=keyboard([[btn("Подтвердить", "mass:" + nonce), btn("Отмена", "admin_menu")]])
    )


@router.callback_query(F.data.startswith("mass:"))
async def confirm_mass(call: CallbackQuery, state: FSMContext):
    d = await state.get_data()
    if not is_admin(call.from_user.id) or d.get("nonce") != call.data.split(":")[1]:
        return await call.answer("Запрос устарел.")
    await state.clear()
    await call.answer()
    audit(call.from_user.id, f"Массовая операция {d['kind']} · {d['n']}")
    msg = call.message.model_copy(update={"from_user": call.from_user}).as_(call.bot)
    await (apply_bonus if d["kind"] == "bonus" else apply_extend)(msg, state, d["n"])


@router.callback_query(F.data == "adm_admins")
async def cb_adm_admins(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    with db_conn() as conn:
        rows = conn.execute("SELECT user_id FROM admins").fetchall()

    lines = ["👮‍♂️ <b>Администраторы бота:</b>\n"]
    kb_rows = []
    for r in rows:
        aid = r["user_id"]
        if is_owner(aid) or aid in INITIAL_ADMINS:
            lines.append(f"• <code>{aid}</code> (👑 владелец — снять нельзя)")
        else:
            lines.append(f"• <code>{aid}</code>")
            kb_rows.append(
                [InlineKeyboardButton(text=f"🗑 Снять админа {aid}", callback_data=f"adm_del_admin:{aid}")]
            )

    lines.append("\nЧтобы выдать админку, отправьте Telegram ID пользователя или выберите его в «👥 Участники»:")
    kb_rows.append([InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")])

    await state.set_state(AdminStates.waiting_new_admin)
    await call.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


@router.callback_query(F.data.startswith("adm_del_admin:"))
async def cb_adm_del_admin(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    aid = int(call.data.split(":")[1])
    if is_owner(aid) or aid in INITIAL_ADMINS:
        await call.answer("⛔ Нельзя снять админку у владельца бота!", show_alert=True)
        return
    revoke_admin(aid)
    audit(call.from_user.id, f"Сняты права администратора {aid}")
    await alert(call.bot, "admin", aid, f"Администратор {call.from_user.id} снял права администратора")
    await call.answer(f"🗑 Администратор {aid} снят.", show_alert=True)
    await cb_adm_admins(call, state)


@router.message(AdminStates.waiting_new_admin)
async def msg_adm_new_admin(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    if not re.fullmatch(r"[0-9]{1,18}", message.text.strip()):
        await message.answer("⚠️ Отправьте числовой Telegram ID.")
        return
    new_id = int(message.text.strip())
    grant_admin(new_id, message.from_user.id)
    await alert(message.bot, "admin", new_id, f"Администратор {message.from_user.id} выдал права администратора")
    await state.clear()
    try:
        await message.bot.send_message(
            new_id,
            "👮‍♂️ <b>Вам выданы права администратора в Terrier VPN!</b>\n"
            "Нажмите /start, чтобы открыть <b>«⚙️ Админ-панель»</b>.",
        )
    except Exception:
        pass
    await message.answer(
        f"✅ Пользователь <code>{new_id}</code> назначен администратором!",
        reply_markup=back_kb("admin_menu"),
    )


@router.callback_query(F.data == "adm_export_users")
async def cb_adm_export_users(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    audit(call.from_user.id, "Создана выгрузка участников")
    await call.answer("📥 Формируем выгрузку...")
    with db_conn() as conn:
        users = conn.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()

    buf = io.StringIO()
    buf.write("USER_ID | USERNAME | FULL_NAME | BALANCE | TRIAL_USED | CREATED_AT\n")
    buf.write("-" * 80 + "\n")
    for u in users:
        buf.write(
            f"{u['user_id']} | @{u['username'] or '-'} | {u['full_name'] or '-'} | "
            f"{u['balance']} RUB | trial={u['trial_used']} | {u['created_at'] or '-'}\n"
        )

    file_bytes = buf.getvalue().encode("utf-8")
    doc = BufferedInputFile(file_bytes, filename=f"terrier_users_{utcnow().strftime('%Y%m%d')}.txt")
    await call.message.answer_document(doc, caption=f"📥 Выгрузка базы пользователей ({len(users)} чел.)")


# ================= ЗАПУСК БОТА =================
async def main():
    if not BOT_TOKEN:
        raise RuntimeError("Не задана переменная окружения BOT_TOKEN!")
    if not PANEL_API_KEY:
        raise RuntimeError("Укажите новый PANEL_API_KEY в переменных окружения хостинга.")
    old_path = os.path.join("data", "database.db")
    if (
        os.path.isfile(old_path)
        and not os.path.isfile(DB_PATH)
        and os.path.realpath(old_path) != os.path.realpath(DB_PATH)
    ):
        raise RuntimeError(
            "Найдена старая data/database.db. Укажите DATA_DIR с действующей базой или перенесите её перед запуском."
        )
    if os.path.isfile(DB_PATH):
        with db_conn() as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(users)")}
            backup_path = DB_PATH + ".before_rollypay"
            if cols and not os.path.exists(backup_path):
                backup = sqlite3.connect(backup_path + ".tmp")
                try:
                    db.backup(backup)
                finally:
                    backup.close()
                os.replace(backup_path + ".tmp", backup_path)
    init_db()
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=False)
    runner = await rp_start()
    workers = [
        asyncio.create_task(job(bot))
        for job in (notifications_loop, sbp_loop, rp_loop, report_loop, renewal_loop, maintenance_loop)
    ]
    logging.info("Terrier VPN Bot запущен.")
    try:
        await dp.start_polling(bot)
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        if runner:
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
