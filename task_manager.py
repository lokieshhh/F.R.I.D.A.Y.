"""Lightweight bounded background task runner and event bus for FRIDAY."""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable


@dataclass
class BackgroundTask:
    """Tracks one background operation or scheduled job."""

    task_id: str
    label: str
    kind: str = "task"
    status: str = "queued"
    announce: bool = True
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    finished_at: str | None = None
    result: Any = None
    error: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "label": self.label,
            "kind": self.kind,
            "status": self.status,
            "announce": self.announce,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "result": self.result,
            "error": self.error,
        }


class TaskManager:
    """Runs slow read/search operations off the voice loop and emits lifecycle events."""

    def __init__(self, max_workers: int = 2) -> None:
        self._max_workers = max_workers
        self._executor: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()
        self._tasks: dict[str, BackgroundTask] = {}
        self._futures: dict[str, Future[Any]] = {}
        self._listeners: list[Callable[[str, dict[str, Any]], None]] = []
        self._seq = 0
        self._closed = False

    def _get_executor(self) -> ThreadPoolExecutor:
        if self._executor is None or self._closed:
            self._closed = False
            self._executor = ThreadPoolExecutor(
                max_workers=self._max_workers,
                thread_name_prefix="friday-bg",
            )
        return self._executor

    def subscribe(self, listener: Callable[[str, dict[str, Any]], None]) -> None:
        """Register an event bus callback receiving (event_name, task_dict)."""
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def clear_listeners(self) -> None:
        with self._lock:
            self._listeners.clear()

    def _publish(self, event_name: str, task_snapshot: dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(event_name, task_snapshot)
            except Exception as exc:
                print(f"[tasks] Event listener error ({event_name}): {exc}")

    def submit(
        self,
        label: str,
        fn: Callable[[threading.Event], Any],
        kind: str = "task",
        announce: bool = True,
    ) -> dict[str, Any]:
        """Queue a non-blocking task and return its initial metadata immediately."""
        with self._lock:
            self._seq += 1
            task_id = f"t{self._seq}"
            task = BackgroundTask(task_id=task_id, label=label, kind=kind, announce=announce)
            self._tasks[task_id] = task
            # Keep bounded history of finished tasks to guard 15.2 GB system RAM
            if len(self._tasks) > 30:
                finished_ids = [
                    tid for tid, t in self._tasks.items()
                    if t.status in {"completed", "failed", "cancelled"}
                ]
                for tid in finished_ids[: len(self._tasks) - 30]:
                    self._tasks.pop(tid, None)
                    self._futures.pop(tid, None)

            executor = self._get_executor()

        snapshot = task.to_dict()
        self._publish("task_queued", snapshot)

        def _worker() -> None:
            if task.cancel_event.is_set():
                with self._lock:
                    task.status = "cancelled"
                    task.finished_at = datetime.now().isoformat(timespec="seconds")
                    snap = task.to_dict()
                self._publish("task_cancelled", snap)
                return

            with self._lock:
                task.status = "running"
                start_snap = task.to_dict()
            self._publish("task_started", start_snap)

            try:
                outcome = fn(task.cancel_event)
                with self._lock:
                    if task.cancel_event.is_set():
                        task.status = "cancelled"
                        ev_name = "task_cancelled"
                    else:
                        task.status = "completed"
                        task.result = outcome
                        ev_name = "task_completed"
                    task.finished_at = datetime.now().isoformat(timespec="seconds")
                    end_snap = task.to_dict()
                self._publish(ev_name, end_snap)
            except Exception as exc:
                with self._lock:
                    task.status = "failed"
                    task.error = str(exc)
                    task.finished_at = datetime.now().isoformat(timespec="seconds")
                    err_snap = task.to_dict()
                self._publish("task_failed", err_snap)

        fut = executor.submit(_worker)
        with self._lock:
            self._futures[task_id] = fut
        return snapshot

    def list_tasks(self, include_done: bool = True) -> list[dict[str, Any]]:
        """Return tracked background tasks ordered newest-first."""
        with self._lock:
            items = list(self._tasks.values())
        if not include_done:
            items = [t for t in items if t.status in {"queued", "running"}]
        return [t.to_dict() for t in reversed(items)]

    def cancel(self, task_id: str) -> dict[str, Any]:
        """Cancel a queued or running task by ID, or 'all' active tasks."""
        target = task_id.strip().lower()
        cancelled: list[str] = []
        with self._lock:
            if target == "all":
                targets = [t for t in self._tasks.values() if t.status in {"queued", "running"}]
            else:
                found = self._tasks.get(target)
                targets = [found] if found is not None else []

            for task in targets:
                if task.status in {"queued", "running"}:
                    task.cancel_event.set()
                    fut = self._futures.get(task.task_id)
                    if fut is not None and fut.cancel():
                        task.status = "cancelled"
                        task.finished_at = datetime.now().isoformat(timespec="seconds")
                    cancelled.append(task.task_id)

        if not targets:
            return {"status": "not_found", "task_id": task_id}
        if not cancelled:
            return {"status": "already_finished", "task_id": task_id}
        return {"status": "cancelled", "cancelled_ids": cancelled}

    def wait_for_idle(self, timeout: float = 3.0) -> bool:
        """Wait briefly for queued/running tasks (helpful in tests)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.list_tasks(include_done=False):
                return True
            time.sleep(0.02)
        return False

    def shutdown(self, wait: bool = False) -> None:
        """Cancel active tasks and shut down the worker pool cleanly."""
        self.cancel("all")
        with self._lock:
            executor = self._executor
            self._executor = None
            self._closed = True
        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=True)


manager = TaskManager()
