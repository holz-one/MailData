import queue
import threading
import time
import uuid
from datetime import datetime
from typing import Callable, Any, Optional


class JobQueue:
    """
    Thread-safe sequential job queue with real-time progress tracking.
    Executes one background task at a time to prevent DuckDB database write locks
    and mbox file collisions.
    """

    def __init__(self, max_history: int = 50):
        self._queue = queue.Queue()
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._worker_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._current_job_id: Optional[str] = None
        self.max_history = max_history
        self._ensure_worker()

    def _ensure_worker(self):
        with self._lock:
            if self._worker_thread is None or not self._worker_thread.is_alive():
                self._stop_event.clear()
                self._worker_thread = threading.Thread(
                    target=self._worker_loop, daemon=True, name="MailData-JobWorker"
                )
                self._worker_thread.start()

    def enqueue(
        self,
        name: str,
        func: Callable,
        args: tuple = (),
        kwargs: Optional[dict] = None,
        job_type: str = "archive",
    ) -> str:
        """Enqueues a new background job and returns its unique job ID."""
        self._ensure_worker()
        job_id = f"job_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        now = datetime.now().isoformat()
        job = {
            "id": job_id,
            "name": name,
            "type": job_type,
            "status": "queued",  # queued, running, completed, failed
            "progress": 0,
            "processed": 0,
            "total": 0,
            "current_step": "Waiting in queue...",
            "created_at": now,
            "started_at": None,
            "completed_at": None,
            "result": None,
            "error": None,
        }
        with self._lock:
            self._jobs[job_id] = job
            self._trim_history()

        self._queue.put((job_id, func, args, kwargs or {}))
        return job_id

    def _trim_history(self):
        """Trims completed or failed jobs beyond max_history."""
        completed = [
            jid
            for jid, j in self._jobs.items()
            if j["status"] in ("completed", "failed")
        ]
        if len(completed) > self.max_history:
            completed.sort(
                key=lambda jid: self._jobs[jid].get("created_at", "")
            )
            to_remove = completed[: len(completed) - self.max_history]
            for jid in to_remove:
                del self._jobs[jid]

    def _worker_loop(self):
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue

            job_id, func, args, kwargs = item
            with self._lock:
                self._current_job_id = job_id
                job = self._jobs.get(job_id)
                if not job:
                    self._queue.task_done()
                    continue
                job["status"] = "running"
                job["started_at"] = datetime.now().isoformat()
                job["current_step"] = "Starting job..."
                job["progress"] = 0

            # Real-time progress updater passed into func
            def update_progress(processed: int, total: int, step: str):
                with self._lock:
                    j = self._jobs.get(job_id)
                    if j:
                        j["processed"] = processed
                        j["total"] = total
                        j["current_step"] = step
                        if total > 0:
                            j["progress"] = min(
                                100, max(0, int((processed / total) * 100))
                            )
                        elif processed > 0:
                            j["progress"] = 50

            kwargs_copy = dict(kwargs)
            kwargs_copy["progress_callback"] = update_progress

            try:
                res = func(*args, **kwargs_copy)
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job:
                        job["status"] = "completed"
                        job["progress"] = 100
                        job["completed_at"] = datetime.now().isoformat()
                        job["result"] = res
                        if isinstance(res, dict) and "message" in res:
                            job["current_step"] = res["message"]
                        else:
                            job["current_step"] = "Completed successfully."
            except Exception as e:
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job:
                        job["status"] = "failed"
                        job["completed_at"] = datetime.now().isoformat()
                        job["error"] = str(e)
                        job["current_step"] = f"Failed: {str(e)}"
            finally:
                with self._lock:
                    self._current_job_id = None
                self._queue.task_done()

    def get_job(self, job_id: str) -> Optional[dict]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def get_all_jobs(self) -> list[dict]:
        with self._lock:
            jobs = list(self._jobs.values())
            jobs.sort(key=lambda j: j.get("created_at", ""), reverse=True)
            return [dict(j) for j in jobs]

    def get_summary(self) -> dict:
        with self._lock:
            running = None
            queued = 0
            for j in self._jobs.values():
                if j["status"] == "running":
                    running = dict(j)
                elif j["status"] == "queued":
                    queued += 1
            return {
                "running": running,
                "queued_count": queued,
                "total_jobs": len(self._jobs),
            }

    def clear_completed(self) -> int:
        with self._lock:
            to_del = [
                jid
                for jid, j in self._jobs.items()
                if j["status"] in ("completed", "failed")
            ]
            for jid in to_del:
                del self._jobs[jid]
            return len(to_del)


# Global job queue singleton
job_queue = JobQueue()
