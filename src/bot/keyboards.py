from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup

from src.parsers.posting import validate_url


def open_list(key):
    return InlineKeyboardMarkup([[Button('📋 Xem danh sách công việc', callback_data=f'{key}:0')]])


def _navigation(key, index, count):
    row = []
    if index > 0:
        row.append(Button('◀️ Trước', callback_data=f'{key}:{index - 1}'))
    row.append(Button(f'{index + 1}/{count}', callback_data=f'{key}:noop'))
    if index + 1 < count:
        row.append(Button('Sau ▶️', callback_data=f'{key}:{index + 1}'))
    return row


def listing(key, index, count, job):
    validate_url(job.url, job.source)
    return InlineKeyboardMarkup([
        [Button('🔍 Xem chi tiết JD', callback_data=f'{key}:{index}:0')],
        [Button('🚀 Mở trang ứng tuyển', url=job.url)],
        _navigation(key, index, count),
    ])


def description(key, index, part, pages):
    rows = [[Button('↩️ Quay lại công việc', callback_data=f'{key}:{index}')]]
    if pages > 1:
        rows.insert(0, _navigation(f'{key}:{index}', part, pages))
    return InlineKeyboardMarkup(rows)
