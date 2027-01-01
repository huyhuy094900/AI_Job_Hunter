import asyncio
import json
import socket
import ssl
import sys
from datetime import date, datetime, timedelta, timezone
from html import unescape
from unittest.mock import Mock

import pytest
from telegram import Update
from telegram.error import Conflict, InvalidToken, NetworkError, TimedOut
from telegram.ext import Application
from telegram.request import HTTPXRequest

import main
from src import database, pipeline
from src.ai import application_assistant as assistant
from src.ai import gemini
from src.bot import handlers, messages


OWNER = {'id': 17, 'first_name': 'Demo', 'is_bot': False}
BOT = {'id': 99, 'first_name': 'Test', 'username': 'offline_bot', 'is_bot': True}
CHAT = {'type': 'private', 'id': 17}
SETTINGS = {'TELEGRAM_ENABLED': 'true', 'TELEGRAM_BOT_TOKEN': '99:fake_offline_token',
            'TELEGRAM_USER_ID': '17', 'TELEGRAM_CHAT_ID': '17'}


def row(key, score):
    return dict(source='ITviec', source_job_id=key, job_id='itviec:' + key,
                title='AI Intern <b> & Python', company='A & B', location='Hà Nội',
                description='Học cách huấn luyện mô hình xử lý văn bản tiếng Việt. ' + '<&🤖' * 1500,
                posted_at=date.today(), url='https://itviec.com/it-jobs/' + key,
                eligible=True, scored_at=True, ai_score=score, ai_reason='<i>Python</i>',
                matched_skills=['Python & ML'], missing_skills=['<SQL>'], hard_requirement_issues=[])


@pytest.fixture
def offline(monkeypatch, tmp_path):
    def deny(*a, **kw):
        pytest.fail('Không dùng mạng hoặc PostgreSQL thật')

    monkeypatch.setattr('socket.getaddrinfo', deny)
    monkeypatch.setattr('socket.socket.connect', deny)
    monkeypatch.setattr(database, '_connect', deny)
    monkeypatch.setattr(database, 'ROOT', tmp_path)
    monkeypatch.setattr(gemini, 'ROOT', tmp_path)
    monkeypatch.setattr(gemini, 'generate_json', deny)
    monkeypatch.setattr(assistant.time, 'sleep', lambda *a: None)
    monkeypatch.setattr(pipeline, 'profile_path', lambda: tmp_path / 'data/profile.json')
    monkeypatch.setattr(handlers, 'dotenv_values', lambda *a, **kw: {})
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, 'argv', ['main.py', 'bot'])


@pytest.fixture
def bot(offline, monkeypatch):
    rows = [row('b', 9), row('c', 6.5), row('a', 9)]
    records = {r['job_id']: r for r in rows}
    clock = [datetime(2026, 5, 12, 3, 15, tzinfo=timezone.utc)]

    def save_job(job_id):
        r = records.get(job_id)
        if not r or r.get('user_status') == 'applied' or r.get('applied_at'):
            return False
        r['user_status'] = 'saved'
        return True

    def unsave_job(job_id):
        r = records.get(job_id)
        if not r or r.get('user_status') != 'saved' or r.get('applied_at'):
            return False
        r['user_status'] = None
        return True

    def skip_job(job_id):
        r = records.get(job_id)
        if not r or r.get('user_status') == 'applied' or r.get('applied_at'):
            return False
        r['user_status'] = 'skipped'
        return True

    def mark_applied(job_id):
        r = records.get(job_id)
        if not r or r.get('user_status') == 'applied' or r.get('applied_at'):
            return False
        r['user_status'] = 'applied'
        r['applied_at'] = clock[0]
        clock[0] = clock[0] + timedelta(minutes=5)
        return True

    def list_saved():
        return [r for r in records.values() if r.get('user_status') == 'saved']

    def list_applied():
        applied = [r for r in records.values() if r.get('user_status') == 'applied']
        applied.sort(key=lambda r: (str(r.get('applied_at') or ''), r['job_id']), reverse=True)
        return applied

    def get_stats(threshold=6.5):
        vals = list(records.values())
        return {
            'total': len(vals),
            'qualified': sum(
                1 for r in vals if r.get('scored_at') and r.get('eligible') is True
                and type(r.get('ai_score')) in (int, float) and threshold <= r['ai_score'] <= 10
            ),
            'notified': sum(1 for r in vals if r.get('notified_at')),
            'saved': sum(1 for r in vals if r.get('user_status') == 'saved'),
            'applied': sum(1 for r in vals if r.get('user_status') == 'applied'),
            'skipped': sum(1 for r in vals if r.get('user_status') == 'skipped'),
        }

    monkeypatch.setattr(database, 'list_qualified_jobs', Mock(return_value=rows))
    monkeypatch.setattr(database, 'get_job', Mock(side_effect=records.get))
    monkeypatch.setattr(database, 'save_job', Mock(side_effect=save_job))
    monkeypatch.setattr(database, 'unsave_job', Mock(side_effect=unsave_job))
    monkeypatch.setattr(database, 'skip_job', Mock(side_effect=skip_job))
    monkeypatch.setattr(database, 'mark_applied', Mock(side_effect=mark_applied))
    monkeypatch.setattr(database, 'list_saved_jobs', Mock(side_effect=list_saved))
    monkeypatch.setattr(database, 'list_applied_jobs', Mock(side_effect=list_applied))
    monkeypatch.setattr(database, 'get_stats', Mock(side_effect=get_stats))
    calls = []
    apps = []

    async def request(self, url, method, request_data=None, **kw):
        action = url.rsplit('/', 1)[-1]
        params = request_data.parameters if request_data else {}
        if action == 'getMe':
            result = BOT
        else:
            assert action in ('sendMessage', 'editMessageText', 'answerCallbackQuery')
            calls.append((action, params))
            result = True
            if action != 'answerCallbackQuery':
                assert len(unescape(params['text']).encode('utf-16-le')) // 2 <= 4096
                for line in params.get('reply_markup', {}).get('inline_keyboard', []):
                    for button in line:
                        if 'callback_data' in button:
                            assert 1 <= len(button['callback_data'].encode()) <= 64
                result = {'message_id': 50, 'date': 123, 'chat': CHAT, 'text': params['text'], 'from': BOT}
        return 200, json.dumps({'ok': True, 'result': result}).encode()

    def polling(app, **kwargs):
        assert kwargs['allowed_updates'] == ['message', 'callback_query']
        apps.append(app)

    monkeypatch.setattr(HTTPXRequest, 'do_request', request)
    monkeypatch.setattr(Application, 'run_polling', polling)
    monkeypatch.setattr(handlers, '_error', fail_handler)
    assert main.main() == 0
    app, = apps

    async def send(text, user=OWNER, chat=CHAT, mid=50):
        message = {'message_id': mid, 'date': 123, 'chat': chat, 'from': BOT, 'text': 'demo'}
        if text.startswith('/'):
            message.update({'from': user, 'text': text, 'entities': [
                {'type': 'bot_command', 'offset': 0, 'length': len(text)}]})
            data = {'message': message}
        else:
            data = {'callback_query': {'id': 'cb', 'chat_instance': 'test', 'from': user,
                                       'message': message, 'data': text}}
        before = len(calls)
        await app.process_update(Update.de_json({'update_id': 1, **data}, app.bot))
        return calls[before:]

    async def run(scenario):
        async with app:
            await scenario(send, records)
    return lambda scenario: asyncio.run(run(scenario))


async def fail_handler(update, context):
    pytest.fail(f'Unexpected handler error: {context.error!r}')


def button(params, label):
    return next(b for line in params['reply_markup']['inline_keyboard'] for b in line if label in b['text'])


def test_pipeline_summary_pagination_and_jd(bot):
    async def scenario(send, records):
        result = pipeline.PipelineResult()
        result.stats['Collected'] = 18
        result.ready = [(pipeline.stored_job(r), None) for r in records.values()]
        pipeline.save_summary(result)
        for command in ('/start', '/help'):
            assert '/jobs' in (await send(command))[0][1]['text']
        (action, summary), = await send('/jobs')
        assert action == 'sendMessage' and 'Đã thu thập: 18' in summary['text']
        assert 'Phù hợp: 3' in summary['text'] and '9/10' in summary['text']
        assert database.list_qualified_jobs.call_args.args[-1] == list(records)
        opening = button(summary, 'Xem danh sách')['callback_data']
        ack, (action, first) = await send(opening)
        assert ack[0] == 'answerCallbackQuery' and action == 'editMessageText' and first['message_id'] == 50
        assert 'Công việc 1/3' in first['text'] and '💰' not in first['text']
        assert '&lt;i&gt;' in first['text'] and 'A &amp; B' in first['text'] and '&lt;SQL&gt;' in first['text']
        assert button(first, 'ứng tuyển')['url'].endswith('/a') and 'Trước' not in str(first)
        assert (await send(opening))[0][1]['text'] == messages.STALE
        assert len(await send(button(first, '1/3')['callback_data'])) == 1
        _, (_, jd) = await send(button(first, 'chi tiết JD')['callback_data'])
        assert 'JD · 1/3' in jd['text'] and '&lt;&amp;' in jd['text']
        _, (_, jd) = await send(button(jd, 'Sau')['callback_data'])
        assert 'JD · 2/3' in jd['text']
        _, (_, first) = await send(button(jd, 'Quay lại')['callback_data'])
        _, (_, second) = await send(button(first, 'Sau')['callback_data'])
        assert button(second, 'ứng tuyển')['url'].endswith('/b')
        _, (_, last) = await send(button(second, 'Sau')['callback_data'])
        assert '3/3' in last['text'] and 'Sau' not in str(last)
        _, (_, back) = await send(button(last, 'Trước')['callback_data'])
        assert '2/3' in back['text']
    bot(scenario)


def test_owner_and_private_chat_required_for_every_action(bot):
    async def scenario(send, records):
        for kwargs in ({'user': OWNER | {'id': 18}}, {'chat': CHAT | {'id': 19}},
                       {'chat': CHAT | {'type': 'group'}}):
            for command in ('/jobs', '/start', '/help'):
                assert all(p['text'] == messages.DENIED for _, p in await send(command, **kwargs))
            (action, params), = await send('forged', **kwargs)
            assert action == 'answerCallbackQuery' and params['text'] == messages.DENIED
        database.list_qualified_jobs.assert_not_called()
        database.get_job.assert_not_called()
    bot(scenario)


def test_missing_changed_and_expired_buttons(bot):
    async def scenario(send, records):
        (_, summary), = await send('/jobs')
        key = button(summary, 'Xem danh sách')['callback_data']
        for data, mid in ((key, 99), ('x' * 65, 50), ('unknown', 50)):
            assert (await send(data, mid=mid))[0][1]['text'] == messages.STALE
        database.get_job.assert_not_called()
        del records['itviec:a']
        _, (_, gone) = await send(key)
        assert gone['text'] == messages.MISSING
        assert (await send(key))[0][1]['text'] == messages.STALE
    bot(scenario)


def test_single_topdev_job_and_changed_link(bot):
    async def scenario(send, records):
        job = row('xy', 7) | {'source': 'TopDev', 'job_id': 'topdev:xy', 'salary': '5 < 7 triệu',
                              'url': 'https://topdev.vn/jobs/xy'}
        database.list_qualified_jobs.return_value = [job]
        records['topdev:xy'] = job
        (_, summary), = await send('/jobs')
        _, (_, page) = await send(button(summary, 'Xem danh sách')['callback_data'])
        assert '💰 5 &lt; 7 triệu' in page['text'] and '1/1' in page['text']
        assert button(page, 'ứng tuyển')['url'] == job['url']
        assert 'Trước' not in str(page) and 'Sau' not in str(page)
        job['url'] = 'https://topdev.vn@evil.example/jobs/xy'
        _, (_, gone) = await send(button(page, 'chi tiết JD')['callback_data'])
        assert gone['text'] == messages.MISSING and 'reply_markup' not in gone
    bot(scenario)


def test_corrupt_summary_is_not_rendered_or_queried(bot):
    async def scenario(send, records):
        directory = database.ROOT / 'data'
        directory.mkdir()
        (directory / 'latest_search.json').write_text(json.dumps(
            {'collected': '<b>bad</b>', 'partial': False, 'ids': None}))
        (_, response), = await send('/jobs')
        assert response['text'] == messages.ERROR
        database.list_qualified_jobs.assert_not_called()
    bot(scenario)


def test_empty_unsafe_and_below_threshold_never_displayed(bot):
    async def scenario(send, records):
        rows = database.list_qualified_jobs.return_value
        rows[:] = [row('a', 6.4), row('b', 10) | {'eligible': False}, row('c', 10) | {'location': 'Huế'},
                   row('d', 10) | {'url': 'https://itviec.com.evil.example/jobs/1'},
                   row('e', 10) | {'url': 'https://topdev.vn/jobs/1'}, row('f', 10) | {'description': None}]
        (_, empty), = await send('/jobs')
        assert 'Phù hợp: 0' in empty['text'] and 'reply_markup' not in empty
        assert 'chưa có thống kê' in empty['text'] and 'evil' not in empty['text']
        database.list_qualified_jobs.side_effect = RuntimeError('private diagnostics')
        (_, error), = await send('/jobs')
        assert error['text'] == messages.ERROR
    bot(scenario)


@pytest.mark.parametrize(('error', 'hint'), [
    (InvalidToken, 'từ chối token'), (TimedOut, 'Hết thời gian'), (NetworkError, 'api.telegram.org'),
    (ssl.SSLCertVerificationError, 'TLS'), (socket.gaierror, 'DNS'), (RuntimeError, 'RuntimeError'),
])
def test_startup_diagnostics_hide_secrets(offline, monkeypatch, caplog, error, hint):
    secret = SETTINGS['TELEGRAM_BOT_TOKEN']
    exc = error(secret)
    if isinstance(exc, OSError):
        wrapped = NetworkError('Request failed: ' + secret)
        wrapped.__cause__ = exc
        exc = wrapped
    monkeypatch.setattr(Application, 'run_polling', Mock(side_effect=exc))
    with pytest.raises(SystemExit, match=hint) as stopped:
        main.main()
    assert secret not in str(stopped.value) + caplog.text


def test_polling_conflict_is_actionable_and_private(caplog):
    secret = SETTINGS['TELEGRAM_BOT_TOKEN']
    asyncio.run(handlers._error(None, Mock(error=Conflict(secret))))
    assert 'Xung đột polling' in caplog.text and secret not in caplog.text


@pytest.mark.parametrize(('name', 'value'), [('TELEGRAM_ENABLED', 'false'), ('TELEGRAM_CHAT_ID', '-17'),
                                            ('TELEGRAM_USER_ID', ''), ('TELEGRAM_BOT_TOKEN', 'bad-secret')])
def test_invalid_settings_fail_closed(offline, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as exc:
        main.main()
    assert 'bad-secret' not in str(exc.value) and SETTINGS['TELEGRAM_BOT_TOKEN'] not in str(exc.value)


def _labels(params):
    return [[b['text'] for b in line] for line in params.get('reply_markup', {}).get('inline_keyboard', [])]


def test_help_and_start_list_tracker_commands(bot):
    async def scenario(send, records):
        for cmd in ('/start', '/help'):
            (_, reply), = await send(cmd)
            for item in ('/jobs', '/saved', '/applied', '/stats'):
                assert item in reply['text']
    bot(scenario)


def test_save_unsave_and_replay_protection(bot):
    async def scenario(send, records):
        (_, summary), = await send('/jobs')
        _, (_, card) = await send(button(summary, 'Xem danh sách')['callback_data'])
        assert _labels(card) == [
            ['🔍 Xem chi tiết JD'],
            ['⭐ Lưu lại', '❌ Bỏ qua'],
            ['🚀 Mở trang ứng tuyển'],
            ['✍️ AI hỗ trợ ứng tuyển'],
            ['✅ Tôi đã ứng tuyển'],
            ['1/3', 'Sau ▶️'],
        ]
        save_cb = button(card, 'Lưu lại')['callback_data']
        ack, (action, saved_card) = await send(save_cb)
        assert ack[0] == 'answerCallbackQuery' and action == 'editMessageText'
        assert records['itviec:a']['user_status'] == 'saved'
        assert records['itviec:a'].get('notified_at') is None
        assert '⭐ Đã lưu' in saved_card['text']
        assert button(saved_card, 'Bỏ lưu')
        # Nhấn lại callback cũ không ghi đè hoặc báo thành công
        (stale_action, stale_params), = await send(save_cb)
        assert stale_action == 'answerCallbackQuery' and stale_params['text'] == messages.STALE
        # Bỏ lưu đưa về trạng thái chưa lựa chọn và đổi lại nút
        _, (action, unsaved_card) = await send(button(saved_card, 'Bỏ lưu')['callback_data'])
        assert action == 'editMessageText' and records['itviec:a']['user_status'] is None
        assert button(unsaved_card, 'Lưu lại')
        assert records['itviec:a'].get('notified_at') is None
    bot(scenario)


def test_skip_updates_pagination_and_last_job(bot):
    async def scenario(send, records):
        (_, summary), = await send('/jobs')
        _, (_, card1) = await send(button(summary, 'Xem danh sách')['callback_data'])
        # Bỏ qua tin đầu (a) -> chuyển sang tin tiếp theo (b) ở vị trí 1/2
        _, (action, card_after_first) = await send(button(card1, 'Bỏ qua')['callback_data'])
        assert action == 'editMessageText' and records['itviec:a']['user_status'] == 'skipped'
        assert 'Công việc 1/2' in card_after_first['text']
        assert button(card_after_first, 'Mở trang ứng tuyển')['url'].endswith('/b')
        # Đi sang tin cuối (c, 2/2) rồi bỏ qua tin cuối -> lùi về 1/1 (b)
        _, (_, card_last) = await send(button(card_after_first, 'Sau')['callback_data'])
        assert 'Công việc 2/2' in card_last['text']
        _, (_, card_only) = await send(button(card_last, 'Bỏ qua')['callback_data'])
        assert records['itviec:c']['user_status'] == 'skipped'
        assert 'Công việc 1/1' in card_only['text']
        assert button(card_only, 'Mở trang ứng tuyển')['url'].endswith('/b')
        # Bỏ qua tin cuối cùng còn lại -> thông báo hết tin, không còn nút
        _, (_, empty) = await send(button(card_only, 'Bỏ qua')['callback_data'])
        assert records['itviec:b']['user_status'] == 'skipped'
        assert 'Không còn công việc' in empty['text'] and 'reply_markup' not in empty
        # Không đề xuất lại các tin đã bỏ qua
        database.list_qualified_jobs.return_value = [
            r for r in records.values() if r.get('user_status') in (None, 'saved')
        ]
        (_, summary2), = await send('/jobs')
        assert 'Phù hợp: 0' in summary2['text']
    bot(scenario)


def test_apply_cancel_confirm_timezone_and_protection(bot):
    async def scenario(send, records):
        (_, summary), = await send('/jobs')
        _, (_, card) = await send(button(summary, 'Xem danh sách')['callback_data'])
        # Nhấn Tôi đã ứng tuyển -> hiển thị xác nhận
        _, (action, confirm) = await send(button(card, 'Tôi đã ứng tuyển')['callback_data'])
        assert action == 'editMessageText'
        assert 'Bạn đã nộp hồ sơ cho công việc này chưa?' in confirm['text']
        assert _labels(confirm) == [['✅ Xác nhận', '◀️ Quay lại']]
        # Hủy xác nhận -> quay lại đúng trang, không đổi database
        _, (_, back) = await send(button(confirm, 'Quay lại')['callback_data'])
        assert 'Công việc 1/3' in back['text']
        assert records['itviec:a'].get('user_status') is None
        assert records['itviec:a'].get('applied_at') is None
        # Xác nhận ứng tuyển -> lưu applied_at và hiển thị giờ Asia/Ho_Chi_Minh (03:15 UTC = 10:15 GMT+7)
        _, (_, confirm2) = await send(button(back, 'Tôi đã ứng tuyển')['callback_data'])
        _, (action, done) = await send(button(confirm2, 'Xác nhận')['callback_data'])
        assert action == 'editMessageText'
        assert records['itviec:a']['user_status'] == 'applied'
        first_applied_at = records['itviec:a']['applied_at']
        assert first_applied_at is not None
        assert '12/05/2026 10:15 (GMT+7)' in done['text']
        assert records['itviec:a'].get('notified_at') is None
        # Tiếp tục danh sách không còn tin đã ứng tuyển
        _, (_, next_card) = await send(button(done, 'Tiếp tục danh sách')['callback_data'])
        assert 'Công việc 1/2' in next_card['text']
        assert button(next_card, 'Mở trang ứng tuyển')['url'].endswith('/b')
        # Nếu tin b bị đánh dấu applied ngoài bot, nhấn Save/Skip không ghi đè applied
        assert database.mark_applied('itviec:b')
        b_applied_at = records['itviec:b']['applied_at']
        ack, (_, next_after_protected) = await send(button(next_card, 'Lưu lại')['callback_data'])
        assert ack[1]['text'] == messages.APPLIED_PROTECTED and ack[1]['show_alert'] is True
        assert records['itviec:b']['user_status'] == 'applied'
        assert records['itviec:b']['applied_at'] == b_applied_at
        assert 'Công việc 1/1' in next_after_protected['text']
        # Xác nhận Applied khi tin c đã applied trước đó -> không đổi ngày ứng tuyển ban đầu
        _, (_, confirm_c) = await send(button(next_after_protected, 'Tôi đã ứng tuyển')['callback_data'])
        assert database.mark_applied('itviec:c')
        c_applied_at = records['itviec:c']['applied_at']
        ack_c, (_, done_c) = await send(button(confirm_c, 'Xác nhận')['callback_data'])
        assert 'trước đó' in ack_c[1]['text'] and records['itviec:c']['applied_at'] == c_applied_at
        assert '12/05/2026 10:25 (GMT+7)' in done_c['text'] and 'reply_markup' not in done_c
    bot(scenario)


def test_saved_and_applied_historical_independent_of_latest_search(bot):
    async def scenario(send, records):
        # Ghi latest_search.json rỗng để chứng minh /saved và /applied không phụ thuộc vào nó
        directory = database.ROOT / 'data'
        directory.mkdir(exist_ok=True)
        (directory / 'latest_search.json').write_text(json.dumps({'collected': 0, 'ids': [], 'partial': False}))

        # Tạo 2 tin lịch sử quá 30 ngày (kể cả TopDev)
        old_saved = row('old-s', 8.0) | {
            'source': 'TopDev', 'job_id': 'topdev:old-s', 'url': 'https://topdev.vn/jobs/old-s',
            'posted_at': date.today() - timedelta(days=90), 'user_status': 'saved',
            'title': 'Old Saved AI Intern',
        }
        old_applied_1 = row('old-a1', 7.5) | {
            'source': 'TopDev', 'job_id': 'topdev:old-a1', 'url': 'https://topdev.vn/jobs/old-a1',
            'posted_at': date.today() - timedelta(days=120), 'user_status': 'applied',
            'applied_at': datetime(2026, 3, 1, 1, 0, tzinfo=timezone.utc), 'title': 'Older Applied ML',
        }
        old_applied_2 = row('old-a2', 8.5) | {
            'source': 'Glints', 'job_id': 'glints:old-a2', 'url': 'https://glints.com/vn/opportunities/jobs/old-a2',
            'posted_at': date.today() - timedelta(days=45), 'user_status': 'applied',
            'applied_at': datetime(2026, 4, 2, 16, 30, tzinfo=timezone.utc), 'title': 'Newer Applied GenAI',
        }
        records.clear()
        records[old_saved['job_id']] = old_saved
        records[old_applied_1['job_id']] = old_applied_1
        records[old_applied_2['job_id']] = old_applied_2
        records['itviec:s2'] = row('s2', 7.0) | {'user_status': 'saved', 'title': 'Second Saved AI'}

        # /saved hiển thị tin lịch sử > 30 ngày, hỗ trợ JD, quay lại giữ đúng trang và bỏ lưu
        (_, saved1), = await send('/saved')
        assert '⭐ Công việc đã lưu 1/2' in saved1['text'] and 'Old Saved AI Intern' in saved1['text']
        _, (_, saved2) = await send(button(saved1, 'Sau')['callback_data'])
        assert '⭐ Công việc đã lưu 2/2' in saved2['text'] and 'Second Saved AI' in saved2['text']
        _, (_, jd) = await send(button(saved2, 'chi tiết JD')['callback_data'])
        assert 'Chi tiết JD' in jd['text']
        _, (_, back) = await send(button(jd, 'Quay lại')['callback_data'])
        assert '⭐ Công việc đã lưu 2/2' in back['text']
        # Bỏ lưu ở /saved cập nhật danh sách ngay
        _, (_, left) = await send(button(back, 'Bỏ lưu')['callback_data'])
        assert '⭐ Công việc đã lưu 1/1' in left['text'] and 'Old Saved AI Intern' in left['text']
        assert records['itviec:s2']['user_status'] is None

        # /applied hiển thị lịch sử từ mới đến cũ theo Asia/Ho_Chi_Minh, không có nút Save/Skip/Apply
        (_, app1), = await send('/applied')
        assert 'Lịch sử ứng tuyển 1/2' in app1['text'] and 'Newer Applied GenAI' in app1['text']
        assert '02/04/2026 23:30 (GMT+7)' in app1['text']
        flat = [label for line in _labels(app1) for label in line]
        assert not any(k in label for label in flat for k in ('Lưu lại', 'Bỏ lưu', 'Bỏ qua', 'Tôi đã ứng tuyển'))
        _, (_, app2) = await send(button(app1, 'Sau')['callback_data'])
        assert 'Lịch sử ứng tuyển 2/2' in app2['text'] and 'Older Applied ML' in app2['text']
        assert '01/03/2026 08:00 (GMT+7)' in app2['text']
        # Xem JD từ /applied trang 2 rồi quay lại vẫn ở /applied trang 2
        _, (_, app_jd) = await send(button(app2, 'chi tiết JD')['callback_data'])
        _, (_, app_back) = await send(button(app_jd, 'Quay lại')['callback_data'])
        assert 'Lịch sử ứng tuyển 2/2' in app_back['text']
    bot(scenario)


def test_stats_and_empty_tracked_lists(bot):
    async def scenario(send, records):
        (_, empty_saved), = await send('/saved')
        assert empty_saved['text'] == messages.EMPTY_SAVED
        (_, empty_applied), = await send('/applied')
        assert empty_applied['text'] == messages.EMPTY_APPLIED

        records['itviec:a']['user_status'] = 'saved'
        records['itviec:b']['user_status'] = 'applied'
        records['itviec:b']['applied_at'] = datetime(2026, 5, 1, 5, 0, tzinfo=timezone.utc)
        records['itviec:c']['user_status'] = 'skipped'
        records['itviec:a']['notified_at'] = datetime(2026, 5, 1, 4, 0, tzinfo=timezone.utc)
        (_, reply), = await send('/stats')
        assert 'Tổng công việc trong database: <b>3</b>' in reply['text']
        assert 'Đạt điều kiện matching (≥ 6.5/10): <b>3</b>' in reply['text']
        assert 'Đã thông báo thành công: <b>1</b>' in reply['text']
        assert 'Yêu thích (đã lưu): <b>1</b>' in reply['text']
        assert 'Đã ứng tuyển: <b>1</b>' in reply['text']
        assert 'Đã bỏ qua: <b>1</b>' in reply['text']
        database.get_stats.assert_called_once_with(6.5)
    bot(scenario)


def test_unauthorized_denied_on_new_commands(bot):
    async def scenario(send, records):
        for kwargs in ({'user': OWNER | {'id': 999}}, {'chat': CHAT | {'id': 888}}, {'chat': CHAT | {'type': 'group'}}):
            for cmd in ('/saved', '/applied', '/stats'):
                assert all(p['text'] == messages.DENIED for _, p in await send(cmd, **kwargs))
        database.list_saved_jobs.assert_not_called()
        database.list_applied_jobs.assert_not_called()
        database.get_stats.assert_not_called()
    bot(scenario)


def test_database_disconnect_never_reports_success(bot):
    async def scenario(send, records):
        (_, summary), = await send('/jobs')
        _, (_, card) = await send(button(summary, 'Xem danh sách')['callback_data'])
        save_cb = button(card, 'Lưu lại')['callback_data']
        skip_cb = button(card, 'Bỏ qua')['callback_data']

        database.save_job.side_effect = RuntimeError('PostgreSQL disconnected')
        (action, params), = await send(save_cb)
        assert action == 'answerCallbackQuery' and params['text'] == messages.ACTION_ERROR
        assert params['show_alert'] is True and records['itviec:a'].get('user_status') is None

        database.skip_job.side_effect = RuntimeError('PostgreSQL disconnected')
        (action, params), = await send(skip_cb)
        assert action == 'answerCallbackQuery' and params['text'] == messages.ACTION_ERROR
        assert records['itviec:a'].get('user_status') is None

        # Lỗi khi xác nhận Applied không báo đã ứng tuyển
        _, (_, confirm) = await send(button(card, 'Tôi đã ứng tuyển')['callback_data'])
        database.mark_applied.side_effect = RuntimeError('PostgreSQL disconnected')
        (action, params), = await send(button(confirm, 'Xác nhận')['callback_data'])
        assert action == 'answerCallbackQuery' and params['text'] == messages.ACTION_ERROR
        assert records['itviec:a'].get('user_status') is None

        # Lỗi trên /saved, /applied, /stats
        for fn, cmd in ((database.list_saved_jobs, '/saved'),
                        (database.list_applied_jobs, '/applied'),
                        (database.get_stats, '/stats')):
            fn.side_effect = RuntimeError('PostgreSQL disconnected')
            (_, err), = await send(cmd)
            assert err['text'] == messages.ERROR
    bot(scenario)


def test_concurrent_double_click_blocked_and_bot_restart_preserves_state(offline, monkeypatch):
    rows = [row('a', 9), row('b', 8)]
    records = {r['job_id']: r for r in rows}
    applied_time = datetime(2026, 5, 12, 4, 0, tzinfo=timezone.utc)

    def save_job(job_id):
        records[job_id]['user_status'] = 'saved'
        return True

    def mark_applied(job_id):
        if records[job_id].get('applied_at'):
            return False
        records[job_id]['user_status'] = 'applied'
        records[job_id]['applied_at'] = applied_time
        return True

    monkeypatch.setattr(database, 'list_qualified_jobs', Mock(
        side_effect=lambda *a: [r for r in records.values() if r.get('user_status') in (None, 'saved')]))
    monkeypatch.setattr(database, 'get_job', Mock(side_effect=records.get))
    monkeypatch.setattr(database, 'save_job', Mock(side_effect=save_job))
    monkeypatch.setattr(database, 'mark_applied', Mock(side_effect=mark_applied))
    monkeypatch.setattr(database, 'list_saved_jobs', Mock(
        side_effect=lambda: [r for r in records.values() if r.get('user_status') == 'saved']))
    monkeypatch.setattr(database, 'list_applied_jobs', Mock(
        side_effect=lambda: [r for r in records.values() if r.get('user_status') == 'applied']))
    monkeypatch.setattr(handlers, '_error', fail_handler)

    calls = []

    async def request(self, url, method, request_data=None, **kw):
        action = url.rsplit('/', 1)[-1]
        params = request_data.parameters if request_data else {}
        if action == 'getMe':
            result = BOT
        else:
            calls.append((action, params))
            result = True if action == 'answerCallbackQuery' else {
                'message_id': 50, 'date': 123, 'chat': CHAT, 'text': params['text'], 'from': BOT,
            }
        return 200, json.dumps({'ok': True, 'result': result}).encode()

    monkeypatch.setattr(HTTPXRequest, 'do_request', request)

    def start_app():
        apps = []
        monkeypatch.setattr(Application, 'run_polling', lambda app, **kw: apps.append(app))
        assert main.main() == 0
        return apps[0]

    async def make_send(app, text):
        message = {'message_id': 50, 'date': 123, 'chat': CHAT, 'from': BOT, 'text': 'demo'}
        if text.startswith('/'):
            message.update({'from': OWNER, 'text': text, 'entities': [
                {'type': 'bot_command', 'offset': 0, 'length': len(text)}]})
            data = {'message': message}
        else:
            data = {'callback_query': {'id': 'cb', 'chat_instance': 'test', 'from': OWNER,
                                       'message': message, 'data': text}}
        before = len(calls)
        await app.process_update(Update.de_json({'update_id': 1, **data}, app.bot))
        return calls[before:]

    async def scenario():
        # Phiên 1: lưu a, ứng tuyển b, kiểm tra chống nhấn nút đồng thời
        app1 = start_app()
        async with app1:
            (_, summary), = await make_send(app1, '/jobs')
            _, (_, card) = await make_send(app1, button(summary, 'Xem danh sách')['callback_data'])
            save_cb = button(card, 'Lưu lại')['callback_data']
            # Giả lập đang xử lý 1 callback (busy=True) khi nhấn đúp
            app1.bot_data['busy'] = True
            (act, params), = await make_send(app1, save_cb)
            assert act == 'answerCallbackQuery' and params['text'] == messages.BUSY
            database.save_job.assert_not_called()
            app1.bot_data['busy'] = False

            _, (_, saved_card) = await make_send(app1, save_cb)
            old_cb = button(saved_card, 'Sau')['callback_data']
            _, (_, card_b) = await make_send(app1, old_cb)
            _, (_, confirm_b) = await make_send(app1, button(card_b, 'Tôi đã ứng tuyển')['callback_data'])
            await make_send(app1, button(confirm_b, 'Xác nhận')['callback_data'])

        # Phiên 2 (sau khi bot restart): nút cũ hết hiệu lực, trạng thái DB vẫn còn nguyên
        app2 = start_app()
        async with app2:
            (act, params), = await make_send(app2, old_cb)
            assert act == 'answerCallbackQuery' and params['text'] == messages.STALE
            (_, saved_view), = await make_send(app2, '/saved')
            assert '⭐ Công việc đã lưu 1/1' in saved_view['text'] and button(saved_view, 'Bỏ lưu')
            (_, applied_view), = await make_send(app2, '/applied')
            assert '12/05/2026 11:00 (GMT+7)' in applied_view['text']
            (_, jobs_summary), = await make_send(app2, '/jobs')
            assert 'Phù hợp: 1' in jobs_summary['text']

    asyncio.run(scenario())


def _write_mock_profile():
    from pathlib import Path
    src_profile = Path(__file__).resolve().parent / 'fixtures' / 'mock_profile.json'
    target = gemini.ROOT / 'data' / 'profile.json'
    target.parent.mkdir(exist_ok=True)
    target.write_text(src_profile.read_text(encoding='utf-8'), encoding='utf-8')
    return target


def test_ai_assistant_menu_navigation_does_not_call_gemini(bot, monkeypatch):
    spy = Mock(side_effect=AssertionError('Không được gọi Gemini khi mở menu hoặc chưa chọn ngôn ngữ'))
    monkeypatch.setattr(gemini, 'generate_json', spy)

    async def scenario(send, records):
        (_, summary), = await send('/jobs')
        _, (_, card) = await send(button(summary, 'Xem danh sách')['callback_data'])
        # Mở menu AI -> không gọi Gemini
        _, (action, menu) = await send(button(card, 'AI hỗ trợ ứng tuyển')['callback_data'])
        assert action == 'editMessageText' and 'AI APPLICATION ASSISTANT' in menu['text']
        assert _labels(menu) == [
            ['📝 Viết Cover Letter'],
            ['📧 Viết email ứng tuyển'],
            ['📄 Gợi ý điều chỉnh CV'],
            ['◀️ Quay lại công việc'],
        ]
        # Chọn chức năng nhưng chưa chọn ngôn ngữ -> không gọi Gemini
        _, (_, lang_menu) = await send(button(menu, 'Viết Cover Letter')['callback_data'])
        assert 'Chọn ngôn ngữ nội dung' in lang_menu['text']
        assert _labels(lang_menu) == [['🇻🇳 Tiếng Việt'], ['🇬🇧 English'], ['◀️ Quay lại']]
        # Quay lại menu rồi quay lại đúng trang công việc -> không gọi Gemini
        _, (_, menu_back) = await send(button(lang_menu, 'Quay lại')['callback_data'])
        assert 'Bạn muốn tôi hỗ trợ điều gì?' in menu_back['text']
        _, (_, job_back) = await send(button(menu_back, 'Quay lại công việc')['callback_data'])
        assert 'Công việc 1/3' in job_back['text']
        spy.assert_not_called()
    bot(scenario)


def test_ai_assistant_full_flow_cache_regen_copyable_and_saved(bot, monkeypatch):
    _write_mock_profile()
    counter = [0]

    def fake_generate(instruction, contents, schema):
        counter[0] += 1
        payload = json.loads(contents)
        kind, lang = payload['content_type'], payload['language']
        if kind == 'cover_letter':
            return json.dumps({
                'content': (f'Cover letter {lang} #{counter[0]} cho [Họ và tên]. ' + 'Python PyTorch NLP. ' * 95),
            })
        if kind == 'email':
            return json.dumps({
                'subject': f'Ứng tuyển AI Intern - [Họ và tên] ({lang}) #{counter[0]}',
                'body': f'Xin chào quý công ty ({lang}) #{counter[0]}. [Họ và tên] | [Số điện thoại] | [Email]',
            })
        return json.dumps({
            'skills_to_highlight': ['Python', 'PyTorch'],
            'priority_projects': ['Vietnamese news classification'],
            'bullet_rewrites': [{
                'project_or_section': 'Vietnamese news classification',
                'current_evidence': 'Macro F1 0.74 -> 0.80',
                'suggested_bullet': f'Tối ưu mô hình phân loại văn bản, tăng macro F1 lên 0.80 (#{counter[0]}).',
            }],
            'missing_skills': ['Docker'],
            'ats_keywords': ['Python', 'PyTorch', 'NLP'],
        })

    monkeypatch.setattr(gemini, 'generate_json', Mock(side_effect=fake_generate))

    async def scenario(send, records):
        # 1. Truy cập từ /jobs trang 2/3 -> Cover Letter (VI) nhiều trang + cache + viết lại + đổi ngôn ngữ + gửi bản sao chép
        (_, summary), = await send('/jobs')
        _, (_, card1) = await send(button(summary, 'Xem danh sách')['callback_data'])
        _, (_, card2) = await send(button(card1, 'Sau')['callback_data'])
        assert 'Công việc 2/3' in card2['text']
        _, (_, menu) = await send(button(card2, 'AI hỗ trợ ứng tuyển')['callback_data'])
        _, (_, lang) = await send(button(menu, 'Viết Cover Letter')['callback_data'])
        events = await send(button(lang, 'Tiếng Việt')['callback_data'])
        # Có trạng thái đang tạo rồi mới thay bằng kết quả
        assert any('Đang tạo nội dung' in p['text'] for a, p in events if a == 'editMessageText')
        res_vi = events[-1][1]
        assert 'Cover letter vi #1' in res_vi['text'] and '1/2' in res_vi['text']
        assert counter[0] == 1
        # Phân trang nội dung AI dài không gọi thêm Gemini
        _, (_, page2) = await send(button(res_vi, 'Sau')['callback_data'])
        assert '2/2' in page2['text'] and counter[0] == 1
        # Gửi bản dễ sao chép dùng cache (0 lần gọi Gemini), protect_content=False, không làm mất trang đang xem
        copy_events = await send(button(page2, 'Gửi bản dễ sao chép')['callback_data'])
        assert counter[0] == 1
        sent_copies = [p for a, p in copy_events if a == 'sendMessage']
        assert sent_copies and all(p['protect_content'] is False and '<pre>' in p['text'] for p in sent_copies)
        # Đổi ngôn ngữ sang English -> gọi Gemini lần 2; đổi lại Tiếng Việt -> hit cache (vẫn 2)
        res_en = (await send(button(page2, 'Đổi ngôn ngữ')['callback_data']))[-1][1]
        assert 'Cover letter en #2' in res_en['text'] and counter[0] == 2
        res_vi_cached = (await send(button(res_en, 'Đổi ngôn ngữ')['callback_data']))[-1][1]
        assert 'Cover letter vi #1' in res_vi_cached['text'] and 'Bộ nhớ đệm' in res_vi_cached['text']
        assert counter[0] == 2
        # Nhấn Viết lại -> gọi Gemini lần 3 và cập nhật nội dung
        res_vi_new = (await send(button(res_vi_cached, 'Viết lại')['callback_data']))[-1][1]
        assert 'Cover letter vi #3' in res_vi_new['text'] and counter[0] == 3
        # Quay lại đúng công việc ở /jobs trang 2/3, không đổi trạng thái tracker hay notified_at
        _, (_, back_job) = await send(button(res_vi_new, 'Quay lại công việc')['callback_data'])
        assert 'Công việc 2/3' in back_job['text']
        assert records['itviec:b'].get('user_status') is None
        assert records['itviec:b'].get('notified_at') is None

        # 2. Truy cập từ /saved -> Email (EN) + bản sao chép tách Subject & Body + CV Suggestions (VI)
        records['itviec:b']['user_status'] = 'saved'
        (_, saved_card), = await send('/saved')
        assert saved_card['protect_content'] is True
        _, (_, smenu) = await send(button(saved_card, 'AI hỗ trợ ứng tuyển')['callback_data'])
        _, (_, slang) = await send(button(smenu, 'Viết email ứng tuyển')['callback_data'])
        email_res = (await send(button(slang, 'English')['callback_data']))[-1][1]
        assert 'Email Subject:' in email_res['text'] and 'Email Body:' in email_res['text']
        email_copies = [p for a, p in await send(button(email_res, 'Gửi bản dễ sao chép')['callback_data'])
                        if a == 'sendMessage']
        assert len(email_copies) == 2 and 'Email Subject' in email_copies[0]['text'] and 'Email Body' in email_copies[1]['text']
        # Quay lại /saved -> Gợi ý điều chỉnh CV (VI) -> Quay lại vẫn ở /saved
        _, (_, back_saved) = await send(button(email_res, 'Quay lại công việc')['callback_data'])
        assert '⭐ Công việc đã lưu 1/1' in back_saved['text']
        _, (_, smenu2) = await send(button(back_saved, 'AI hỗ trợ ứng tuyển')['callback_data'])
        _, (_, vlang) = await send(button(smenu2, 'Gợi ý điều chỉnh CV')['callback_data'])
        cv_res = (await send(button(vlang, 'Tiếng Việt')['callback_data']))[-1][1]
        assert 'Kỹ năng đã có nên nhấn mạnh' in cv_res['text'] and 'Kỹ năng còn thiếu' in cv_res['text']
        assert records['itviec:b']['user_status'] == 'saved' and records['itviec:b'].get('notified_at') is None
        # Trong /applied không hiển thị nút AI hỗ trợ ứng tuyển
        records['itviec:c']['user_status'] = 'applied'
        records['itviec:c']['applied_at'] = datetime(2026, 5, 12, 3, 15, tzinfo=timezone.utc)
        (_, applied_card), = await send('/applied')
        assert not any('AI hỗ trợ' in label for line in _labels(applied_card) for label in line)
    bot(scenario)


def test_ai_assistant_missing_profile_gemini_errors_and_unauthorized(bot, monkeypatch):
    async def scenario(send, records):
        (_, summary), = await send('/jobs')
        _, (_, card) = await send(button(summary, 'Xem danh sách')['callback_data'])
        _, (_, menu) = await send(button(card, 'AI hỗ trợ ứng tuyển')['callback_data'])
        _, (_, lang) = await send(button(menu, 'Viết Cover Letter')['callback_data'])
        vi_cb = button(lang, 'Tiếng Việt')['callback_data']

        # Người dùng không được phép không thể bấm nút AI
        (act, denied), = await send(vi_cb, user=OWNER | {'id': 999})
        assert act == 'answerCallbackQuery' and denied['text'] == messages.DENIED

        # Thiếu profile.json -> báo rõ lý do, không gọi Gemini, vẫn quay lại công việc được
        _, (_, missing_err) = await send(vi_cb)
        assert 'profile.json' in missing_err['text']
        assert button(missing_err, 'Quay lại công việc')
        # Callback cũ bị từ chối
        (stale_act, stale_p), = await send(vi_cb)
        assert stale_act == 'answerCallbackQuery' and stale_p['text'] == messages.STALE

        # Có profile nhưng Gemini timeout -> hiển thị lỗi + nút Thử lại và Quay lại
        _write_mock_profile()
        monkeypatch.setattr(gemini, 'generate_json', Mock(side_effect=gemini.TemporaryError('Hết thời gian chờ Gemini.')))
        _, (_, card_back) = await send(button(missing_err, 'Quay lại công việc')['callback_data'])
        _, (_, menu2) = await send(button(card_back, 'AI hỗ trợ ứng tuyển')['callback_data'])
        _, (_, lang2) = await send(button(menu2, 'Viết email ứng tuyển')['callback_data'])
        err_events = await send(button(lang2, 'English')['callback_data'])
        err_card = err_events[-1][1]
        assert 'Hết thời gian chờ Gemini' in err_card['text']
        assert button(err_card, 'Thử lại') and button(err_card, 'Quay lại công việc')
        assert gemini.generate_json.call_count == 2

        # Job trong /saved thiếu JD đầy đủ -> báo rõ lý do, không gọi thêm Gemini
        gemini.generate_json.reset_mock()
        records['itviec:short'] = row('short', 8.0) | {
            'user_status': 'saved', 'description': 'AI Intern ngắn...',
        }
        (_, scard), = await send('/saved')
        _, (_, smenu) = await send(button(scard, 'AI hỗ trợ ứng tuyển')['callback_data'])
        _, (_, slang) = await send(button(smenu, 'Gợi ý điều chỉnh CV')['callback_data'])
        _, (_, jd_err) = await send(button(slang, 'Tiếng Việt')['callback_data'])
        assert 'JD' in jd_err['text'] and button(jd_err, 'Quay lại công việc')
        gemini.generate_json.assert_not_called()
    bot(scenario)


def test_status_search_permissions_and_auto_notification_view_isolation(offline, monkeypatch):
    rows = [row('a', 9), row('b', 8), row('c', 7.5)]
    records = {r['job_id']: r for r in rows}
    records['itviec:b']['user_status'] = 'saved'
    state = {
        'lock_owner': None, 'locked_at': None,
        'last_run_at': datetime(2026, 5, 12, 3, 0, tzinfo=timezone.utc),
        'last_run_status': 'partial', 'last_run_error': None,
        'last_success_at': datetime(2026, 5, 9, 3, 0, tzinfo=timezone.utc),
        'next_run_at': datetime(2026, 5, 15, 3, 0, tzinfo=timezone.utc),
        'consecutive_failures': 0,
        'last_sources': {'ITviec': 'ok', 'Glints': 'error', 'CareerLink': 'ok', 'JobsGO': 'ok'},
        'last_stats': {'Collected': 20, 'Scored': 3, 'Qualified': 2},
        'last_notification_at': None, 'last_notified_ids': [], 'pending_notified_ids': [],
    }
    monkeypatch.setattr(database, 'list_qualified_jobs', Mock(return_value=rows))
    monkeypatch.setattr(database, 'get_job', Mock(side_effect=records.get))
    monkeypatch.setattr(database, 'list_saved_jobs', Mock(
        side_effect=lambda: [r for r in records.values() if r.get('user_status') == 'saved']))
    monkeypatch.setattr(database, 'get_scheduler_state', Mock(return_value=state))
    monkeypatch.setattr(database, 'count_queue_status', Mock(
        return_value={'pending_score': 2, 'pending_notify': 1}))
    monkeypatch.setattr(database, 'save_job', Mock(side_effect=lambda jid: (
        records[jid].__setitem__('user_status', 'saved') or True)))
    monkeypatch.setattr(handlers, '_error', fail_handler)

    calls = []
    next_mid = [50]

    async def request(self, url, method, request_data=None, **kw):
        action = url.rsplit('/', 1)[-1]
        params = request_data.parameters if request_data else {}
        if action == 'getMe':
            result = BOT
        else:
            calls.append((action, params))
            if action == 'answerCallbackQuery':
                result = True
            elif action == 'sendMessage':
                mid = next_mid[0]
                next_mid[0] += 1
                result = {'message_id': mid, 'date': 123, 'chat': CHAT, 'text': params['text'], 'from': BOT}
            else:
                result = {'message_id': params['message_id'], 'date': 123, 'chat': CHAT,
                          'text': params['text'], 'from': BOT}
        return 200, json.dumps({'ok': True, 'result': result}).encode()

    apps = []
    monkeypatch.setattr(HTTPXRequest, 'do_request', request)
    monkeypatch.setattr(Application, 'run_polling', lambda app, **kw: apps.append(app))
    assert main.main() == 0
    app, = apps

    async def send(text, user=OWNER, chat=CHAT, mid=50):
        message = {'message_id': mid, 'date': 123, 'chat': chat, 'from': BOT, 'text': 'demo'}
        if text.startswith('/'):
            message.update({'from': user, 'text': text, 'entities': [
                {'type': 'bot_command', 'offset': 0, 'length': len(text)}]})
            data = {'message': message}
        else:
            data = {'callback_query': {'id': 'cb', 'chat_instance': 'test', 'from': user,
                                       'message': message, 'data': text}}
        before = len(calls)
        await app.process_update(Update.de_json({'update_id': 1, **data}, app.bot))
        return calls[before:]

    async def scenario():
        async with app:
            # Người dùng không được phép bị chặn trên /search và /status
            for cmd in ('/search', '/status'):
                assert (await send(cmd, user=OWNER | {'id': 999}))[0][1]['text'] == messages.DENIED

            # Mặc định không có --confirm-services -> /search bị tắt
            (_, denied_search), = await send('/search')
            assert denied_search['text'] == messages.SEARCH_DISABLED

            # /status hiển thị đầy đủ lịch chạy, trạng thái nguồn và hàng đợi
            (_, status_msg), = await send('/status')
            assert 'Scheduler: ⏸️ Đang tắt' in status_msg['text']
            assert '12/05/2026 10:00 (GMT+7)' in status_msg['text']
            assert 'Glints: ❌ Lỗi truy cập' in status_msg['text']
            assert 'Chờ chấm AI: 2 · Chờ gửi thông báo: 1' in status_msg['text']

            # Người dùng đang xem /saved (message_id = 52)
            (_, saved_card), = await send('/saved')
            saved_mid = next_mid[0] - 1
            saved_jd_cb = button(saved_card, 'chi tiết JD')['callback_data']

            # Thông báo tự động mới đến (message_id = 53) với tin [a, c]
            send_notification = app.bot_data['scheduler'].send_notification
            notif_mid = await send_notification('🤖 Bản tin mới', [('itviec:a', 9), ('itviec:c', 7.5)])
            assert notif_mid != saved_mid
            notif_params = calls[-1][1]
            open_new_cb = button(notif_params, 'Xem công việc mới')['callback_data']

            # Nút cũ trên /saved vẫn thao tác ĐÚNG tin b, không bị thông báo mới làm nhầm Job!
            _, (_, saved_jd) = await send(saved_jd_cb, mid=saved_mid)
            assert saved_jd['message_id'] == saved_mid and 'Chi tiết JD' in saved_jd['text']
            # Bấm Xem công việc mới trên bản tin mở ĐÚNG danh sách bản tin mới (a rồi c)
            _, (_, new1) = await send(open_new_cb, mid=notif_mid)
            assert new1['message_id'] == notif_mid and 'Công việc 1/2' in new1['text']
            assert button(new1, 'Mở trang ứng tuyển')['url'].endswith('/a')
            # Dùng sai message_id giữa 2 tin bị từ chối STALE
            (act, stale), = await send(button(new1, 'Sau')['callback_data'], mid=saved_mid)
            assert act == 'answerCallbackQuery' and stale['text'] == messages.STALE

            # Bật quyền dịch vụ cho /search: kiểm tra chạy bất đồng bộ + chống gọi trùng
            app.bot_data['allow_services'] = True
            from src.scheduler import CycleOutcome
            done_event = asyncio.Event()

            async def fake_run_once(*, trigger='manual'):
                await done_event.wait()
                return CycleOutcome(
                    status='success', run_at=datetime(2026, 5, 12, 4, 0, tzinfo=timezone.utc),
                    sources={'ITviec': 'ok', 'Glints': 'ok', 'CareerLink': 'ok', 'JobsGO': 'ok'},
                    stats={'Collected': 8, 'Scored': 2}, new_count=0,
                )

            fake_sched = app.bot_data['scheduler']
            fake_sched.run_once = fake_run_once
            (_, started_msg), = await send('/search')
            assert 'Đang tìm kiếm' in started_msg['text']
            # Gọi /search lặp lại ngay lập tức khi lượt trước đang chạy -> bị chặn (busy)
            (_, busy_msg), = await send('/search')
            assert busy_msg['text'] == messages.SEARCH_BUSY
            # Trong lúc /search chạy nền, lệnh /help vẫn phản hồi ngay (không bị block event loop)
            (_, help_msg), = await send('/help')
            assert '/search' in help_msg['text'] and '/status' in help_msg['text']
            done_event.set()
            for task in list(app.bot_data.get('bg_tasks') or ()):
                await task
            assert any('Không có công việc mới phù hợp' in p['text'] for a, p in calls if a == 'editMessageText')

    asyncio.run(scenario())
