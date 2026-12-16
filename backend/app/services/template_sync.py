"""A single in-process catalog refresh, shared by blocking and polling clients.

Registry requests have their own worker so a slow registry cannot occupy the
job consumer that samples traffic. Only the current future and last report are
kept. After a panel restart the caller can request another incremental sync.
"""
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from app.services.template_service import TemplateService

logger = logging.getLogger(__name__)


class TemplateSync:
    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='template-sync')
        self._lock = threading.Lock()
        self._current = None
        self._last = None

    def _collect(self):
        """Called under the lock. Never wait for network work while holding it."""
        if not self._current or not self._current[1].done():
            return
        sync_id, future = self._current
        self._current = None
        try:
            self._last = {'id': sync_id, 'status': 'completed', 'result': future.result()}
        except Exception:
            logger.exception('Template sync %s failed', sync_id)
            self._last = {'id': sync_id, 'status': 'failed'}

    def start(self, background):
        with self._lock:
            self._collect()
            if not self._current:
                self._current = (uuid.uuid4().hex, self._pool.submit(TemplateService.sync_templates))
            sync_id, future = self._current
        if background:
            return {'id': sync_id, 'status': 'running'}
        return future.result()

    def status(self, sync_id=None):
        with self._lock:
            self._collect()
            if self._current and sync_id in (None, self._current[0]):
                return {'id': self._current[0], 'status': 'running'}
            if self._last and sync_id in (None, self._last['id']):
                return self._last
            return {'status': 'expired', 'id': sync_id} if sync_id else {'status': 'idle'}


template_sync = TemplateSync()
