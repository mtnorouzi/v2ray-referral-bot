import asyncio
import logging
import os
import secrets
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery, Update, InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton
)
from dotenv import load_dotenv
from aiohttp import web

import database as db

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@v2rayfreeconfm").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/v2rayfreeconfm").strip()
REFERRAL_REWARD = int(os.getenv("REFERRAL_REWARD", "1"))

# These are example prices. Change them in .env before launching.
PRICE_1GB = int(os.getenv("PRICE_1GB", "15"))
PRICE_5GB = int(os.getenv("PRICE_5GB", "35"))
PRICE_10GB = int(os.getenv("PRICE_10GB", "55"))
PRICE_50GB = int(os.getenv("PRICE_50GB", "205"))
PRICE_100GB = int(os.getenv("PRICE_100GB", "355"))

PRICES = {
    1: PRICE_1GB,
    5: PRICE_5GB,
    10: PRICE_10GB,
    50: PRICE_50GB,
    100: PRICE_100GB,
}
VOLUMES = (1, 5, 10, 50, 100)

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing. Copy .env.example to .env and set BOT_TOKEN.")
if not ADMIN_ID_RAW.isdigit():
    raise RuntimeError("ADMIN_ID must be your numeric Telegram user ID in the .env file.")
ADMIN_ID = int(ADMIN_ID_RAW)

logging.basicConfig(level=logging.INFO)
bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())


class AddConfig(StatesGroup):
    waiting_for_text = State()


def main_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="👥 دعوت دوستان"), KeyboardButton(text="💳 اعتبار من")],
            [KeyboardButton(text="📥 برداشت کانفیگ"), KeyboardButton(text="📊 آمار من")],
            [KeyboardButton(text="📦 موجودی کانفیگ‌ها"), KeyboardButton(text="ℹ️ راهنما")],
        ],
        resize_keyboard=True
    )


def membership_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="عضویت در کانال", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="بررسی عضویت", callback_data="check_membership")]
    ])


def volume_keyboard():
    rows = []
    for volume in VOLUMES:
        rows.append([InlineKeyboardButton(
            text=f"{volume} گیگابایت — {PRICES[volume]} اعتبار",
            callback_data=f"withdraw:{volume}"
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_request_keyboard(request_id):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ تأیید و تحویل", callback_data=f"request:approve:{request_id}"),
        InlineKeyboardButton(text="❌ رد درخواست", callback_data=f"request:reject:{request_id}")
    ]])


async def is_channel_member(user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(CHANNEL_ID, user_id)
        status = str(member.status)
        if status in ("creator", "administrator", "member"):
            return True
        if status == "restricted" and getattr(member, "is_member", False):
            return True
        return False
    except Exception:
        logging.exception("Could not check channel membership")
        return False


async def require_membership(message_or_callback, user_id: int) -> bool:
    if db.is_banned(user_id):
        text = "حساب شما توسط مدیر مسدود شده است."
        if isinstance(message_or_callback, Message):
            await message_or_callback.answer(text)
        else:
            await message_or_callback.answer(text, show_alert=True)
        return False
    if await is_channel_member(user_id):
        return True
    text = (
        "برای استفاده از ربات ابتدا باید عضو کانال شوید.\n\n"
        "پس از عضویت، روی «بررسی عضویت» بزنید."
    )
    if isinstance(message_or_callback, Message):
        await message_or_callback.answer(text, reply_markup=membership_keyboard())
    else:
        await message_or_callback.message.answer(text, reply_markup=membership_keyboard())
        await message_or_callback.answer()
    return False


async def show_home(message: Message):
    await message.answer(
        "سلام! به ربات دریافت کانفیگ خوش آمدید.\n"
        "از منوی زیر یکی از بخش‌ها را انتخاب کنید.",
        reply_markup=main_keyboard()
    )


@dp.message(CommandStart())
async def start_handler(message: Message):
    user_id = message.from_user.id
    args = (message.text or "").split(maxsplit=1)
    referrer_id = None
    if len(args) > 1 and args[1].isdigit():
        candidate = int(args[1])
        if candidate != user_id:
            referrer_id = candidate

    db.add_user(user_id, message.from_user.username, referrer_id)

    if not await is_channel_member(user_id):
        await message.answer(
            "برای فعال‌سازی ربات ابتدا عضو کانال شوید.\n"
            "بعد از عضویت، دکمه بررسی عضویت را بزنید.",
            reply_markup=membership_keyboard()
        )
        return

    credited = db.confirm_referral(user_id, REFERRAL_REWARD)
    if credited:
        await bot.send_message(
            credited,
            f"🎉 یک دعوت موفق!\n{REFERRAL_REWARD} اعتبار به حساب شما اضافه شد."
        )
    await show_home(message)


@dp.callback_query(F.data == "check_membership")
async def check_membership_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_channel_member(user_id):
        await callback.answer("هنوز عضویت شما تأیید نشده است.", show_alert=True)
        return
    credited = db.confirm_referral(user_id, REFERRAL_REWARD)
    if credited:
        try:
            await bot.send_message(
                credited,
                f"🎉 یک دعوت موفق!\n{REFERRAL_REWARD} اعتبار به حساب شما اضافه شد."
            )
        except Exception:
            logging.exception("Could not notify referrer")
    await callback.message.answer("عضویت شما تأیید شد. خوش آمدید!", reply_markup=main_keyboard())
    await callback.answer("عضویت تأیید شد.")


@dp.message(F.text == "👥 دعوت دوستان")
async def referral_handler(message: Message):
    if not await require_membership(message, message.from_user.id):
        return
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start={message.from_user.id}"
    count = db.referral_count(message.from_user.id)
    await message.answer(
        f"لینک اختصاصی دعوت شما:\n<code>{link}</code>\n\n"
        f"به‌ازای هر دعوت موفق که عضو کانال شود و عضویتش تأیید شود، "
        f"{REFERRAL_REWARD} اعتبار دریافت می‌کنید.\n"
        f"دعوت‌های موفق شما: {count}"
    )


@dp.message(F.text == "💳 اعتبار من")
async def balance_handler(message: Message):
    if not await require_membership(message, message.from_user.id):
        return
    balance = db.get_balance(message.from_user.id)
    reserved = db.pending_cost(message.from_user.id)
    await message.answer(
        f"اعتبار کل: <b>{balance}</b>\n"
        f"اعتبار در انتظار تأیید: <b>{reserved}</b>\n"
        f"اعتبار قابل استفاده: <b>{balance - reserved}</b>"
    )


@dp.message(F.text == "📥 برداشت کانفیگ")
async def withdraw_menu(message: Message):
    if not await require_membership(message, message.from_user.id):
        return
    await message.answer("حجم کانفیگ موردنظر را انتخاب کنید:", reply_markup=volume_keyboard())


@dp.callback_query(F.data.startswith("withdraw:"))
async def create_withdrawal(callback: CallbackQuery):
    if not await require_membership(callback, callback.from_user.id):
        return
    try:
        volume = int(callback.data.split(":")[1])
    except (ValueError, IndexError):
        await callback.answer("درخواست نامعتبر است.", show_alert=True)
        return
    if volume not in PRICES:
        await callback.answer("حجم نامعتبر است.", show_alert=True)
        return
    result = db.create_withdrawal(callback.from_user.id, volume, PRICES[volume])
    if result[0] == "balance":
        await callback.answer("اعتبار کافی ندارید.", show_alert=True)
        return
    if result[0] == "stock":
        await callback.answer("فعلاً کانفیگ این حجم موجود نیست.", show_alert=True)
        return
    request_id = result[1]
    user = callback.from_user
    admin_text = (
        f"📥 <b>درخواست برداشت جدید</b>\n"
        f"شناسه درخواست: <code>{request_id}</code>\n"
        f"کاربر: {user.full_name}\n"
        f"شناسه کاربر: <code>{user.id}</code>\n"
        f"حجم: <b>{volume} گیگابایت</b>\n"
        f"هزینه: <b>{PRICES[volume]} اعتبار</b>"
    )
    await bot.send_message(ADMIN_ID, admin_text, reply_markup=admin_request_keyboard(request_id))
    await callback.message.answer(
        f"درخواست شما با شماره {request_id} برای مدیر ارسال شد.\n"
        "پس از تأیید مدیر، کانفیگ برای شما ارسال می‌شود."
    )
    await callback.answer()


@dp.message(F.text == "📊 آمار من")
async def user_stats(message: Message):
    if not await require_membership(message, message.from_user.id):
        return
    await message.answer(
        f"دعوت‌های موفق: {db.referral_count(message.from_user.id)}\n"
        f"تعداد درخواست‌ها: {db.user_withdrawal_count(message.from_user.id)}\n"
        f"اعتبار فعلی: {db.get_balance(message.from_user.id)}"
    )


@dp.message(F.text == "📦 موجودی کانفیگ‌ها")
async def stock_handler(message: Message):
    if not await require_membership(message, message.from_user.id):
        return
    stock = db.stock_counts()
    text = "موجودی فعلی کانفیگ‌ها:\n\n"
    for volume in VOLUMES:
        text += f"{volume} گیگابایت: {stock.get(volume, 0)} عدد\n"
    await message.answer(text)


@dp.message(F.text == "ℹ️ راهنما")
async def help_handler(message: Message):
    if not await require_membership(message, message.from_user.id):
        return
    await message.answer(
        "راهنما:\n"
        "۱. با لینک اختصاصی خود دوستانتان را دعوت کنید.\n"
        "۲. پاداش پس از عضویت دعوت‌شده در کانال و تأیید عضویت ثبت می‌شود.\n"
        "۳. با اعتبار خود درخواست کانفیگ ثبت کنید.\n"
        "۴. تحویل کانفیگ پس از تأیید مدیر انجام می‌شود."
    )


@dp.message(Command("addconfig"))
async def add_config_start(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    rows = [[InlineKeyboardButton(text=f"{v} گیگابایت", callback_data=f"addvol:{v}")] for v in VOLUMES]
    await message.answer("حجم کانفیگی را که می‌خواهید اضافه کنید انتخاب کنید:",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@dp.callback_query(F.data.startswith("addvol:"))
async def add_config_volume(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("دسترسی ندارید.", show_alert=True)
        return
    volume = int(callback.data.split(":")[1])
    if volume not in VOLUMES:
        await callback.answer("حجم نامعتبر است.", show_alert=True)
        return
    await state.update_data(volume=volume)
    await state.set_state(AddConfig.waiting_for_text)
    await callback.message.answer(
        f"حالا متن کانفیگ {volume} گیگابایتی را در یک پیام ارسال کنید.\n"
        "متن کانفیگ محرمانه است و فقط پس از تأیید درخواست به کاربر تحویل داده می‌شود."
    )
    await callback.answer()


@dp.message(AddConfig.waiting_for_text)
async def add_config_save(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    config_text = (message.text or "").strip()
    if not config_text:
        await message.answer("متن کانفیگ خالی است. دوباره ارسال کنید.")
        return
    data = await state.get_data()
    volume = int(data["volume"])
    config_id = db.add_config(volume, config_text)
    await state.clear()
    await message.answer(f"کانفیگ با موفقیت ذخیره شد. شناسه: {config_id}")


@dp.message(Command("configs"))
async def admin_configs(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    stock = db.stock_counts()
    text = "موجودی کانفیگ‌ها:\n" + "\n".join(
        f"{v} گیگابایت: {stock.get(v, 0)} عدد" for v in VOLUMES
    )
    await message.answer(text)


@dp.message(Command("requests"))
async def admin_requests(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    requests = db.pending_requests()
    if not requests:
        await message.answer("درخواست در انتظار بررسی وجود ندارد.")
        return
    for req in requests:
        await message.answer(
            f"درخواست #{req['id']}\nکاربر: <code>{req['user_id']}</code>\n"
            f"حجم: {req['volume']} گیگ\nهزینه: {req['cost']} اعتبار",
            reply_markup=admin_request_keyboard(req["id"])
        )


@dp.callback_query(F.data.startswith("request:"))
async def handle_admin_request(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("دسترسی ندارید.", show_alert=True)
        return
    _, action, request_id_raw = callback.data.split(":")
    request_id = int(request_id_raw)
    if action == "reject":
        result = db.reject_withdrawal(request_id)
        if result:
            await bot.send_message(result, f"درخواست برداشت #{request_id} توسط مدیر رد شد.")
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.answer("درخواست رد شد.")
        else:
            await callback.answer("این درخواست در وضعیت انتظار نیست.", show_alert=True)
        return
    if action == "approve":
        result = db.approve_withdrawal(request_id)
        if result[0] == "not_pending":
            await callback.answer("این درخواست قبلاً بررسی شده است.", show_alert=True)
            return
        if result[0] == "no_stock":
            await callback.answer("برای این حجم کانفیگ موجود نیست.", show_alert=True)
            return
        if result[0] == "balance":
            await callback.answer("اعتبار کاربر کافی نیست.", show_alert=True)
            return
        user_id, volume, config_text, cost = result[1:]
        try:
            await bot.send_message(
                user_id,
                f"✅ درخواست شما تأیید شد.\n"
                f"حجم: {volume} گیگابایت\n"
                f"اعتبار کسرشده: {cost}\n\n"
                f"<b>کانفیگ شما:</b>\n<code>{config_text}</code>"
            )
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.answer("تأیید شد و کانفیگ ارسال شد.")
        except Exception:
            logging.exception("Could not deliver config")
            await callback.answer("ثبت انجام شد، اما ارسال پیام به کاربر ناموفق بود.", show_alert=True)


@dp.message(Command("give"))
async def give_credit(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await message.answer("فرمت: /give USER_ID AMOUNT")
        return
    db.change_balance(int(parts[1]), int(parts[2]))
    await message.answer("اعتبار اضافه شد.")


@dp.message(Command("remove"))
async def remove_credit(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await message.answer("فرمت: /remove USER_ID AMOUNT")
        return
    ok = db.change_balance(int(parts[1]), -int(parts[2]))
    await message.answer("اعتبار کم شد." if ok else "اعتبار کاربر کافی نیست.")


@dp.message(Command("stats"))
async def admin_stats(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    stats = db.admin_stats()
    await message.answer(
        f"کاربران: {stats['users']}\n"
        f"دعوت‌های موفق: {stats['referrals']}\n"
        f"درخواست‌های کل: {stats['requests']}\n"
        f"درخواست‌های در انتظار: {stats['pending']}"
    )


@dp.message(Command("ban"))
async def ban_user(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("فرمت: /ban USER_ID")
        return
    db.set_banned(int(parts[1]), True)
    await message.answer("کاربر مسدود شد.")


@dp.message(Command("unban"))
async def unban_user(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("فرمت: /unban USER_ID")
        return
    db.set_banned(int(parts[1]), False)
    await message.answer("مسدودیت کاربر برداشته شد.")


@dp.message(Command("broadcast"))
async def broadcast(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    text = (message.text or "").partition(" ")[2].strip()
    if not text:
        await message.answer("فرمت: /broadcast متن پیام")
        return
    users = db.all_user_ids()
    sent = 0
    for user_id in users:
        try:
            await bot.send_message(user_id, text)
            sent += 1
        except Exception:
            pass
    await message.answer(f"پیام برای {sent} کاربر ارسال شد.")


@dp.message()
async def fallback(message: Message):
    if message.from_user.id != ADMIN_ID:
        if not await require_membership(message, message.from_user.id):
            return
        if db.is_banned(message.from_user.id):
            await message.answer("حساب شما توسط مدیر مسدود شده است.")
            return
    await message.answer("لطفاً از دکمه‌های منو استفاده کنید.", reply_markup=main_keyboard())


WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip() or secrets.token_urlsafe(32)
WEBHOOK_PATH = "/telegram-webhook"


async def health(request: web.Request):
    return web.json_response({"status": "ok"})


async def telegram_webhook(request: web.Request):
    if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        raise web.HTTPForbidden(text="Forbidden")
    try:
        payload = await request.json()
        update = Update.model_validate(payload, context={"bot": bot})
        await dp.feed_update(bot, update)
    except Exception:
        logging.exception("Failed to process Telegram update")
        raise web.HTTPInternalServerError(text="Update processing failed")
    return web.Response(text="OK")


async def main():
    db.init_db()
    hostname = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
    port = int(os.getenv("PORT", "10000"))
    if not hostname:
        raise RuntimeError("RENDER_EXTERNAL_HOSTNAME is missing. Deploy this version as a Render Web Service.")

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_post(WEBHOOK_PATH, telegram_webhook)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    webhook_url = f"https://{hostname}{WEBHOOK_PATH}"
    try:
        me = await bot.get_me()
        await bot.set_webhook(
            url=webhook_url,
            secret_token=WEBHOOK_SECRET,
            allowed_updates=dp.resolve_used_update_types(),
        )
        logging.info("Webhook bot started: @%s at %s", me.username, webhook_url)
        await asyncio.Event().wait()
    finally:
        # Keep the webhook registered while Render sleeps; an incoming Telegram
        # update can then wake the free Web Service again.
        await bot.session.close()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
