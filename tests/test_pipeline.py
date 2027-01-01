import json
import sys
from dataclasses import replace
from datetime import date

import pytest

import main
from src import database, pipeline
from src.ai import gemini
from src.collectors.common import Client
from src.filters import load_config


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail('Không được truy cập mạng, Gemini hay PostgreSQL thật')

    monkeypatch.setattr('socket.getaddrinfo', deny)
    monkeypatch.setattr('socket.socket.connect', deny)
    monkeypatch.setattr(database, '_connect', deny)
    monkeypatch.setattr(gemini, 'generate_json', deny)
    monkeypatch.setattr(pipeline, 'profile_path', deny)
    monkeypatch.setattr(database, 'mark_notified', deny)


def test_cli_offline_end_to_end(monkeypatch, capsys):
    db = pipeline.MockDatabase()
    monkeypatch.setattr(pipeline, 'MockDatabase', lambda: db)
    monkeypatch.setattr(sys, 'argv', ['main.py', 'run', '--mock'])
    assert main.main() == 0
    output = capsys.readouterr().out
    assert 'Collected: 18 / Duplicates: 1 / Filtered: 8 / Missing Data: 2' in output
    assert 'Scored: 7 / Failed: 0 / Qualified: 5 / Pending: 0' in output
    assert [line.split(' | ')[0] for line in output.splitlines() if '/10 |' in line] == [
        '8.5/10', '7/10', '7/10', '7/10', '6.5/10']
    assert 'topdev:CV-004' not in output and 'itviec:nlp-03' not in output
    assert db.rows['topdev:CV-004']['eligible'] is False
    assert len(db.rows) == 7 and not any(row.get('notified_at') for row in db.rows.values())


def test_cli_all_scores_failed_is_not_an_empty_search(monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['main.py', 'run', '--mock'])
    monkeypatch.setattr(pipeline, '_mock_generate', lambda *args: '[]')
    assert main.main() == 1
    assert 'Scored: 0 / Failed: 7 / Qualified: 0 / Pending: 7' in capsys.readouterr().out
    monkeypatch.setattr(pipeline, 'load_jobs', lambda path: [])
    assert main.main() == 0


def test_cached_result_cannot_mask_failed_new_scores(monkeypatch, tmp_path, capsys):
    match = pipeline.match_jobs

    def with_cache(*args, **kwargs):
        kwargs['cache_dir'] = tmp_path
        return match(*args, **kwargs)

    monkeypatch.setattr(pipeline, 'match_jobs', with_cache)
    monkeypatch.setattr(sys, 'argv', ['main.py', 'run', '--mock', '--limit', '1'])
    assert main.main() == 0
    monkeypatch.setattr(pipeline, '_mock_generate', lambda *args: '[]')
    assert main.main() == 1
    output = capsys.readouterr()
    assert 'Scored: 1 / Failed: 1 / Qualified: 1 / Pending: 6' in output.out
    assert 'toàn bộ lượt chấm mới thất bại' in output.err


def test_cli_disabled_not_empty(monkeypatch, capsys):
    config = load_config()
    for key in ('itviec', 'glints', 'careerlink', 'jobsgo'):
        config[key] = config[key] | {'access_approved': False}
    monkeypatch.setattr(main, 'load_config', lambda: config)
    monkeypatch.setattr(sys, 'argv', ['main.py', 'run', '--limit', '5'])
    assert main.main() == 1
    out = capsys.readouterr().out
    for name in ('ITviec', 'Glints', 'CareerLink', 'JobsGO'):
        assert f'{name}: HTTP pending' in out
    assert 'không có kết quả' not in out and 'Qualified: 0' not in out


def test_requires_consent_before_reading_profile():
    config = load_config()
    config['itviec']['access_approved'] = True
    with pytest.raises(ValueError, match='confirm-services'):
        pipeline.run_pipeline(config)
    with pytest.raises(ValueError, match='limit'):
        pipeline.run_pipeline(config, mock=True, limit=0)


def test_retry_failures_and_budget_even_when_listings_disappear(monkeypatch):
    db = pipeline.MockDatabase()
    monkeypatch.setattr(pipeline, 'MockDatabase', lambda: db)
    config = load_config() | {'score_threshold': 8}
    with monkeypatch.context() as patch:
        patch.setattr(pipeline, '_mock_generate', lambda *args: '[]')
        first = pipeline.run_pipeline(config, mock=True, limit=2)
    assert first.stats['Failed'] == 2 and first.stats['Pending'] == 7
    assert not first.ready and len(db.rows) == 7
    assert all('ai_score' not in row for row in db.rows.values())
    monkeypatch.setattr(pipeline, 'load_jobs', lambda path: [])
    second = pipeline.run_pipeline(config, mock=True)
    assert second.stats['Scored'] == 7 and not second.pending
    assert [(j.job_id, m.score) for j, m in second.ready] == [('topdev:101', 8.5)]
    assert not pipeline.run_pipeline(config, mock=True).ready


@pytest.mark.parametrize('change', [{'description': None}, {'description': 'Đoạn giới thiệu…'}, {'url': None}])
def test_incomplete_refresh_blocks_old_jd_until_valid_again(monkeypatch, change):
    db = pipeline.MockDatabase()
    monkeypatch.setattr(pipeline, 'MockDatabase', lambda: db)
    config = load_config()
    original = pipeline.load_jobs(main.MOCK_JOBS)[0]
    db.upsert_job(original, ready_for_scoring=True)
    jobs = [replace(original, **change)]
    monkeypatch.setattr(pipeline, 'load_jobs', lambda path: jobs)
    with monkeypatch.context() as patch:
        patch.setattr(pipeline, '_mock_generate', lambda *args: pytest.fail('Không được chấm JD cũ'))
        result = pipeline.run_pipeline(config, mock=True)
        assert result.stats['Missing Data'] == 1 and not result.ready
        assert db.rows[original.job_id]['description'] == original.description
        jobs.clear()
        assert not pipeline.run_pipeline(config, mock=True).ready
    jobs.append(original)
    assert pipeline.run_pipeline(config, mock=True).ready[0][0] == original


def test_pending_cannot_override_new_rejection_or_user_choice(monkeypatch):
    db = pipeline.MockDatabase()
    monkeypatch.setattr(pipeline, 'MockDatabase', lambda: db)
    config = load_config()
    base = pipeline.load_jobs(main.MOCK_JOBS)[0]
    jobs = [replace(base, source_job_id=key) for key in 'abcdef']
    monkeypatch.setattr(pipeline, 'load_jobs', lambda path: jobs)
    with monkeypatch.context() as patch:
        patch.setattr(pipeline, '_mock_generate', lambda *args: '[]')
        pipeline.run_pipeline(config, mock=True, limit=1)
    for key, status in zip('bcd', ('saved', 'skipped', 'applied')):
        db.rows['itviec:' + key]['user_status'] = status
    jobs[4] = replace(jobs[4], title='Senior AI Engineer')
    second = pipeline.run_pipeline(config, mock=True, limit=1)
    assert [job.job_id for job, _ in second.ready] == ['itviec:f']
    assert list(second.pending) == ['itviec:a']
    jobs.clear()
    third = pipeline.run_pipeline(config, mock=True)
    assert [job.job_id for job, _ in third.ready] == ['itviec:a']
    assert third.sources == {'ITviec': 'empty', 'TopDev': 'empty'}
    assert all('ai_score' not in db.rows['itviec:' + key] for key in 'bcde')


@pytest.mark.parametrize('stop_at', ['/viec-lam-it/b', '/viec-lam-it/nlp'])
def test_access_denied_stops_source_but_keeps_first_detail(monkeypatch, stop_at):
    config = load_config() | {'search_keywords': ['AI', 'NLP', 'LLM']}
    config['itviec']['access_approved'] = True
    calls = []

    def get(client, target, content_type):
        calls.append(target)
        if target == '/robots.txt':
            return 'User-agent: *\nAllow: /'
        if target == '/viec-lam-it/ai':
            return ''.join(f"""<article data-search--job-selection-job-slug-value='{key}'>
                <h3 data-search--job-selection-target='jobTitle'><a href='/viec-lam-it/{key}'>AI Intern</a></h3>
                <span data-job-location='Hanoi'>Hanoi</span></article>""" for key in ('abc' if stop_at.endswith('/b') else 'a'))
        if target == stop_at:
            return '<title>Access Denied</title>'
        assert target == '/viec-lam-it/a'
        posting = {'@type': 'JobPosting', 'identifier': 'a', 'datePosted': '2026-05-10',
                   'description': 'Dùng Python để huấn luyện mô hình phân loại ảnh.'}
        return f'<script type="application/ld+json">{json.dumps(posting)}</script>'

    monkeypatch.setattr(Client, '_get', get)
    report = pipeline.CollectionReport()
    with pytest.warns(UserWarning, match='chưa đầy đủ'):
        jobs = pipeline.search_itviec(config, today=date(2026, 5, 12), report=report)
    assert [job.job_id for job in jobs] == ['itviec:a']
    assert report.counts['Partial'] == 1
    assert calls == ['/robots.txt', '/viec-lam-it/ai', '/viec-lam-it/a', stop_at]


def test_history_failure_is_not_an_http_or_parser_error(monkeypatch, capsys):
    def fail(self, job_id):
        raise RuntimeError('private diagnostics')

    monkeypatch.setattr(pipeline.MockDatabase, 'get_job', fail)
    result = pipeline.run_pipeline(load_config(), mock=True)
    out, err = capsys.readouterr()
    assert not result.available and 'Database' in out and 'Supabase' in out
    assert 'private diagnostics' not in out + err and 'không có kết quả' not in out


def test_real_collector_path_with_fake_http_and_one_timeout(monkeypatch, tmp_path, capsys):
    config = load_config() | {'search_keywords': ['AI', 'NLP']}
    config['itviec']['access_approved'] = True
    config['glints']['access_approved'] = True
    config['careerlink']['access_approved'] = False
    config['jobsgo']['access_approved'] = False
    db = pipeline.MockDatabase()
    monkeypatch.setattr(pipeline, 'database', db)
    monkeypatch.setattr(pipeline, 'profile_path', lambda: pipeline.FIXTURES / 'mock_profile.json')
    monkeypatch.setattr(gemini, 'generate_json', pipeline._mock_generate)
    match = pipeline.match_jobs
    monkeypatch.setattr(pipeline, 'match_jobs', lambda *a, **kw: match(*a, **kw, cache_dir=tmp_path))
    calls = []

    def get(client, target, content_type):
        calls.append(target)
        if client.source == 'Glints':
            raise TimeoutError('timeout')
        if target == '/robots.txt':
            return 'User-agent: *\nAllow: /'
        if target in ('/viec-lam-it/ai', '/viec-lam-it/nlp'):
            return """<article data-search--job-selection-job-slug-value='101'>
                <h3 data-search--job-selection-target='jobTitle'><a href='/viec-lam-it/101'>AI Intern</a></h3>
                <span data-job-location='Hanoi'>Hanoi</span></article>"""
        posting = {'@type': 'JobPosting', 'identifier': '101', 'datePosted': '2026-05-10',
                   'description': 'Dùng Python để huấn luyện mô hình phân loại ảnh.'}
        return f'<script type="application/ld+json">{json.dumps(posting)}</script>'

    monkeypatch.setattr(Client, '_get', get)
    result = pipeline.run_pipeline(config, today=date(2026, 5, 12), confirm_services=True)
    assert result.sources == {'ITviec': 'ok', 'Glints': 'error', 'CareerLink': 'disabled', 'JobsGO': 'disabled'}
    assert 'Glints: HTTP: hết thời gian chờ' in capsys.readouterr().out
    assert result.stats['Duplicates'] == 1 and calls.count('/viec-lam-it/101') == 1
    assert [job.job_id for job, _ in result.ready] == ['itviec:101']
    again = pipeline.run_pipeline(config, today=date(2026, 5, 12), confirm_services=True)
    assert not again.ready and calls.count('/viec-lam-it/101') == 1
