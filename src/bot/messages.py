from html import escape

HELP = ('🤖 AI JOB HUNTER\n\n/jobs — Xem kết quả tìm việc đã lưu.\n'
        '/help — Hướng dẫn sử dụng.\n/start — Bắt đầu.\n\n'
        'Dùng ◀️ và ▶️ để chuyển trang. Mở liên kết không tự ứng tuyển.')
DENIED = 'Bạn không có quyền sử dụng bot này.'
STALE = 'Nút đã hết hiệu lực. Dùng /jobs để xem lại.'
MISSING = 'Tin không còn khả dụng. Dùng /jobs để cập nhật.'
ERROR = 'Không đọc được kết quả. Vui lòng thử lại /jobs sau.'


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


def listing(job, row, index, count):
    return (f'<b>Công việc {index + 1}/{count}</b>\n\n💼 <b>{_text(job.title, 160)}</b>\n'
            f'🏢 {_text(job.company, 120)}\n📍 {_text(job.location, 96)}\n'
            + (f'💰 {_text(job.salary, 96)}\n' if job.salary else '')
            + f'🕒 {job.posted_at:%d/%m/%Y}\n🌐 {job.source}\n⭐ Matching Score: {row["ai_score"]:g}/10\n\n'
            f'✅ Lý do phù hợp: {_text(row["ai_reason"], 440)}\n'
            f'🧩 Kỹ năng phù hợp: {_text(", ".join(row["matched_skills"]), 320)}\n'
            f'⚠️ Kỹ năng còn thiếu: {_text(", ".join(row["missing_skills"]), 320)}')


def description(job, part):
    # Cut before escaping. Even 1,800 non-BMP characters fit Telegram's 4,096 UTF-16 units.
    size = 1800
    pages = (len(job.description) + size - 1) // size
    body = job.description[part * size:(part + 1) * size]
    return f'<b>🔍 Chi tiết JD · {part + 1}/{pages}</b>\n\n{escape(body, quote=False)}', pages
