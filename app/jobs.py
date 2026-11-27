"""Tiny in-memory background job runner so long scans don't block the UI."""
import logging
import threading
import time
import uuid

log = logging.getLogger("jobs")
_JOBS: dict[str, "Job"] = {}
_lock = threading.Lock()
MAX_JOBS = 20


class Job:
    def __init__(self, kind: str, params: dict):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.params = params
        self.status = "running"
        self.progress = "starting…"
        self.result = None
        self.error = None
        self.started = time.time()
        self.finished = None
        self.lock = threading.Lock()  # serialises deletes against this job's result

    def set_progress(self, msg: str):
        self.progress = msg

    def to_dict(self, with_result=True):
        d = {"id": self.id, "kind": self.kind, "params": self.params, "status": self.status,
             "progress": self.progress, "error": self.error, "started": self.started,
             "finished": self.finished}
        if with_result:
            r = self.result
            if isinstance(r, dict):  # keys starting with "_" stay server-side (e.g. the disk-usage tree)
                r = {k: v for k, v in r.items() if not k.startswith("_")}
            d["result"] = r
        return d


def start(kind: str, params: dict, fn, pass_job: bool = False) -> Job:
    """Run fn(progress) in a thread, or fn(job) with pass_job=True (for jobs that publish partial results)."""
    job = Job(kind, params)

    def run():
        try:
            job.result = fn(job if pass_job else job.set_progress)
            job.status = "done"
        except Exception as e:  # surfaced to the UI
            log.exception("job %s failed", kind)
            job.status, job.error = "error", str(e)
        job.finished = time.time()

    with _lock:
        _JOBS[job.id] = job
        for old in sorted(_JOBS.values(), key=lambda j: j.started)[:-MAX_JOBS]:
            _JOBS.pop(old.id, None)
    threading.Thread(target=run, daemon=True, name=f"job-{kind}").start()
    return job


def get(job_id: str) -> Job | None:
    return _JOBS.get(job_id)


def all_of(kind: str) -> list[Job]:
    return [j for j in list(_JOBS.values()) if j.kind == kind]


def latest(kind: str) -> Job | None:
    js = [j for j in _JOBS.values() if j.kind == kind]
    return max(js, key=lambda j: j.started) if js else None
