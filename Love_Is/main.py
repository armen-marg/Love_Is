import asyncio
import logging
import os
from datetime import datetime

import aiosqlite
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

# ─── Logging ──────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# ─── Config ───────────────────────────────────────────────────────────────────

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DB_PATH   = os.getenv("DB_PATH", "Data.db")

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN env variable is not set!")

MAX_NAME_LEN = 50
MAX_BIO_LEN  = 300

# ─── Bot / Dispatcher ─────────────────────────────────────────────────────────

bot = Bot(token=BOT_TOKEN)
dp  = Dispatcher(storage=MemoryStorage())

# ─── DB init ──────────────────────────────────────────────────────────────────

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id  INTEGER PRIMARY KEY,
            name     TEXT    NOT NULL,
            surname  TEXT    NOT NULL,
            age      INTEGER NOT NULL,
            city     TEXT    NOT NULL,
            bio      TEXT    NOT NULL,
            photo    TEXT    NOT NULL
        );

        CREATE TABLE IF NOT EXISTS likes (
            from_user  INTEGER NOT NULL,
            to_user    INTEGER NOT NULL,
            created_at TEXT    NOT NULL,
            PRIMARY KEY (from_user, to_user)
        );

        CREATE TABLE IF NOT EXISTS views (
            user_id    INTEGER NOT NULL,
            target_id  INTEGER NOT NULL,
            action     TEXT    NOT NULL,
            created_at TEXT    NOT NULL,
            PRIMARY KEY (user_id, target_id)
        );
        """)
        await db.commit()
    logger.info("Database initialised at %s", DB_PATH)

# ─── DB helpers ───────────────────────────────────────────────────────────────

async def get_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT user_id, name, surname, age, city, bio, photo "
            "FROM users WHERE user_id = ?",
            (user_id,)
        ) as cur:
            return await cur.fetchone()


async def save_user(user_id: int, name: str, surname: str,
                    age: int, city: str, bio: str, photo: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO users (user_id, name, surname, age, city, bio, photo)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                name    = excluded.name,
                surname = excluded.surname,
                age     = excluded.age,
                city    = excluded.city,
                bio     = excluded.bio,
                photo   = excluded.photo
        """, (user_id, name, surname, age, city, bio, photo))
        await db.commit()


async def mark_view(user_id: int, target_id: int, action: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO views (user_id, target_id, action, created_at)
            VALUES (?, ?, ?, ?)
        """, (user_id, target_id, action,
              datetime.now().isoformat(timespec="seconds")))
        await db.commit()


async def add_like_and_check_mutual(from_user: int, to_user: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO likes (from_user, to_user, created_at)
            VALUES (?, ?, ?)
        """, (from_user, to_user,
              datetime.now().isoformat(timespec="seconds")))

        async with db.execute(
            "SELECT 1 FROM likes WHERE from_user = ? AND to_user = ?",
            (to_user, from_user)
        ) as cur:
            mutual = await cur.fetchone() is not None

        await db.commit()
        return mutual


async def get_next_candidate(viewer_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT user_id, name, surname, age, city, bio, photo
            FROM users
            WHERE user_id != ?
              AND user_id NOT IN (
                  SELECT target_id FROM views WHERE user_id = ?
              )
            ORDER BY RANDOM()
            LIMIT 1
        """, (viewer_id, viewer_id)) as cur:
            return await cur.fetchone()

# ─── FSM ──────────────────────────────────────────────────────────────────────

class ProfileForm(StatesGroup):
    name    = State()
    surname = State()
    age     = State()
    city    = State()
    bio     = State()
    photo   = State()

# ─── UI helpers ───────────────────────────────────────────────────────────────

def profile_caption(row) -> str:
    _, name, surname, age, city, bio, _ = row
    return (
        f"Анкета ❤️\n\n"
        f"Имя: {name}\n"
        f"Фамилия: {surname}\n"
        f"Возраст: {age}\n"
        f"Город: {city}\n"
        f"О себе: {bio}"
    )


def profile_keyboard(target_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="❤️ Нравится",   callback_data=f"like:{target_id}")
    kb.button(text="👎 Пропустить", callback_data=f"skip:{target_id}")
    kb.adjust(2)
    return kb.as_markup()


async def show_next_card(chat_id: int, viewer_id: int,
                         state: FSMContext, bot_obj: Bot):
    candidate = await get_next_candidate(viewer_id)

    if not candidate:
        await bot_obj.send_message(chat_id, "Новых анкет пока нет 😔")
        return

    await state.update_data(current_target=candidate[0])

    await bot_obj.send_photo(
        chat_id=chat_id,
        photo=candidate[6],
        caption=profile_caption(candidate),
        reply_markup=profile_keyboard(candidate[0])
    )

# ─── Handlers: commands ───────────────────────────────────────────────────────

@dp.message(Command("start"))
async def start_handler(message: types.Message, state: FSMContext):
    if await get_user(message.from_user.id):
        await message.answer(
            "👋 Профиль уже есть!\n\n"
            "/profile — посмотреть свой профиль\n"
            "/browse — смотреть анкеты\n"
            "/edit — изменить анкету\n"
            "/help — помощь"
        )
    else:
        await message.answer(
            "👋 Привет! Давай создадим твою анкету.\n\n"
            "Введи своё имя:"
        )
        await state.set_state(ProfileForm.name)


@dp.message(Command("help"))
async def help_handler(message: types.Message):
    await message.answer(
        "📋 Команды:\n\n"
        "/start — запуск\n"
        "/profile — мой профиль\n"
        "/browse — смотреть анкеты\n"
        "/edit — изменить анкету\n"
        "/help — помощь"
    )


@dp.message(Command("profile"))
async def my_profile(message: types.Message):
    user = await get_user(message.from_user.id)
    if not user:
        await message.answer("Профиля нет. Напиши /start")
        return
    await message.answer_photo(photo=user[6], caption=profile_caption(user))


@dp.message(Command("edit"))
async def edit_profile(message: types.Message, state: FSMContext):
    await message.answer("✏️ Начнём заново. Введи имя:")
    await state.set_state(ProfileForm.name)


@dp.message(Command("browse"))
async def browse(message: types.Message, state: FSMContext):
    if not await get_user(message.from_user.id):
        await message.answer("Сначала создай профиль через /start")
        return
    await show_next_card(message.chat.id, message.from_user.id, state, message.bot)

# ─── Handlers: profile form ───────────────────────────────────────────────────

@dp.message(ProfileForm.name)
async def get_name(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши имя текстом.")
        return
    await state.update_data(name=message.text.strip()[:MAX_NAME_LEN])
    await message.answer("Введи фамилию:")
    await state.set_state(ProfileForm.surname)


@dp.message(ProfileForm.surname)
async def get_surname(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши фамилию текстом.")
        return
    await state.update_data(surname=message.text.strip()[:MAX_NAME_LEN])
    await message.answer("Введи возраст:")
    await state.set_state(ProfileForm.age)


@dp.message(ProfileForm.age)
async def get_age(message: types.Message, state: FSMContext):
    if not message.text or not message.text.isdigit():
        await message.answer("Возраст должен быть числом.")
        return
    age = int(message.text)
    if age < 13 or age > 99:
        await message.answer("Введи возраст от 13 до 99.")
        return
    await state.update_data(age=age)
    await message.answer("Введи город:")
    await state.set_state(ProfileForm.city)


@dp.message(ProfileForm.city)
async def get_city(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши город текстом.")
        return
    await state.update_data(city=message.text.strip()[:MAX_NAME_LEN])
    await message.answer("Напиши коротко о себе:")
    await state.set_state(ProfileForm.bio)


@dp.message(ProfileForm.bio)
async def get_bio(message: types.Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши текстом.")
        return
    await state.update_data(bio=message.text.strip()[:MAX_BIO_LEN])
    await message.answer("Отправь фото профиля 📸")
    await state.set_state(ProfileForm.photo)


@dp.message(ProfileForm.photo)
async def get_photo(message: types.Message, state: FSMContext):
    if not message.photo:
        await message.answer("Это не фото, попробуй ещё раз.")
        return

    data = await state.get_data()
    await save_user(
        user_id=message.from_user.id,
        name=data["name"],
        surname=data["surname"],
        age=int(data["age"]),
        city=data["city"],
        bio=data["bio"],
        photo=message.photo[-1].file_id,
    )
    await state.clear()
    await message.answer(
        "✅ Анкета сохранена!\n\n"
        "Теперь смотри анкеты через /browse 👀"
    )

# ─── Handlers: like / skip ────────────────────────────────────────────────────

@dp.callback_query(F.data.startswith("like:"))
async def like_callback(callback: CallbackQuery, state: FSMContext):
    if not await get_user(callback.from_user.id):
        await callback.answer("Сначала создай профиль /start", show_alert=True)
        return

    target_id = int(callback.data.split(":")[1])

    data = await state.get_data()
    if data.get("current_target") != target_id:
        await callback.answer("Устаревшая кнопка.", show_alert=True)
        return

    await mark_view(callback.from_user.id, target_id, "like")
    mutual = await add_like_and_check_mutual(callback.from_user.id, target_id)

    if mutual:
        target_user = await get_user(target_id)
        my_user     = await get_user(callback.from_user.id)

        await callback.message.answer(
            f"❤️ Взаимный интерес!\n"
            f"Вы понравились друг другу с {target_user[1]} {target_user[2]}!"
        )
        try:
            await callback.bot.send_message(
                target_id,
                f"❤️ Взаимный интерес!\n"
                f"{my_user[1]} {my_user[2]} тоже лайкнул(а) тебя!"
            )
        except Exception:
            pass
    else:
        await callback.message.answer("👍 Лайк отправлен.")

    await callback.answer()
    await show_next_card(callback.message.chat.id,
                         callback.from_user.id, state, callback.bot)


@dp.callback_query(F.data.startswith("skip:"))
async def skip_callback(callback: CallbackQuery, state: FSMContext):
    if not await get_user(callback.from_user.id):
        await callback.answer("Сначала создай профиль /start", show_alert=True)
        return

    target_id = int(callback.data.split(":")[1])

    data = await state.get_data()
    if data.get("current_target") != target_id:
        await callback.answer("Устаревшая кнопка.", show_alert=True)
        return

    await mark_view(callback.from_user.id, target_id, "skip")
    await callback.answer("Пропущено")
    await show_next_card(callback.message.chat.id,
                         callback.from_user.id, state, callback.bot)

# ─── Startup ──────────────────────────────────────────────────────────────────

async def set_commands(bot_obj: Bot):
    await bot_obj.set_my_commands([
        BotCommand(command="start",   description="Запуск"),
        BotCommand(command="profile", description="Мой профиль"),
        BotCommand(command="browse",  description="Смотреть анкеты"),
        BotCommand(command="edit",    description="Изменить анкету"),
        BotCommand(command="help",    description="Помощь"),
    ])


async def main():
    logger.info("Starting bot...")
    await init_db()
    await set_commands(bot)
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()
        logger.info("Bot stopped.")


if __name__ == "__main__":
    asyncio.run(main())