from datetime import date, datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


try:
    VN_TZ = ZoneInfo('Asia/Ho_Chi_Minh')
except ZoneInfoNotFoundError:
    VN_TZ = timezone(timedelta(hours=7))


HELP = (
    '🤖 AI JOB HUNTER\n\n'
    '/jobs — Xem kết quả tìm việc mới nhất.\n'
    '/saved — Xem công việc đã lưu.\n'
    '/applied — Xem lịch sử đã ứng tuyển.\n'
    '/stats — Xem thống kê tìm việc.\n'
    '/help — Hướng dẫn sử dụng.\n'
    '/start — Bắt đầu.\n\n'
    'Dùng ◀️ và ▶️ để chuyển trang. Mở liên kết không tự ứng tuyển.'
)
DENIED = 'Bạn không có quyền sử dụng bot này.'
STALE = 'Nút đã hết hiệu lực. Dùng /jobs, /saved hoặc /applied để xem lại.'
MISSING = 'Tin không còn khả dụng. Dùng /jobs, /saved hoặc /applied để cập nhật.'
ERROR = 'Không đọc được kết quả. Vui lòng thử lại sau.'
ACTION_ERROR = 'Không thể cập nhật trạng thái do lỗi dữ liệu. Vui lòng thử lại sau.'
BUSY = 'Đang xử lý yêu cầu trước đó, vui lòng chờ.'
APPLIED_PROTECTED = 'Công việc này đã được đánh dấu ứng tuyển, không thể thay đổi trạng thái.'
EMPTY_SAVED = '⭐ Bạn chưa lưu công việc nào.'
EMPTY_APPLIED = '✅ Bạn chưa đánh dấu ứng tuyển công việc nào.'
NO_JD = 'Tin này chưa có nội dung JD chi tiết.'


def format_applied_at(value) -> str:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return '—'
        try:
            dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
        except ValueError:
            return escape(text, quote=False)
    elif isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        return f'{value:%d/%m/%Y}'
    else:
        return '—'
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(VN_TZ)
    return f'{local:%d/%m/%Y %H:%M} (GMT+7)'


def summary(collected, count, highest, partial):
    total = collected if collected is not None else 'chưa có thống kê lượt chạy'
    score = f'{highest:g}/10' if highest is not None else '—'
    text = ('🤖 <b>AI JOB HUNTER</b>\n📍 Hà Nội\n🎯 AI / Machine Learning\n🎓 Intern &amp; Fresher\n\n'
            f'🔍 Đã thu thập: {total}\n✅ Phù hợp: {count}\n⭐ Điểm cao nhất: {score}')
    if partial:
        text += '\n⚠️ Kết quả chưa đầy đủ.'
    if not count:
        text += '\nChưa có tin phù hợp đã lưu để hiển thị.'
    return text


def _text(value, limit):
    text = ' '.join((value or '—').split())
    return escape(text if len(text) <= limit else text[:limit - 1] + '…', quote=False)


def _heading(mode, index, count):
    if mode == 'saved':
        return f'<b>⭐ Công việc đã lưu {index + 1}/{count}</b>'
    if mode == 'applied':
        return f'<b>✅ Lịch sử ứng tuyển {index + 1}/{count}</b>'
    return f'<b>Công việc {index + 1}/{count}</b>'


def listing(job, row, index, count, *, mode='jobs'):
    lines = [
        _heading(mode, index, count),
        '',
        f'💼 <b>{_text(job.title, 160)}</b>',
        f'🏢 {_text(job.company, 120)}',
        f'📍 {_text(job.location, 96)}',
    ]
    if job.salary:
        lines.append(f'💰 {_text(job.salary, 96)}')
    if job.posted_at:
        lines.append(f'🕒 {job.posted_at:%d/%m/%Y}')
    lines.append(f'🌐 {escape(job.source, quote=False)}')
    score = row.get('ai_score')
    if type(score) in (float, int):
        lines.append(f'⭐ Matching Score: {score:g}/10')
    status = row.get('user_status')
    if status == 'saved':
        lines.append('📌 Trạng thái: ⭐ Đã lưu')
    elif status == 'applied':
        lines.append(f'📅 Ngày ứng tuyển: {format_applied_at(row.get("applied_at"))}')

    details = []
    reason = row.get('ai_reason')
    if isinstance(reason, str) and reason.strip():
        details.append(f'✅ Lý do phù hợp: {_text(reason, 440)}')
    matched = row.get('matched_skills')
    if isinstance(matched, list):
        details.append(f'🧩 Kỹ năng phù hợp: {_text(", ".join(s for s in matched if isinstance(s, str)), 320)}')
    missing = row.get('missing_skills')
    if isinstance(missing, list):
        details.append(f'⚠️ Kỹ năng còn thiếu: {_text(", ".join(s for s in missing if isinstance(s, str)), 320)}')
    if details:
        lines.append('')
        lines.extend(details)
    return '\n'.join(lines)


def confirm_apply(job):
    return (
        '<b>✅ Xác nhận ứng tuyển</b>\n\n'
        f'💼 <b>{_text(job.title, 160)}</b>\n'
        f'🏢 {_text(job.company, 120)}\n\n'
        'Bạn đã nộp hồ sơ cho công việc này chưa?'
    )


def applied_confirmed(job, applied_at, remaining, mode):
    text = (
        '<b>✅ Đã đánh dấu ứng tuyển</b>\n\n'
        f'💼 <b>{_text(job.title, 160)}</b>\n'
        f'🏢 {_text(job.company, 120)}\n'
        f'📅 Thời gian ứng tuyển: <b>{format_applied_at(applied_at)}</b>\n\n'
        'Công việc đã được lưu vào /applied và sẽ không được đề xuất lại.'
    )
    if not remaining:
        tail = 'danh sách đã lưu' if mode == 'saved' else 'danh sách hiện tại'
        text += f'\nKhông còn công việc nào trong {tail}.'
    return text


def empty_list(mode):
    if mode == 'saved':
        return '⭐ Không còn công việc nào trong danh sách đã lưu.'
    if mode == 'applied':
        return EMPTY_APPLIED
    return 'Không còn công việc nào trong danh sách hiện tại.'


def stats(counts, threshold):
    return (
        '📊 <b>THỐNG KÊ TÌM VIỆC</b>\n\n'
        f'🗄️ Tổng công việc trong database: <b>{counts["total"]}</b>\n'
        f'✅ Đạt điều kiện matching (≥ {threshold:g}/10): <b>{counts["qualified"]}</b>\n'
        f'📬 Đã thông báo thành công: <b>{counts["notified"]}</b>\n'
        f'⭐ Yêu thích (đã lưu): <b>{counts["saved"]}</b>\n'
        f'📝 Đã ứng tuyển: <b>{counts["applied"]}</b>\n'
        f'❌ Đã bỏ qua: <b>{counts["skipped"]}</b>'
    )


def description(job, part):
    # Cut before escaping. Even 1,800 non-BMP characters fit Telegram's 4,096 UTF-16 units.
    content = job.description or ''
    if not content:
        return f'<b>🔍 Chi tiết JD</b>\n\n{NO_JD}', 0
    size = 1800
    pages = (len(content) + size - 1) // size
    body = content[part * size:(part + 1) * size]
    return f'<b>🔍 Chi tiết JD · {part + 1}/{pages}</b>\n\n{escape(body, quote=False)}', pages
