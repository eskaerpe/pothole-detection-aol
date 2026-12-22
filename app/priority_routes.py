"""Route dashboard prioritas dan verifikasi berkala (memakai login admin yang sama)."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.priority_store import PriorityConflict, PriorityNotFound, PriorityStore


class AnswerPayload(BaseModel):
    response: Literal['belum_ditangani', 'sedang_dikerjakan', 'sudah_ditangani']
    note: str | None = Field(default=None, max_length=500)


class SettingsPayload(BaseModel):
    interval_months: Literal[3, 6, 12]


def _http(exc):
    if isinstance(exc, PriorityNotFound):
        return HTTPException(404, str(exc))
    if isinstance(exc, PriorityConflict):
        return HTTPException(409, str(exc))
    return HTTPException(422, str(exc))


def build_priority_router(store: PriorityStore, auth, templates) -> APIRouter:
    router = APIRouter()

    def page(request: Request, view: str):
        response = templates.TemplateResponse(
            request, 'pemerintah.html',
            {'authenticated': auth.has_valid_session(request), 'view': view})
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @router.get('/dashboard', response_class=HTMLResponse)
    def dashboard_page(request: Request):
        return page(request, 'dashboard')

    @router.get('/verifikasi', response_class=HTMLResponse)
    def verification_page(request: Request):
        return page(request, 'verifikasi')

    @router.get('/admin/priority')
    def priority(sort: Literal['score', 'potholes', 'reports', 'age', 'unhandled', 'name'] = 'score',
                 dir: Literal['asc', 'desc'] = 'desc', _=Depends(auth.require_session)):
        store.refresh()
        return store.overview(sort, dir)

    @router.get('/admin/priority/segments/{segment_id}')
    def priority_segment(segment_id: str, _=Depends(auth.require_session)):
        store.refresh()
        try:
            return store.segment_detail(segment_id)
        except (PriorityNotFound, ValueError) as exc:
            raise _http(exc) from None

    @router.get('/admin/verification')
    def verification(_=Depends(auth.require_session)):
        store.refresh()
        return store.verification_view()

    @router.post('/admin/verification/tasks/{task_id}')
    def answer(task_id: str, payload: AnswerPayload, _=Depends(auth.require_csrf)):
        try:
            return store.answer_task(task_id, payload.response, payload.note, actor='admin')
        except ValueError as exc:
            raise _http(exc) from None
        except PriorityNotFound as exc:
            raise _http(exc) from None

    @router.post('/admin/verification/settings')
    def settings(payload: SettingsPayload, _=Depends(auth.require_csrf)):
        try:
            return store.set_interval(payload.interval_months)
        except ValueError as exc:
            raise _http(exc) from None

    @router.post('/admin/verification/run-now', status_code=201)
    def run_now(_=Depends(auth.require_csrf)):
        store.sync_from_reviews()
        try:
            return store.run_now()
        except ValueError as exc:
            raise _http(exc) from None

    @router.post('/admin/verification/close-now')
    def close_now(_=Depends(auth.require_csrf)):
        try:
            return store.close_now()
        except ValueError as exc:
            raise _http(exc) from None

    return router
