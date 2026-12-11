"""Bounded keyword searches shared by concurrent SSE clients in this worker."""

import threading
import time
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass, field


@dataclass
class _Search:
    cancelled: threading.Event = field(default_factory=threading.Event)
    listeners: set = field(default_factory=set)
    events: list = field(default_factory=list)
    started: bool = False


class SearchPool:
    def __init__(self, priority, workers, load, token_valid, *, limit=64, ttl=60, clock=time.monotonic):
        self._rank = {source: i for i, source in enumerate(priority)}
        self._workers = workers
        self._load = load
        self._token_valid = token_valid
        self._limit = limit
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._jobs = {}
        self._active = 0
        self._cache = OrderedDict()

    def subscribe(self, source, keyword, out):
        key = source, keyword
        with self._lock:
            cached = self._cache.get(key)
            if cached:
                expires, events = cached
                if self._clock() < expires and all(self._token_valid(data['token'])
                                                   for event, data in events if event == 'result'):
                    self._cache.move_to_end(key)
                    for event in events:
                        out.put(event)
                    return
                del self._cache[key]
            job = self._jobs.get(key)
            if job is None:
                job = self._jobs[key] = _Search()
            for event in job.events:
                out.put(event)
            job.listeners.add(out)
            self._schedule()

    def unsubscribe(self, out):
        with self._lock:
            for key, job in list(self._jobs.items()):
                job.listeners.discard(out)
                if not job.listeners:
                    job.cancelled.set()
                    del self._jobs[key]

    def _schedule(self):
        # Keep new domestic searches ahead of the previous browser's queued tail.
        while self._active < self._workers:
            waiting = (key for key, job in self._jobs.items() if not job.started)
            key = min(waiting, key=lambda k: self._rank[k[0]], default=None)
            if key is None:
                return
            job = self._jobs[key]
            job.started = True
            self._active += 1
            threading.Thread(target=self._run, args=(key, job), daemon=True).start()

    def _run(self, key, job):
        source, keyword = key
        timed_out = False
        error = None
        count = 0
        try:
            with closing(self._load(source, keyword, job.cancelled)) as events:
                for event in events:
                    with self._lock:
                        if job.cancelled.is_set():
                            break
                        count += event[0] == 'result'
                        job.events.append(event)
                        for listener in job.listeners:
                            listener.put(event)
        except TimeoutError:
            timed_out = True
        except Exception as exc:
            error = str(exc)
        finally:
            with self._lock:
                # A disconnected browser may already have been replaced by a new job for this key.
                if self._jobs.get(key) is job:
                    del self._jobs[key]
                    if error is None:
                        event = 'source_done', {'source': source, 'count': count, 'timed_out': timed_out}
                        if job.events and not timed_out:
                            self._cache[key] = self._clock() + self._ttl, [*job.events, event]
                            if len(self._cache) > self._limit:
                                self._cache.popitem(last=False)
                    else:
                        event = 'source_error', {'source': source, 'message': error}
                    for listener in job.listeners:
                        listener.put(event)
                self._active -= 1
                self._schedule()
