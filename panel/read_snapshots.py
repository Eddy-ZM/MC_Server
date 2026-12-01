"""Bounded background reads for HTTP displays, never for mutation admission.

Callers must recheck every start/stop/write guard through the original methods.
Cached display capabilities may be stale and should be masked by the HTTP layer.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field
import math
import threading
import time

_MISSING=object()
_ALL=object()


@dataclass
class _Entry:
    value: object = _MISSING
    produced_at: float | None = None
    attempted_at: float | None = None
    failed: bool = False
    expired: bool = True
    generation: int = 0
    token: object | None = None
    ready: threading.Event = field(default_factory=threading.Event)


class BoundedReadSnapshots:
    """At most four workers and 32 cached/in-flight keys, with detached values.

    Cold and expired warm gets wait at most wait_timeout (capped at one
    second), then retain any existing baseline. Producer errors remain
    private, preserve the baseline and retry after max_age. Invalidation keeps
    the baseline but discards any completion from the older generation.
    """
    def __init__(self, *, max_workers=4, max_keys=32, clock=time.monotonic):
        if type(max_workers) is not int or not 1<=max_workers<=4:
            raise ValueError('max_workers must be between one and four')
        if type(max_keys) is not int or not 1<=max_keys<=32:
            raise ValueError('max_keys must be between one and 32')
        self._clock=clock
        self._max_keys=max_keys
        self._lock=threading.Lock()
        self._entries=OrderedDict()
        self._closed=False
        self._pool=ThreadPoolExecutor(max_workers=max_workers,thread_name_prefix='mc-read-snapshot')

    @staticmethod
    def _duration(value, name):
        if type(value) not in (int,float) or not math.isfinite(value) or value<0:
            raise ValueError(name+' must be a finite nonnegative number')
        return float(value)

    def get(self, key, producer, *, wait_timeout=.25, max_age=2):
        hash(key)
        if not callable(producer):raise TypeError('producer must be callable')
        wait_timeout=min(1.,self._duration(wait_timeout,'wait_timeout'))
        max_age=self._duration(max_age,'max_age')
        with self._lock:
            entry=self._entries.get(key)
            if entry is None and not self._closed:
                if len(self._entries)>=self._max_keys:
                    victim=next((name for name,item in self._entries.items() if item.token is None),_MISSING)
                    if victim is _MISSING:
                        return self._unavailable()
                    del self._entries[victim]
                entry=_Entry()
                self._entries[key]=entry
            if entry is None:return self._unavailable()
            self._entries.move_to_end(key)
            now=self._clock()
            stale=(entry.expired or entry.value is _MISSING or
                   now-entry.produced_at>=max_age)
            retry=(not entry.failed or entry.expired or entry.attempted_at is None or
                   now-entry.attempted_at>=max_age)
            if stale and retry and entry.token is None and not self._closed:
                token=object();entry.token=token
                entry.ready=threading.Event()
                entry.attempted_at=now
                try:
                    self._pool.submit(self._produce,key,entry,token,entry.generation,producer,entry.ready)
                except RuntimeError:
                    entry.token=None;entry.failed=True;entry.expired=False;entry.ready.set()
            waiting=entry.token is not None
            event=entry.ready
        if waiting and wait_timeout:event.wait(wait_timeout)
        return self._snapshot(key,entry)

    @staticmethod
    def _unavailable():
        return {'value':None,'pending':True,'refreshing':False,'age_seconds':None,'failed':True}

    def _snapshot(self,key,entry):
        with self._lock:
            # A cold waiter may have been evicted after its producer completed.
            # Its detached entry still belongs to that exact request/key.
            value=entry.value
            pending=value is _MISSING
            result={'value':None,'pending':pending,
                    'refreshing':(entry.token is not None or entry.expired) and not self._closed,
                    'age_seconds':None if entry.produced_at is None else max(0.,self._clock()-entry.produced_at),
                    'failed':bool(entry.failed or self._closed)}
        if not pending:
            try:result['value']=deepcopy(value)
            except Exception:
                result.update(value=None,pending=True,failed=True)
        return result

    def _produce(self,key,entry,token,generation,producer,event):
        success=False;value=None
        try:
            value=deepcopy(producer())
            success=True
        except Exception:
            # Never surface exceptions, tracebacks, paths or credentials in a
            # read response. The HTTP layer receives only the failed flag.
            pass
        finally:
            with self._lock:
                if self._entries.get(key) is entry and entry.token is token:
                    entry.token=None
                    if entry.generation==generation and not self._closed:
                        entry.attempted_at=self._clock()
                        entry.failed=not success
                        entry.expired=False
                        if success:
                            entry.value=value
                            entry.produced_at=self._clock()
            event.set()

    def invalidate(self,key=_ALL):
        """Expire one key, or every key with no argument, retaining last good data."""
        if key is not _ALL:hash(key)
        with self._lock:
            entries=list(self._entries.values()) if key is _ALL else [self._entries.get(key)]
            for entry in entries:
                if entry is not None:
                    entry.generation+=1
                    entry.expired=True

    def close(self, *, wait=False):
        with self._lock:
            self._closed=True
            for entry in self._entries.values():entry.ready.set()
        self._pool.shutdown(wait=wait,cancel_futures=True)
