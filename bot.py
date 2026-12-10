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
from aiogram.filters import Command, CommandStart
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

# ID главных администраторов (можно добавить дополнительные ID через админку)
INITIAL_ADMINS = {1991878700}

# Параметры пробной подписки
TRIAL_DAYS = 3
TRIAL_DEVICES = 3
TRIAL_GB = 10

# Тарифы магазина
TARIFFS = {
    "1m": {"title": "1 месяц (30 дн.)", "days": 30, "price": 149, "devices": 3, "gb": 0},
    "3m": {"title": "3 месяца (90 дн.)", "days": 90, "price": 399, "devices": 5, "gb": 0},
    "6m": {"title": "6 месяцев (180 дн.)", "days": 180, "price": 699, "devices": 5, "gb": 0},
    "12m": {"title": "1 год (365 дн.)", "days": 365, "price": 1199, "devices": 10, "gb": 0},
}

DB_DIR = "data"
DB_PATH = os.path.join(DB_DIR, "database.db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

router = Router()
PROCESSING_USERS: set[int] = set()


# ================= БАЗА ДАННЫХ SQLITE =================
def init_db():
    os.makedirs(DB_DIR, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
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
        # Автоматическое добавление недостающих колонок в существующую БД
        existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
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
                uses_left INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS promo_uses (
                user_id INTEGER,
                code TEXT,
                PRIMARY KEY (user_id, code)
            )
            """
        )
        for admin_id in INITIAL_ADMINS:
            conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by, added_at) VALUES (?, ?, ?)",
                (admin_id, 0, datetime.utcnow().isoformat()),
            )
        conn.commit()


def db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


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
        conn.execute("UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 2) WHERE user_id = ?", (delta, user_id))
        conn.commit()


def set_subscription(
    user_id: int,
    days: int,
    vpn_key: str,
    vpn_uuid: str,
    panel_name: str,
    mark_trial: bool = False,
) -> str:
    user = get_user(user_id)
    now = datetime.utcnow()
    base_dt = now
    if user and user.get("sub_end"):
        try:
            old_end = datetime.fromisoformat(user["sub_end"])
            if old_end > now:
                base_dt = old_end
        except ValueError:
            pass

    new_end = (base_dt + timedelta(days=days)).isoformat()
    with db_conn() as conn:
        if mark_trial:
            conn.execute(
                """
                UPDATE users
                SET vpn_key = ?, vpn_uuid = ?, panel_name = ?, sub_end = ?, trial_used = 1
                WHERE user_id = ?
                """,
                (vpn_key, vpn_uuid, panel_name, new_end, user_id),
            )
        else:
            conn.execute(
                """
                UPDATE users
                SET vpn_key = ?, vpn_uuid = ?, panel_name = ?, sub_end = ?
                WHERE user_id = ?
                """,
                (vpn_key, vpn_uuid, panel_name, new_end, user_id),
            )
        conn.commit()
    return new_end


# ================= ИНТЕГРАЦИЯ С API ПАНЕЛИ H1 =================
def _fmt_gb(val_bytes_or_gb) -> float:
    try:
        v = float(val_bytes_or_gb or 0)
        if v > 100_000:
            return round(v / (1024 ** 3), 2)
        return round(v, 2)
    except (ValueError, TypeError):
        return 0.0


async def provision_h1_subscription(
    user_id: int,
    days: int,
    device_limit: int = 3,
    traffic_limit_gb: int = 0,
) -> tuple[bool, str, str, str]:
    """
    Создаёт или продлевает клиента в панели H1 через POST /create и PATCH /clients/{name}.
    Возвращает: (успех, ссылка_подписки_или_ошибка, uuid, panel_name)
    """
    user = get_user(user_id)
    panel_name = (user.get("panel_name") if user else None) or f"tg_{user_id}"
    client_uuid = (user.get("vpn_uuid") if user else None) or str(uuid.uuid4())
    existing_key = user.get("vpn_key") if user else ""

    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    now = datetime.utcnow()
    base_dt = now
    if user and user.get("sub_end"):
        try:
            old_end = datetime.fromisoformat(user["sub_end"])
            if old_end > now:
                base_dt = old_end
        except ValueError:
            pass
    target_dt = base_dt + timedelta(days=days)
    expire_ts = int(target_dt.timestamp())

    try:
        async with aiohttp.ClientSession() as session:
            # 1. Если клиент уже был создан ранее, пробуем продлить через PATCH /clients/{name}
            if existing_key:
                patch_payload = {
                    "days": days,
                    "expire": expire_ts,
                    "device_limit": device_limit,
                    "traffic_limit": traffic_limit_gb,
                    "enable": True,
                }
                async with session.patch(
                    f"{PANEL_URL}/clients/{panel_name}",
                    json=patch_payload,
                    headers=headers,
                    timeout=15,
                ) as resp:
                    if resp.status in (200, 201):
                        data = await resp.json()
                        sub_url = (
                            data.get("subscription_url")
                            or data.get("sub_url")
                            or data.get("url")
                            or existing_key
                        )
                        return True, sub_url, client_uuid, panel_name

            # 2. Создаём нового клиента через POST /create
            create_payload = {
                "name": panel_name,
                "uuid": client_uuid,
                "days": days,
                "expire": expire_ts,
                "device_limit": device_limit,
                "traffic_limit": traffic_limit_gb,
                "enable": True,
            }
            async with session.post(
                f"{PANEL_URL}/create",
                json=create_payload,
                headers=headers,
                timeout=15,
            ) as resp:
                text_resp = await resp.text()
                if resp.status in (200, 201):
                    data = await resp.json()
                    client_obj = data.get("client") or data.get("data") or data
                    sub_url = (
                        client_obj.get("subscription_url")
                        or client_obj.get("sub_url")
                        or data.get("subscription_url")
                        or data.get("sub_url")
                        or data.get("url")
                    )
                    real_name = client_obj.get("name") or panel_name
                    real_uuid = client_obj.get("uuid") or client_uuid
                    if sub_url:
                        return True, sub_url, real_uuid, real_name
                    return False, f"Панель не вернула ссылку подписки: {text_resp[:200]}", real_uuid, real_name

                # Если клиент с таким именем уже существует в панели — обновляем через PATCH
                if resp.status in (400, 409, 422):
                    async with session.patch(
                        f"{PANEL_URL}/clients/{panel_name}",
                        json=create_payload,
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
                                or existing_key
                            )
                            if sub_url:
                                return True, sub_url, client_uuid, panel_name

                return False, f"Ошибка панели H1 (HTTP {resp.status}): {text_resp[:200]}", client_uuid, panel_name

    except aiohttp.ClientError as e:
        return False, f"Нет связи с панелью H1: {e}", client_uuid, panel_name
    except Exception as e:
        return False, f"Внутренняя ошибка при запросе к H1: {e}", client_uuid, panel_name


async def get_h1_client_info(panel_name: str) -> Optional[dict]:
    if not panel_name:
        return None
    headers = {"Authorization": f"Bearer {PANEL_API_KEY}", "Accept": "application/json"}
    url = f"{PANEL_URL}/clients/{panel_name}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers, timeout=10) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("client") or data.get("data") or data
    except Exception as e:
        logging.warning(f"H1 get_client error ({panel_name}): {e}")
    return None


async def reset_h1_client_devices(panel_name: str) -> tuple[bool, str]:
    if not panel_name:
        return False, "Имя клиента в панели не найдено."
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
                        return True, "Список устройств успешно очищен!"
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


# ================= КЛАВИАТУРЫ =================
def back_kb(target: str = "main_menu") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="◀️ Назад", callback_data=target)]]
    )


def main_menu_kb(user_id: int) -> InlineKeyboardMarkup:
    user = get_user(user_id)
    rows = [
        [InlineKeyboardButton(text="💳 Купить подписку", callback_data="buy_menu")],
        [InlineKeyboardButton(text="🔑 Моя подписка", callback_data="my_key")],
    ]
    if user and not user.get("trial_used"):
        rows.insert(
            0,
            [
                InlineKeyboardButton(
                    text=f"🎁 Пробная подписка ({TRIAL_DEVICES} устр. / {TRIAL_GB} ГБ)",
                    callback_data="get_trial",
                )
            ],
        )
    rows.append(
        [
            InlineKeyboardButton(text="💰 Пополнить баланс", callback_data="topup_menu"),
            InlineKeyboardButton(text="🎟 Промокод", callback_data="promo_enter"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="👥 Рефералы", callback_data="ref_menu"),
            InlineKeyboardButton(text="🆘 Поддержка", url=SUPPORT_URL),
        ]
    )
    if is_admin(user_id):
        rows.append([InlineKeyboardButton(text="⚙️ Админ-панель", callback_data="admin_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def sub_apps_kb(sub_url: str, include_manage: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="📱 Happ", callback_data="sub_app:happ"),
            InlineKeyboardButton(text="⚡ INCY", callback_data="sub_app:incy"),
        ],
        [
            InlineKeyboardButton(text="🚀 v2rayN / v2rayNG", callback_data="sub_app:v2ray"),
        ],
    ]
    if include_manage:
        rows.append(
            [
                InlineKeyboardButton(text="🗑 Очистить устройства", callback_data="reset_devices_confirm"),
                InlineKeyboardButton(text="🔄 Обновить", callback_data="my_key"),
            ]
        )
    if sub_url.startswith("http"):
        rows.append([InlineKeyboardButton(text="🌐 Автоимпорт в браузере", url=sub_url)])
    rows.append([InlineKeyboardButton(text="🏠 В главное меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ================= FSM СОСТОЯНИЯ =================
class UserStates(StatesGroup):
    waiting_promo = State()
    waiting_topup_amount = State()


class AdminStates(StatesGroup):
    waiting_balance_input = State()
    waiting_new_promo = State()
    waiting_broadcast = State()
    waiting_new_admin = State()


# ================= ГЛАВНОЕ МЕНЮ И /START =================
async def send_main_menu(message: Message, user_id: int, edit: bool = False):
    user = get_user(user_id) or {}
    balance = user.get("balance", 0)
    sub_status = "❌ Не активна"
    if user.get("sub_end"):
        try:
            end_dt = datetime.fromisoformat(user["sub_end"])
            if end_dt > datetime.utcnow():
                sub_status = f"✅ До {end_dt.strftime('%d.%m.%Y %H:%M')}"
            else:
                sub_status = "⌛ Истекла"
        except ValueError:
            pass

    text = (
        f"🐕 <b>Добро пожаловать в Terrier VPN!</b>\n\n"
        f"⚡ Высокоскоростной VLESS Reality без рекламы и тормозов.\n\n"
        f"🆔 Ваш ID: <code>{user_id}</code>\n"
        f"💰 Баланс: <b>{balance}₽</b>\n"
        f"🔐 Подписка: <b>{sub_status}</b>\n\n"
        f"Выберите действие в меню ниже:"
    )

    if edit:
        try:
            await message.edit_text(text, reply_markup=main_menu_kb(user_id))
            return
        except Exception:
            pass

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
    ref_id = None
    if len(args) > 1 and args[1].isdigit():
        ref_id = int(args[1])

    ensure_user(
        user_id=message.from_user.id,
        username=message.from_user.username or "",
        full_name=message.from_user.full_name or "",
        referrer_id=ref_id,
    )

    if not await check_channel_subscription(message.bot, message.from_user.id):
        await message.answer(
            "👋 <b>Для доступа к Terrier VPN подпишитесь на наш официальный канал!</b>\n\n"
            "Там публикуются новости, зеркала и раздачи промокодов.\n"
            "После подписки нажмите кнопку <b>«✅ Я подписался»</b>.",
            reply_markup=sub_gate_kb(),
        )
        return

    await send_main_menu(message, message.from_user.id, edit=False)


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(call: CallbackQuery):
    if await check_channel_subscription(call.bot, call.from_user.id):
        await call.answer("✅ Подписка подтверждена!")
        try:
            await call.message.delete()
        except Exception:
            pass
        await send_main_menu(call.message, call.from_user.id, edit=False)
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
    await send_main_menu(call.message, call.from_user.id, edit=False)


# ================= ПРОБНАЯ ПОДПИСКА =================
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

        await call.answer("⏳ Активируем пробный доступ...")
        ok, res_or_err, vpn_uuid, panel_name = await provision_h1_subscription(
            user_id=uid,
            days=TRIAL_DAYS,
            device_limit=TRIAL_DEVICES,
            traffic_limit_gb=TRIAL_GB,
        )
        if not ok:
            await call.message.answer(f"❌ {res_or_err}", reply_markup=back_kb("main_menu"))
            return

        new_end = set_subscription(
            user_id=uid,
            days=TRIAL_DAYS,
            vpn_key=res_or_err,
            vpn_uuid=vpn_uuid,
            panel_name=panel_name,
            mark_trial=True,
        )
        dt_str = datetime.fromisoformat(new_end).strftime("%d.%m.%Y %H:%M")

        try:
            await call.message.delete()
        except Exception:
            pass

        await call.message.answer(
            f"<blockquote>✅ <b>Пробная подписка на {TRIAL_DAYS} дн. активирована!</b>\n"
            f"📱 Устройств: {TRIAL_DEVICES} | Трафик: {TRIAL_GB} ГБ\n"
            f"⏳ Активна до: {dt_str}</blockquote>\n\n"
            f"📋 Нажмите на ссылку, чтобы скопировать:\n<code>{res_or_err}</code>\n\n"
            f"👇 <b>Выберите приложение для подключения:</b>",
            reply_markup=sub_apps_kb(res_or_err, include_manage=False),
        )
    finally:
        PROCESSING_USERS.discard(uid)


# ================= ПОКУПКА ТАРИФА =================
@router.callback_query(F.data == "buy_menu")
async def cb_buy_menu(call: CallbackQuery):
    if not await check_channel_subscription(call.bot, call.from_user.id):
        await call.answer("❌ Сначала подпишитесь на канал @TerrierVpn!", show_alert=True)
        return

    user = get_user(call.from_user.id) or {}
    rows = []
    for k, t in TARIFFS.items():
        gb_lbl = "∞ ГБ" if t["gb"] == 0 else f"{t['gb']} ГБ"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{t['title']} — {t['price']}₽ ({t['devices']} устр. / {gb_lbl})",
                    callback_data=f"tariff_{k}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="💰 Пополнить баланс", callback_data="topup_menu")])
    rows.append([InlineKeyboardButton(text="◀️ В меню", callback_data="main_menu")])

    try:
        await call.message.delete()
    except Exception:
        pass

    await call.message.answer(
        f"💳 <b>Выберите тарифный план Terrier VPN:</b>\n\n"
        f"💰 Ваш текущий баланс: <b>{user.get('balance', 0)}₽</b>\n"
        f"После оплаты подписка активируется автоматически.",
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
            await call.answer("❌ Недостаточно средств на балансе! Пополните счет.", show_alert=True)
            return

        await call.answer("⏳ Оформляем подписку...")
        ok, res_or_err, vpn_uuid, panel_name = await provision_h1_subscription(
            user_id=uid,
            days=tariff["days"],
            device_limit=tariff["devices"],
            traffic_limit_gb=tariff["gb"],
        )
        if not ok:
            await call.message.edit_text(
                f"❌ Не удалось выдать подписку:\n{res_or_err}\n\nСредства с баланса не списаны.",
                reply_markup=back_kb("main_menu"),
            )
            return

        update_balance(uid, -tariff["price"])
        new_end = set_subscription(
            user_id=uid,
            days=tariff["days"],
            vpn_key=res_or_err,
            vpn_uuid=vpn_uuid,
            panel_name=panel_name,
        )
        dt_str = datetime.fromisoformat(new_end).strftime("%d.%m.%Y %H:%M")

        # Реферальный бонус 15% при покупке
        if user.get("referrer_id"):
            bonus = round(tariff["price"] * 0.15, 2)
            update_balance(user["referrer_id"], bonus)
            try:
                await call.bot.send_message(
                    user["referrer_id"],
                    f"🎉 Ваш реферал оплатил подписку! На ваш баланс начислено <b>+{bonus}₽</b>.",
                )
            except Exception:
                pass

        await call.message.edit_text(
            f"<blockquote>✅ <b>Подписка на {tariff['days']} дн. создана!</b>\n"
            f"💰 Списано: {tariff['price']}₽\n"
            f"⏳ Активна до: {dt_str}</blockquote>\n\n"
            f"📋 Нажмите на ссылку, чтобы скопировать:\n<code>{res_or_err}</code>\n\n"
            f"👇 <b>Выберите приложение для подключения:</b>",
            reply_markup=sub_apps_kb(res_or_err, include_manage=False),
        )
    finally:
        PROCESSING_USERS.discard(uid)


# ================= МОЯ ПОДПИСКА (ГБ, УСТРОЙСТВА, ОЧИСТКА И ПРИЛОЖЕНИЯ) =================
@router.callback_query(F.data == "my_key")
async def cb_my_key(call: CallbackQuery):
    user = get_user(call.from_user.id)
    try:
        await call.message.delete()
    except Exception:
        pass

    if not user or not user.get("vpn_key"):
        await call.message.answer(
            "🔑 У вас пока нет активной подписки.\nВы можете взять пробный период или купить тариф в главном меню!",
            reply_markup=back_kb("main_menu"),
        )
        return

    dt_str = "Неизвестно"
    if user.get("sub_end"):
        try:
            dt_str = datetime.fromisoformat(user["sub_end"]).strftime("%d.%m.%Y %H:%M")
        except ValueError:
            pass

    panel_name = user.get("panel_name") or f"tg_{call.from_user.id}"
    info = await get_h1_client_info(panel_name)

    traffic_text = "Загрузка недоступна"
    devices_text = "  • Нет активных сессий"
    dev_count = 0
    dev_limit = "—"

    if info:
        limit_raw = info.get("traffic_limit") or info.get("total_gb") or 0
        used_raw = info.get("traffic_used") or info.get("used_gb") or 0
        dev_limit = info.get("device_limit") or info.get("max_devices") or "—"

        limit_gb = _fmt_gb(limit_raw)
        used_gb = _fmt_gb(used_raw)

        if limit_gb <= 0:
            traffic_text = f"∞ Безлимит (использовано {used_gb} ГБ)"
        else:
            left_gb = max(0.0, round(limit_gb - used_gb, 2))
            traffic_text = f"<b>{left_gb} ГБ</b> из {limit_gb} ГБ (потрачено {used_gb} ГБ)"

        raw_devices = info.get("devices") or info.get("online_devices") or info.get("ips") or []
        if isinstance(raw_devices, list) and raw_devices:
            dev_count = len(raw_devices)
            lines = []
            for idx, d in enumerate(raw_devices[:10], 1):
                if isinstance(d, dict):
                    name = (
                        d.get("device_name")
                        or d.get("model")
                        or d.get("user_agent")
                        or d.get("ip")
                        or f"Устройство #{idx}"
                    )
                    ip = d.get("ip")
                    lines.append(f"  {idx}. <code>{name}</code>" + (f" ({ip})" if ip and ip != name else ""))
                else:
                    lines.append(f"  {idx}. <code>{d}</code>")
            devices_text = "\n".join(lines)

    sub_url = user["vpn_key"]
    await call.message.answer(
        f"<blockquote>🔑 <b>Ваша подписка Terrier VPN</b>\n"
        f"⏳ Активна до: <b>{dt_str}</b>\n"
        f"📊 Осталось трафика: {traffic_text}\n"
        f"📱 Устройства ({dev_count}/{dev_limit}):\n{devices_text}</blockquote>\n\n"
        f"📋 Ссылка подписки (нажмите для копирования):\n<code>{sub_url}</code>\n\n"
        f"👇 <b>Выберите приложение для подключения:</b>",
        reply_markup=sub_apps_kb(sub_url, include_manage=True),
    )


@router.callback_query(F.data == "reset_devices_confirm")
async def cb_reset_devices_confirm(call: CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Да, очистить", callback_data="reset_devices_exec"),
                InlineKeyboardButton(text="❌ Отмена", callback_data="my_key"),
            ]
        ]
    )
    await call.message.edit_text(
        "⚠️ <b>Сброс подключённых устройств</b>\n\n"
        "Все текущие сессии и привязанные устройства будут отвязаны от подписки. "
        "На текущих устройствах потребуется заново обновить подписку в приложении.\n\n"
        "Продолжить?",
        reply_markup=kb,
    )


@router.callback_query(F.data == "reset_devices_exec")
async def cb_reset_devices_exec(call: CallbackQuery):
    user = get_user(call.from_user.id)
    if not user:
        await call.answer("❌ Профиль не найден.", show_alert=True)
        return

    panel_name = user.get("panel_name") or f"tg_{call.from_user.id}"
    await call.answer("⏳ Очищаем устройства...")
    ok, msg = await reset_h1_client_devices(panel_name)

    if ok:
        await call.answer("✅ Устройства очищены!", show_alert=True)
    else:
        await call.answer(f"⚠️ {msg}", show_alert=True)

    await cb_my_key(call)


# ================= ИНСТРУКЦИИ ПО ПРИЛОЖЕНИЯМ =================
@router.callback_query(F.data.startswith("sub_app:"))
async def cb_sub_app_guide(call: CallbackQuery):
    app_id = call.data.split(":", 1)[1]
    user = get_user(call.from_user.id)
    sub_url = user.get("vpn_key") if user else ""

    if not sub_url:
        await call.answer("❌ Активная подписка не найдена.", show_alert=True)
        return

    guides = {
        "happ": (
            "📱 <b>Подключение через Happ (iOS / Android / Windows / macOS)</b>\n\n"
            "1. Установите <b>Happ</b> на своё устройство:\n"
            "• <a href='https://apps.apple.com/app/happ-proxy-utility/id6504287215'>iPhone / iPad (App Store)</a>\n"
            "• <a href='https://play.google.com/store/apps/details?id=com.happproxy'>Android (Google Play)</a>\n"
            "• <a href='https://github.com/Happ-proxy/happ-desktop/releases/latest'>Windows / macOS (GitHub)</a>\n\n"
            "2. Нажмите на ссылку ниже, чтобы скопировать её:\n"
            f"<code>{sub_url}</code>\n\n"
            "3. Откройте <b>Happ</b> → нажмите <b>«+»</b> в правом верхнем углу → <b>«Вставить из буфера обмена»</b> и нажмите кнопку включения."
        ),
        "incy": (
            "⚡ <b>Подключение через INCY (iOS / Android / ПК)</b>\n\n"
            "1. Установите приложение <b>INCY</b> из App Store / Google Play или по кнопке автоимпорта ниже.\n\n"
            "2. Скопируйте вашу ссылку подписки нажатием:\n"
            f"<code>{sub_url}</code>\n\n"
            "3. Зайдите в <b>INCY</b> → нажмите <b>«+»</b> (Добавить подписку) → вставьте скопированную ссылку и запустите VPN."
        ),
        "v2ray": (
            "🚀 <b>Подключение через v2rayN (ПК) и v2rayNG (Android)</b>\n\n"
            "1. Скачайте клиент под ваше устройство:\n"
            "• <a href='https://github.com/2dust/v2rayN/releases/latest'>v2rayN для Windows (GitHub)</a>\n"
            "• <a href='https://github.com/2dust/v2rayNG/releases/latest'>v2rayNG для Android (GitHub)</a>\n\n"
            "2. Скопируйте ссылку подписки:\n"
            f"<code>{sub_url}</code>\n\n"
            "3. В приложении нажмите <b>«+»</b> (или <i>Подписки → Добавить</i>) → <b>«Импорт из буфера обмена»</b> → обновите подписку и включите соединение."
        ),
    }

    text = guides.get(app_id, "Выберите приложение из списка.")
    kb_rows = []
    if sub_url.startswith("http"):
        kb_rows.append([InlineKeyboardButton(text="🌐 Открыть автоимпорт в 1 клик", url=sub_url)])
    kb_rows.append([InlineKeyboardButton(text="◀️ Назад к подписке", callback_data="my_key")])

    await call.message.edit_text(
        text,
        disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
    )


# ================= ПОПОЛНЕНИЕ БАЛАНСА, ПРОМОКОДЫ И РЕФЕРАЛЫ =================
@router.callback_query(F.data == "topup_menu")
async def cb_topup_menu(call: CallbackQuery, state: FSMContext):
    try:
        await call.message.delete()
    except Exception:
        pass
    await state.set_state(UserStates.waiting_topup_amount)
    await call.message.answer(
        "💰 <b>Пополнение баланса</b>\n\n"
        "Введите сумму пополнения в рублях (например: <code>150</code>) или обратитесь в поддержку для перевода:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="💬 Написать администратору", url=SUPPORT_URL)],
                [InlineKeyboardButton(text="◀️ В меню", callback_data="main_menu")],
            ]
        ),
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
        f"Перешлите это сообщение администратору для получения реквизитов и мгновенного зачисления баланса:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="💳 Оплатить через поддержку", url=SUPPORT_URL)],
                [InlineKeyboardButton(text="🏠 В главное меню", callback_data="main_menu")],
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
            await message.answer("❌ Промокод не найден или исчерпал лимит активаций.", reply_markup=back_kb("main_menu"))
            await state.clear()
            return

        used = conn.execute(
            "SELECT 1 FROM promo_uses WHERE user_id = ? AND code = ?",
            (uid, code),
        ).fetchone()
        if used:
            await message.answer("⚠️ Вы уже активировали этот промокод!", reply_markup=back_kb("main_menu"))
            await state.clear()
            return

        conn.execute("INSERT INTO promo_uses (user_id, code) VALUES (?, ?)", (uid, code))
        conn.execute("UPDATE promocodes SET uses_left = uses_left - 1 WHERE code = ?", (code,))
        conn.execute("UPDATE users SET balance = ROUND(COALESCE(balance, 0) + ?, 2) WHERE user_id = ?", (promo["amount"], uid))
        conn.commit()

    await state.clear()
    await message.answer(
        f"✅ Промокод <code>{code}</code> активирован!\n💰 На ваш баланс зачислено: <b>+{promo['amount']}₽</b>",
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
        f"👥 <b>Реферальная программа Terrier VPN</b>\n\n"
        f"Приглашайте друзей и получайте <b>15%</b> на баланс с каждой их покупки!\n\n"
        f"👤 Приглашено друзей: <b>{cnt}</b>\n"
        f"🔗 Ваша реферальная ссылка:\n<code>{ref_link}</code>",
        reply_markup=back_kb("main_menu"),
    )


# ================= АДМИН-ПАНЕЛЬ =================
def admin_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="adm_stats"),
                InlineKeyboardButton(text="👥 Участники", callback_data="adm_users:0"),
            ],
            [
                InlineKeyboardButton(text="💰 Выдать баланс", callback_data="adm_add_bal"),
                InlineKeyboardButton(text="🎟 Создать промокод", callback_data="adm_new_promo"),
            ],
            [
                InlineKeyboardButton(text="📢 Рассылка", callback_data="adm_broadcast"),
                InlineKeyboardButton(text="👮‍♂️ Админы", callback_data="adm_admins"),
            ],
            [InlineKeyboardButton(text="◀️ В меню", callback_data="main_menu")],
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
        active_subs = conn.execute("SELECT COUNT(*) FROM users WHERE sub_end > ?", (now_iso,)).fetchone()[0]
        trials = conn.execute("SELECT COUNT(*) FROM users WHERE trial_used = 1").fetchone()[0]
        total_bal = conn.execute("SELECT COALESCE(SUM(balance), 0) FROM users").fetchone()[0]

    await call.message.edit_text(
        f"📊 <b>Статистика бота</b>\n\n"
        f"👤 Всего пользователей: <b>{total_users}</b>\n"
        f"✅ Активных подписок: <b>{active_subs}</b>\n"
        f"🎁 Использовано триалов: <b>{trials}</b>\n"
        f"💰 Суммарный баланс юзеров: <b>{round(total_bal, 2)}₽</b>",
        reply_markup=back_kb("admin_menu"),
    )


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
            "SELECT user_id, username, balance, sub_end FROM users ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()

    lines = [f"👥 <b>Участники бота</b> (всего: {total}, стр. {page + 1})\n"]
    now = datetime.utcnow()
    for r in rows:
        uname = f"@{r['username']}" if r["username"] else "без ника"
        status = "❌"
        if r["sub_end"]:
            try:
                if datetime.fromisoformat(r["sub_end"]) > now:
                    status = "✅"
            except ValueError:
                pass
        lines.append(f"{status} <code>{r['user_id']}</code> ({uname}) — {r['balance']}₽")

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"adm_users:{page - 1}"))
    if offset + limit < total:
        nav.append(InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"adm_users:{page + 1}"))

    kb_rows = []
    if nav:
        kb_rows.append(nav)
    kb_rows.append([InlineKeyboardButton(text="◀️ В админку", callback_data="admin_menu")])

    await call.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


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


@router.callback_query(F.data == "adm_new_promo")
async def cb_adm_new_promo(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_new_promo)
    await call.message.edit_text(
        "🎟 <b>Создание промокода</b>\n\n"
        "Введите через пробел: <code>КОД СУММА КОЛИЧЕСТВО_АКТИВАЦИЙ</code>\n"
        "Пример: <code>TERRIER100 100 50</code>",
        reply_markup=back_kb("admin_menu"),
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
            "INSERT OR REPLACE INTO promocodes (code, amount, uses_left) VALUES (?, ?, ?)",
            (code, amount, uses),
        )
        conn.commit()

    await state.clear()
    await message.answer(
        f"✅ Промокод <code>{code}</code> на <b>{amount}₽</b> ({uses} акт.) создан!",
        reply_markup=back_kb("admin_menu"),
    )


@router.callback_query(F.data == "adm_broadcast")
async def cb_adm_broadcast(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_broadcast)
    await call.message.edit_text(
        "📢 <b>Рассылка всем пользователям</b>\n\nОтправьте текст (или фото с подписью), который получат все участники бота:",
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
    adm_list = "\n".join([f"• <code>{r['user_id']}</code>" for r in rows])

    await state.set_state(AdminStates.waiting_new_admin)
    await call.message.edit_text(
        f"👮‍♂️ <b>Список администраторов:</b>\n{adm_list}\n\n"
        f"Чтобы добавить нового админа, отправьте его Telegram ID:",
        reply_markup=back_kb("admin_menu"),
    )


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
