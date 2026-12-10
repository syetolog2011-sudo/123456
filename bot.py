import asyncio
import logging
import os
import sqlite3
import time
import uuid
from datetime import datetime, timedelta

import aiohttp
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)
from dotenv import load_dotenv

load_dotenv()

# ================= НАСТРОЙКИ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
# Обязательно с /api на конце, например: https://s-25174.de2.hopnode.icu/api
PANEL_URL = os.getenv("PANEL_URL", "https://s-25174.de2.hopnode.icu/api").rstrip("/")
PANEL_API_KEY = os.getenv("PANEL_API_KEY", "")

REQUIRED_CHANNEL_USERNAME = "@TerrierVpn"
REQUIRED_CHANNEL_URL = "https://t.me/TerrierVpn"

SUPER_ADMIN_ID = 1991878700
DATA_DIR = "data"
DB_NAME = os.path.join(DATA_DIR, "database.db")
BANNER_PATH = "main_menu.jpg"

# Параметры пробной подписки
TRIAL_DAYS = 3
TRIAL_DEVICES = 3
TRIAL_GB = 10

# Платные тарифы (traffic_gb: 0 = безлимит)
TARIFFS = {
    "1m": {"name": "1 месяц (3 устр.)", "days": 30, "price": 150, "devices": 3, "gb": 0},
    "3m": {"name": "3 месяца (3 устр.)", "days": 90, "price": 400, "devices": 3, "gb": 0},
    "6m": {"name": "6 месяцев (5 устр.)", "days": 180, "price": 750, "devices": 5, "gb": 0},
}

STARS_PACKS = {
    "stars_100": {"rub": 150, "stars": 75},
    "stars_300": {"rub": 400, "stars": 200},
    "stars_500": {"rub": 750, "stars": 375},
}

logging.basicConfig(level=logging.INFO)
router = Router()

# Защита от двойного нажатия и параллельных запросов
LAST_CLICK_TIME: dict[int, float] = {}
PROCESSING_USERS: set[int] = set()


# ================= MIDDLEWARE ЗАЩИТЫ ОТ ДАБЛ-КЛИКА =================
class AntiDoubleClickMiddleware(BaseMiddleware):
    def __init__(self, cooldown: float = 1.2):
        self.cooldown = cooldown

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user and isinstance(event, CallbackQuery):
            now = time.monotonic()
            last = LAST_CLICK_TIME.get(user.id, 0.0)
            if now - last < self.cooldown:
                await event.answer("⏳ Не нажимайте так часто...", show_alert=False)
                return
            LAST_CLICK_TIME[user.id] = now
        return await handler(event, data)


# ================= БАЗА ДАННЫХ (В ПАПКЕ data/) =================
def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            balance REAL DEFAULT 0.0,
            referrer_id INTEGER,
            sub_end TEXT,
            vpn_key TEXT,
            vpn_uuid TEXT,
            panel_name TEXT,
            trial_used INTEGER DEFAULT 0,
            is_admin INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    for col_sql in [
        "ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0",
        "ALTER TABLE users ADD COLUMN trial_used INTEGER DEFAULT 0",
        "ALTER TABLE users ADD COLUMN panel_name TEXT",
    ]:
        try:
            cursor.execute(col_sql)
        except sqlite3.OperationalError:
            pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS promocodes (
            code TEXT PRIMARY KEY,
            amount REAL NOT NULL,
            uses_left INTEGER NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS promo_uses (
            user_id INTEGER,
            code TEXT,
            PRIMARY KEY (user_id, code)
        )
    """)
    cursor.execute(
        "INSERT OR IGNORE INTO users (user_id, is_admin) VALUES (?, 1)",
        (SUPER_ADMIN_ID,),
    )
    cursor.execute("UPDATE users SET is_admin = 1 WHERE user_id = ?", (SUPER_ADMIN_ID,))
    conn.commit()
    conn.close()


def is_admin(user_id: int) -> bool:
    if user_id == SUPER_ADMIN_ID:
        return True
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT is_admin FROM users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    return bool(row and row[0] == 1)


def set_admin_status(user_id: int, status: int):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
    cursor.execute("UPDATE users SET is_admin = ? WHERE user_id = ?", (status, user_id))
    conn.commit()
    conn.close()


def add_user(user_id: int, username: str | None = None, referrer_id: int | None = None) -> bool:
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
    if not cursor.fetchone():
        adm = 1 if user_id == SUPER_ADMIN_ID else 0
        cursor.execute(
            "INSERT INTO users (user_id, username, referrer_id, is_admin) VALUES (?, ?, ?, ?)",
            (user_id, username, referrer_id, adm),
        )
        conn.commit()
        conn.close()
        return True
    if username:
        cursor.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))
        conn.commit()
    conn.close()
    return False


def get_user(user_id: int) -> dict | None:
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def update_balance(user_id: int, amount: float):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id))
    conn.commit()
    conn.close()


def set_subscription(
    user_id: int,
    days: int,
    vpn_key: str,
    vpn_uuid: str,
    panel_name: str,
    mark_trial: bool = False,
) -> str:
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    user = get_user(user_id)
    now = datetime.now()

    if user and user.get("sub_end"):
        try:
            current_end = datetime.fromisoformat(user["sub_end"])
            start_from = current_end if current_end > now else now
        except ValueError:
            start_from = now
    else:
        start_from = now

    new_end = (start_from + timedelta(days=days)).isoformat()
    if mark_trial:
        cursor.execute(
            """UPDATE users
               SET sub_end = ?, vpn_key = ?, vpn_uuid = ?, panel_name = ?, trial_used = 1
               WHERE user_id = ?""",
            (new_end, vpn_key, vpn_uuid, panel_name, user_id),
        )
    else:
        cursor.execute(
            """UPDATE users
               SET sub_end = ?, vpn_key = ?, vpn_uuid = ?, panel_name = ?
               WHERE user_id = ?""",
            (new_end, vpn_key, vpn_uuid, panel_name, user_id),
        )
    conn.commit()
    conn.close()
    return new_end


def create_promocode(code: str, amount: float, uses: int):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO promocodes (code, amount, uses_left) VALUES (?, ?, ?)",
        (code.upper().strip(), amount, uses),
    )
    conn.commit()
    conn.close()


def activate_promocode(user_id: int, code: str) -> tuple[bool, str | float]:
    code = code.upper().strip()
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT amount, uses_left FROM promocodes WHERE code = ?", (code,))
    promo = cursor.fetchone()
    if not promo:
        conn.close()
        return False, "Промокод не найден."

    amount, uses_left = promo
    if uses_left <= 0:
        conn.close()
        return False, "Лимит активаций исчерпан."

    cursor.execute("SELECT 1 FROM promo_uses WHERE user_id = ? AND code = ?", (user_id, code))
    if cursor.fetchone():
        conn.close()
        return False, "Вы уже активировали этот промокод."

    cursor.execute("UPDATE promocodes SET uses_left = uses_left - 1 WHERE code = ?", (code,))
    cursor.execute("INSERT INTO promo_uses (user_id, code) VALUES (?, ?)", (user_id, code))
    cursor.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id))
    conn.commit()
    conn.close()
    return True, amount


def get_all_users_full() -> list[dict]:
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users ORDER BY created_at DESC")
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows


def get_stats() -> dict:
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM users")
    total = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM users WHERE sub_end > ?", (datetime.now().isoformat(),))
    active = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM users WHERE is_admin = 1")
    admins = cursor.fetchone()[0]
    conn.close()
    return {"total": total, "active": active, "admins": admins}


# ================= API ПАНЕЛИ H1 (СОЗДАНИЕ / ПРОДЛЕНИЕ) =================
async def provision_h1_subscription(
    user_id: int,
    days: int,
    device_limit: int = 3,
    traffic_limit_gb: int = 0,
) -> tuple[bool, str, str, str]:
    """
    Создает или продлевает клиента в H1 Panel API.
    Возвращает: (успех, ссылка_подписки_или_ошибка, uuid, имя_клиента_в_панели)
    """
    user = get_user(user_id)
    client_name = (user.get("panel_name") if user else None) or f"tg_{user_id}"
    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "Content-Type": "application/json",
    }

    async with aiohttp.ClientSession() as session:
        # 1. Если у клиента уже есть запись в панели — пробуем продлить через PATCH /clients/{name}
        if user and user.get("panel_name") and user.get("vpn_key"):
            patch_payload = {
                "days": days,
                "device_limit": device_limit,
                "traffic_limit_gb": traffic_limit_gb,
            }
            try:
                async with session.patch(
                    f"{PANEL_URL}/clients/{client_name}",
                    json=patch_payload,
                    headers=headers,
                    timeout=15,
                ) as resp:
                    data = await resp.json()
                    if resp.status == 200 and data.get("ok"):
                        client = data.get("client", {})
                        sub_url = (
                            client.get("subscription_url")
                            or client.get("sub_url")
                            or user["vpn_key"]
                        )
                        c_uuid = client.get("uuid") or user.get("vpn_uuid") or ""
                        return True, sub_url, c_uuid, client_name
            except Exception as e:
                logging.warning(f"H1 PATCH failed, fallback to create: {e}")

        # 2. Создаем нового клиента через POST /create
        new_uuid = str(uuid.uuid4())
        create_payload = {
            "name": client_name,
            "uuid": new_uuid,
            "days": days,
            "device_limit": device_limit,
            "traffic_limit_gb": traffic_limit_gb,
        }
        try:
            async with session.post(
                f"{PANEL_URL}/create",
                json=create_payload,
                headers=headers,
                timeout=15,
            ) as resp:
                data = await resp.json()
                # Если имя уже занято (409), пробуем с уникальным суффиксом
                if resp.status == 409:
                    client_name = f"tg_{user_id}_{new_uuid[:4]}"
                    create_payload["name"] = client_name
                    async with session.post(
                        f"{PANEL_URL}/create",
                        json=create_payload,
                        headers=headers,
                        timeout=15,
                    ) as resp2:
                        data = await resp2.json()
                        if resp2.status in (200, 201) and data.get("ok"):
                            client = data.get("client", {})
                            sub_url = client.get("subscription_url") or client.get("sub_url") or ""
                            return True, sub_url, client.get("uuid", new_uuid), client_name

                if resp.status in (200, 201) and data.get("ok"):
                    client = data.get("client", {})
                    sub_url = client.get("subscription_url") or client.get("sub_url") or ""
                    return True, sub_url, client.get("uuid", new_uuid), client_name

                err_msg = data.get("error", f"HTTP {resp.status}")
                logging.error(f"H1 create error: {err_msg} | response: {data}")
                return False, f"Ошибка панели H1: {err_msg}", "", client_name
        except Exception as e:
            logging.error(f"H1 connection error: {e}")
            return False, f"Нет связи с панелью H1: {e}", "", client_name


# ================= ПРОВЕРКА ПОДПИСКИ НА КАНАЛ =================
async def check_channel_subscription(bot: Bot, user_id: int) -> bool:
    if user_id == SUPER_ADMIN_ID:
        return True
    try:
        member = await bot.get_chat_member(chat_id=REQUIRED_CHANNEL_USERNAME, user_id=user_id)
        return member.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.CREATOR,
        )
    except Exception as e:
        logging.warning(f"Check sub error for {user_id}: {e}")
        return False


def sub_required_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📢 Подписаться на Terrier VPN", url=REQUIRED_CHANNEL_URL)],
            [InlineKeyboardButton(text="✅ Я подписался", callback_data="check_sub")],
        ]
    )


# ================= FSM СОСТОЯНИЯ =================
class UserStates(StatesGroup):
    waiting_promo = State()


class AdminStates(StatesGroup):
    waiting_give_bal = State()
    waiting_new_promo = State()
    waiting_broadcast = State()
    waiting_toggle_admin = State()


# ================= КЛАВИАТУРЫ =================
def main_menu_kb(user_id: int) -> InlineKeyboardMarkup:
    user = get_user(user_id)
    buttons = []

    # Показываем кнопку триала только тем, кто ещё не брал пробную подписку
    if not user or not user.get("trial_used"):
        buttons.append([
            InlineKeyboardButton(
                text=f"🎁 Пробная подписка ({TRIAL_DEVICES} устр. / {TRIAL_GB} ГБ)",
                callback_data="get_trial",
            )
        ])

    buttons.extend([
        [InlineKeyboardButton(text="🛡 Купить / Продлить VPN", callback_data="buy_vpn")],
        [
            InlineKeyboardButton(text="🔑 Моя подписка", callback_data="my_key"),
            InlineKeyboardButton(text="💳 Пополнить баланс", callback_data="topup"),
        ],
        [
            InlineKeyboardButton(text="🎟 Промокод", callback_data="enter_promo"),
            InlineKeyboardButton(text="👥 Рефералы", callback_data="referrals"),
        ],
        [InlineKeyboardButton(text="📖 Инструкция подключения", callback_data="guide")],
    ])

    if is_admin(user_id):
        buttons.append([InlineKeyboardButton(text="⚙️ Админ-панель", callback_data="admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def back_kb(target: str = "main_menu") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="◀️ Назад", callback_data=target)]]
    )


# ================= ОТПРАВКА ГЛАВНОГО МЕНЮ =================
async def send_main_menu(message: Message, user_id: int, edit: bool = False):
    user = get_user(user_id)
    bal = user["balance"] if user else 0.0
    sub_text = "Не активна"
    if user and user.get("sub_end"):
        try:
            dt = datetime.fromisoformat(user["sub_end"])
            if dt > datetime.now():
                sub_text = f"Активна до {dt.strftime('%d.%m.%Y %H:%M')}"
        except ValueError:
            pass

    caption = (
        f"🐾 <b>Terrier VPN — Главное меню</b>\n\n"
        f"🆔 Ваш ID: <code>{user_id}</code>\n"
        f"💰 Баланс: <b>{bal:.2f} ₽</b>\n"
        f"📡 Подписка: <b>{sub_text}</b>\n\n"
        f"Выберите действие ниже:"
    )

    if edit:
        try:
            await message.delete()
        except Exception:
            pass

    if os.path.exists(BANNER_PATH):
        await message.answer_photo(
            photo=FSInputFile(BANNER_PATH),
            caption=caption,
            reply_markup=main_menu_kb(user_id),
        )
    else:
        await message.answer(text=caption, reply_markup=main_menu_kb(user_id))


# ================= ХЕНДЛЕРЫ ПОЛЬЗОВАТЕЛЯ =================
@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    ref_id = None
    if command.args and command.args.isdigit():
        candidate = int(command.args)
        if candidate != message.from_user.id:
            ref_id = candidate

    is_new = add_user(message.from_user.id, message.from_user.username, ref_id)
    if is_new and ref_id and get_user(ref_id):
        update_balance(ref_id, 30.0)

    if not await check_channel_subscription(message.bot, message.from_user.id):
        await message.answer(
            "🐾 <b>Добро пожаловать в Terrier VPN!</b>\n\n"
            "Для доступа к боту и получения бесплатного пробного периода "
            "подпишитесь на наш официальный канал:",
            reply_markup=sub_required_kb(),
        )
        return

    await send_main_menu(message, message.from_user.id)


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(call: CallbackQuery, state: FSMContext):
    if not await check_channel_subscription(call.bot, call.from_user.id):
        await call.answer("❌ Вы ещё не подписались на канал @TerrierVpn!", show_alert=True)
        return
    await call.answer("✅ Подписка подтверждена!")
    await state.clear()
    await send_main_menu(call.message, call.from_user.id, edit=True)


@router.callback_query(F.data == "main_menu")
async def cb_main_menu(call: CallbackQuery, state: FSMContext):
    if not await check_channel_subscription(call.bot, call.from_user.id):
        await call.message.answer(
            "📢 Для работы с ботом подпишитесь на канал:",
            reply_markup=sub_required_kb(),
        )
        return
    await state.clear()
    await send_main_menu(call.message, call.from_user.id, edit=True)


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
            f"🎁 <b>Пробная подписка активирована!</b>\n\n"
            f"📱 Лимит устройств: <b>{TRIAL_DEVICES}</b>\n"
            f"📊 Трафик: <b>{TRIAL_GB} ГБ</b>\n"
            f"⏳ Действует до: <b>{dt_str}</b>\n\n"
            f"🔗 <b>Ваша ссылка подписки (нажмите, чтобы скопировать):</b>\n"
            f"<code>{res_or_err}</code>",
            reply_markup=back_kb("main_menu"),
        )
    finally:
        PROCESSING_USERS.discard(uid)


# ================= ПОКУПКА ПЛАТНЫХ ТАРИФОВ =================
@router.callback_query(F.data == "buy_vpn")
async def cb_buy_vpn(call: CallbackQuery):
    if not await check_channel_subscription(call.bot, call.from_user.id):
        await call.answer("❌ Сначала подпишитесь на канал @TerrierVpn!", show_alert=True)
        return

    buttons = []
    for key, item in TARIFFS.items():
        buttons.append([
            InlineKeyboardButton(
                text=f"{item['name']} — {item['price']} ₽",
                callback_data=f"tariff_{key}",
            )
        ])
    buttons.append([InlineKeyboardButton(text="◀️ Назад", callback_data="main_menu")])

    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        "🛡 <b>Выберите тариф подписки Terrier VPN:</b>\n\n"
        "• Безлимитный трафик и высокая скорость\n"
        "• Автоматическое переключение локаций в одной подписке\n"
        "• Работает на iOS, Android, Windows и macOS",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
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

        await call.message.edit_text(
            f"✅ <b>Подписка успешно оформлена!</b>\n\n"
            f"📱 Устройств: <b>до {tariff['devices']}</b>\n"
            f"⏳ Действует до: <b>{dt_str}</b>\n\n"
            f"🔗 <b>Ваша ссылка подписки (нажмите, чтобы скопировать):</b>\n"
            f"<code>{res_or_err}</code>",
            reply_markup=back_kb("main_menu"),
        )
    finally:
        PROCESSING_USERS.discard(uid)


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

    await call.message.answer(
        f"🔑 <b>Ваша ссылка подписки Terrier VPN:</b>\n\n"
        f"<code>{user['vpn_key']}</code>\n\n"
        f"⏳ Подписка активна до: <b>{dt_str}</b>",
        reply_markup=back_kb("main_menu"),
    )


@router.callback_query(F.data == "topup")
async def cb_topup(call: CallbackQuery):
    buttons = []
    for pack_id, info in STARS_PACKS.items():
        buttons.append([
            InlineKeyboardButton(
                text=f"Пополнить на {info['rub']} ₽ ({info['stars']} ⭐️)",
                callback_data=f"pay_{pack_id}",
            )
        ])
    buttons.append([InlineKeyboardButton(text="◀️ Назад", callback_data="main_menu")])

    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        "💳 <b>Пополнение баланса через Telegram Stars:</b>\n\nВыберите сумму пополнения:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("pay_"))
async def cb_send_stars_invoice(call: CallbackQuery):
    pack_id = call.data.split("_", 1)[1]
    pack = STARS_PACKS.get(pack_id)
    if not pack:
        return

    await call.message.answer_invoice(
        title=f"Пополнение баланса Terrier VPN ({pack['rub']} ₽)",
        description=f"Зачисление {pack['rub']} ₽ на внутренний баланс бота.",
        prices=[LabeledPrice(label=f"{pack['rub']} ₽", amount=pack["stars"])],
        provider_token="",
        payload=f"topup:{pack['rub']}",
        currency="XTR",
    )
    await call.answer()


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery):
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(message: Message):
    payload = message.successful_payment.invoice_payload
    if payload.startswith("topup:"):
        rub_amount = float(payload.split(":")[1])
        update_balance(message.from_user.id, rub_amount)
        await message.answer(
            f"✅ Оплата прошла успешно! На ваш баланс зачислено <b>{rub_amount:.2f} ₽</b>.",
            reply_markup=back_kb("main_menu"),
        )


@router.callback_query(F.data == "enter_promo")
async def cb_enter_promo(call: CallbackQuery, state: FSMContext):
    try:
        await call.message.delete()
    except Exception:
        pass
    await state.set_state(UserStates.waiting_promo)
    await call.message.answer("🎟 Введите промокод:", reply_markup=back_kb("main_menu"))


@router.message(UserStates.waiting_promo)
async def msg_activate_promo(message: Message, state: FSMContext):
    uid = message.from_user.id
    if uid in PROCESSING_USERS:
        return
    PROCESSING_USERS.add(uid)
    try:
        ok, res = activate_promocode(uid, message.text or "")
        await state.clear()
        if ok:
            await message.answer(
                f"✅ Промокод активирован! Начислено <b>{res:.2f} ₽</b>.",
                reply_markup=back_kb("main_menu"),
            )
        else:
            await message.answer(f"❌ {res}", reply_markup=back_kb("main_menu"))
    finally:
        PROCESSING_USERS.discard(uid)


@router.callback_query(F.data == "referrals")
async def cb_referrals(call: CallbackQuery):
    me = await call.bot.get_me()
    ref_link = f"https://t.me/{me.username}?start={call.from_user.id}"
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        f"👥 <b>Реферальная программа Terrier VPN</b>\n\n"
        f"Приглашайте друзей и получайте <b>30 ₽</b> на баланс за каждого нового пользователя!\n\n"
        f"🔗 Ваша ссылка:\n<code>{ref_link}</code>",
        reply_markup=back_kb("main_menu"),
    )


@router.callback_query(F.data == "guide")
async def cb_guide(call: CallbackQuery):
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        "📖 <b>Инструкция по подключению:</b>\n\n"
        "1. Скопируйте ссылку подписки в разделе <b>«🔑 Моя подписка»</b>.\n"
        "2. Скачайте приложение:\n"
        "   • <b>iOS:</b> V2RayTun или Streisand\n"
        "   • <b>Android:</b> v2rayNG или Hiddify\n"
        "   • <b>Windows / macOS:</b> Hiddify или Nekoray\n"
        "3. Нажмите <b>«+» → «Импорт из буфера обмена»</b> (подписка добавит все доступные локации) и включите VPN.",
        reply_markup=back_kb("main_menu"),
    )


# ================= АДМИН-ПАНЕЛЬ =================
@router.callback_query(F.data == "admin_panel")
async def cb_admin_panel(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.clear()
    stats = get_stats()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="👥 Список участников", callback_data="adm_users_0")],
            [InlineKeyboardButton(text="🛡 Выдать / Снять админку", callback_data="adm_toggle_admin")],
            [InlineKeyboardButton(text="💸 Выдать баланс", callback_data="adm_give_bal")],
            [InlineKeyboardButton(text="🎟 Создать промокод", callback_data="adm_new_promo")],
            [InlineKeyboardButton(text="📢 Сделать рассылку", callback_data="adm_broadcast")],
            [InlineKeyboardButton(text="◀️ В меню", callback_data="main_menu")],
        ]
    )
    try:
        await call.message.delete()
    except Exception:
        pass
    await call.message.answer(
        f"⚙️ <b>Админ-панель Terrier VPN</b>\n\n"
        f"👤 Всего пользователей: <b>{stats['total']}</b>\n"
        f"🟢 Активных подписок: <b>{stats['active']}</b>\n"
        f"🛡 Администраторов: <b>{stats['admins']}</b>",
        reply_markup=kb,
    )


@router.callback_query(F.data.startswith("adm_users_"))
async def cb_adm_users(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return
    page = int(call.data.split("_")[-1])
    users = get_all_users_full()
    per_page = 10
    total_pages = max(1, (len(users) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))

    chunk = users[page * per_page : (page + 1) * per_page]
    lines = [f"👥 <b>Участники бота (стр. {page + 1}/{total_pages}, всего {len(users)}):</b>\n"]

    now = datetime.now()
    for u in chunk:
        uname = f"@{u['username']}" if u.get("username") else "без юзернейма"
        role = " 🛡<b>[АДМИН]</b>" if u.get("is_admin") or u["user_id"] == SUPER_ADMIN_ID else ""
        sub = "❌"
        if u.get("sub_end"):
            try:
                dt = datetime.fromisoformat(u["sub_end"])
                if dt > now:
                    sub = f"✅ до {dt.strftime('%d.%m')}"
            except ValueError:
                pass
        lines.append(
            f"• <code>{u['user_id']}</code> ({uname}){role}\n"
            f"   Баланс: <b>{u['balance']:.0f} ₽</b> | Подписка: {sub}"
        )

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"adm_users_{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="Вперед ➡️", callback_data=f"adm_users_{page + 1}"))

    kb_rows = []
    if nav:
        kb_rows.append(nav)
    kb_rows.append([InlineKeyboardButton(text="◀️ В админку", callback_data="admin_panel")])

    await call.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
    )


@router.callback_query(F.data == "adm_toggle_admin")
async def cb_adm_toggle_admin(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_toggle_admin)
    await call.message.edit_text(
        "🛡 Введите Telegram ID пользователя, чтобы выдать или забрать права администратора "
        "(например: <code>123456789</code>):\n\n"
        "<i>Если пользователь уже админ — права будут сняты.</i>",
        reply_markup=back_kb("admin_panel"),
    )


@router.message(AdminStates.waiting_toggle_admin)
async def msg_adm_toggle_admin(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("❌ ID должен состоять только из цифр.")
        return

    target_id = int(raw)
    if target_id == SUPER_ADMIN_ID:
        await state.clear()
        await message.answer(
            "❌ Нельзя снять права с главного владельца бота.",
            reply_markup=back_kb("admin_panel"),
        )
        return

    currently_admin = is_admin(target_id)
    new_status = 0 if currently_admin else 1
    set_admin_status(target_id, new_status)
    await state.clear()

    if new_status == 1:
        await message.answer(
            f"✅ Пользователю <code>{target_id}</code> <b>выданы</b> права администратора!",
            reply_markup=back_kb("admin_panel"),
        )
    else:
        await message.answer(
            f"⚠️ У пользователя <code>{target_id}</code> <b>отозваны</b> права администратора.",
            reply_markup=back_kb("admin_panel"),
        )


@router.callback_query(F.data == "adm_give_bal")
async def cb_adm_give_bal(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_give_bal)
    await call.message.edit_text(
        "💸 Введите ID пользователя и сумму через пробел (например: <code>1991878700 500</code>):",
        reply_markup=back_kb("admin_panel"),
    )


@router.message(AdminStates.waiting_give_bal)
async def msg_adm_give_bal(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[0].isdigit():
        await message.answer("❌ Неверный формат. Пример: <code>1991878700 500</code>")
        return
    uid, amount = int(parts[0]), float(parts[1])
    add_user(uid)
    update_balance(uid, amount)
    await state.clear()
    await message.answer(
        f"✅ Пользователю <code>{uid}</code> начислено <b>{amount:.2f} ₽</b>.",
        reply_markup=back_kb("admin_panel"),
    )


@router.callback_query(F.data == "adm_new_promo")
async def cb_adm_new_promo(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_new_promo)
    await call.message.edit_text(
        "🎟 Введите промокод, сумму и кол-во активаций через пробел (например: <code>TERRIER 100 10</code>):",
        reply_markup=back_kb("admin_panel"),
    )


@router.message(AdminStates.waiting_new_promo)
async def msg_adm_new_promo(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[2].isdigit():
        await message.answer("❌ Неверный формат. Пример: <code>TERRIER 100 10</code>")
        return
    code, amount, uses = parts[0].upper(), float(parts[1]), int(parts[2])
    create_promocode(code, amount, uses)
    await state.clear()
    await message.answer(
        f"✅ Промокод <code>{code}</code> на <b>{amount:.2f} ₽</b> ({uses} шт.) создан!",
        reply_markup=back_kb("admin_panel"),
    )


@router.callback_query(F.data == "adm_broadcast")
async def cb_adm_broadcast(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return
    await state.set_state(AdminStates.waiting_broadcast)
    await call.message.edit_text(
        "📢 Отправьте текст рассылки для всех пользователей:",
        reply_markup=back_kb("admin_panel"),
    )


@router.message(AdminStates.waiting_broadcast)
async def msg_adm_broadcast(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    users = get_all_users_full()
    sent = 0
    for u in users:
        try:
            await message.bot.send_message(u["user_id"], message.text or "")
            sent += 1
        except Exception:
            pass
    await state.clear()
    await message.answer(
        f"✅ Рассылка завершена. Доставлено: <b>{sent} из {len(users)}</b>.",
        reply_markup=back_kb("admin_panel"),
    )


# ================= ЗАПУСК =================
async def main():
    if not BOT_TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных окружения!")
    init_db()
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.callback_query.middleware(AntiDoubleClickMiddleware(cooldown=1.2))
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Terrier VPN Bot started!")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
