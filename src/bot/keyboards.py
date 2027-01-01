from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup

from src.parsers.posting import validate_url


def open_list(key):
    return InlineKeyboardMarkup([[Button('📋 Xem danh sách công việc', callback_data=f'{key}:go:0')]])


def _navigation(prefix, index, count):
    key = prefix.split(':', 1)[0]
    row = []
    if index > 0:
        row.append(Button('◀️ Trước', callback_data=f'{prefix}:{index - 1}'))
    row.append(Button(f'{index + 1}/{count}', callback_data=f'{key}:noop'))
    if index + 1 < count:
        row.append(Button('Sau ▶️', callback_data=f'{prefix}:{index + 1}'))
    return row


def listing(key, index, count, job, *, mode='jobs', status=None):
    rows = []
    if job.description and job.description.strip():
        rows.append([Button('🔍 Xem chi tiết JD', callback_data=f'{key}:jd:{index}:0')])
    if mode != 'applied' and status != 'applied':
        save_button = (
            Button('⭐ Bỏ lưu', callback_data=f'{key}:us:{index}')
            if status == 'saved'
            else Button('⭐ Lưu lại', callback_data=f'{key}:sv:{index}')
        )
        rows.append([save_button, Button('❌ Bỏ qua', callback_data=f'{key}:sk:{index}')])
    if job.url:
        validate_url(job.url, job.source)
        rows.append([Button('🚀 Mở trang ứng tuyển', url=job.url)])
    elif mode == 'jobs':
        validate_url('', job.source)
    if mode != 'applied' and status != 'applied':
        rows.append([Button('✅ Tôi đã ứng tuyển', callback_data=f'{key}:ap:{index}')])
    rows.append(_navigation(f'{key}:go', index, count))
    return InlineKeyboardMarkup(rows)


def confirm_apply(key, index):
    return InlineKeyboardMarkup([[
        Button('✅ Xác nhận', callback_data=f'{key}:cf:{index}'),
        Button('◀️ Quay lại', callback_data=f'{key}:go:{index}'),
    ]])


def after_apply(key, next_index, remaining):
    return InlineKeyboardMarkup([[
        Button(f'📋 Tiếp tục danh sách ({remaining})', callback_data=f'{key}:go:{next_index}'),
    ]])


def description(key, index, part, pages):
    rows = [[Button('↩️ Quay lại công việc', callback_data=f'{key}:go:{index}')]]
    if pages > 1:
        rows.insert(0, _navigation(f'{key}:jd:{index}', part, pages))
    return InlineKeyboardMarkup(rows)
