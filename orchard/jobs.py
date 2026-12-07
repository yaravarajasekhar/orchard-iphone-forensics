"""Background jobs with progress, a live log and a final result."""
from __future__ import annotations

import threading
import traceback
import uuid

from .util import now_iso


class Job:
    def __init__(self, kind: str, title: str):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.title = title
        self.status = "running"
        self.progress = 0.0
        self.message = "Starting"
        self.steps: list[dict] = []
        self.log: list[dict] = []
        self.result = None
        self.error = None
        self.started = now_iso()
        self.finished = None
        self.attention = None  # a message the examiner must act on now (e.g. "unlock the iPhone")
        self.cancel = threading.Event()  # set by the UI's Cancel; long jobs check it
        self._lock = threading.Lock()

    def set(self, progress: float | None = None, message: str | None = None):
        with self._lock:
            if progress is not None:
                self.progress = max(0.0, min(1.0, progress))
            if message:
                self.message = message

    def add_log(self, msg: str, level: str = "info"):
        with self._lock:
            self.log.append({"ts": now_iso(), "level": level, "msg": msg})

    def step(self, sid: str, **kw):
        with self._lock:
            for s in self.steps:
                if s["id"] == sid:
                    s.update(kw)
                    return
            self.steps.append({"id": sid, **kw})

    def as_dict(self, since: int = 0) -> dict:
        with self._lock:
            return {"id": self.id, "kind": self.kind, "title": self.title, "status": self.status,
                    "progress": round(self.progress, 4), "message": self.message, "steps": list(self.steps),
                    "log": self.log[since:], "log_total": len(self.log), "result": self.result,
                    "error": self.error, "started": self.started, "finished": self.finished,
                    "attention": self.attention}


class JobManager:
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self.on_finish = None  # called after every job ends (the server forgets cached answers then)

    def running(self) -> bool:
        return any(j.status == "running" for j in list(self.jobs.values()))

    def start(self, kind: str, title: str, fn, *args, **kwargs) -> Job:
        job = Job(kind, title)
        self.jobs[job.id] = job

        def runner():
            try:
                job.result = fn(job, *args, **kwargs)
                job.status = "done"
                job.set(1.0, job.message if job.message and job.progress >= 1 else "Done")
            except Exception as e:  # surface every failure to the UI
                job.status = "error"
                job.error = str(e) or type(e).__name__
                job.add_log(f"{type(e).__name__}: {e}", "error")
                job.add_log(traceback.format_exc(limit=6), "debug")
            finally:
                job.finished = now_iso()
                if self.on_finish:
                    try:
                        self.on_finish()
                    except Exception:
                        pass

        threading.Thread(target=runner, daemon=True, name=f"job-{job.id}").start()
        return job

    def get(self, jid: str) -> Job | None:
        return self.jobs.get(jid)
