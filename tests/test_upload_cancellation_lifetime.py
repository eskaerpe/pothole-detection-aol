import asyncio
import os
import threading

import anyio
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.auth import AuthConfig, hash_password
from app.main import _run_upload_worker, create_app
from app.private_upload import PrivateUploadStore


def test_cancelled_upload_keeps_resources_until_worker_exits(tmp_path, monkeypatch):
    async def scenario():
        app = create_app(tmp_path / 'db', tmp_path / 'private',
                         AuthConfig(hash_password('password')), max_upload_bytes=100,
                         max_storage_bytes=200, max_active_uploads=1)
        endpoint = next(route.endpoint for route in app.routes if route.path == '/reports')
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        observed = []

        def blocked_save(self, root, stream, persist):
            started.set()
            try:
                if not release.wait(5):
                    raise RuntimeError('worker timed out')
                os.fstat(root)
                observed.append(stream.read(1))
            finally:
                finished.set()

        monkeypatch.setattr(PrivateUploadStore, 'save_reserved', blocked_save)

        def request():
            async def receive():
                return {'type': 'http.request', 'body': b'x', 'more_body': False}
            return Request({'type': 'http', 'method': 'POST', 'path': '/reports',
                            'headers': [(b'x-road-location', b'A'),
                                        (b'x-observed-date', b'2026-11-27'),
                                        (b'x-consent', b'true'),
                                        (b'content-type', b'video/mp4')]}, receive)

        async with app.router.lifespan_context(app):
            task = asyncio.create_task(endpoint(request()))
            try:
                assert await asyncio.to_thread(started.wait, 5)
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
                with pytest.raises(HTTPException) as exc:
                    await endpoint(request())
                assert exc.value.status_code == 503
            finally:
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert await asyncio.to_thread(finished.wait, 5)
            assert observed == [b'x']

    asyncio.run(scenario())


def test_worker_result_and_exception_propagate():
    async def scenario():
        assert await _run_upload_worker(lambda: 42) == 42
        def fail():
            raise ValueError('worker failure')
        with pytest.raises(ValueError, match='worker failure'):
            await _run_upload_worker(fail)
    asyncio.run(scenario())


def test_anyio_cancellation_waits_for_worker():
    async def scenario():
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        async def run():
            with anyio.CancelScope() as scope:
                scopes.append(scope)
                await _run_upload_worker(worker)
        def worker():
            started.set()
            if not release.wait(5):
                raise RuntimeError('worker timed out')
            finished.set()
        scopes = []
        task = asyncio.create_task(run())
        try:
            assert await asyncio.to_thread(started.wait, 5)
            scopes[0].cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
            await task
        assert finished.is_set()
    asyncio.run(scenario())
