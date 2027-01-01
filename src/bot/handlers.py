"""Private interactive Telegram job tracker & on-demand AI assistant. No collector calls."""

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
from src.ai import application_assistant as assistant
from src.bot import keyboards, messages
from src.filters import Reason, check_description, filter_jobs, load_config
from src.parsers.posting import DOMAINS
from src.pipeline import stored_job


HTML = dict(parse_mode='HTML', disable_web_page_preview=True, protect_content=True)
EDIT_HTML = dict(parse_mode='HTML', disable_web_page_preview=True)
COPYABLE_HTML = dict(parse_mode='HTML', disable_web_page_preview=True, protect_content=False)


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
    if not job.url:
        return None
    checked = check_description(filter_jobs([job], config, today=today)[0])
    return job if checked.reason == Reason.PASSED else None


def _tracked_job(row, expected_status):
    if not row or row.get('source') not in DOMAINS or row.get('user_status') != expected_status:
        return None
    if expected_status == 'applied' and not row.get('applied_at'):
        return None
    try:
        return stored_job(row)
    except ValueError:
        return None


def _validate_row(mode, row, expected_score, config, today):
    if mode == 'jobs':
        job = _job(row, config, today)
        if not job or row.get('ai_score') != expected_score:
            return None
        return job
    return _tracked_job(row, mode)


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


def _tracked_list(mode):
    rows = database.list_saved_jobs() if mode == 'saved' else database.list_applied_jobs()
    items = []
    first = None
    for row in rows:
        job = _tracked_job(row, mode)
        if job:
            items.append((row['job_id'], None))
            if first is None:
                first = (job, row)
    return items, first


def _stats_data():
    config = load_config()
    threshold = max(6.5, config['score_threshold'])
    return database.get_stats(threshold), threshold


def _fetch_job_and_config(job_id):
    return database.get_job(job_id), load_config()


def _mutate_status(action, job_id):
    fn = {
        'sv': database.save_job,
        'us': database.unsave_job,
        'sk': database.skip_job,
        'cf': database.mark_applied,
    }[action]
    updated = fn(job_id)
    row = database.get_job(job_id)
    config = load_config() if action != 'cf' else None
    return updated, row, config


def _owner(update, context):
    user, chat = update.effective_user, update.effective_chat
    return (user and chat and chat.type == 'private'
            and (user.id, chat.id) == context.bot_data['owner'])


def _set_view(context, mode, message_id, items, markup):
    context.bot_data['view'] = {
        'mode': mode,
        'message_id': message_id,
        'items': items,
        'markup': markup,
    }


def _assistant_cache(context) -> assistant.AssistantCache:
    cache = context.bot_data.get('assistant_cache')
    if cache is None:
        cache = assistant.AssistantCache()
        context.bot_data['assistant_cache'] = cache
    return cache


def _match_info(row: dict) -> dict:
    return {
        key: row.get(key)
        for key in ('ai_score', 'ai_reason', 'matched_skills', 'missing_skills')
        if row.get(key) is not None
    }


async def _show_remaining(query, context, mode, message_id, remaining, start_index, config, toast, *, alert=False):
    today = date.today()
    items = list(remaining)
    idx = min(start_index, len(items) - 1) if items else 0
    while items:
        idx = min(idx, len(items) - 1)
        next_id, next_score = items[idx]
        try:
            next_row = await asyncio.to_thread(database.get_job, next_id)
        except (OSError, RuntimeError, ValueError):
            await query.answer(toast, show_alert=alert)
            await query.edit_message_text(messages.ERROR)
            context.bot_data.pop('view', None)
            return
        next_job = _validate_row(mode, next_row, next_score, config, today)
        if next_job and next_job.job_id == next_id:
            key = secrets.token_hex(6)
            text = messages.listing(next_job, next_row, idx, len(items), mode=mode)
            markup = keyboards.listing(key, idx, len(items), next_job,
                                       mode=mode, status=next_row.get('user_status'))
            await query.answer(toast, show_alert=alert)
            await query.edit_message_text(text, reply_markup=markup, **EDIT_HTML)
            _set_view(context, mode, message_id, items, markup)
            return
        items.pop(idx)
    await query.answer(toast, show_alert=alert)
    await query.edit_message_text(messages.empty_list(mode), **EDIT_HTML)
    context.bot_data.pop('view', None)


async def command(update, context):
    message = update.effective_message
    if not _owner(update, context):
        if message and update.effective_chat and update.effective_chat.type == 'private':
            await message.reply_text(messages.DENIED)
        return
    if not message or not message.text:
        return
    cmd = message.text.split()[0].split('@')[0].lower()
    if cmd in ('/start', '/help'):
        await message.reply_text(messages.HELP, protect_content=True)
        return
    if cmd == '/stats':
        try:
            counts, threshold = await asyncio.to_thread(_stats_data)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            await message.reply_text(messages.ERROR)
            return
        await message.reply_text(messages.stats(counts, threshold), **HTML)
        return
    if cmd in ('/saved', '/applied'):
        mode = cmd[1:]
        try:
            items, first = await asyncio.to_thread(_tracked_list, mode)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            await message.reply_text(messages.ERROR)
            return
        if not items or first is None:
            empty_text = messages.EMPTY_SAVED if mode == 'saved' else messages.EMPTY_APPLIED
            await message.reply_text(empty_text, protect_content=True)
            return
        job, row = first
        key = secrets.token_hex(6)
        text = messages.listing(job, row, 0, len(items), mode=mode)
        markup = keyboards.listing(key, 0, len(items), job, mode=mode, status=row.get('user_status'))
        sent = await message.reply_text(text, reply_markup=markup, **HTML)
        _set_view(context, mode, sent.message_id, items, markup)
        return
    if cmd != '/jobs':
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
    _set_view(context, 'jobs', sent.message_id, ranked, markup)


async def callback(update, context):
    query = update.callback_query
    if not _owner(update, context):
        await query.answer(messages.DENIED, show_alert=True)
        return
    if context.bot_data.get('busy'):
        await query.answer(messages.BUSY)
        return
    view = context.bot_data.get('view') or {}
    message_id = view.get('message_id')
    items = view.get('items') or []
    markup = view.get('markup')
    mode = view.get('mode')
    data = query.data
    # Only accept buttons on the owner's current page, not arbitrary client-supplied indexes.
    if (not query.message or query.message.message_id != message_id or not markup or mode not in ('jobs', 'saved', 'applied')
            or not isinstance(data, str) or not data or len(data.encode()) > 64
            or not any(data == b.callback_data for row in markup.inline_keyboard for b in row)):
        await query.answer(messages.STALE, show_alert=True)
        return
    if data.endswith(':noop'):
        await query.answer()
        return
    parts = data.split(':')
    if len(parts) < 3:
        await query.answer(messages.STALE, show_alert=True)
        return
    _, action, *rest = parts
    try:
        index = int(rest[0])
    except ValueError:
        await query.answer(messages.STALE, show_alert=True)
        return
    if not 0 <= index < len(items):
        await query.answer(messages.STALE, show_alert=True)
        return
    job_id, score = items[index]
    context.bot_data['busy'] = True
    try:
        if action in ('ai', 'ak', 'ag', 'ar', 'apg', 'acp'):
            await _handle_assistant(query, context, mode, message_id, items, index, job_id, score, action, rest[1:])
        else:
            part = None
            if action == 'jd':
                if len(rest) != 2:
                    await query.answer(messages.STALE, show_alert=True)
                    return
                try:
                    part = int(rest[1])
                except ValueError:
                    await query.answer(messages.STALE, show_alert=True)
                    return
            await _handle_action(query, context, mode, message_id, items, index, job_id, score, action, part)
    finally:
        context.bot_data['busy'] = False


async def _handle_assistant(query, context, mode, message_id, items, index, job_id, score, action, extra):
    if mode not in ('jobs', 'saved'):
        await query.answer(messages.STALE, show_alert=True)
        return
    today = date.today()
    try:
        row, config = await asyncio.to_thread(_fetch_job_and_config, job_id)
    except (OSError, RuntimeError, ValueError):
        await query.answer(messages.ACTION_ERROR, show_alert=True)
        return
    job = _validate_row(mode, row, score, config, today)
    if not job or job.job_id != job_id:
        await query.answer()
        await query.edit_message_text(messages.MISSING)
        context.bot_data.pop('view', None)
        return

    if action == 'ai':
        key = secrets.token_hex(6)
        new_markup = keyboards.assistant_menu(key, index)
        await query.answer()
        await query.edit_message_text(messages.assistant_menu(job), reply_markup=new_markup, **EDIT_HTML)
        _set_view(context, mode, message_id, items, new_markup)
        return

    if not extra or extra[0] not in assistant.KIND_CODES:
        await query.answer(messages.STALE, show_alert=True)
        return
    kind_code = extra[0]
    kind = assistant.KIND_CODES[kind_code]

    if action == 'ak':
        key = secrets.token_hex(6)
        new_markup = keyboards.assistant_language(key, index, kind_code)
        await query.answer()
        await query.edit_message_text(messages.assistant_language(job, kind), reply_markup=new_markup, **EDIT_HTML)
        _set_view(context, mode, message_id, items, new_markup)
        return

    if len(extra) < 2 or extra[1] not in assistant.LANGUAGES:
        await query.answer(messages.STALE, show_alert=True)
        return
    language = extra[1]
    cache = _assistant_cache(context)
    match_info = _match_info(row)

    if action in ('apg', 'acp'):
        try:
            cached = await asyncio.to_thread(
                assistant.lookup_cached, job, kind, language, match_info=match_info, cache=cache,
            )
        except assistant.AssistantInputError as exc:
            await query.answer(str(exc), show_alert=True)
            return
        if cached is None:
            await query.answer(messages.CACHE_EXPIRED, show_alert=True)
            return
        if action == 'acp':
            await query.answer('📋 Đã gửi bản dễ sao chép bên dưới.')
            for chunk in messages.assistant_copyable_chunks(cached):
                await query.message.reply_text(chunk, **COPYABLE_HTML)
            return
        if len(extra) != 3:
            await query.answer(messages.STALE, show_alert=True)
            return
        try:
            part = int(extra[2])
        except ValueError:
            await query.answer(messages.STALE, show_alert=True)
            return
        pages = messages.assistant_result_pages(job, cached)
        if not 0 <= part < len(pages):
            await query.answer(messages.STALE, show_alert=True)
            return
        key = secrets.token_hex(6)
        new_markup = keyboards.assistant_result(key, index, kind_code, language, job, part, len(pages))
        await query.answer()
        await query.edit_message_text(pages[part], reply_markup=new_markup, **EDIT_HTML)
        _set_view(context, mode, message_id, items, new_markup)
        return

    # action in ('ag', 'ar')
    force = action == 'ar'
    if not force:
        try:
            cached = await asyncio.to_thread(
                assistant.lookup_cached, job, kind, language, match_info=match_info, cache=cache,
            )
        except assistant.AssistantInputError as exc:
            key = secrets.token_hex(6)
            new_markup = keyboards.assistant_error(key, index, retryable=False)
            await query.answer()
            await query.edit_message_text(messages.assistant_error(job, str(exc)), reply_markup=new_markup, **EDIT_HTML)
            _set_view(context, mode, message_id, items, new_markup)
            return
        if cached is not None:
            pages = messages.assistant_result_pages(job, cached)
            key = secrets.token_hex(6)
            new_markup = keyboards.assistant_result(key, index, kind_code, language, job, 0, len(pages))
            await query.answer()
            await query.edit_message_text(pages[0], reply_markup=new_markup, **EDIT_HTML)
            _set_view(context, mode, message_id, items, new_markup)
            return

    await query.answer('⏳ Đang tạo nội dung bằng AI...')
    await query.edit_message_text(messages.assistant_loading(job, kind, language), **EDIT_HTML)
    try:
        generated = await asyncio.to_thread(
            assistant.generate_application_content,
            job, kind, language, match_info=match_info, cache=cache, force_regenerate=force,
        )
    except assistant.AssistantInputError as exc:
        key = secrets.token_hex(6)
        new_markup = keyboards.assistant_error(key, index, retryable=False)
        await query.edit_message_text(messages.assistant_error(job, str(exc)), reply_markup=new_markup, **EDIT_HTML)
        _set_view(context, mode, message_id, items, new_markup)
        return
    except assistant.AssistantGenerationError as exc:
        key = secrets.token_hex(6)
        new_markup = keyboards.assistant_error(key, index, kind_code, language, retryable=exc.retryable)
        await query.edit_message_text(messages.assistant_error(job, str(exc)), reply_markup=new_markup, **EDIT_HTML)
        _set_view(context, mode, message_id, items, new_markup)
        return

    pages = messages.assistant_result_pages(job, generated)
    key = secrets.token_hex(6)
    new_markup = keyboards.assistant_result(key, index, kind_code, language, job, 0, len(pages))
    await query.edit_message_text(pages[0], reply_markup=new_markup, **EDIT_HTML)
    _set_view(context, mode, message_id, items, new_markup)


async def _handle_action(query, context, mode, message_id, items, index, job_id, score, action, part):
    today = date.today()
    if action in ('go', 'jd', 'ap'):
        try:
            row, config = await asyncio.to_thread(_fetch_job_and_config, job_id)
        except (OSError, RuntimeError, ValueError):
            if action == 'ap':
                await query.answer(messages.ACTION_ERROR, show_alert=True)
                return
            await query.answer()
            await query.edit_message_text(messages.ERROR)
            context.bot_data.pop('view', None)
            return
        if action == 'ap' and row and row.get('user_status') == 'applied' and row.get('applied_at'):
            applied_job = _tracked_job(row, 'applied')
            if not applied_job:
                await query.answer()
                await query.edit_message_text(messages.MISSING)
                context.bot_data.pop('view', None)
                return
            remaining = items[:index] + items[index + 1:]
            await _render_applied_confirmed(
                query, context, mode, message_id, remaining, index,
                applied_job, row['applied_at'], 'Công việc đã được đánh dấu ứng tuyển trước đó.',
            )
            return
        job = _validate_row(mode, row, score, config, today)
        if not job or job.job_id != job_id:
            await query.answer()
            await query.edit_message_text(messages.MISSING)
            context.bot_data.pop('view', None)
            return
        key = secrets.token_hex(6)
        if action == 'go':
            text = messages.listing(job, row, index, len(items), mode=mode)
            new_markup = keyboards.listing(key, index, len(items), job,
                                           mode=mode, status=row.get('user_status'))
        elif action == 'jd':
            text, pages = messages.description(job, part)
            if pages == 0:
                await query.answer(messages.NO_JD, show_alert=True)
                return
            if not 0 <= part < pages:
                await query.answer()
                await query.edit_message_text(messages.STALE)
                context.bot_data.pop('view', None)
                return
            new_markup = keyboards.description(key, index, part, pages)
        else:
            if mode == 'applied':
                await query.answer(messages.APPLIED_PROTECTED, show_alert=True)
                return
            text = messages.confirm_apply(job)
            new_markup = keyboards.confirm_apply(key, index)
        await query.answer()
        await query.edit_message_text(text, reply_markup=new_markup, **EDIT_HTML)
        _set_view(context, mode, message_id, items, new_markup)
        return

    if mode == 'applied' or action not in ('sv', 'us', 'sk', 'cf'):
        await query.answer(messages.STALE, show_alert=True)
        return

    try:
        updated, row, config = await asyncio.to_thread(_mutate_status, action, job_id)
    except (OSError, RuntimeError, ValueError):
        await query.answer(messages.ACTION_ERROR, show_alert=True)
        return

    if not row:
        await query.answer()
        await query.edit_message_text(messages.MISSING)
        context.bot_data.pop('view', None)
        return

    if action == 'cf':
        if row.get('user_status') != 'applied' or not row.get('applied_at'):
            await query.answer(messages.ACTION_ERROR, show_alert=True)
            return
        applied_job = _tracked_job(row, 'applied')
        if not applied_job or applied_job.job_id != job_id:
            await query.answer()
            await query.edit_message_text(messages.MISSING)
            context.bot_data.pop('view', None)
            return
        remaining = items[:index] + items[index + 1:]
        toast = '✅ Đã đánh dấu ứng tuyển.' if updated else 'Công việc đã được đánh dấu ứng tuyển trước đó.'
        await _render_applied_confirmed(
            query, context, mode, message_id, remaining, index,
            applied_job, row['applied_at'], toast,
        )
        return

    if not updated and row.get('user_status') == 'applied':
        remaining = items[:index] + items[index + 1:]
        await _show_remaining(
            query, context, mode, message_id, remaining, index, config,
            messages.APPLIED_PROTECTED, alert=True,
        )
        return

    if action == 'sv':
        if not updated or row.get('user_status') != 'saved':
            await query.answer(messages.ACTION_ERROR, show_alert=True)
            return
        job = _validate_row(mode, row, score, config, today)
        if not job or job.job_id != job_id:
            await query.answer()
            await query.edit_message_text(messages.MISSING)
            context.bot_data.pop('view', None)
            return
        key = secrets.token_hex(6)
        text = messages.listing(job, row, index, len(items), mode=mode)
        new_markup = keyboards.listing(key, index, len(items), job, mode=mode, status='saved')
        await query.answer('⭐ Đã lưu công việc.')
        await query.edit_message_text(text, reply_markup=new_markup, **EDIT_HTML)
        _set_view(context, mode, message_id, items, new_markup)
        return

    if action == 'us':
        if not updated and row.get('user_status') is not None:
            await query.answer(messages.ACTION_ERROR, show_alert=True)
            return
        if mode == 'saved':
            remaining = items[:index] + items[index + 1:]
            await _show_remaining(
                query, context, mode, message_id, remaining, index, config, 'Đã bỏ lưu công việc.',
            )
            return
        job = _validate_row(mode, row, score, config, today)
        if not job or job.job_id != job_id:
            await query.answer()
            await query.edit_message_text(messages.MISSING)
            context.bot_data.pop('view', None)
            return
        key = secrets.token_hex(6)
        text = messages.listing(job, row, index, len(items), mode=mode)
        new_markup = keyboards.listing(key, index, len(items), job, mode=mode, status=None)
        await query.answer('Đã bỏ lưu công việc.')
        await query.edit_message_text(text, reply_markup=new_markup, **EDIT_HTML)
        _set_view(context, mode, message_id, items, new_markup)
        return

    # action == 'sk'
    if not updated and row.get('user_status') != 'skipped':
        await query.answer(messages.ACTION_ERROR, show_alert=True)
        return
    remaining = items[:index] + items[index + 1:]
    await _show_remaining(
        query, context, mode, message_id, remaining, index, config, '❌ Đã bỏ qua công việc.',
    )


async def _render_applied_confirmed(query, context, mode, message_id, remaining, index, job, applied_at, toast):
    text = messages.applied_confirmed(job, applied_at, len(remaining), mode)
    if remaining:
        key = secrets.token_hex(6)
        next_index = min(index, len(remaining) - 1)
        new_markup = keyboards.after_apply(key, next_index, len(remaining))
        await query.answer(toast)
        await query.edit_message_text(text, reply_markup=new_markup, **EDIT_HTML)
        _set_view(context, mode, message_id, remaining, new_markup)
    else:
        await query.answer(toast)
        await query.edit_message_text(text, **EDIT_HTML)
        context.bot_data.pop('view', None)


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
        app.bot_data['assistant_cache'] = assistant.AssistantCache()
        app.add_handler(CommandHandler(['start', 'help', 'jobs', 'saved', 'applied', 'stats'], command))
        app.add_handler(CallbackQueryHandler(callback))
        app.add_error_handler(_error)
        app.run_polling(allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY])
    except (TelegramError, OSError, RuntimeError, ValueError) as exc:
        raise RuntimeError(_error_hint(exc)) from None
