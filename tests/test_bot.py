import asyncio
import json
import socket
import ssl
import sys
from datetime import date
from html import unescape
from unittest.mock import Mock

import pytest
from telegram import Update
from telegram.error import Conflict, InvalidToken, NetworkError, TimedOut
from telegram.ext import Application
from telegram.request import HTTPXRequest

import main
from src import database, pipeline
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
    monkeypatch.setattr(pipeline, 'profile_path', lambda: tmp_path / 'data/profile.json')
    monkeypatch.setattr(handlers, 'dotenv_values', lambda *a, **kw: {})
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, 'argv', ['main.py', 'bot'])


@pytest.fixture
def bot(offline, monkeypatch):
    rows = [row('b', 9), row('c', 6.5), row('a', 9)]
    records = {r['job_id']: r for r in rows}
    monkeypatch.setattr(database, 'list_qualified_jobs', Mock(return_value=rows))
    monkeypatch.setattr(database, 'get_job', Mock(side_effect=records.get))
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
