"""Local-only newsroom HTTP API. No publishing routes or platform credentials."""
from contextlib import asynccontextmanager
import hashlib
import json
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .evidence import collect_fresh, import_topics, topic_is_fresh, vietnamese_text
from .jobs import DEFAULT_SCHEDULE, Jobs, Scheduler
from .pipeline import check_script, make_briefing, render_briefing
from .provider import FreeOpenRouter, ProviderError
from .settings import load_settings
from .store import Store, digest
from .trends import latest_trends, refresh_trends
from .workflow import process, selected_trends


class StrictBody(BaseModel):
    model_config = ConfigDict(extra='forbid')


class CollectBody(StrictBody):
    max_urls: int = Field(default=12, ge=1, le=50)


class BriefBody(StrictBody):
    topic_ids: list[str] = Field(min_length=1, max_length=5)
    mode: Literal['student_teacher', 'extractive'] = 'student_teacher'
    title: str | None = Field(default=None, min_length=1, max_length=180)


class PrepareBody(StrictBody):
    max_topics: int = Field(default=3, ge=1, le=5)
    refresh: bool = True


class ProcessBody(StrictBody):
    trend_ids: list[str] = Field(default_factory=list, max_length=5)
    max_topics: int = Field(default=3, ge=1, le=5)
    render_video: bool = True
    learn: bool = True


class DistillBody(StrictBody):
    trend_ids: list[str] = Field(default_factory=list, max_length=5)
    max_topics: int = Field(default=3, ge=1, le=5)
    refresh: bool = True
    train: bool = True


class ScriptItem(StrictBody):
    topic_id: str = Field(max_length=64)
    headline: str = Field(min_length=1, max_length=400)
    narration: str = Field(min_length=30, max_length=2000)
    evidence_ids: list[str] = Field(min_length=1, max_length=12)


class ScriptBody(StrictBody):
    title: str = Field(min_length=1, max_length=180)
    intro: str = Field(max_length=300)
    items: list[ScriptItem] = Field(min_length=1, max_length=5)
    outro: str = Field(max_length=300)


class EditBody(StrictBody):
    script: ScriptBody


class StudentBody(StrictBody):
    topic_ids: list[str] = Field(min_length=1, max_length=5)
    max_new_tokens: int = Field(default=64, ge=1, le=128)


class ReviewBody(StrictBody):
    decision: Literal['approved', 'rejected', 'changes_requested']
    notes: str = Field(default='', max_length=4000)
    stage: Literal['script', 'video'] = 'script'


class ScheduleBody(StrictBody):
    enabled: bool
    hour: int = Field(default=19, ge=0, le=23)
    minute: int = Field(default=0, ge=0, le=59)
    max_topics: int = Field(default=3, ge=1, le=5)


def create_app(settings=None):
    settings = settings or load_settings()
    store = Store(settings.database)
    provider = FreeOpenRouter(settings, store)
    jobs = Jobs(store, settings.api_key)

    def daily(max_topics, progress, refresh=True):
        if refresh:
            refresh_trends(settings, store, lambda stage, percent: progress(stage, int(percent * .05)))
        return process(settings, store, provider, {'max_topics': max_topics}, progress)

    scheduler = Scheduler(store, jobs, daily)

    @asynccontextmanager
    async def lifespan(app):
        jobs.recover()
        from .learning import recover_learning
        recover_learning(settings, store)
        scheduler.thread.start()
        yield
        scheduler.close()
        jobs.close()
        provider.client.close()

    app = FastAPI(title='Bản tin Việt — Local Newsroom', version=__version__, lifespan=lifespan)
    app.state.store, app.state.jobs, app.state.provider = store, jobs, provider
    app.state.settings, app.state.scheduler = settings, scheduler
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost', 'testserver'])

    @app.middleware('http')
    async def security(request: Request, call_next):
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            origin = request.headers.get('origin')
            if origin and origin != str(request.base_url).rstrip('/'):
                return JSONResponse({'detail': 'Không chấp nhận yêu cầu từ trang khác'}, status_code=403)
            try:
                content_length = int(request.headers.get('content-length', '0') or 0)
            except ValueError:
                return JSONResponse({'detail': 'Content-Length không hợp lệ'}, status_code=400)
            if content_length < 0 or content_length > 65536:
                return JSONResponse({'detail': 'Yêu cầu quá lớn'}, status_code=413)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response

    @app.exception_handler(KeyError)
    async def not_found(request, exc):
        return JSONResponse({'detail': str(exc).strip("'")}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=400)

    @app.get('/api/health')
    def health():
        return {'status': 'ok', 'service': 'vietnamese-newsroom', 'version': __version__,
                'publishing_enabled': False}

    @app.get('/api/status')
    def status():
        return {'counts': {'topics': len(store.list_topics()), 'briefings': len(store.briefings())},
                'provider': {'configured': bool(settings.api_key), 'free_only': True,
                             'selected_model': settings.selected_model, 'ai_image_available': False},
                'scheduler': scheduler.configuration(),
                'active_jobs': [j for j in jobs.list() if j['status'] in ('queued', 'running')]}

    @app.get('/api/models')
    def models():
        try:
            catalog = provider.catalog()
        except ProviderError as exc:
            raise HTTPException(503, str(exc))
        return {'models': [{'id': m['id'], 'name': m.get('name', m['id']),
                            'context_length': m.get('context_length')} for m in catalog],
                'free_only': True, 'selected_model': settings.selected_model}

    @app.post('/api/collect', status_code=202)
    def collect(body: CollectBody):
        return jobs.submit('collect', body.model_dump(),
                           lambda p: collect_fresh(settings, store, body.max_urls, p))

    @app.get('/api/trends')
    def trends():
        return latest_trends(settings, store)

    @app.post('/api/trends/refresh', status_code=202)
    def refresh():
        return jobs.submit('trends_refresh', {}, lambda p: refresh_trends(settings, store, p))

    @app.post('/api/process', status_code=202)
    def start_process(body: ProcessBody):
        selected_trends(settings, store, body.trend_ids)
        return jobs.submit('process', body.model_dump(),
                           lambda p: process(settings, store, provider, body.model_dump(), p))

    @app.get('/api/learning')
    def learning():
        from .learning import learning_status
        return learning_status(settings, store)

    @app.post('/api/learning/train', status_code=202)
    def train():
        from .learning import run_learning
        return jobs.submit('learning', {}, lambda p: run_learning(settings, store, p))

    @app.post('/api/distill', status_code=202)
    def distill(body: DistillBody):
        from .distillation import run_distillation
        return jobs.submit('distillation', body.model_dump(), lambda p: run_distillation(
            settings, store, provider, body.model_dump(), p))

    @app.get('/api/distillation')
    def distillation():
        directory = settings.output / 'distillation'
        reports = sorted(directory.glob('*/report.json'), key=lambda path: path.stat().st_mtime,
                         reverse=True) if directory.is_dir() else []
        latest = json.loads(reports[0].read_text(encoding='utf-8')) if reports else None
        return {'latest': latest, 'runs': [str(path.parent.name) for path in reports[:20]]}

    @app.post('/api/import')
    def import_existing():
        return import_topics(settings, store)

    @app.post('/api/prepare', status_code=202)
    def prepare(body: PrepareBody):
        return jobs.submit('daily_draft', body.model_dump(),
                           lambda p: daily(body.max_topics, p, body.refresh))

    @app.get('/api/topics')
    def topics():
        return {'topics': sorted(store.list_topics(), key=lambda t: (
            not topic_is_fresh(t, settings.max_article_age_hours), -t['score']))}

    @app.get('/api/topics/{identifier}')
    def topic(identifier: str):
        return store.topic(identifier)

    @app.post('/api/topics/{identifier}/review')
    def review_topic(identifier: str, body: ReviewBody):
        return store.review('topic', identifier, body.decision, body.notes)

    @app.post('/api/briefings', status_code=202)
    def create_briefing(body: BriefBody):
        # Fail invalid selections synchronously, before entering the queue.
        if len(set(body.topic_ids)) != len(body.topic_ids):
            raise ValueError('Chủ đề bị lặp')
        for identifier in body.topic_ids:
            store.topic(identifier)
        return jobs.submit('briefing', body.model_dump(), lambda p: make_briefing(
            settings, store, provider, body.topic_ids, body.mode, body.title, p))

    @app.post('/api/student/generate', status_code=202)
    def generate_student(body: StudentBody):
        evidence = [e for t in body.topic_ids for e in store.topic(t)['evidence']]
        def generate(progress):
            from .student import student_draft
            progress('Mô hình 110M đang viết', 20)
            return student_draft(evidence, body.max_new_tokens, root=settings.root,
                                 adapter=store.config('active_student_checkpoint'))
        return jobs.submit('student', body.model_dump(), generate)

    @app.get('/api/briefings')
    def briefings():
        return {'briefings': store.briefings()}

    @app.get('/api/briefings/{identifier}')
    def briefing(identifier: str):
        return store.briefing(identifier)

    @app.post('/api/briefings/{identifier}/review')
    def review_briefing(identifier: str, body: ReviewBody):
        if body.decision == 'approved':
            brief = store.briefing(identifier)
            if any(not vietnamese_text(i['narration']) for i in brief['script']['items']):
                raise ValueError('Bản tin có lời đọc chưa phải tiếng Việt; cần dịch và duyệt lại')
        return store.review('briefing', identifier, body.decision, body.notes, body.stage)

    @app.put('/api/briefings/{identifier}/script')
    def edit_script(identifier: str, body: EditBody):
        brief = store.briefing(identifier)
        topics = [store.topic(t) for t in brief['topic_revisions']]
        script = body.script.model_dump()
        quality = check_script(script, topics)
        if not quality['passed']:
            raise ValueError('; '.join(quality['errors']))
        if any(not vietnamese_text(i['narration']) for i in script['items']):
            raise ValueError('Lời đọc phải là đoạn tiếng Việt được dẫn nguồn')
        return store.revise_script(identifier, script, {t['id']: digest(t['evidence']) for t in topics}, quality)

    @app.post('/api/briefings/{identifier}/render', status_code=202)
    def render(identifier: str):
        brief = store.briefing(identifier)
        return jobs.submit('render', {'id': identifier, 'script': brief['script']},
                           lambda p: render_briefing(settings, store, identifier, p))

    @app.get('/api/assets/{identifier}/{filename}')
    def asset(identifier: str, filename: str):
        brief = store.briefing(identifier)
        manifest = brief.get('assets', {})
        generation = manifest.get('generation', '')
        prefix = generation + '--' if generation else ''
        name = filename.removeprefix(prefix)
        allowed = {a['filename']: a for a in manifest.get('assets', [])}
        if not filename.startswith(prefix) or name not in allowed or Path(name).name != name:
            raise HTTPException(404, 'Không tìm thấy tài sản đã đăng ký')
        directory = (settings.output / 'assets' / identifier / generation).resolve()
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise HTTPException(404, 'Không tìm thấy tệp')
        with path.open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if actual != allowed[name]['sha256'] or path.stat().st_size != allowed[name]['bytes']:
            raise HTTPException(409, 'Tệp đã thay đổi; kiểm tra manifest trước khi sử dụng')
        return FileResponse(path)

    @app.get('/api/jobs')
    def job_list():
        return {'jobs': jobs.list()}

    @app.get('/api/jobs/{identifier}')
    def job(identifier: str):
        return jobs.get(identifier)

    @app.get('/api/scheduler')
    def schedule():
        return scheduler.configuration()

    @app.put('/api/scheduler')
    def update_schedule(body: ScheduleBody):
        store.set_config('schedule', body.model_dump())
        return scheduler.configuration()

    @app.post('/api/backup')
    def backup():
        return store.backup()

    web = Path(__file__).with_name('web')

    @app.get('/')
    def index():
        return FileResponse(web / 'index.html')

    @app.get('/app.js')
    def javascript():
        return FileResponse(web / 'app.js', media_type='text/javascript')

    @app.get('/style.css')
    def stylesheet():
        return FileResponse(web / 'style.css', media_type='text/css')

    @app.get('/favicon.ico', status_code=204)
    def favicon():
        from fastapi.responses import Response
        return Response(status_code=204)

    return app


app = create_app()
