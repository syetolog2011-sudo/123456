import asyncio
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timedelta

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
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
PANEL_URL = os.getenv("PANEL_URL", "https://s-25174.de2.hopnode.icu/api").rstrip("/")
PANEL_API_KEY = os.getenv("PANEL_API_KEY", "")

SUPER_ADMIN_ID = 1991878700  # Главный владелец (нельзя снять админку)
DATA_DIR = "data"
DB_NAME = os.path.join(DATA_DIR, "database.db")
BANNER_PATH = "main_menu.jpg"

TARIFFS = {
    "1m": {"name": "1 месяц", "days": 30, "price": 150},
    "3m": {"name": "3 месяца", "days": 90, "price": 400},
    "6m": {"name": "6 месяцев", "days": 180, "price": 750},
}

STARS_PACKS = {
    "stars_100": {"rub": 150, "stars": 75},
    "stars_300": {"rub": 400, "stars": 200},
    "stars_500": {"rub": 750, "stars": 375},
}

logging.basicConfig(level=logging.INFO)
router = Router()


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
            is_admin INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # Безопасное добавление колонки is_admin, если база уже существовала
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0")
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
    # Гарантируем, что главный владелец есть в базе и является админом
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


def set_subscription(user_id: int, days: int, vpn_key: str, vpn_uuid: str) -> str:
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
    cursor.execute(
        "UPDATE users SET sub_end = ?, vpn_key = ?, vpn_uuid = ? WHERE user_id = ?",
        (new_end, vpn_key, vpn_uuid, user_id),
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


# ================= API ПАНЕЛИ H1/VLESS =================
async def create_vpn_key(user_id: int, days: int = 30) -> tuple[str, str]:
    client_uuid = str(uuid.uuid4())
    email = f"terrier_{user_id}_{client_uuid[:6]}"
    headers = {
        "Authorization": f"Bearer {PANEL_API_KEY}",
        "X-API-Key": PANEL_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {"id": client_uuid, "email": email, "days": days}

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{PANEL_URL}/v1/clients",
                json=payload,
                headers=headers,
                timeout=15,
            ) as resp:
                if resp.status in (200, 201):
                    data = await resp.json()
                    link = data.get("link") or data.get("vless") or data.get("subscription_url")
                    if link:
                        return link, client_uuid
    except Exception as e:
        logging.error(f"Panel API error: {e}")

    domain = PANEL_URL.replace("https://", "").replace("http://", "").split("/")[0]
    fallback_link = (
        f"vless://{client_uuid}@{domain}:443"
        f"?security=tls&type=tcp&headerType=none#TerrierVPN-{user_id}"
    )
    return fallback_link, client_uuid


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
    buttons = [
        [InlineKeyboardButton(text="🛡 Купить / Продлить VPN", callback_data="buy_vpn")],
        [
            InlineKeyboardButton(text="🔑 Мой ключ", callback_data="my_key"),
            InlineKeyboardButton(text="💳 Пополнить баланс", callback_data="topup"),
        ],
        [
            InlineKeyboardButton(text="🎟 Промокод", callback_data="enter_promo"),
            InlineKeyboardButton(text="👥 Рефералы", callback_data="referrals"),
        ],
        [InlineKeyboardButton(text="📖 Инструкция подключения", callback_data="guide")],
    ]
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

    await send_main_menu(message, message.from_user.id)


@router.callback_query(F.data == "main_menu")
async def cb_main_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await send_main_menu(call.message, call.from_user.id, edit=True)


@router.callback_query(F.data == "buy_vpn")
async def cb_buy_vpn(call: CallbackQuery):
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
        "• Протокол VLESS Reality / TLS\n"
        "• Работает на iOS, Android, Windows и macOS",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("tariff_"))
async def cb_process_buy(call: CallbackQuery):
    key = call.data.split("_", 1)[1]
    tariff = TARIFFS.get(key)
    if not tariff:
        return

    user = get_user(call.from_user.id)
    if not user or user["balance"] < tariff["price"]:
        await call.answer("❌ Недостаточно средств на балансе! Пополните счет.", show_alert=True)
        return

    update_balance(call.from_user.id, -tariff["price"])
    vpn_link, vpn_uuid = await create_vpn_key(call.from_user.id, tariff["days"])
    new_end = set_subscription(call.from_user.id, tariff["days"], vpn_link, vpn_uuid)
    dt_str = datetime.fromisoformat(new_end).strftime("%d.%m.%Y %H:%M")

    await call.message.edit_text(
        f"✅ <b>Подписка успешно оформлена!</b>\n\n"
        f"⏳ Действует до: <b>{dt_str}</b>\n\n"
        f"🔑 <b>Ваш ключ доступа (нажмите, чтобы скопировать):</b>\n"
        f"<code>{vpn_link}</code>",
        reply_markup=back_kb("main_menu"),
    )


@router.callback_query(F.data == "my_key")
async def cb_my_key(call: CallbackQuery):
    user = get_user(call.from_user.id)
    try:
        await call.message.delete()
    except Exception:
        pass

    if not user or not user.get("vpn_key"):
        await call.message.answer(
            "🔑 У вас пока нет активного ключа.\nОформите подписку в главном меню!",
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
        f"🔑 <b>Ваш ключ Terrier VPN:</b>\n\n"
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
    ok, res = activate_promocode(message.from_user.id, message.text or "")
    await state.clear()
    if ok:
        await message.answer(
            f"✅ Промокод активирован! Начислено <b>{res:.2f} ₽</b>.",
            reply_markup=back_kb("main_menu"),
        )
    else:
        await message.answer(f"❌ {res}", reply_markup=back_kb("main_menu"))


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
        "1. Скопируйте свой ключ в разделе <b>«🔑 Мой ключ»</b>.\n"
        "2. Скачайте приложение:\n"
        "   • <b>iOS:</b> V2RayTun или Streisand\n"
        "   • <b>Android:</b> v2rayNG или Hiddify\n"
        "   • <b>Windows / macOS:</b> Hiddify или Nekoray\n"
        "3. Нажмите <b>«+» → «Импорт из буфера обмена»</b> и включите VPN.",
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
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Terrier VPN Bot started!")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
