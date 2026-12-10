import asyncio
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timedelta
from typing import Optional

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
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

REQUIRED_CHANNEL = "@TerrierVpn"
REQUIRED_CHANNEL_URL = "https://t.me/TerrierVpn"
SUPPORT_URL = "https://t.me/TerrierVpn"

INITIAL_ADMINS = {1991878700}

# Пробный период
TRIAL_DAYS = 3
TRIAL_DEVICES = 3
TRIAL_GB = 10

# Тарифы при покупке новой подписки
TARIFFS = {
    "1m": {"title": "1 месяц (30 дн.)", "days": 30, "price": 149, "devices": 3, "gb": 0},
    "3m": {"title": "3 месяца (90 дн.)", "days": 90, "price": 399, "devices": 5, "gb": 0},
    "6m": {"title": "6 месяцев (180 дн.)", "days": 180, "price": 699, "devices": 5, "gb": 0},
    "12m": {"title": "1 год (365 дн.)", "days": 365, "price": 1199, "devices": 10, "gb": 0},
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


# ================= БАЗА ДАННЫХ SQLITE И АВТОМИГРАЦИЯ =================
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
            "created_at": "TEXT",
        }
        for col, col_type in migrations.items():
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col} {col_type}")

        # Таблица подписок (поддержка нескольких подписок у одного пользователя)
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

        # Перенос старой одиночной подписки из users в subscriptions, если она была
        old_users = conn.execute(
            "SELECT user_id, vpn_key, vpn_uuid, panel_name, sub_end FROM users WHERE vpn_key IS NOT NULL AND vpn_key != ''"
        ).fetchall()
        for u in old_users:
            exists = conn.execute("SELECT 1 FROM subscriptions WHERE user_id = ?", (u["user_id"],)).fetchone()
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
                        3,
                        0,
                        u["sub_end"],
                        datetime.utcnow().isoformat(),
                    ),
                )

        for admin_id in INITIAL_ADMINS:
            conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by, added_at) VALUES (?, ?, ?)",
                (admin_id, 0, datetime.utcnow().isoformat()),
            )
        conn.commit()


def ensure_user(user_id: int, username: str = "", full_name: str = "", referrer_id: Optional[int] = None):
    with db_conn() as conn:
        row = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            ref = referrer_id if referrer_id and referrer_id != user_id else None
            conn.execute(
                """
                INSERT INTO users (user_id, username, full_name, balance, trial_used, referrer_id, created_at)
                VALUES (?, ?, ?, 0, 0, ?, ?)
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


def is_admin(user_id: int) -> bool:
    if user_id in INITIAL_ADMINS:
        return True
    with db_conn() as conn:
        row = conn.execute("SELECT user_id FROM admins WHERE user_id = ?", (user_id,)).fetchone()
        return row is not None


def update_balance(user_id: int, delta: float):
    with db_conn() as conn:
        conn.execute(
            "UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 2) WHERE user_id = ?",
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
) -> dict:
    existing = get_user_subscriptions(user_id)
    num = len(existing) + 1
    title = f"⚡ VPN - №{num}"
    now = datetime.utcnow()
    end_dt = now + timedelta(days=days)
    end_iso = end_dt.isoformat()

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
    """Создаёт нового клиента в панели H1 через POST /create."""
    existing = get_user_subscriptions(user_id)
    idx = len(existing) + 1
    panel_name = f"tg_{user_id}_{idx}" if idx > 1 else f"tg_{user_id}"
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

                # Если клиент с таким именем уже есть — обновляем через PATCH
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
                        return True, "Устройства успешно очищены!"
    except Exception as e:
        return False, f"Ошибка связи с панелью: {e}"
    return False, "Панель не подтвердила сброс устройств."


# ================= ПРОВЕРКА ПОДПИСКИ НА КАНАЛ =================
async def check_channel_subscription(bot: Bot, user_id: int) -> bool:
    if is_admin(user_id):
        return True
    try:
        member = await bot.get_chat_member(chat_id=REQUIRED_CHANNEL, user_id=user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception as e:
        logging.warning(f"Ошибка проверки подписки на {REQUIRED_CHANNEL}: {e}")
        return False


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
    waiting_topup_amount = State()


class AdminStates(StatesGroup):
    waiting_balance_input = State()
    waiting_new_promo = State()
    waiting_broadcast = State()
    waiting_new_admin = State()
    waiting_user_search = State()


# ================= ГЛАВНОЕ МЕНЮ (КАК НА ФОТО) =================
def main_menu_kb(user_id: int) -> InlineKeyboardMarkup:
    user = get_user(user_id)
    rows = []
    if user and not user.get("trial_used"):
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🎁 Пробная подписка ({TRIAL_DEVICES} устр. / {TRIAL_GB} ГБ)",
                    callback_data="get_trial",
                )
            ]
        )
    rows.extend(
        [
            [InlineKeyboardButton(text="🚀 Купить подписку", callback_data="buy_menu")],
            [InlineKeyboardButton(text="🔐 Мои подписки", callback_data="my_subs")],
            [
                InlineKeyboardButton(text="💰 Пополнить", callback_data="topup_menu"),
                InlineKeyboardButton(text="🎟 Промокод", callback_data="promo_enter"),
            ],
            [InlineKeyboardButton(text="👥 Пригласить", callback_data="ref_menu")],
            [
                InlineKeyboardButton(text="📄 Документы", callback_data="docs_info"),
                InlineKeyboardButton(text="ℹ️ О сервисе", callback_data="about_service"),
            ],
        ]
    )
    if is_admin(user_id):
        rows.append([InlineKeyboardButton(text="⚙️ Админ-панель", callback_data="admin_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_main_menu(message: Message, user_id: int, fallback_name: str = "Пользователь"):
    user = get_user(user_id) or {}
    balance = user.get("balance", 0)
    display_name = user.get("full_name") or fallback_name

    now = datetime.utcnow()
    subs = get_user_subscriptions(user_id)
    active_count = 0
    for s in subs:
        try:
            if datetime.fromisoformat(s["sub_end"]) > now:
                active_count += 1
        except ValueError:
            pass

    text = (
        f"👤 <b>Профиль:</b>\n"
        f"<blockquote>📝 Имя: {display_name}\n"
        f"🆔 ID: <code>{user_id}</code>\n"
        f"💰 Баланс: {balance} ₽</blockquote>\n"
        f"🔑 Активных подписок: <b>{active_count}</b>"
    )

    if os.path.exists("main_menu.jpg"):
        try:
            await message.answer_photo(
                photo=FSInputFile("main_menu.jpg"),
                caption=text,
                reply_markup=main_menu_kb(user_id),
            )
            return
        except Exception:
            pass

    await message.answer(text, reply_markup=main_menu_kb(user_id))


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

    await send_main_menu(message, message.from_user.id, message.from_user.full_name or "Пользователь")


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(call: CallbackQuery):
    if await check_channel_subscription(call.bot, call.from_user.id):
        await call.answer("✅ Подписка подтверждена!")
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


# ================= ПРОБНАЯ ПОДПИСКА И ПОКУПКА (КНОПКА «🔗 Подключиться») =================
def post_purchase_kb(sub_url: str, sub_id: int) -> InlineKeyboardMarkup:
    rows = []
    if sub_url.startswith("http"):
        rows.append([InlineKeyboardButton(text="🔗 Подключиться", url=sub_url)])
    rows.append([InlineKeyboardButton(text="🔐 Открыть подписку", callback_data=f"sub_view:{sub_id}")])
    rows.append([InlineKeyboardButton(text="В меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "get_trial")
async def cb_get_trial(call: CallbackQuery):
    uid = call.from_user.id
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
            f"💰 Списано: 0₽ (Пробный период)</blockquote>",
            reply_markup=post_purchase_kb(res_or_err, sub["id"]),
        )
    finally:
        PROCESSING_USERS.discard(uid)


@router.callback_query(F.data == "buy_menu")
async def cb_buy_menu(call: CallbackQuery):
    if not await check_channel_subscription(call.bot, call.from_user.id):
        await call.answer("❌ Сначала подпишитесь на канал @TerrierVpn!", show_alert=True)
        return

    user = get_user(call.from_user.id) or {}
    rows = []
    for k, t in TARIFFS.items():
        gb_lbl = "∞" if t["gb"] == 0 else f"{t['gb']} ГБ"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{t['title']} — {t['price']}₽ ({t['devices']} устр. / {gb_lbl})",
                    callback_data=f"tariff_{k}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="💰 Пополнить баланс", callback_data="topup_menu")])
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")])

    try:
        await call.message.delete()
    except Exception:
        pass

    await call.message.answer(
        f"💳 <b>Выберите тарифный план для создания нового ключа:</b>\n"
        f"Ваш баланс: <b>{user.get('balance', 0)} ₽</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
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
        if not user or user["balance"] < tariff["price"]:
            await call.answer("❌ Недостаточно средств на балансе! Пополните счёт.", show_alert=True)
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
                f"❌ Не удалось создать подписку:\n{res_or_err}\n\nСредства не списаны.",
                reply_markup=back_kb("main_menu"),
            )
            return

        update_balance(uid, -tariff["price"])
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
            bonus = round(tariff["price"] * 0.15, 2)
            update_balance(user["referrer_id"], bonus)
            try:
                await call.bot.send_message(
                    user["referrer_id"],
                    f"🎉 Ваш реферал купил подписку! Начислено <b>+{bonus}₽</b>.",
                )
            except Exception:
                pass

        await call.message.edit_text(
            f"<blockquote>✅ Подписка на {tariff['days']} дн. создана!\n"
            f"💰 Списано: {tariff['price']}₽</blockquote>",
            reply_markup=post_purchase_kb(res_or_err, sub["id"]),
        )
    finally:
        PROCESSING_USERS.discard(uid)


# ================= МОИ ПОДПИСКИ (КАК НА ФОТО) =================
@router.callback_query(F.data == "my_subs")
async def cb_my_subs(call: CallbackQuery):
    subs = get_user_subscriptions(call.from_user.id)
    try:
        await call.message.delete()
    except Exception:
        pass

    if not subs:
        await call.message.answer(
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

    await call.message.answer(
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

    # Подтягиваем реальные данные по трафику и лимитам из панели H1
    info = await h1_get_client_info(sub["panel_name"])
    dev_limit = sub["device_limit"]
    gb_text = "∞" if sub["traffic_limit_gb"] <= 0 else f"{sub['traffic_limit_gb']} ГБ"

    if info:
        dev_limit = info.get("device_limit") or info.get("max_devices") or dev_limit
        limit_gb = _fmt_gb(info.get("traffic_limit") or info.get("total_gb") or sub["traffic_limit_gb"])
        used_gb = _fmt_gb(info.get("traffic_used") or info.get("used_gb") or 0)
        if limit_gb <= 0:
            gb_text = f"∞ (потрачено {used_gb} ГБ)"
        else:
            left_gb = max(0.0, round(limit_gb - used_gb, 2))
            gb_text = f"{left_gb} ГБ из {limit_gb} ГБ"

    rows = []
    if sub["sub_url"].startswith("http"):
        rows.append([InlineKeyboardButton(text="🔗 Подключиться", url=sub["sub_url"])])
    rows.extend(
        [
            [InlineKeyboardButton(text="📱 Текущие устройства", callback_data=f"sub_devs:{sub_id}")],
            [InlineKeyboardButton(text="➕ Докупить устройства", callback_data=f"sub_add_dev:{sub_id}")],
            [InlineKeyboardButton(text="📶 Докупить гигабайты", callback_data=f"sub_add_gb:{sub_id}")],
            [InlineKeyboardButton(text="🔄 Продлить подписку", callback_data=f"sub_renew:{sub_id}")],
            [InlineKeyboardButton(text="↩️ Назад", callback_data="my_subs")],
        ]
    )

    text = (
        f"<b>{sub['title']}</b>\n"
        f"<blockquote>📅 Действует до: {dt_str}\n"
        f"🖥 Лимит устройств: {dev_limit}\n"
        f"📶 Лимит гигабайт: {gb_text}</blockquote>"
    )

    try:
        await call.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    except Exception:
        await call.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


# ================= ТЕКУЩИЕ УСТРОЙСТВА И ОЧИСТКА =================
@router.callback_query(F.data.startswith("sub_devs:"))
async def cb_sub_devs(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    sub = get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != call.from_user.id:
        return

    info = await h1_get_client_info(sub["panel_name"])
    dev_limit = sub["device_limit"]
    dev_lines = ["• Активных устройств пока не зафиксировано"]
    dev_count = 0

    if info:
        dev_limit = info.get("device_limit") or dev_limit
        raw_devices = info.get("devices") or info.get("online_devices") or info.get("ips") or []
        if isinstance(raw_devices, list) and raw_devices:
            dev_count = len(raw_devices)
            dev_lines = []
            for idx, d in enumerate(raw_devices[:15], 1):
                if isinstance(d, dict):
                    name = (
                        d.get("device_name")
                        or d.get("model")
                        or d.get("user_agent")
                        or d.get("ip")
                        or f"Устройство #{idx}"
                    )
                    ip = d.get("ip")
                    dev_lines.append(f"{idx}. <code>{name}</code>" + (f" ({ip})" if ip and ip != name else ""))
                else:
                    dev_lines.append(f"{idx}. <code>{d}</code>")

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Очистить все устройства", callback_data=f"sub_devs_clear:{sub_id}")],
            [InlineKeyboardButton(text="🔄 Обновить список", callback_data=f"sub_devs:{sub_id}")],
            [InlineKeyboardButton(text="↩️ Назад", callback_data=f"sub_view:{sub_id}")],
        ]
    )

    await call.message.edit_text(
        f"📱 <b>Текущие устройства ({dev_count}/{dev_limit})</b>\n"
        f"Подписка: <b>{sub['title']}</b>\n\n"
        f"<blockquote>" + "\n".join(dev_lines) + "</blockquote>",
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("sub_devs_clear:"))
async def cb_sub_devs_clear(call: CallbackQuery):
    sub_id = int(call.data.split(":")[1])
    sub = get_subscription_by_id(sub_id)
    if not sub or sub["user_id"] != call.from_user.id:
        return

    await call.answer("⏳ Очищаем устройства...")
    ok, msg = await h1_reset_devices(sub["panel_name"])
    await call.answer(("✅ " if ok else "⚠️ ") + msg, show_alert=True)
    await cb_sub_devs(call)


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
        await call.answer("ℹ️ У этой подписки уже безлимитный трафик!", show_alert=True)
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
    rows = [
        [InlineKeyboardButton(text=f"{t['title']} — {t['price']}₽", callback_data=f"do_renew:{sub_id}:{k}")]
        for k, t in TARIFFS.items()
    ]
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
    if user["balance"] < tariff["price"]:
        await call.answer("❌ Недостаточно средств на балансе!", show_alert=True)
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

    update_balance(call.from_user.id, -tariff["price"])
    with db_conn() as conn:
        conn.execute("UPDATE subscriptions SET sub_end = ? WHERE id = ?", (new_end_iso, sub_id))
        conn.commit()

    await call.answer(f"✅ Подписка продлена на {tariff['days']} дн.!", show_alert=True)
    call.data = f"sub_view:{sub_id}"
    await cb_sub_view(call)


# ================= ПОПОЛНЕНИЕ, ПРОМОКОДЫ, РЕФЕРАЛЫ, ДОКУМЕНТЫ =================
@router.callback_query(F.data == "topup_menu")
async def cb_topup_menu(call: CallbackQuery, state: FSMContext):
    try:
        await call.message.delete()
    except Exception:
        pass
    await state.set_state(UserStates.waiting_topup_amount)
    await call.message.answer(
        "💰 <b>Пополнение баланса</b>\n\nВведите сумму пополнения в рублях (например: <code>150</code>):",
        reply_markup=back_kb("main_menu"),
    )


@router.message(UserStates.waiting_topup_amount)
async def msg_topup_amount(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().isdigit():
        await message.answer("⚠️ Введите целое число в рублях (например: 150).")
        return
    amount = int(message.text.strip())
    if amount < 10 or amount > 50000:
        await message.answer("⚠️ Сумма должна быть от 10₽ до 50 000₽.")
        return

    await state.clear()
    await message.answer(
        f"🧾 <b>Заявка на пополнение: {amount}₽</b>\n\n"
        f"Ваш ID: <code>{message.from_user.id}</code>\n"
        f"Перешлите это сообщение администратору для зачисления баланса:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="💳 Оплатить через поддержку", url=SUPPORT_URL)],
                [InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")],
            ]
        ),
    )


@router.callback_query(F.data == "promo_enter")
async def cb_promo_enter(call: CallbackQuery, state: FSMContext):
    try:
        await call.message.delete()
    except Exception:
        pass
    await state.set_state(UserStates.waiting_promo)
    await call.message.answer(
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
        f"✅ Промокод <code>{code}</code> активирован!\n💰 На баланс зачислено: <b>+{promo['amount']}₽</b>",
        reply_markup=back_kb("main_menu"),
    )


@router.callback_query(F.data == "ref_menu")
async def cb_ref_menu(call: CallbackQuery):
    uid = call.from_user.id
    me = await call.bot.get_me()
    ref_link = f"https://t.me/{me.username}?start={uid}"
    with db_conn() as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM users WHERE referrer_id = ?", (uid,)).fetchone()[0]

    try:
        await call.message.delete()
    except Exception:
        pass

    await call.message.answer(
        f"👥 <b>Партнёрская программа Terrier VPN</b>\n\n"
        f"Получайте <b>15%</b> на баланс с каждой покупки приглашённых друзей!\n\n"
        f"👤 Приглашено: <b>{cnt}</b>\n"
        f"🔗 Ваша ссылка:\n<code>{ref_link}</code>",
        reply_markup=back_kb("main_menu"),
    )


@router.callback_query(F.data == "docs_info")
async def cb_docs_info(call: CallbackQuery):
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        "📄 <b>Документы и правила сервиса</b>\n\n"
        "Используя сервис Terrier VPN, вы соглашаетесь соблюдать законодательство и не использовать сеть для спама, DDoS-атак и противоправных действий.",
        reply_markup=back_kb("main_menu"),
    )


@router.callback_query(F.data == "about_service")
async def cb_about_service(call: CallbackQuery):
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        "ℹ️ <b>О сервисе Terrier VPN</b>\n\n"
        "• Современный протокол VLESS Reality\n"
        "• Подключение в 1 клик через Happ, INCY, v2rayN / v2rayNG\n"
        "• Поддержка и новости: @TerrierVpn",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🆘 Написать в поддержку", url=SUPPORT_URL)],
                [InlineKeyboardButton(text="↩️ Назад", callback_data="main_menu")],
            ]
        ),
    )


# ================= УЛУЧШЕННАЯ АДМИН-ПАНЕЛЬ =================
def admin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="adm_stats"),
                InlineKeyboardButton(text="👥 Участники", callback_data="adm_users:0"),
            ],
            [
                InlineKeyboardButton(text="🔍 Найти юзера по ID", callback_data="adm_find_user"),
                InlineKeyboardButton(text="💰 Выдать баланс", callback_data="adm_add_bal"),
            ],
            [
                InlineKeyboardButton(text="🎟 Промокоды (список / уд.)", callback_data="adm_promos"),
                InlineKeyboardButton(text="➕ Новый промокод", callback_data="adm_new_promo"),
            ],
            [
                InlineKeyboardButton(text="📢 Рассылка", callback_data="adm_broadcast"),
                InlineKeyboardButton(text="👮‍♂️ Админы", callback_data="adm_admins"),
            ],
            [InlineKeyboardButton(text="↩️ В меню", callback_data="main_menu")],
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
        f"✅ Активных подписок: <b>{active_subs}</b> (всего создано: {total_subs})\n"
        f"🎁 Выдано пробных: <b>{trials}</b>\n"
        f"🎟 Активных промокодов: <b>{active_promos}</b>\n"
        f"💰 Баланс пользователей: <b>{round(total_bal, 2)} ₽</b>",
        reply_markup=back_kb("admin_menu"),
    )


# --- Управление промокодами (просмотр активных, остаток активаций, удаление) ---
@router.callback_query(F.data == "adm_promos")
async def cb_adm_promos(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    with db_conn() as conn:
        promos = conn.execute("SELECT * FROM promocodes ORDER BY rowid DESC").fetchall()

    if not promos:
        await call.message.edit_text(
            "🎟 <b>Список промокодов пуст.</b>\nНажмите кнопку ниже, чтобы создать первый промокод:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="➕ Создать промокод", callback_data="adm_new_promo")],
                    [InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")],
                ]
            ),
        )
        return

    lines = ["🎟 <b>Промокоды (нажмите на промокод ниже, чтобы удалить):</b>\n"]
    rows = []
    for p in promos:
        status_icon = "🟢" if p["uses_left"] > 0 else "🔴"
        lines.append(f"{status_icon} <code>{p['code']}</code> — <b>{p['amount']}₽</b> (осталось акт.: <b>{p['uses_left']}</b>)")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Удалить {p['code']} ({p['amount']}₽ | {p['uses_left']} акт.)",
                    callback_data=f"adm_del_promo:{p['code']}",
                )
            ]
        )

    rows.append([InlineKeyboardButton(text="➕ Создать новый промокод", callback_data="adm_new_promo")])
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
        "Отправьте через пробел: <code>КОД СУММА КОЛИЧЕСТВО_АКТИВАЦИЙ</code>\n"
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


# --- Участники, поиск юзера и выдача баланса ---
@router.callback_query(F.data.startswith("adm_users:"))
async def cb_adm_users(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    page = int(call.data.split(":")[1])
    limit = 10
    offset = page * limit

    with db_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        rows = conn.execute(
            "SELECT user_id, username, full_name, balance FROM users ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()

    lines = [f"👥 <b>Участники бота</b> (всего: {total}, стр. {page + 1})\n"]
    now_iso = datetime.utcnow().isoformat()
    with db_conn() as conn:
        for r in rows:
            uname = f"@{r['username']}" if r["username"] else (r["full_name"] or "без ника")
            cnt = conn.execute(
                "SELECT COUNT(*) FROM subscriptions WHERE user_id = ? AND sub_end > ?",
                (r["user_id"], now_iso),
            ).fetchone()[0]
            icon = "✅" if cnt > 0 else "❌"
            lines.append(f"{icon} <code>{r['user_id']}</code> ({uname}) — {r['balance']}₽ | подписок: {cnt}")

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"adm_users:{page - 1}"))
    if offset + limit < total:
        nav.append(InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"adm_users:{page + 1}"))

    kb_rows = []
    if nav:
        kb_rows.append(nav)
    kb_rows.append([InlineKeyboardButton(text="🔍 Найти юзера по ID", callback_data="adm_find_user")])
    kb_rows.append([InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")])

    await call.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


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
    user = get_user(uid)
    if not user:
        await message.answer("❌ Пользователь с таким ID не найден.", reply_markup=back_kb("admin_menu"))
        await state.clear()
        return

    await state.clear()
    subs = get_user_subscriptions(uid)
    sub_lines = []
    for s in subs:
        try:
            dt = datetime.fromisoformat(s["sub_end"]).strftime("%d.%m.%Y %H:%M")
        except ValueError:
            dt = s["sub_end"]
        sub_lines.append(f"• {s['title']} ({s['panel_name']}) — до {dt}")

    subs_block = "\n".join(sub_lines) if sub_lines else "• Подписок нет"
    await message.answer(
        f"👤 <b>Карточка пользователя</b>\n\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"📝 Имя: {user.get('full_name') or '—'} (@{user.get('username') or '—'})\n"
        f"💰 Баланс: <b>{user.get('balance', 0)} ₽</b>\n"
        f"🎁 Триал использован: {'Да' if user.get('trial_used') else 'Нет'}\n\n"
        f"<b>Подписки:</b>\n{subs_block}",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="💰 Изменить баланс", callback_data="adm_add_bal")],
                [InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")],
            ]
        ),
    )


@router.callback_query(F.data == "adm_add_bal")
async def cb_adm_add_bal(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_balance_input)
    await call.message.edit_text(
        "💰 <b>Выдача / списание баланса</b>\n\n"
        "Отправьте ID пользователя и сумму через пробел:\n"
        "Пример: <code>1991878700 500</code> (или <code>1991878700 -100</code> для списания)",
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

    update_balance(uid, amount)
    await state.clear()
    await message.answer(
        f"✅ Баланс пользователя <code>{uid}</code> изменён на <b>{amount:+}₽</b>.",
        reply_markup=back_kb("admin_menu"),
    )
    try:
        await message.bot.send_message(uid, f"💰 Администратор начислил вам <b>{amount:+}₽</b> на баланс!")
    except Exception:
        pass


# --- Рассылка и управление администраторами ---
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
        if aid in INITIAL_ADMINS:
            lines.append(f"• <code>{aid}</code> (главный админ)")
        else:
            lines.append(f"• <code>{aid}</code>")
            kb_rows.append([InlineKeyboardButton(text=f"🗑 Снять админа {aid}", callback_data=f"adm_del_admin:{aid}")])

    lines.append("\nЧтобы добавить нового админа, отправьте его Telegram ID:")
    kb_rows.append([InlineKeyboardButton(text="↩️ В админку", callback_data="admin_menu")])

    await state.set_state(AdminStates.waiting_new_admin)
    await call.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


@router.callback_query(F.data.startswith("adm_del_admin:"))
async def cb_adm_del_admin(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    aid = int(call.data.split(":")[1])
    if aid in INITIAL_ADMINS:
        await call.answer("⛔ Нельзя удалить главного администратора.", show_alert=True)
        return
    with db_conn() as conn:
        conn.execute("DELETE FROM admins WHERE user_id = ?", (aid,))
        conn.commit()
    await call.answer(f"🗑 Администратор {aid} удалён.", show_alert=True)
    await cb_adm_admins(call, state)


@router.message(AdminStates.waiting_new_admin)
async def msg_adm_new_admin(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or not message.text:
        return
    if not message.text.strip().isdigit():
        await message.answer("⚠️ Отправьте числовой Telegram ID.")
        return
    new_id = int(message.text.strip())
    with db_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO admins (user_id, added_by, added_at) VALUES (?, ?, ?)",
            (new_id, message.from_user.id, datetime.utcnow().isoformat()),
        )
        conn.commit()
    await state.clear()
    await message.answer(
        f"✅ Пользователь <code>{new_id}</code> назначен администратором!",
        reply_markup=back_kb("admin_menu"),
    )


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
