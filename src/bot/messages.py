from datetime import date, datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.ai.application_assistant import ApplicationEmail, CoverLetter, CVSuggestions, GeneratedContent


try:
    VN_TZ = ZoneInfo('Asia/Ho_Chi_Minh')
except ZoneInfoNotFoundError:
    VN_TZ = timezone(timedelta(hours=7))


HELP = (
    '🤖 AI JOB HUNTER\n\n'
    '/jobs — Xem kết quả tìm việc đã lưu.\n'
    '/saved — Xem công việc đã lưu.\n'
    '/applied — Xem lịch sử đã ứng tuyển.\n'
    '/stats — Xem thống kê tìm việc.\n'
    '/search — Chủ động tìm việc mới ngay (khi đã bật quyền dịch vụ).\n'
    '/status — Xem trạng thái bot, scheduler và các nguồn tuyển dụng.\n'
    '/help — Hướng dẫn sử dụng.\n'
    '/start — Bắt đầu.\n\n'
    'Dùng ◀️ và ▶️ để chuyển trang. Mở liên kết không tự ứng tuyển.\n'
    'Dùng ✍️ AI hỗ trợ ứng tuyển trên từng công việc để tạo thư, email hoặc gợi ý CV theo yêu cầu.'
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
CACHE_EXPIRED = 'Nội dung không còn trong bộ nhớ đệm. Hãy chọn chức năng để tạo lại.'
SEARCH_DISABLED = (
    'Chức năng /search đang tắt. Khởi động bot với cờ --confirm-services '
    'khi bạn đồng ý chạy tìm việc thật (collector, Gemini và Supabase).'
)
SEARCH_BUSY = '⏳ Đang có một lượt tìm kiếm chạy (scheduler, /search hoặc CLI). Dùng /status để theo dõi.'
SEARCH_STARTED = (
    '🔍 <b>Đang tìm kiếm công việc mới...</b>\n'
    'Hệ thống đang thu thập từ các nguồn đã bật, chấm điểm Gemini và lưu Supabase.\n'
    'Bạn vẫn có thể dùng các lệnh khác trong lúc chờ.'
)
DB_MARK_WARN = (
    '⚠️ Đã gửi thông báo công việc mới, nhưng tạm thời chưa ghi được notified_at vào Supabase. '
    'Hệ thống đã lưu danh sách chờ cục bộ và sẽ tự đồng bộ lại khi database kết nối lại.'
)

SOURCE_ORDER = ('ITviec', 'Glints', 'CareerLink', 'JobsGO')
SOURCE_STATUS_LABELS = {
    'ok': '✅ Hoạt động bình thường',
    'empty': 'ℹ️ Không có tin mới',
    'partial': '⚠️ Một phần (hết ngân sách request hoặc bị dừng sớm)',
    'error': '❌ Lỗi truy cập',
    'disabled': '⏸️ Đang tắt',
}
RUN_STATUS_LABELS = {
    'success': '✅ Thành công',
    'partial': '⚠️ Một phần (partial)',
    'failed': '❌ Thất bại',
}

KIND_LABELS = {
    'cover_letter': '📝 Cover Letter',
    'email': '📧 Email ứng tuyển',
    'cv_suggestions': '📄 Gợi ý điều chỉnh CV',
}
LANG_LABELS = {
    'vi': '🇻🇳 Tiếng Việt',
    'en': '🇬🇧 English',
}


def format_vn_time(value) -> str:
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


format_applied_at = format_vn_time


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


def assistant_menu(job):
    return (
        '🤖 <b>AI APPLICATION ASSISTANT</b>\n\n'
        f'💼 <b>{_text(job.title, 160)}</b>\n'
        f'🏢 {_text(job.company, 120)}\n\n'
        'Bạn muốn tôi hỗ trợ điều gì?'
    )


def assistant_language(job, kind):
    return (
        '🤖 <b>AI APPLICATION ASSISTANT</b>\n\n'
        f'💼 <b>{_text(job.title, 160)}</b>\n'
        f'🏢 {_text(job.company, 120)}\n'
        f'🎯 Chức năng: <b>{KIND_LABELS[kind]}</b>\n\n'
        'Chọn ngôn ngữ nội dung:'
    )


def assistant_loading(job, kind, language):
    return (
        '⏳ <b>Đang tạo nội dung bằng AI...</b>\n\n'
        f'💼 <b>{_text(job.title, 160)}</b>\n'
        f'🏢 {_text(job.company, 120)}\n'
        f'🎯 {KIND_LABELS[kind]} · {LANG_LABELS[language]}\n\n'
        'Vui lòng chờ trong giây lát.'
    )


def assistant_error(job, reason):
    return (
        '⚠️ <b>Không thể tạo nội dung ứng tuyển</b>\n\n'
        f'💼 <b>{_text(job.title, 160)}</b>\n'
        f'🏢 {_text(job.company, 120)}\n\n'
        f'{escape(reason, quote=False)}'
    )


def _split_chunks(text: str, limit: int = 1600) -> list[str]:
    text = text.strip()
    if not text:
        return ['—']
    chunks = []
    remaining = text
    while len(remaining) > limit:
        cut = remaining.rfind('\n', 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind(' ', 0, limit)
        if cut < limit // 3:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _plain_body(generated: GeneratedContent) -> str:
    result = generated.result
    if isinstance(result, CoverLetter):
        return result.content
    if isinstance(result, ApplicationEmail):
        return f'Email Subject:\n{result.subject}\n\nEmail Body:\n{result.body}'
    if isinstance(result, CVSuggestions):
        sections = []
        if result.skills_to_highlight:
            items = '\n'.join(f'• {item}' for item in result.skills_to_highlight)
            sections.append(f'1. Kỹ năng đã có nên nhấn mạnh:\n{items}')
        if result.priority_projects:
            items = '\n'.join(f'• {item}' for item in result.priority_projects)
            sections.append(f'2. Dự án thực tế nên đưa lên đầu:\n{items}')
        if result.bullet_rewrites:
            items = '\n'.join(
                f'• [{b.project_or_section}]\n  Hiện có: {b.current_evidence}\n  Gợi ý: {b.suggested_bullet}'
                for b in result.bullet_rewrites
            )
            sections.append(f'3. Gợi ý viết lại bullet points (từ dữ liệu thật):\n{items}')
        if result.missing_skills:
            items = '\n'.join(f'• {item}' for item in result.missing_skills)
            sections.append(f'4. Kỹ năng còn thiếu (cần học thêm — không ghi như đã có):\n{items}')
        if result.ats_keywords:
            sections.append(f'5. Từ khóa ATS phù hợp với hồ sơ:\n{", ".join(result.ats_keywords)}')
        return '\n\n'.join(sections)
    return ''


def assistant_result_pages(job, generated: GeneratedContent) -> list[str]:
    body_chunks = _split_chunks(_plain_body(generated), limit=1600)
    total = len(body_chunks)
    source_note = ' · 💾 Bộ nhớ đệm' if generated.from_cache else ''
    pages = []
    for idx, chunk in enumerate(body_chunks):
        page_label = f' · {idx + 1}/{total}' if total > 1 else ''
        header = (
            f'<b>{KIND_LABELS[generated.kind]}</b> · {LANG_LABELS[generated.language]}{page_label}{source_note}\n'
            f'💼 <b>{_text(job.title, 140)}</b> · 🏢 {_text(job.company, 100)}\n\n'
        )
        pages.append(header + escape(chunk, quote=False))
    return pages


def assistant_copyable_chunks(generated: GeneratedContent) -> list[str]:
    """Copy-friendly HTML messages sent only when the owner explicitly requests them."""
    result = generated.result
    if isinstance(result, ApplicationEmail):
        chunks = [f'<b>📧 Email Subject</b>\n<pre>{escape(result.subject, quote=False)}</pre>']
        for idx, part in enumerate(_split_chunks(result.body, limit=1600)):
            label = f'<b>📧 Email Body ({idx + 1})</b>' if idx else '<b>📧 Email Body</b>'
            chunks.append(f'{label}\n<pre>{escape(part, quote=False)}</pre>')
        return chunks
    title = KIND_LABELS[generated.kind]
    parts = _split_chunks(_plain_body(generated), limit=1600)
    total = len(parts)
    chunks = []
    for idx, part in enumerate(parts):
        suffix = f' ({idx + 1}/{total})' if total > 1 else ''
        chunks.append(f'<b>{title}{suffix}</b>\n<pre>{escape(part, quote=False)}</pre>')
    return chunks


def _source_lines(sources: dict | None) -> str:
    mapping = sources if isinstance(sources, dict) else {}
    lines = []
    for name in SOURCE_ORDER:
        raw = mapping.get(name)
        label = SOURCE_STATUS_LABELS.get(raw, '—')
        lines.append(f'{name}: {label}')
    return '\n'.join(lines)


def auto_digest(*, run_at, collected, scored, new_count, highest, sources, status):
    total = collected if collected is not None else '—'
    evaluated = scored if scored is not None else '—'
    score_text = f'{highest:g}/10' if highest is not None else '—'
    text = (
        '🤖 <b>AI JOB HUNTER</b>\n\n'
        f'📅 Thời gian tìm kiếm: {format_vn_time(run_at)}\n'
        '📍 Hà Nội\n'
        '🎯 AI / Machine Learning\n'
        '🎓 Intern &amp; Fresher\n\n'
        f'🔍 Đã thu thập: {total}\n'
        f'🧠 Đã đánh giá: {evaluated}\n'
        f'✅ Công việc mới phù hợp: {new_count}\n'
        f'⭐ Điểm cao nhất: {score_text}\n\n'
        '<b>Trạng thái từng nguồn:</b>\n'
        f'{_source_lines(sources)}'
    )
    if status == 'partial':
        text += '\n\n⚠️ Lượt chạy chưa đầy đủ (partial): một số nguồn lỗi, bị dừng sớm hoặc còn tin chờ chấm.'
    return text


def search_result_summary(outcome):
    if outcome.status == 'busy':
        return SEARCH_BUSY
    if outcome.status in ('failed', 'error'):
        reason = escape(outcome.error or 'Lượt tìm kiếm thất bại.', quote=False)
        text = f'❌ <b>Tìm kiếm thất bại</b>\n\nLý do: {reason}'
        if outcome.sources:
            text += f'\n\n<b>Trạng thái từng nguồn:</b>\n{_source_lines(outcome.sources)}'
        if outcome.next_run_at:
            text += f'\n\n⏭️ Lần chạy tự động tiếp theo: {format_vn_time(outcome.next_run_at)}'
        return text
    if outcome.new_count == 0:
        text = (
            '🤖 <b>AI JOB HUNTER — KẾT QUẢ /search</b>\n\n'
            f'📅 Thời gian: {format_vn_time(outcome.run_at)}\n'
            f'🔍 Đã thu thập: {outcome.stats.get("Collected", 0)}\n'
            f'🧠 Đã đánh giá: {outcome.stats.get("Scored", 0)}\n'
            '✅ Công việc mới phù hợp: 0\n\n'
            '<b>Trạng thái từng nguồn:</b>\n'
            f'{_source_lines(outcome.sources)}\n\n'
            'Không có công việc mới phù hợp chưa thông báo.'
        )
        if outcome.status == 'partial':
            text += '\n⚠️ Kết quả chưa đầy đủ (partial).'
        return text
    if outcome.notify_status == 'failed':
        return (
            f'⚠️ Đã tìm thấy <b>{outcome.new_count}</b> công việc mới phù hợp nhưng gửi bản tin Telegram thất bại. '
            'Các tin vẫn ở trạng thái chưa thông báo và sẽ được gửi lại mà không gọi lại Gemini.'
        )
    if outcome.notify_status == 'db_mark_failed':
        return DB_MARK_WARN
    return f'✅ Hoàn tất tìm kiếm: đã gửi bản tin gồm <b>{outcome.new_count}</b> công việc mới phù hợp bên dưới.'


def scheduler_error(outcome):
    reason = escape(outcome.error or 'Không hoàn tất được lượt tìm kiếm định kỳ.', quote=False)
    text = f'⚠️ <b>Lượt tìm kiếm tự động gặp lỗi</b>\n\nLý do: {reason}'
    if outcome.next_run_at:
        text += f'\n⏭️ Lần thử/chạy tiếp theo: {format_vn_time(outcome.next_run_at)}'
    return text


def status_report(*, scheduler_enabled: bool, allow_services: bool, interval_hours,
                  score_limit: int, active_sources: list[str], is_running: bool,
                  state: dict | None, queue: dict[str, int] | None,
                  migration_missing: bool = False):
    sched_text = (
        f'✅ Đang bật (mỗi {interval_hours:g} giờ, giới hạn {score_limit} tin AI/lượt)'
        if scheduler_enabled else '⏸️ Đang tắt (chạy --schedule --confirm-services để bật)'
    )
    service_text = '✅ Đã cấp phép (--confirm-services)' if allow_services else '🔒 Đang tắt'
    sources_text = ', '.join(active_sources) if active_sources else 'Không có nguồn nào bật'
    last_run = format_vn_time(state.get('last_run_at')) if state else 'Chưa có'
    last_status = RUN_STATUS_LABELS.get((state or {}).get('last_run_status'), '—')
    last_success = format_vn_time(state.get('last_success_at')) if state else 'Chưa có'
    next_run = (
        format_vn_time(state.get('next_run_at'))
        if scheduler_enabled and state and state.get('next_run_at')
        else ('Chạy bù khi đến lượt' if scheduler_enabled else 'Chưa bật')
    )
    last_new = (state or {}).get('last_stats', {}).get('Qualified', '—')
    p_score = queue['pending_score'] if queue else '—'
    p_notify = queue['pending_notify'] if queue else '—'
    lines = [
        '📊 <b>TRẠNG THÁI HỆ THỐNG</b>',
        '',
        '🤖 Bot Telegram: ✅ Đang hoạt động (polling)',
        f'🔐 Quyền dịch vụ thật: {service_text}',
        f'⏰ Scheduler: {sched_text}',
        f'🔄 Đang tìm việc: {"Có" if is_running else "Không"}',
        f'🌐 Nguồn đang bật: {escape(sources_text, quote=False)}',
        '',
        f'🕒 Lần chạy gần nhất: {last_run} ({last_status})',
        f'✅ Thành công gần nhất: {last_success}',
        f'⏭️ Chạy tự động tiếp theo: {next_run}',
        f'🆕 Job mới đạt chuẩn (lần gần nhất): {last_new}',
        f'⏳ Chờ chấm AI: {p_score} · Chờ gửi thông báo: {p_notify}',
    ]
    if state and state.get('last_sources'):
        lines.extend(['', '<b>Trạng thái từng nguồn (lần gần nhất):</b>', _source_lines(state['last_sources'])])
    if state and state.get('last_run_status') == 'failed' and state.get('last_run_error'):
        lines.append(f'\n⚠️ Lỗi gần nhất: {escape(str(state["last_run_error"]), quote=False)}')
    if migration_missing:
        lines.append('\n⚠️ Chưa có bảng job_hunter.scheduler_state — hãy chạy sql/migrations/002_scheduler_state.sql.')
    return '\n'.join(lines)
