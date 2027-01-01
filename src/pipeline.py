"""One job search run. Never sends notifications."""

import json
from collections import Counter
from dataclasses import dataclass, field, fields
from datetime import date, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from src import database
from src.ai.job_matcher import Match, match_jobs
from src.ai.resume_parser import profile_path, validate_profile
from src.collectors.careerlink import search_careerlink
from src.collectors.common import CollectionReport, collection_hint, prepare_jobs
from src.collectors.glints import search_glints
from src.collectors.itviec import search_itviec
from src.collectors.jobsgo import search_jobsgo
from src.collectors.topdev import search_topdev
from src.filters import Reason, check_description, filter_jobs
from src.models import Job, load_jobs, parse_job
from src.parsers.posting import source_job


FIXTURES = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures'
METRICS = ('Collected', 'Duplicates', 'Filtered', 'Missing Data', 'Scored', 'Failed', 'Qualified', 'Pending')


@dataclass
class PipelineResult:
    ready: list[tuple[Job, Match]] = field(default_factory=list)
    pending: dict[str, str] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    stats: Counter = field(default_factory=Counter)

    @property
    def available(self) -> bool:
        return any(status in ('ok', 'empty', 'partial') for status in self.sources.values())


class MockDatabase:
    def __init__(self):
        self.rows = {}

    def get_job(self, job_id):
        return self.rows.get(job_id)

    def list_pending_jobs(self, since, today):
        return [row for row in self.rows.values() if row['ready_for_scoring']
                and not (row.get('scored_at') or row.get('user_status') or row.get('notified_at'))
                and since <= row['posted_at'] <= today]

    def upsert_job(self, job, *, ready_for_scoring):
        row = self.rows.setdefault(job.job_id, {'job_id': job.job_id})
        row.update(vars(job), ready_for_scoring=ready_for_scoring)
        return row

    def update_pending(self, job_id, *, retry):
        row = self.rows.pop(job_id)
        row['ready_for_scoring'] = retry
        self.rows[job_id] = row

    def save_ai_result(self, job_id, score, reason, **details):
        self.rows[job_id].update(details, ai_score=score, ai_reason=reason, scored_at=True)
        return True


def _mock_generate(instruction, contents, schema):
    scores = {'itviec:101': 6.5, 'topdev:101': 8.5, 'itviec:nlp-03': 6.4, 'topdev:CV-004': 9}
    rows = []
    for job in json.loads(contents)['jobs']:
        key = job['job_id']
        rows.append(dict(job_id=key, score=scores.get(key, 7), eligible=key != 'topdev:CV-004',
                         reason='Điểm mô phỏng', matched_skills=[], missing_skills=[],
                         experience_match='Mô phỏng', education_match='Mô phỏng', hard_requirement_issues=[]))
    return json.dumps(rows)


def save_summary(result: PipelineResult) -> None:
    """Keep only counts and IDs; /jobs always reads the actual postings from Supabase."""
    directory = profile_path().parent
    directory.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=directory, mode='w', encoding='utf-8', delete_on_close=False) as tmp:
        json.dump({'collected': result.stats['Collected'], 'ids': [j.job_id for j, _ in result.ready],
                   'partial': any(s != 'ok' and s != 'empty' for s in result.sources.values())
                              or bool(result.pending)}, tmp)
        tmp.close()
        Path(tmp.name).replace(directory / 'latest_search.json')


def stored_job(row, *, mock: bool = False) -> Job:
    data = {f.name: row.get(f.name) for f in fields(Job)}
    if isinstance(data['posted_at'], date):
        data['posted_at'] = data['posted_at'].isoformat()
    job = parse_job(data) if mock else source_job(data, row['source'])
    if job.job_id != row['job_id']:
        raise ValueError('Mã tin không khớp')
    return job


def run_pipeline(config: dict, *, today: date | None = None, limit: int = 30,
                 mock: bool = False, confirm_services: bool = False) -> PipelineResult:
    if type(limit) is not int or limit < 1:
        raise ValueError('--limit phải là số nguyên dương')
    result = PipelineResult()
    stats = result.stats
    today = today or (date(2026, 5, 12) if mock else date.today())
    print(f"[1] Cấu hình: {today} | ngưỡng {config['score_threshold']} | giới hạn chấm mới {limit}")
    active = {}
    sources = (
        (('ITviec', search_itviec), ('TopDev', search_topdev)) if mock else
        (('ITviec', search_itviec), ('Glints', search_glints),
         ('CareerLink', search_careerlink), ('JobsGO', search_jobsgo))
    )
    for name, search in sources:
        options = config.get(name.casefold())
        if mock or isinstance(options, dict) and options.get('access_approved') is True:
            active[name] = search
        else:
            result.sources[name] = 'disabled'
            print(f'{name}: HTTP pending — đang tắt, chưa xác nhận quyền thu thập tự động.')
    if not active:
        print('Chưa tìm kiếm: không có nguồn được bật. Không đọc hồ sơ hoặc gọi dịch vụ.')
        print(' / '.join(f'{key}: —' for key in METRICS))
        return result
    if not mock and not confirm_services:
        raise ValueError('Cần --confirm-services để truy cập nguồn đã duyệt, Supabase và gửi hồ sơ/JD tới Gemini.')

    db = MockDatabase() if mock else database
    path = FIXTURES / 'mock_profile.json' if mock else profile_path()
    profile = validate_profile(path.read_bytes())
    print('[2] Hồ sơ hợp lệ.' + (' MOCK: tin, hồ sơ, Gemini và database đều ngoại tuyến.' if mock else ''))
    fixtures = load_jobs(FIXTURES / 'mock_jobs.json') if mock else []
    print('[3] Thu thập → chuẩn hóa → loại trùng → lọc sơ bộ → lịch sử → kiểm tra JD')
    fresh = []
    rejected = set()
    for name, search in active.items():
        report = CollectionReport()
        counts = report.counts
        try:
            if mock:
                jobs = prepare_jobs([j for j in fixtures if j.source == name], config, today, db.get_job, report)
            else:
                jobs = search(config, today=today, history=db.get_job, report=report)
        except (ValueError, RuntimeError, OSError) as exc:
            result.sources[name] = 'error'
            print(f'{name}: {collection_hint(exc)} Kết quả chưa xác định.')
            if counts['Collected']:
                print(report.diagnostics())
            continue
        finally:
            stats.update(counts)
            rejected.update(report.rejected)
        fresh.extend(jobs)
        status = 'partial' if counts['Partial'] else 'ok' if counts['Collected'] else 'empty'
        result.sources[name] = status
        label = {'partial': 'partial — chưa đầy đủ', 'ok': 'thành công', 'empty': 'không có kết quả'}[status]
        print(f'{name}: {label} | {report.diagnostics()}')
    if not result.available:
        print('Không nguồn nào hoàn tất tìm kiếm; chưa thể kết luận số tin phù hợp.')
        print(' / '.join(f"{key}: {stats.get(key, '—')}" for key in METRICS))
        return result
    print(f"[4] Đã xử lý trước đây: {stats['History']} | JD tải bổ sung: {stats['Details']}")

    # Queue before limiting Gemini so a failed run never consumes an unscored job.
    print(f'[5] Lưu {len(fresh)} tin đủ JD và kiểm tra lại hàng đợi')
    for job in fresh:
        db.upsert_job(job, ready_for_scoring=True)
    waiting = {}
    since = today - timedelta(days=config['max_age_days'])
    for row in db.list_pending_jobs(since, today):
        if row['source'] not in active:
            continue
        if row['job_id'] in rejected:
            db.update_pending(row['job_id'], retry=False)
            continue
        try:
            job = stored_job(row, mock=mock)
        except ValueError:
            stats['Missing Data'] += 1
            continue
        checked = check_description(filter_jobs([job], config, today=today)[0])
        if checked.reason == Reason.PASSED:
            waiting[job.job_id] = job
    print(f'[6] Gemini Matching: {len(waiting)} tin | kiểm tra eligible, ngưỡng điểm và xếp giảm dần')
    options = dict(generate=_mock_generate, cache_dir=None) if mock else {}
    matches = match_jobs(list(waiting.values()), profile, config, today=today, limit=limit, **options)
    result.pending.update(matches.pending)
    for job_id in matches.failed:
        db.update_pending(job_id, retry=True)
    stats['Attempted'] = matches.attempted
    stats['Failed'] = len(matches.failed)
    stats['Scored'] = len(matches.scored)
    saved = set()
    for match in matches.scored:
        if db.save_ai_result(**match.model_dump()):
            saved.add(match.job_id)
    result.ready = [(waiting[m.job_id], m) for m in matches.qualified if m.job_id in saved]
    stats['Qualified'] = len(result.ready)
    stats['Pending'] = len(result.pending)
    print(f'[7] Đã lưu {len(saved)} kết quả. Chưa gửi Telegram, chưa đánh dấu notified.')
    print(' / '.join(f'{key}: {stats[key]}' for key in METRICS))
    return result
