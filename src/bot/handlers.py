"""Private, read-only Telegram commands. No collector or Gemini requests."""

import asyncio
import json
import logging
import os
import re
import secrets
import socket
import ssl
from datetime import date, timedelta

from dotenv import dotenv_values
from telegram import Update
from telegram.error import BadRequest, Conflict, InvalidToken, NetworkError, RetryAfter, TelegramError, TimedOut
from telegram.ext import Application, CallbackQueryHandler, CommandHandler

from src import database
from src.bot import keyboards, messages
from src.filters import Reason, check_description, filter_jobs, load_config
from src.parsers.posting import DOMAINS
from src.pipeline import stored_job


HTML = dict(parse_mode='HTML', disable_web_page_preview=True, protect_content=True)


def _job(row, config, today):
    if not row or row.get('source') not in DOMAINS or row.get('eligible') is not True:
        return None
    score = row.get('ai_score')
    if (not row.get('scored_at') or row.get('user_status') not in (None, 'saved')
            or type(score) not in (float, int) or not max(6.5, config['score_threshold']) <= score <= 10
            or row.get('hard_requirement_issues') != [] or not isinstance(row.get('ai_reason'), str)
            or not row['ai_reason'].strip()):
        return None
    if not all(isinstance(row.get(key), list) and all(isinstance(s, str) for s in row[key])
               for key in ('matched_skills', 'missing_skills')):
        return None
    try:
        job = stored_job(row)
    except ValueError:
        return None
    checked = check_description(filter_jobs([job], config, today=today)[0])
    return job if checked.reason == Reason.PASSED else None


def _results():
    config = load_config()
    today = date.today()
    path = database.ROOT / 'data' / 'latest_search.json'
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError('Đường dẫn không an toàn')
    try:
        summary = json.loads(path.read_text(encoding='utf-8'))
        if (not isinstance(summary, dict) or type(summary.get('collected')) is not int
                or not 0 <= summary['collected'] <= 2**63 - 1 or type(summary.get('partial')) is not bool
                or not isinstance(summary.get('ids'), list)
                or not all(isinstance(key, str) and key for key in summary['ids'])):
            raise ValueError('Thống kê không hợp lệ')
    except FileNotFoundError:
        # Older databases have no collection count. Never substitute the number of saved rows.
        summary = {'collected': None, 'ids': None, 'partial': False}
    rows = database.list_qualified_jobs(today - timedelta(days=config['max_age_days']), today,
                                        config['score_threshold'], summary['ids'])
    ranked = [(row['job_id'], row['ai_score']) for row in rows if _job(row, config, today)]
    ranked.sort(key=lambda item: (-item[1], item[0]))
    return summary['collected'], ranked, summary['partial']


def _owner(update, context):
    user, chat = update.effective_user, update.effective_chat
    return (user and chat and chat.type == 'private'
            and (user.id, chat.id) == context.bot_data['owner'])


async def command(update, context):
    message = update.effective_message
    if not _owner(update, context):
        if message and update.effective_chat.type == 'private':
            await message.reply_text(messages.DENIED)
        return
    if message.text.split()[0].split('@')[0].lower() != '/jobs':
        await message.reply_text(messages.HELP, protect_content=True)
        return
    try:
        collected, ranked, partial = await asyncio.to_thread(_results)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        await message.reply_text(messages.ERROR)
        return
    key = secrets.token_hex(6)
    text = messages.summary(collected, len(ranked), ranked[0][1] if ranked else None, partial)
    markup = keyboards.open_list(key) if ranked else None
    sent = await message.reply_text(text, reply_markup=markup, **HTML)
    context.bot_data['view'] = (sent.message_id, ranked, markup)


async def callback(update, context):
    query = update.callback_query
    if not _owner(update, context):
        await query.answer(messages.DENIED, show_alert=True)
        return
    message_id, ranked, markup = context.bot_data.get('view', (None, [], None))
    data = query.data
    # Only accept buttons on the owner's current page, not arbitrary client-supplied indexes.
    if (not query.message or query.message.message_id != message_id or not markup
            or not isinstance(data, str) or not data or len(data.encode()) > 64
            or not any(data == b.callback_data for row in markup.inline_keyboard for b in row)):
        await query.answer(messages.STALE, show_alert=True)
        return
    await query.answer()
    if data.endswith(':noop'):
        return
    _, page, *detail = data.split(':')
    index = int(page)
    job_id, score = ranked[index]
    try:
        row = await asyncio.to_thread(database.get_job, job_id)
        job = _job(row, load_config(), date.today())
    except (OSError, RuntimeError, ValueError):
        await query.edit_message_text(messages.ERROR)
        context.bot_data.pop('view', None)
        return
    if not job or job.job_id != job_id or row['ai_score'] != score:
        await query.edit_message_text(messages.MISSING)
        context.bot_data.pop('view', None)
        return
    key = secrets.token_hex(6)
    if detail:
        part = int(detail[0])
        text, pages = messages.description(job, part)
        if part >= pages:
            await query.edit_message_text(messages.STALE)
            context.bot_data.pop('view', None)
            return
        markup = keyboards.description(key, index, part, pages)
    else:
        text = messages.listing(job, row, index, len(ranked))
        markup = keyboards.listing(key, index, len(ranked), job)
    await query.edit_message_text(text, parse_mode='HTML', disable_web_page_preview=True, reply_markup=markup)
    context.bot_data['view'] = (message_id, ranked, markup)


def _error_hint(exc):
    # Telegram and HTTPX exceptions can contain the token in the request URL.
    if isinstance(exc, InvalidToken):
        return 'Telegram từ chối token. Kiểm tra TELEGRAM_BOT_TOKEN với @BotFather và biến môi trường.'
    if isinstance(exc, Conflict):
        return 'Xung đột polling. Kiểm tra phiên bot khác hoặc webhook dùng cùng token.'
    if isinstance(exc, RetryAfter):
        return 'Telegram giới hạn yêu cầu. Chờ trước khi thử lại.'
    if isinstance(exc, BadRequest):
        return 'Telegram từ chối yêu cầu (BadRequest).'
    if isinstance(exc, (TimedOut, TimeoutError)):
        return 'Hết thời gian chờ Telegram. Kiểm tra mạng, VPN hoặc proxy.'
    cause = exc
    while cause is not None:
        if isinstance(cause, ssl.SSLCertVerificationError) or 'CERTIFICATE_VERIFY_FAILED' in str(cause):
            return 'Không xác minh được chứng chỉ TLS. Kiểm tra ngày giờ và chứng chỉ CA của Python.'
        if isinstance(cause, socket.gaierror):
            return 'Lỗi DNS: không phân giải được địa chỉ máy chủ. Kiểm tra mạng và DNS.'
        cause = cause.__cause__ or cause.__context__
    if isinstance(exc, NetworkError):
        return 'Không kết nối được api.telegram.org. Kiểm tra mạng, VPN hoặc proxy.'
    return f'Không xử lý được yêu cầu Telegram ({type(exc).__name__}).'


async def _error(update, context):
    logging.getLogger(__name__).error('%s', _error_hint(context.error))


def run_bot():
    settings = dotenv_values(database.ROOT / '.env', interpolate=False) | os.environ
    if settings.get('TELEGRAM_ENABLED') != 'true':
        raise ValueError('Bot đang tắt. Chỉ đặt TELEGRAM_ENABLED=true khi cho phép Telegram và Supabase.')
    token = settings.get('TELEGRAM_BOT_TOKEN') or ''
    ids = [settings.get(name) or '' for name in ('TELEGRAM_USER_ID', 'TELEGRAM_CHAT_ID')]
    if not re.fullmatch(r'[1-9][0-9]*:[A-Za-z0-9_-]+', token) or not all(
            re.fullmatch(r'[1-9][0-9]{0,15}', value) for value in ids):
        raise ValueError('Kiểm tra TELEGRAM_BOT_TOKEN, TELEGRAM_USER_ID và TELEGRAM_CHAT_ID.')
    for name in ('telegram', 'httpx', 'httpcore'):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)
    try:
        app = Application.builder().token(token).build()
        app.bot_data['owner'] = tuple(map(int, ids))
        app.add_handler(CommandHandler(['start', 'help', 'jobs'], command))
        app.add_handler(CallbackQueryHandler(callback))
        app.add_error_handler(_error)
        app.run_polling(allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY])
    except (TelegramError, OSError, RuntimeError, ValueError) as exc:
        raise RuntimeError(_error_hint(exc)) from None
