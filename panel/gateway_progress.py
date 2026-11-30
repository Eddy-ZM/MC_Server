"""Measured, bounded progress events; percentages describe the current phase."""
from __future__ import annotations

import time


class ProgressReporter:
    def __init__(self, callback=None, *, clock=time.monotonic, interval=0.25):
        self.callback=callback
        self.clock=clock
        self.interval=interval
        self.last_key=None
        self.last_time=None

    def emit(self,stage,message,*,completed=None,total=None,unit=None,force=False,finished=False):
        if self.callback is None:return
        measured=type(completed) is int and completed>=0
        known=type(total) is int and total>=0 and measured and completed<=total
        percent=(completed*100/total if total else 100.0 if finished else None) if known else None
        event={'stage':stage,'message':message,'percent':percent,
               'completed':completed if measured else None,'total':total if known else None,'unit':unit}
        key=(stage,message,unit,event['total'])
        now=self.clock()
        if not force and key==self.last_key and self.last_time is not None and now-self.last_time<self.interval:return
        self.last_key,self.last_time=key,now
        try:self.callback(event)
        except Exception:
            # UI/persistence observers cannot corrupt an otherwise valid copy.
            pass


class CopyProgress:
    """Aggregate the exact byte counts of the planned tree-copy operations."""
    def __init__(self,reporter,total_bytes,total_files):
        self.reporter=reporter
        self.total_bytes=total_bytes
        self.total_files=total_files
        self.completed_bytes=0
        self.completed_files=0
        self.message='正在复制运行文件和存档副本'

    def report(self,*,force=False,finished=False):
        completed,total,unit=(self.completed_bytes,self.total_bytes,'bytes') if self.total_bytes else (self.completed_files,self.total_files,'files')
        if completed==total and not finished:total=None
        self.reporter.emit('copying',self.message,completed=completed,total=total,unit=unit,force=force,finished=finished)

    def begin(self,message):
        self.message=message
        self.report(force=True)

    def advance(self,count):
        self.completed_bytes+=count
        # Reaching the byte total is published only after the copy/hash checks.
        if self.completed_bytes<self.total_bytes:self.report()

    def file_verified(self):
        self.completed_files+=1

    def tree_verified(self):
        if self.completed_bytes==self.total_bytes and self.completed_files==self.total_files:
            self.report(force=True,finished=True)
        elif self.completed_bytes<self.total_bytes:self.report()
