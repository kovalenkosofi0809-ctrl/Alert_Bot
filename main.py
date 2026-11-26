import asyncio
import logging
import os
import sqlite3
import time
from pathlib import Path
from contextlib import suppress

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.exceptions import TelegramForbiddenError, TelegramBadRequest, TelegramRetryAfter
from alerts_in_ua import AsyncClient
from dotenv import load_dotenv

from ukrainealarm_map import MAX_AGE, REGIONS, fetch_snapshot

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / '.env')
logging.basicConfig(level=logging.INFO)
log = logging.getLogger('mydefence')
dp = Dispatcher()
ALERTS_TOKEN = os.getenv('ALERTS_TOKEN', '').strip()
USE_MAP = not ALERTS_TOKEN
# The two sources use independent region IDs. Keep their subscriptions apart.
database_name = 'map-subscriptions.sqlite3' if USE_MAP else 'subscriptions.sqlite3'
db = sqlite3.connect(BASE / database_name)
db.execute('CREATE TABLE IF NOT EXISTS subscriptions (chat INTEGER, uid INTEGER, name TEXT, last TEXT, PRIMARY KEY(chat,uid))')
db.commit()
locations = REGIONS.copy() if USE_MAP else {}
current = {}
valid_until = 0.0
LABELS = {'R':'🔴 Повітряна тривога. Прямуйте в укриття!', 'Y':'🟡 Попередня загроза. Стежте за офіційними повідомленнями.', 'P':'🟠 Часткова тривога. Перевірте свій район.', 'N':'🟢 За даними сервісу тривога не активна.'}
source = 'публічна мапа UkraineAlarm' if USE_MAP else 'alerts.in.ua'
NOTICE = f'\nДжерело: {source}. Бот є додатковим каналом, не замінює офіційні оповіщення.'
if USE_MAP:
    NOTICE += '\nСтатус області стосується всієї області. У районах і громадах можливі окремі тривоги.'
    LABELS['N'] = 'За даними мапи тривога на рівні цієї території не позначена.'

def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=c) for t,c in row] for row in rows])

def menu():
    return keyboard([[('📍 Обрати регіон','regions'),('📡 Статус','status')],[('🔔 Мої підписки','subs'),('ℹ️ Допомога','help')]])

def fresh():
    return time.monotonic() < valid_until

def status_text(uid):
    return LABELS.get(current.get(uid),'⚪ Немає даних для регіону.') if fresh() else '⚪ Дані тимчасово недоступні. Перевірте офіційні оповіщення.'

def page(kind, n=0):
    items = sorted(((u,s) for u,s in locations.items() if (kind=='oblast' and (s.endswith(' область') or u in (29,30,31,9999))) or (kind=='district' and s.endswith(' район')) or (kind=='other' and not s.endswith((' область',' район')) and u not in (29,30,31,9999))), key=lambda x:x[1])
    n=max(0,min(n,max(0,(len(items)-1)//12)))
    rows=[[(s[:60],f'add:{u}')] for u,s in items[n*12:n*12+12]]
    nav=[]
    if n: nav.append(('⬅️',f'page:{kind}:{n-1}'))
    if (n+1)*12<len(items): nav.append(('➡️',f'page:{kind}:{n+1}'))
    if nav: rows.append(nav)
    rows.append([('Назад', 'home' if USE_MAP else 'regions')])
    return keyboard(rows)

@dp.message(CommandStart())
async def start(m: Message):
    await m.answer('🛡 MyDefence | Повітряна тривога\nОберіть регіон для сповіщень.'+NOTICE,reply_markup=menu())

@dp.message(Command('status'))
async def status_command(m: Message):
    await m.answer(summary(m.chat.id),reply_markup=menu())

def summary(chat):
    rows=db.execute('SELECT uid,name FROM subscriptions WHERE chat=? ORDER BY name',(chat,)).fetchall()
    return ('\n\n'.join(f'{name}\n{status_text(uid)}' for uid,name in rows) if rows else 'Ви ще не обрали регіон.')+NOTICE

@dp.callback_query(F.message)
async def action(q: CallbackQuery):
    await q.answer()
    chat=q.message.chat.id
    cmd=q.data or ''
    if cmd=='regions':
        if USE_MAP:
            await q.message.answer('Оберіть область, місто Київ або АР Крим.', reply_markup=page('oblast'))
            return
        await q.message.answer('Оберіть тип території. Якщо список ще порожній, перевірте підключення API.',reply_markup=keyboard([[('Області / спец. міста','page:oblast:0')],[('Райони','page:district:0')],[('Інші локації','page:other:0')]]))
    elif cmd.startswith('page:'):
        _,kind,n=cmd.split(':')
        await q.message.edit_text('Оберіть територію:',reply_markup=page(kind,int(n)))
    elif cmd.startswith('add:'):
        uid=int(cmd.split(':')[1])
        if uid not in locations: return
        name=locations[uid]
        state=current.get(uid) if fresh() else None
        db.execute('INSERT OR IGNORE INTO subscriptions VALUES (?,?,?,?)',(chat,uid,name,state)); db.commit()
        await q.message.answer(f'✅ Підписка: {name}\n{status_text(uid)}'+NOTICE,reply_markup=menu())
    elif cmd=='status':
        await q.message.answer(summary(chat),reply_markup=menu())
    elif cmd=='subs':
        rows=db.execute('SELECT uid,name FROM subscriptions WHERE chat=?',(chat,)).fetchall()
        await q.message.answer('Натисніть на регіон, щоб відписатися.' if rows else 'Підписок немає.',reply_markup=keyboard([[('❌ '+name[:55],f'del:{uid}')] for uid,name in rows]+[[('Меню','home')]]))
    elif cmd.startswith('del:'):
        db.execute('DELETE FROM subscriptions WHERE chat=? AND uid=?',(chat,int(cmd.split(':')[1]))); db.commit()
        await q.message.answer('Підписку видалено.',reply_markup=menu())
    elif cmd=='help':
        await q.message.answer('Оберіть один або кілька регіонів. /status — поточний стан. Дані можуть надходити із затримкою.'+NOTICE,reply_markup=menu())
    elif cmd=='home':
        await q.message.answer('Головне меню',reply_markup=menu())

def decode(item):
    if item.status=='no_alert': return 'N'
    if item.status=='partly': return 'P'
    if item.status=='active': return {'red':'R','yellow':'Y'}.get(item.alert_level)
    return None

async def monitor(bot,client):
    global valid_until, current
    last_revision = None
    while True:
        delay = 40 if USE_MAP else 15
        try:
            if USE_MAP:
                revision, snapshot, modified = await asyncio.to_thread(fetch_snapshot)
                if last_revision is not None and revision < last_revision:
                    raise ValueError('Out-of-order UkraineAlarm snapshot')
                last_revision = revision
                valid_until = time.monotonic() + MAX_AGE - max(0, time.time() - modified)
            else:
                result = await asyncio.wait_for(
                    client.get_air_raid_alert_statuses(use_cache=False, include_alert_level=True),
                    timeout=20,
                )
                snapshot = {}
                for item in result:
                    uid = int(item.uid)
                    locations[uid] = item.location_title
                    state = decode(item)
                    if state:
                        snapshot[uid] = state
                if not snapshot:
                    raise ValueError('Empty status snapshot')
                valid_until = time.monotonic() + 45
            current = snapshot
            for chat,uid,name,previous in db.execute('SELECT chat,uid,name,last FROM subscriptions').fetchall():
                if not fresh():
                    break
                state=snapshot.get(uid)
                if state is None or state==previous: continue
                if previous is None and state=='N':
                    db.execute('UPDATE subscriptions SET last=? WHERE chat=? AND uid=?',(state,chat,uid)); db.commit(); continue
                text=LABELS[state]
                if not USE_MAP and state=='N' and previous in ('R','P','Y'): text='🟢 За даними сервісу загроза завершилася. Дотримуйтеся офіційних повідомлень.'
                try:
                    await bot.send_message(chat,f'{name}\n{text}'+NOTICE)
                except (TelegramForbiddenError,TelegramBadRequest):
                    log.warning('Cannot deliver to chat %s',chat); continue
                except TelegramRetryAfter as e:
                    delay=max(delay,e.retry_after); break
                except Exception as e:
                    log.warning('Delivery error: %s',type(e).__name__); continue
                db.execute('UPDATE subscriptions SET last=? WHERE chat=? AND uid=?',(state,chat,uid)); db.commit()
        except Exception as e:
            valid_until = 0
            delay = 60
            log.warning('API unavailable: %s',type(e).__name__)
        await asyncio.sleep(delay)

async def main():
    token = os.getenv('BOT_TOKEN', '').strip()
    if not token:
        raise RuntimeError('Заповніть BOT_TOKEN у .env')
    bot = Bot(token=token)
    client = AsyncClient(token=ALERTS_TOKEN) if ALERTS_TOKEN else None
    log.info('Джерело тривог: %s', source)
    task=asyncio.create_task(monitor(bot,client))
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError): await task
        await bot.session.close()
        db.close()

if __name__=='__main__': asyncio.run(main())
