import asyncio
import io
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import quote

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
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
from dotenv import load_dotenv

load_dotenv()

# ================= НАСТРОЙКИ И ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
PANEL_URL = os.getenv("PANEL_URL", "https://s-25174.de2.hopnode.icu/api").strip().rstrip("/")
PANEL_API_KEY = os.getenv(
    "PANEL_API_KEY",
    "ceb255b0e0ac47adb5dda7823395975d02e68e2296ca4b1aa7060d9692a91230",
).strip()

GITHUB_RAW_BASE = os.getenv(
    "GITHUB_RAW_BASE",
    "https://raw.githubusercontent.com/syetolog2011-sudo/123456/main",
).strip().rstrip("/")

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
SBP_PAY_URL = os.getenv("SBP_PAY_URL", SUPPORT_URL).strip()
CARD_PAY_URL = os.getenv("CARD_PAY_URL", SUPPORT_URL).strip()
CRYPTO_PAY_URL = os.getenv("CRYPTO_PAY_URL", SUPPORT_URL).strip()

PRIVACY_POLICY_URL = "https://teletype.in/@terriervpnhelp/vU8p96hYkmM"
TERMS_OF_USE_URL = "https://teletype.in/@terriervpnhelp/bEk_xxQ5_sO"

OWNER_ID = 1991878700
INITIAL_ADMINS = {OWNER_ID}

# Пробная подписка (лимит 10 ГБ)
TRIAL_DAYS = 3
TRIAL_DEVICES = 3
TRIAL_GB = 10

# Тарифы при покупке и продлении подписки (0 ГБ = безлимит)
TARIFFS = {
    "7d": {"title": "7 дней", "days": 7, "price": 49, "devices": 5, "gb": 0},
    "1m": {"title": "1 месяц", "days": 30, "price": 149, "devices": 5, "gb": 0},
    "3m": {"title": "3 месяца", "days": 90, "price": 399, "devices": 5, "gb": 0},
    "6m": {"title": "6 месяцев", "days": 180, "price": 699, "devices": 5, "gb": 0},
    "12m": {"title": "1 год", "days": 365, "price": 1199, "devices": 10, "gb": 0},
}

# Пакеты докупки устройств и гигабайт
ADD_DEVICES_PACKS = {
    "dev_1": {"label": "+1 устройство — 49₽", "devices": 1, "price": 49},
    "dev_3": {"label": "+3 устройства — 119₽", "devices": 3, "price": 119},
}
ADD_GB_PACKS = {
    "gb_25": {"label": "+25 ГБ — 49₽", "gb": 25, "price": 49},
    "gb_100": {"label": "+100 ГБ — 129₽", "gb": 100, "price": 129},
}

DB_DIR = "data"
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
def db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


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
                        datetime.utcnow().isoformat(),
                    ),
                )

        defaults = {
            "global_discount": "0",
            "maintenance_mode": "0",
            "trial_enabled": "1",
        }
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

        for admin_id in INITIAL_ADMINS:
            conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by, added_at) VALUES (?, ?, ?)",
                (admin_id, 0, datetime.utcnow().isoformat()),
            )
        conn.commit()


def get_setting(key: str, default: str = "") -> str:
    with db_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str):
    with db_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))
        conn.commit()


def get_tariff_price(base_price: int) -> tuple[int, int]:
    try:
        disc = max(0, min(99, int(get_setting("global_discount", "0"))))
    except ValueError:
        disc = 0
    if disc == 0:
        return base_price, 0
    final_price = max(1, round(base_price * (100 - disc) / 100))
    return final_price, disc


def ensure_user(user_id: int, username: str = "", full_name: str = "", referrer_id: Optional[int] = None):
    with db_conn() as conn:
        row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            ref = referrer_id if referrer_id and referrer_id != user_id else None
            conn.execute(
                """
                INSERT INTO users (user_id, username, full_name, balance, trial_used, referrer_id, ref_rewarded, created_at)
                VALUES (?, ?, ?, 0, 0, ?, 0, ?)
                """,
                (user_id, username or "", full_name or "", ref, datetime.utcnow().isoformat()),
            )
        else:
            conn.execute(
                "UPDATE users SET username = ?, full_name = ? WHERE user_id = ?",
                (username or "", full_name or "", user_id),
            )
        conn.commit()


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
            (user_id, added_by, datetime.utcnow().isoformat()),
        )
        conn.commit()


def revoke_admin(user_id: int) -> bool:
    if is_owner(user_id) or user_id in INITIAL_ADMINS:
        return False
    with db_conn() as conn:
        conn.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))
        conn.commit()
    return True


def update_balance(user_id: int, delta: float):
    with db_conn() as conn:
        conn.execute(
            "UPDATE users SET balance = MAX(0, ROUND(COALESCE(balance, 0) + ?, 2)) WHERE user_id = ?",
            (delta, user_id),
        )
        conn.commit()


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
) -> dict:
    existing = get_user_subscriptions(user_id)
    num = len(existing) + 1
    title = custom_title or (f"🎁 Пробная - №{num}" if mark_trial else f"⚡ VPN - №{num}")
    now = datetime.utcnow()
    end_iso = (now + timedelta(days=days)).isoformat()

    with db_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO subscriptions (user_id, title, panel_name, vpn_uuid, sub_url, device_limit, traffic_limit_gb, sub_end, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, title, panel_name, vpn_uuid, sub_url, device_limit, traffic_limit_gb, end_iso, now.isoformat()),
        )
        sub_id = cur.lastrowid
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
        conn.commit()

    return get_subscription_by_id(sub_id)


def delete_subscription_record(sub_id: int, user_id: int):
    with db_conn() as conn:
        conn.execute("DELETE FROM subscriptions WHERE id = ? AND user_id = ?", (sub_id, user_id))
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


# ================= РАБОТА С API ПАНЕЛИ H1 =================
def _fmt_gb(val_bytes_or_gb) -> float:
    try:
        v = float(val_bytes_or_gb or 0)
        if v > 100_000:
            return round(v / (1024 ** 3), 2)
        return round(v, 2)
    except (ValueError, TypeError):
        return 0.0


async def h1_create_client(
    user_id: int,
    days: int,
    device_limit: int,
    traffic_limit_gb: int,
) -> tuple[bool, str, str, str]:
    existing = get_user_subscriptions(user_id)
    idx = len(existing) + 1
    panel_name = f"tg_{user_id}_{idx}_{uuid.uuid4().hex[:4]}" if idx > 1 else f"tg_{user_id}"
    client_uuid = str(uuid.uuid4())

    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    expire_ts = int((datetime.utcnow() + timedelta(days=days)).timestamp())
    payload = {
        "name": panel_name,
        "uuid": client_uuid,
        "days": days,
        "expire": expire_ts,
        "device_limit": device_limit,
        "traffic_limit": traffic_limit_gb,
        "enable": True,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{PANEL_URL}/create", json=payload, headers=headers, timeout=15) as resp:
                text_resp = await resp.text()
                if resp.status in (200, 201):
                    data = await resp.json()
                    c_obj = data.get("client") or data.get("data") or data
                    sub_url = (
                        c_obj.get("subscription_url")
                        or c_obj.get("sub_url")
                        or data.get("subscription_url")
                        or data.get("sub_url")
                        or data.get("url")
                    )
                    real_name = c_obj.get("name") or panel_name
                    real_uuid = c_obj.get("uuid") or client_uuid
                    if sub_url:
                        return True, sub_url, real_uuid, real_name
                    return False, f"Панель не вернула ссылку подписки: {text_resp[:180]}", real_uuid, real_name

                if resp.status in (400, 409, 422):
                    async with session.patch(
                        f"{PANEL_URL}/clients/{panel_name}",
                        json=payload,
                        headers=headers,
                        timeout=15,
                    ) as p_resp:
                        if p_resp.status in (200, 201):
                            p_data = await p_resp.json()
                            c_obj = p_data.get("client") or p_data.get("data") or p_data
                            sub_url = (
                                c_obj.get("subscription_url")
                                or c_obj.get("sub_url")
                                or p_data.get("subscription_url")
                            )
                            if sub_url:
                                return True, sub_url, client_uuid, panel_name

                return False, f"Ошибка панели H1 (HTTP {resp.status}): {text_resp[:180]}", client_uuid, panel_name
    except Exception as e:
        return False, f"Нет связи с панелью H1: {e}", client_uuid, panel_name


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
    expire_ts = int(datetime.fromisoformat(new_end_iso).timestamp())
    payload = {
        "expire": expire_ts,
        "device_limit": device_limit,
        "traffic_limit": traffic_limit_gb,
        "enable": True,
    }
    if add_days > 0:
        payload["days"] = add_days
    try:
        async with aiohttp.ClientSession() as session:
            async with session.patch(
                f"{PANEL_URL}/clients/{panel_name}",
                json=payload,
                headers=headers,
                timeout=15,
            ) as resp:
                return resp.status in (200, 201)
    except Exception as e:
        logging.warning(f"H1 patch error ({panel_name}): {e}")
        return False


async def h1_delete_or_disable_client(panel_name: str) -> bool:
    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.delete(f"{PANEL_URL}/clients/{panel_name}", headers=headers, timeout=15) as resp:
                if resp.status in (200, 204, 404):
                    return True
            async with session.patch(
                f"{PANEL_URL}/clients/{panel_name}",
                json={"enable": False, "expire": 1},
                headers=headers,
                timeout=15,
            ) as p_resp:
                return p_resp.status in (200, 201, 204)
    except Exception as e:
        logging.warning(f"H1 delete/disable error ({panel_name}): {e}")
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
        logging.warning(f"H1 get_client error ({panel_name}): {e}")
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
        ("POST", f"{PANEL_URL}/clients/{panel_name}/devices/delete", {"device": device_key, "ip": device_key, "id": device_key}),
        ("POST", f"{PANEL_URL}/clients/{panel_name}/remove-device", {"device": device_key, "ip": device_key, "id": device_key}),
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


async def process_referral_signup_reward(bot: Bot, invited_user_id: int):
    user = get_user(invited_user_id)
    if not user or not user.get("referrer_id") or user.get("ref_rewarded"):
        return

    ref_id = user["referrer_id"]
    if ref_id == invited_user_id:
        return

    with db_conn() as conn:
        conn.execute("UPDATE users SET ref_rewarded = 1 WHERE user_id = ?", (invited_user_id,))
        conn.commit()

    ref_subs = get_user_subscriptions(ref_id)
    now = datetime.utcnow()
    active_sub = None
    for s in ref_subs:
        try:
            if datetime.fromisoformat(s["sub_end"]) > now:
                active_sub = s
                break
        except ValueError:
            pass

    if active_sub:
        new_end_iso = (datetime.fromisoformat(active_sub["sub_end"]) + timedelta(days=1)).isoformat()
        ok = await h1_patch_client(
            active_sub["panel_name"],
            new_end_iso,
            active_sub["device_limit"],
            active_sub["traffic_limit_gb"],
            add_days=1,
        )
        if ok:
            with db_conn() as conn:
                conn.execute("UPDATE subscriptions SET sub_end = ? WHERE id = ?", (new_end_iso, active_sub["id"]))
                conn.commit()
            try:
                await bot.send_message(
                    ref_id,
                    f"🎉 По вашей реферальной ссылке пришёл новый участник и подписался на канал!\n"
                    f"⏳ Ваша подписка <b>{active_sub['title']}</b> продлена на <b>+1 день</b>!",
                )
            except Exception:
                pass
    else:
        ok, res_or_err, vpn_uuid, panel_name = await h1_create_client(
            user_id=ref_id,
            days=1,
            device_limit=TARIFFS["1m"]["devices"],
            traffic_limit_gb=TARIFFS["1m"]["gb"],
        )
        if ok:
            save_new_subscription(
                user_id=ref_id,
                panel_name=panel_name,
                vpn_uuid=vpn_uuid,
                sub_url=res_or_err,
                days=1,
                device_limit=TARIFFS["1m"]["devices"],
                traffic_limit_gb=TARIFFS["1m"]["gb"],
                custom_title="🎁 Бонус за друга",
            )
            try:
                await bot.send_message(
                    ref_id,
                    "🎉 По вашей реферальной ссылке пришёл новый участник и подписался на канал!\n"
                    "🎁 Вам начислена подписка <b>Terrier VPN на +1 день</b> (доступна в «🔐 Мои подписки»)!",
                )
            except Exception:
                pass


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
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="↩️ Назад", callback_data=target)]]
    )


# ================= FSM СОСТОЯНИЯ =================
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
        return datetime.fromisoformat(sub_end_iso) > (now or datetime.utcnow())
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

    now = datetime.utcnow()
    subs = get_user_subscriptions(user_id)
    active_count = sum(1 for s in subs if _is_sub_active(s["sub_end"], now))

    text = (
        f"👤 <b>Профиль:</b>\n"
        f"<blockquote>📝 Имя: {display_name}\n"
        f"🆔 ID: <code>{user_id}</code>\n"
        f"💰 Баланс: {balance} ₽</blockquote>\n"
        f"🔑 Активных подписок: <b>{active_count}</b>"
    )
    await send_screen(message, "main_menu", text, reply_markup=main_menu_kb(user_id))


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    args = message.text.split(maxsplit=1)
    ref_id = int(args[1]) if len(args) > 1 and args[1].isdigit() else None

    ensure_user(
        user_id=message.from_user.id,
        username=message.from_user.username or "",
        full_name=message.from_user.full_name or "",
        referrer_id=ref_id,
    )

    if not await check_channel_subscription(message.bot, message.from_user.id):
        await message.answer(
            "👋 <b>Для доступа к Terrier VPN подпишитесь на наш официальный канал!</b>\n\n"
            "После подписки нажмите кнопку <b>«✅ Я подписался»</b>.",
            reply_markup=sub_gate_kb(),
        )
        return

    await process_referral_signup_reward(message.bot, message.from_user.id)
    await send_main_menu(message, message.from_user.id, message.from_user.full_name or "Пользователь")


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(call: CallbackQuery):
    if await check_channel_subscription(call.bot, call.from_user.id):
        await call.answer("✅ Подписка подтверждена!")
        await process_referral_signup_reward(call.bot, call.from_user.id)
        try:
            await call.message.delete()
        except Exception:
            pass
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
def post_purchase_kb(sub_url: str, sub_id: int) -> InlineKeyboardMarkup:
    rows = []
    if sub_url.startswith("http"):
        rows.append([InlineKeyboardButton(text="🔗 Подключиться", url=sub_url)])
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
        )
        if not ok:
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
        )

        try:
            await call.message.delete()
        except Exception:
            pass

        await call.message.answer(
            f"<blockquote>✅ Подписка на {TRIAL_DAYS} дн. создана!\n"
            f"💰 Списано: 0₽</blockquote>",
            reply_markup=post_purchase_kb(res_or_err, sub["id"]),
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

    user = get_user(uid) or {}
    balance = user.get("balance", 0)
    _, disc = get_tariff_price(100)

    rows = []
    for k, t in TARIFFS.items():
        price, _ = get_tariff_price(t["price"])
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{t['title']} — {price}₽",
                    callback_data=f"buy_confirm:{k}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="💰 Пополнить баланс", callback_data="topup_menu")])
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")])

    try:
        await call.message.delete()
    except Exception:
        pass

    disc_line = f"\n🔥 Действует глобальная скидка: <b>-{disc}%</b>!" if disc > 0 else ""
    await send_screen(
        call.message,
        "buy",
        f"💳 <b>Выберите тарифный план Terrier VPN:</b>\n"
        f"Ваш баланс: <b>{balance} ₽</b>{disc_line}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("buy_confirm:"))
async def cb_buy_confirm(call: CallbackQuery):
    uid = call.from_user.id
    key = call.data.split(":", 1)[1]
    tariff = TARIFFS.get(key)
    if not tariff:
        return

    user = get_user(uid) or {}
    balance = user.get("balance", 0)
    price, disc = get_tariff_price(tariff["price"])
    gb_str = "Безлимит (∞)" if tariff["gb"] == 0 else f"{tariff['gb']} ГБ"

    try:
        await call.message.delete()
    except Exception:
        pass

    if balance < price:
        missing = max(3, int(round(price - balance)))
        await call.message.answer(
            f"⚠️ <b>Недостаточно средств для покупки</b>\n\n"
            f"• Тариф: <b>{tariff['title']}</b>\n"
            f"• Стоимость: <b>{price} ₽</b>\n"
            f"• Ваш баланс: <b>{balance} ₽</b> (не хватает <b>{missing} ₽</b>)\n\n"
            f"Выберите способ пополнения баланса:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="💰 Пополнить баланс", callback_data="topup_menu")],
                    [InlineKeyboardButton(text="↩️ К выбору тарифа", callback_data="buy_menu")],
                ]
            ),
        )
        return

    disc_info = f" (скидка -{disc}%)" if disc > 0 else ""
    await call.message.answer(
        f"🧾 <b>Подтверждение покупки</b>\n\n"
        f"• Тариф: <b>{tariff['title']}</b> ({tariff['days']} дн.)\n"
        f"• Устройств: <b>{tariff['devices']}</b>\n"
        f"• Трафик: <b>{gb_str}</b>\n"
        f"• К списанию: <b>{price} ₽</b>{disc_info}\n"
        f"• Ваш баланс: <b>{balance} ₽</b>\n\n"
        f"Подтверждаете покупку?",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=f"✅ Подтвердить и оплатить {price}₽", callback_data=f"tariff_{key}")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="buy_menu")],
            ]
        ),
    )


@router.callback_query(F.data.startswith("tariff_"))
async def cb_process_buy(call: CallbackQuery):
    uid = call.from_user.id
    if uid in PROCESSING_USERS:
        await call.answer("⏳ Оплата уже обрабатывается...", show_alert=False)
        return

    key = call.data.split("_", 1)[1]
    tariff = TARIFFS.get(key)
    if not tariff:
        return

    PROCESSING_USERS.add(uid)
    try:
        user = get_user(uid)
        price, _ = get_tariff_price(tariff["price"])
        if not user or user["balance"] < price:
            await call.answer("❌ Недостаточно средств на балансе!", show_alert=True)
            call.data = f"buy_confirm:{key}"
            await cb_buy_confirm(call)
            return

        await call.answer("⏳ Создаём подписку...")
        ok, res_or_err, vpn_uuid, panel_name = await h1_create_client(
            user_id=uid,
            days=tariff["days"],
            device_limit=tariff["devices"],
            traffic_limit_gb=tariff["gb"],
        )
        if not ok:
            await call.message.edit_text(
                f"❌ Не удалось создать подписку:\n{res_or_err}\n\nСредства с баланса не списаны.",
                reply_markup=back_kb("main_menu"),
            )
            return

        update_balance(uid, -price)
        sub = save_new_subscription(
            user_id=uid,
            panel_name=panel_name,
            vpn_uuid=vpn_uuid,
            sub_url=res_or_err,
            days=tariff["days"],
            device_limit=tariff["devices"],
            traffic_limit_gb=tariff["gb"],
        )

        if user.get("referrer_id"):
            bonus = round(price * 0.15, 2)
            update_balance(user["referrer_id"], bonus)
            try:
                await call.bot.send_message(
                    user["referrer_id"],
                    f"🎉 Ваш реферал оплатил подписку! На ваш баланс начислено <b>+{bonus}₽</b> (15%).",
                )
            except Exception:
                pass

        await call.message.edit_text(
            f"<blockquote>✅ Подписка на {tariff['days']} дн. создана!\n"
            f"💰 Списано: {price}₽</blockquote>",
            reply_markup=post_purchase_kb(res_or_err, sub["id"]),
        )
    finally:
        PROCESSING_USERS.discard(uid)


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


def topup_methods_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🏦 СБП", callback_data="topup_method:sbp"),
                InlineKeyboardButton(text="💳 Банковская карта", callback_data="topup_method:card"),
            ],
            [
                InlineKeyboardButton(text="🪙 Криптовалюта", callback_data="topup_method:crypto"),
                InlineKeyboardButton(text="⭐️ Telegram Stars", callback_data="topup_method:stars"),
            ],
            [InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")],
        ]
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
        "💰 <b>Пополнение баланса Terrier VPN</b>\n\n"
        "Выберите удобный способ пополнения баланса:",
        reply_markup=topup_methods_kb(),
    )


@router.callback_query(F.data.startswith("topup_method:"))
async def cb_topup_method(call: CallbackQuery, state: FSMContext):
    method = call.data.split(":", 1)[1]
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
    if not info:
        return

    await state.set_state(UserStates.waiting_fiat_amount)
    await state.update_data(pay_method=method)
    await call.message.answer(
        f"💳 <b>Пополнение через {info['title']}</b>\n\n"
        f"Введите сумму пополнения в рублях (минимум <code>3</code> ₽):",
        reply_markup=back_kb("topup_menu"),
    )


@router.message(UserStates.waiting_stars_amount)
async def msg_stars_amount(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().isdigit():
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


@router.message(UserStates.waiting_fiat_amount)
async def msg_fiat_amount(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().isdigit():
        await message.answer("⚠️ Введите целую сумму в рублях (минимум 3₽).")
        return
    amount = int(message.text.strip())
    if amount < 3 or amount > 100000:
        await message.answer("⚠️ Минимальная сумма пополнения — 3₽ (максимум 100 000₽).")
        return

    data = await state.get_data()
    method = data.get("pay_method", "sbp")
    info = PAY_METHODS_INFO.get(method, PAY_METHODS_INFO["sbp"])
    await state.clear()

    order_id = uuid.uuid4().hex[:8].upper()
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
        f"Нажмите кнопку ниже для перехода к оплате:",
        reply_markup=kb,
    )


@router.pre_checkout_query()
async def on_pre_checkout_query(pre_checkout_query: PreCheckoutQuery):
    await pre_checkout_query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(message: Message):
    payment = message.successful_payment
    payload = payment.invoice_payload or ""
    if payload.startswith("stars_topup:"):
        parts = payload.split(":")
        uid = int(parts[1])
        rub_amount = int(parts[2])
        update_balance(uid, rub_amount)
        user = get_user(uid) or {}
        await message.answer(
            f"✅ <b>Оплата прошла успешно!</b>\n\n"
            f"⭐️ Списано: <b>{payment.total_amount} звёзд</b>\n"
            f"💰 Пришло на баланс: <b>{rub_amount} ₽</b>\n"
            f"💳 Текущий баланс: <b>{user.get('balance', rub_amount)} ₽</b>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🚀 Купить подписку", callback_data="buy_menu")],
                    [InlineKeyboardButton(text="🏠 В главное меню", callback_data="main_menu")],
                ]
            ),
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
            dt_str = datetime.fromisoformat(s["sub_end"]).strftime("%d.%m.%Y %H:%M")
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
async def cb_sub_view(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    sub = get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != call.from_user.id:
        await call.answer("❌ Подписка не найдена.", show_alert=True)
        return

    try:
        dt_str = datetime.fromisoformat(sub["sub_end"]).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        dt_str = sub["sub_end"]

    info = await h1_get_client_info(sub["panel_name"])
    dev_limit = sub["device_limit"]
    local_gb_limit = sub["traffic_limit_gb"]
    is_unlimited = local_gb_limit <= 0
    gb_text = "∞" if is_unlimited else f"{local_gb_limit} ГБ"

    if info:
        dev_limit = info.get("device_limit") or info.get("max_devices") or dev_limit
        panel_limit_gb = _fmt_gb(info.get("traffic_limit") or info.get("total_gb") or local_gb_limit)
        used_gb = _fmt_gb(info.get("traffic_used") or info.get("used_gb") or 0)
        if panel_limit_gb <= 0:
            is_unlimited = True
            gb_text = f"∞ (потрачено {used_gb} ГБ)"
        else:
            is_unlimited = False
            left_gb = max(0.0, round(panel_limit_gb - used_gb, 2))
            gb_text = f"{left_gb} ГБ из {panel_limit_gb} ГБ"

    rows = []
    if sub["sub_url"].startswith("http"):
        rows.append([InlineKeyboardButton(text="🔗 Подключиться", url=sub["sub_url"])])
    rows.append([InlineKeyboardButton(text="📱 Текущие устройства", callback_data=f"sub_devs:{sub_id}")])
    rows.append([InlineKeyboardButton(text="➕ Докупить устройства", callback_data=f"sub_add_dev:{sub_id}")])
    if not is_unlimited:
        rows.append([InlineKeyboardButton(text="📶 Докупить гигабайты", callback_data=f"sub_add_gb:{sub_id}")])
    rows.append([InlineKeyboardButton(text="🔄 Продлить подписку", callback_data=f"sub_renew:{sub_id}")])
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="my_subs")])

    text = (
        f"<b>{sub['title']}</b>\n"
        f"<blockquote>📅 Действует до: {dt_str}\n"
        f"🖥 Лимит устройств: {dev_limit}\n"
        f"📶 Лимит гигабайт: {gb_text}</blockquote>"
    )

    if call.message.photo:
        try:
            await call.message.delete()
        except Exception:
            pass
        await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        return

    try:
        await call.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    except Exception:
        await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


# ================= ТЕКУЩИЕ УСТРОЙСТВА =================
def _extract_devices_list(info: Optional[dict]) -> list[tuple[str, str]]:
    if not info:
        return []
    raw_devices = info.get("devices") or info.get("online_devices") or info.get("ips") or []
    result = []
    if isinstance(raw_devices, list):
        for idx, d in enumerate(raw_devices[:15], 1):
            if isinstance(d, dict):
                dev_key = str(d.get("id") or d.get("hwid") or d.get("ip") or d.get("device_name") or idx)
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
        dev_lines = [f"{i}. <code>{label}</code>" for i, (_, label) in enumerate(devices, 1)]
        for idx, (_, label) in enumerate(devices):
            short_label = (label[:24] + "…") if len(label) > 25 else label
            kb_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🗑 Удалить: {short_label}",
                        callback_data=f"del_one_dev:{sub['id']}:{idx}",
                    )
                ]
            )
        kb_rows.append([InlineKeyboardButton(text="🧹 Очистить все устройства", callback_data=f"sub_devs_clear:{sub['id']}")])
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
    idx = int(idx_str)
    sub = get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != call.from_user.id:
        return

    info = await h1_get_client_info(sub["panel_name"])
    devices = _extract_devices_list(info)
    if idx < 0 or idx >= len(devices):
        await call.answer("⚠️ Список устройств обновился.", show_alert=False)
        await _render_sub_devices_view(call.message, sub)
        return

    dev_key, _ = devices[idx]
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
    rows = [
        [InlineKeyboardButton(text=p["label"], callback_data=f"buy_dev:{sub_id}:{k}")]
        for k, p in ADD_DEVICES_PACKS.items()
    ]
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub_id}")])
    await call.message.edit_text(
        "➕ <b>Докупка лимита устройств</b>\nВыберите пакет для увеличения лимита:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("buy_dev:"))
async def cb_buy_dev(call: CallbackQuery):
    _, sub_id_str, pack_key = call.data.split(":")
    sub_id = int(sub_id_str)
    pack = ADD_DEVICES_PACKS.get(pack_key)
    sub = get_subscription_by_id(sub_id)
    user = get_user(call.from_user.id)
    if not pack or not sub or not user:
        return
    if user["balance"] < pack["price"]:
        await call.answer("❌ Недостаточно средств на балансе!", show_alert=True)
        return

    new_limit = sub["device_limit"] + pack["devices"]
    ok = await h1_patch_client(sub["panel_name"], sub["sub_end"], new_limit, sub["traffic_limit_gb"])
    if not ok:
        await call.answer("❌ Ошибка при обновлении лимита в панели.", show_alert=True)
        return

    update_balance(call.from_user.id, -pack["price"])
    with db_conn() as conn:
        conn.execute("UPDATE subscriptions SET device_limit = ? WHERE id = ?", (new_limit, sub_id))
        conn.commit()

    await call.answer(f"✅ Лимит устройств увеличен до {new_limit}!", show_alert=True)
    call.data = f"sub_view:{sub_id}"
    await cb_sub_view(call)


@router.callback_query(F.data.startswith("sub_add_gb:"))
async def cb_sub_add_gb(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    sub = get_subscription_by_id(sub_id)
    if not sub or sub["traffic_limit_gb"] <= 0:
        await call.answer("ℹ️ У этой подписки безлимитный трафик!", show_alert=True)
        return

    rows = [
        [InlineKeyboardButton(text=p["label"], callback_data=f"buy_gb:{sub_id}:{k}")]
        for k, p in ADD_GB_PACKS.items()
    ]
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub_id}")])
    await call.message.edit_text(
        "📶 <b>Докупка гигабайт трафика</b>\nВыберите дополнительный пакет ГБ:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("buy_gb:"))
async def cb_buy_gb(call: CallbackQuery):
    _, sub_id_str, pack_key = call.data.split(":")
    sub_id = int(sub_id_str)
    pack = ADD_GB_PACKS.get(pack_key)
    sub = get_subscription_by_id(sub_id)
    user = get_user(call.from_user.id)
    if not pack or not sub or not user:
        return
    if sub["traffic_limit_gb"] <= 0:
        await call.answer("ℹ️ У этой подписки безлимитный трафик!", show_alert=True)
        return
    if user["balance"] < pack["price"]:
        await call.answer("❌ Недостаточно средств на балансе!", show_alert=True)
        return

    new_gb = sub["traffic_limit_gb"] + pack["gb"]
    ok = await h1_patch_client(sub["panel_name"], sub["sub_end"], sub["device_limit"], new_gb)
    if not ok:
        await call.answer("❌ Ошибка при обновлении трафика в панели.", show_alert=True)
        return

    update_balance(call.from_user.id, -pack["price"])
    with db_conn() as conn:
        conn.execute("UPDATE subscriptions SET traffic_limit_gb = ? WHERE id = ?", (new_gb, sub_id))
        conn.commit()

    await call.answer(f"✅ Добавлено +{pack['gb']} ГБ!", show_alert=True)
    call.data = f"sub_view:{sub_id}"
    await cb_sub_view(call)


@router.callback_query(F.data.startswith("sub_renew:"))
async def cb_sub_renew(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    rows = []
    for k, t in TARIFFS.items():
        price, _ = get_tariff_price(t["price"])
        rows.append([InlineKeyboardButton(text=f"{t['title']} — {price}₽", callback_data=f"do_renew:{sub_id}:{k}")])
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub_id}")])
    await call.message.edit_text(
        "🔄 <b>Продление подписки</b>\nВыберите срок продления:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("do_renew:"))
async def cb_do_renew(call: CallbackQuery):
    _, sub_id_str, t_key = call.data.split(":")
    sub_id = int(sub_id_str)
    tariff = TARIFFS.get(t_key)
    sub = get_subscription_by_id(sub_id)
    user = get_user(call.from_user.id)
    if not tariff or not sub or not user:
        return

    price, _ = get_tariff_price(tariff["price"])
    if user["balance"] < price:
        missing = max(3, int(round(price - user["balance"])))
        await call.message.edit_text(
            f"⚠️ <b>Недостаточно средств для продления ({price}₽).</b>\n"
            f"Ваш баланс: <b>{user['balance']} ₽</b> (не хватает <b>{missing} ₽</b>).",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="💰 Пополнить баланс", callback_data="topup_menu")],
                    [InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub_id}")],
                ]
            ),
        )
        return

    now = datetime.utcnow()
    try:
        old_end = datetime.fromisoformat(sub["sub_end"])
        base = old_end if old_end > now else now
    except ValueError:
        base = now
    new_end_iso = (base + timedelta(days=tariff["days"])).isoformat()

    ok = await h1_patch_client(
        sub["panel_name"],
        new_end_iso,
        sub["device_limit"],
        sub["traffic_limit_gb"],
        add_days=tariff["days"],
    )
    if not ok:
        await call.answer("❌ Ошибка продления в панели H1.", show_alert=True)
        return

    update_balance(call.from_user.id, -price)
    with db_conn() as conn:
        conn.execute("UPDATE subscriptions SET sub_end = ? WHERE id = ?", (new_end_iso, sub_id))
        conn.commit()

    await call.answer(f"✅ Подписка продлена на {tariff['days']} дн.!", show_alert=True)
    call.data = f"sub_view:{sub_id}"
    await cb_sub_view(call)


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


@router.message(UserStates.waiting_promo)
async def msg_promo_activate(message: Message, state: FSMContext):
    if not message.text:
        return
    code = message.text.strip().upper()
    uid = message.from_user.id

    with db_conn() as conn:
        promo = conn.execute("SELECT * FROM promocodes WHERE code = ?", (code,)).fetchone()
        if not promo or promo["uses_left"] <= 0:
            await message.answer("❌ Промокод не найден или закончились активации.", reply_markup=back_kb("main_menu"))
            await state.clear()
            return

        used = conn.execute("SELECT 1 FROM promo_uses WHERE user_id = ? AND code = ?", (uid, code)).fetchone()
        if used:
            await message.answer("⚠️ Вы уже активировали этот промокод!", reply_markup=back_kb("main_menu"))
            await state.clear()
            return

        conn.execute("INSERT INTO promo_uses (user_id, code) VALUES (?, ?)", (uid, code))
        conn.execute("UPDATE promocodes SET uses_left = uses_left - 1 WHERE code = ?", (code,))
        conn.execute(
            "UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 2) WHERE user_id = ?",
            (promo["amount"], uid),
        )
        conn.commit()

    await state.clear()
    await message.answer(
        f"✅ Промокод <code>{code}</code> активирован!\n💰 Вам зачислено <b>{promo['amount']} рублей</b> на баланс!",
        reply_markup=back_kb("main_menu"),
    )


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
        f"• <b>+1 день подписки</b> сразу после того, как друг подпишется на канал @TerrierVpn;\n"
        f"• <b>15% на баланс</b> с каждой оплаты приглашённого друга!\n\n"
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
        "📄 <b>Документы сервиса Terrier VPN</b>\n\n"
        "Ознакомьтесь с правовой информацией по кнопкам ниже:",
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


# ================= ПРОДВИНУТАЯ АДМИН-ПАНЕЛЬ =================
def admin_kb() -> InlineKeyboardMarkup:
    _, disc = get_tariff_price(TARIFFS["1m"]["price"])
    maint = get_setting("maintenance_mode", "0") == "1"
    trial_on = get_setting("trial_enabled", "1") == "1"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="adm_stats"),
                InlineKeyboardButton(text="👥 Участники", callback_data="adm_users:0"),
            ],
            [
                InlineKeyboardButton(text="🔍 Найти юзера по ID", callback_data="adm_find_user"),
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
    now_iso = datetime.utcnow().isoformat()
    price_1m, disc = get_tariff_price(TARIFFS["1m"]["price"])
    with db_conn() as conn:
        total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        active_subs = conn.execute("SELECT COUNT(*) FROM subscriptions WHERE sub_end > ?", (now_iso,)).fetchone()[0]
        total_subs = conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0]
        trials = conn.execute("SELECT COUNT(*) FROM users WHERE trial_used = 1").fetchone()[0]
        total_bal = conn.execute("SELECT COALESCE(SUM(balance), 0) FROM users").fetchone()[0]
        active_promos = conn.execute("SELECT COUNT(*) FROM promocodes WHERE uses_left > 0").fetchone()[0]

    await call.message.edit_text(
        f"📊 <b>Статистика Terrier VPN</b>\n\n"
        f"👤 Всего пользователей: <b>{total_users}</b>\n"
        f"✅ Активных подписок: <b>{active_subs}</b> (всего: {total_subs})\n"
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
    await call.answer(f"🛠 Режим техработ {'включён' if new_val == '1' else 'выключен'}!")
    await call.message.edit_reply_markup(reply_markup=admin_kb())


@router.callback_query(F.data == "adm_toggle_trial")
async def cb_adm_toggle_trial(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    cur = get_setting("trial_enabled", "1")
    new_val = "0" if cur == "1" else "1"
    set_setting("trial_enabled", new_val)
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
    await call.answer("✅ Глобальная скидка сброшена (0%)!", show_alert=True)
    await call.message.edit_text("⚙️ <b>Панель администратора Terrier VPN</b>", reply_markup=admin_kb())


@router.message(AdminStates.waiting_global_discount)
async def msg_adm_global_discount(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdigit():
        await message.answer("⚠️ Введите целое число от 0 до 90.")
        return
    val = int(message.text.strip())
    if val < 0 or val > 90:
        await message.answer("⚠️ Процент скидки должен быть от 0 до 90.")
        return
    set_setting("global_discount", str(val))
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
        amount = float(message.text.strip())
    except ValueError:
        await message.answer("⚠️ Введите число (например: 50).")
        return
    if amount <= 0 or amount > 10000:
        await message.answer("⚠️ Сумма должна быть от 1 до 10000₽.")
        return

    await state.clear()
    with db_conn() as conn:
        users = [r["user_id"] for r in conn.execute("SELECT user_id FROM users").fetchall()]
        conn.execute("UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 2)", (amount,))
        conn.commit()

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
    if not message.text.strip().isdigit():
        await message.answer("⚠️ Введите целое число дней (например: 3).")
        return
    add_days = int(message.text.strip())
    if add_days <= 0 or add_days > 365:
        await message.answer("⚠️ Количество дней должно быть от 1 до 365.")
        return

    await state.clear()
    now_iso = datetime.utcnow().isoformat()
    with db_conn() as conn:
        subs = conn.execute("SELECT * FROM subscriptions WHERE sub_end > ?", (now_iso,)).fetchall()

    updated = 0
    for s in subs:
        new_end = (datetime.fromisoformat(s["sub_end"]) + timedelta(days=add_days)).isoformat()
        ok = await h1_patch_client(s["panel_name"], new_end, s["device_limit"], s["traffic_limit_gb"], add_days=add_days)
        if ok:
            with db_conn() as conn:
                conn.execute("UPDATE subscriptions SET sub_end = ? WHERE id = ?", (new_end, s["id"]))
                conn.commit()
            updated += 1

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
    now_iso = datetime.utcnow().isoformat()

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
            lines.append(f"{icon} {role_badge}<code>{uid}</code> — {uname} | <b>{r['balance']}₽</b>")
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

    kb_rows.append([InlineKeyboardButton(text="🔍 Найти по ID", callback_data="adm_find_user")])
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
    sub_lines = []
    for s in subs:
        try:
            dt = datetime.fromisoformat(s["sub_end"]).strftime("%d.%m.%Y %H:%M")
        except ValueError:
            dt = s["sub_end"]
        sub_lines.append(f"• {s['title']} ({s['panel_name']}) — до {dt}")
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
        f"📝 Имя: {user.get('full_name') or '—'} (@{user.get('username') or '—'})\n"
        f"🛡 Роль: <b>{role_str}</b>\n"
        f"💰 Баланс: <b>{user.get('balance', 0)} ₽</b>\n"
        f"🎁 Триал использован: {'Да' if user.get('trial_used') else 'Нет'}\n\n"
        f"<b>Подписки:</b>\n{subs_block}"
    )

    kb_rows = [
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
            [InlineKeyboardButton(text="🗑 Снять подписку у юзера", callback_data=f"adm_u_rem_sub_list:{uid}:{back_page}")]
        )

    if is_owner(uid):
        kb_rows.append([InlineKeyboardButton(text="👑 Владелец (права защищены)", callback_data="adm_owner_protected")])
    elif is_admin(uid):
        kb_rows.append([InlineKeyboardButton(text="🚫 Снять админку", callback_data=f"adm_u_toggle_adm:{uid}:{back_page}")])
    else:
        kb_rows.append([InlineKeyboardButton(text="👮‍♂️ Выдать админку", callback_data=f"adm_u_toggle_adm:{uid}:{back_page}")])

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
            dt = datetime.fromisoformat(s["sub_end"]).strftime("%d.%m.%Y")
        except ValueError:
            dt = s["sub_end"]
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Снять: {s['title']} (до {dt})",
                    callback_data=f"adm_u_rem_sub_exec:{uid}:{s['id']}:{page}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="↩️ Назад в карточку", callback_data=f"adm_user_card:{uid}:{page}")])

    await call.message.edit_text(
        f"🗑 <b>Выберите подписку пользователя <code>{uid}</code> для снятия:</b>\n"
        f"<i>Подписка будет удалена из бота и отключена в панели H1.</i>",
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

    await call.answer("⏳ Снимаем подписку...")
    await h1_delete_or_disable_client(sub["panel_name"])
    delete_subscription_record(sub_id, uid)

    try:
        await call.bot.send_message(uid, f"ℹ️ Администратор аннулировал вашу подписку <b>{sub['title']}</b>.")
    except Exception:
        pass

    await call.answer("✅ Подписка снята и отключена в панели!", show_alert=True)
    await _render_admin_user_card(call, uid, back_page=page, is_edit=True)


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
        conn.execute("UPDATE users SET balance = 0 WHERE user_id = ?", (uid,))
        conn.commit()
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
        amount = abs(float(message.text.strip()))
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
        update_balance(uid, amount)
        try:
            await message.bot.send_message(uid, f"💰 Вам зачислено <b>{amount} рублей</b> на баланс!")
        except Exception:
            pass
        await message.answer(f"✅ Пользователю <code>{uid}</code> зачислено <b>{amount} рублей</b>.")
    else:
        if is_owner(uid) and message.from_user.id != OWNER_ID:
            await message.answer("⛔ Нельзя забирать баланс у владельца бота.")
            return
        update_balance(uid, -amount)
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
        await call.answer(f"❌ Ошибка H1: {res_or_err}", show_alert=True)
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
    try:
        await call.bot.send_message(
            uid,
            f"🎁 Администратор выдал вам подписку <b>Terrier VPN</b> на <b>{days} дн.</b>!\n"
            f"Она уже доступна в разделе <b>«🔐 Мои подписки»</b>.",
        )
    except Exception:
        pass

    await call.answer(f"✅ Подписка на {days} дн. выдана!", show_alert=True)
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
    if not message.text.strip().isdigit():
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
        await message.answer(f"❌ Ошибка H1: {res_or_err}", reply_markup=back_kb("admin_menu"))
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
    try:
        await message.bot.send_message(
            uid,
            f"🎁 Администратор выдал вам подписку <b>Terrier VPN</b> на <b>{days} дн.</b>!\n"
            f"Откройте <b>«🔐 Мои подписки»</b> для подключения.",
        )
    except Exception:
        pass

    await message.answer(f"✅ Подписка на <b>{days} дн.</b> успешно выдана пользователю <code>{uid}</code>.")
    await _render_admin_user_card(message, uid, back_page=0, is_edit=False)


@router.callback_query(F.data == "adm_find_user")
async def cb_adm_find_user(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_user_search)
    await call.message.edit_text(
        "🔍 <b>Поиск пользователя</b>\n\nОтправьте Telegram ID пользователя:",
        reply_markup=back_kb("admin_menu"),
    )


@router.message(AdminStates.waiting_user_search)
async def msg_adm_find_user(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdigit():
        await message.answer("⚠️ Введите числовой Telegram ID.")
        return
    uid = int(message.text.strip())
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
    if len(parts) != 2 or not parts[0].isdigit():
        await message.answer("⚠️ Формат: <code>ID СУММА</code> (например: <code>1991878700 300</code>)")
        return
    try:
        uid = int(parts[0])
        amount = float(parts[1])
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

    update_balance(uid, amount)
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


@router.callback_query(F.data == "adm_promos")
async def cb_adm_promos(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    with db_conn() as conn:
        promos = conn.execute("SELECT * FROM promocodes ORDER BY rowid DESC").fetchall()

    if not promos:
        await call.message.edit_text(
            "🎟 <b>Список промокодов пуст.</b>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="➕ Создать промокод", callback_data="adm_new_promo")],
                    [InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")],
                ]
            ),
        )
        return

    lines = ["🎟 <b>Активные промокоды (нажмите для удаления):</b>\n"]
    rows = []
    for p in promos:
        icon = "🟢" if p["uses_left"] > 0 else "🔴"
        lines.append(f"{icon} <code>{p['code']}</code> — <b>{p['amount']}₽</b> (осталось акт.: <b>{p['uses_left']}</b>)")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Удалить {p['code']} ({p['amount']}₽ | {p['uses_left']} акт.)",
                    callback_data=f"adm_del_promo:{p['code']}",
                )
            ]
        )

    rows.append([InlineKeyboardButton(text="➕ Создать промокод", callback_data="adm_new_promo")])
    rows.append([InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")])

    await call.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("adm_del_promo:"))
async def cb_adm_del_promo(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    code = call.data.split(":", 1)[1]
    with db_conn() as conn:
        conn.execute("DELETE FROM promocodes WHERE code = ?", (code,))
        conn.execute("DELETE FROM promo_uses WHERE code = ?", (code,))
        conn.commit()
    await call.answer(f"🗑 Промокод {code} удалён!", show_alert=True)
    await cb_adm_promos(call)


@router.callback_query(F.data == "adm_new_promo")
async def cb_adm_new_promo(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_new_promo)
    await call.message.edit_text(
        "🎟 <b>Создание промокода</b>\n\n"
        "Введите через пробел: <code>КОД СУММА КОЛИЧЕСТВО_АКТИВАЦИЙ</code>\n"
        "Пример: <code>TERRIER100 100 50</code>",
        reply_markup=back_kb("adm_promos"),
    )


@router.message(AdminStates.waiting_new_promo)
async def msg_adm_new_promo(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    parts = message.text.strip().split()
    if len(parts) != 3 or not parts[2].isdigit():
        await message.answer("⚠️ Формат: <code>КОД СУММА КОЛ_ВО</code> (например: <code>BONUS50 50 20</code>)")
        return
    try:
        code = parts[0].upper()
        amount = float(parts[1])
        uses = int(parts[2])
    except ValueError:
        await message.answer("⚠️ Ошибка в числах.")
        return

    with db_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO promocodes (code, amount, uses_left, created_at) VALUES (?, ?, ?, ?)",
            (code, amount, uses, datetime.utcnow().isoformat()),
        )
        conn.commit()

    await state.clear()
    await message.answer(
        f"✅ Промокод <code>{code}</code> на <b>{amount}₽</b> ({uses} акт.) создан!",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🎟 К списку промокодов", callback_data="adm_promos")],
                [InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")],
            ]
        ),
    )


@router.callback_query(F.data == "adm_broadcast")
async def cb_adm_broadcast(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_broadcast)
    await call.message.edit_text(
        "📢 <b>Рассылка всем пользователям</b>\n\nОтправьте сообщение (текст или фото), которое получат все участники бота:",
        reply_markup=back_kb("admin_menu"),
    )


@router.message(AdminStates.waiting_broadcast)
async def msg_adm_broadcast(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    with db_conn() as conn:
        users = [r["user_id"] for r in conn.execute("SELECT user_id FROM users").fetchall()]

    sent = 0
    for uid in users:
        try:
            await message.copy_to(uid)
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass

    await message.answer(
        f"✅ Рассылка завершена! Доставлено: <b>{sent}</b> из <b>{len(users)}</b>.",
        reply_markup=back_kb("admin_menu"),
    )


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
            kb_rows.append([InlineKeyboardButton(text=f"🗑 Снять админа {aid}", callback_data=f"adm_del_admin:{aid}")])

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
    await call.answer(f"🗑 Администратор {aid} снят.", show_alert=True)
    await cb_adm_admins(call, state)


@router.message(AdminStates.waiting_new_admin)
async def msg_adm_new_admin(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdigit():
        await message.answer("⚠️ Отправьте числовой Telegram ID.")
        return
    new_id = int(message.text.strip())
    grant_admin(new_id, message.from_user.id)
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
    doc = BufferedInputFile(file_bytes, filename=f"terrier_users_{datetime.utcnow().strftime('%Y%m%d')}.txt")
    await call.message.answer_document(doc, caption=f"📥 Выгрузка базы пользователей ({len(users)} чел.)")


# ================= ЗАПУСК БОТА =================
async def main():
    if not BOT_TOKEN:
        raise RuntimeError("Не задана переменная окружения BOT_TOKEN!")
    init_db()
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Terrier VPN Bot успешно запущен.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
