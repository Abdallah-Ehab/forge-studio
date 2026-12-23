"""Append-only event log. The file is the bus: every process that follows it sees every event."""

import asyncio
import json
import os
import re
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

from forge_core.event_types import validate_payload
from forge_core.files import file_lock
from forge_core.schemas import Actor, Event, utcnow

POLL_INTERVAL_S = 0.05
_BATCH_BYTES = 1 << 20
_SEQ = re.compile(rb'\{"seq":(\d+),')


def _seq_of(line: bytes) -> int:
    match = _SEQ.match(line)
    return int(match[1]) if match else int(json.loads(line)["seq"])


class _Tail:
    """Reads complete lines from a growing file, remembering where it stopped."""

    def __init__(self, path: Path, since: int) -> None:
        self.path = path
        self.since = since
        self.offset = 0

    def read_batch(self) -> list[Event]:
        """The next events after `since`, about 1 MiB at a time. Empty when there is nothing new."""
        events: list[Event] = []
        try:
            handle = open(self.path, "rb")
        except FileNotFoundError:
            return events
        with handle:
            handle.seek(self.offset)
            size = 0
            while not events or size < _BATCH_BYTES:
                line = handle.readline()
                if not line.endswith(b"\n"):  # end of file, or an append in progress
                    break
                self.offset += len(line)
                if _seq_of(line) > self.since:
                    size += len(line)
                    event = Event.model_validate_json(line)
                    self.since = event.seq
                    events.append(event)
        return events


class EventLog:
    """The `events.jsonl` of one project."""

    def __init__(self, path: Path, project_id: str) -> None:
        self.path = path
        self.project_id = project_id
        self._lock_path = path.parent / ".forge" / "events.lock"

    def append(self, event_type: str, data: Any, actor: Actor) -> Event:
        """Validate, number and persist an event. Safe across threads and processes."""
        payload = validate_payload(event_type, data)
        with file_lock(self._lock_path), open(self.path, "a+b") as handle:
            event = Event(
                seq=self._last_seq(handle) + 1,
                ts=utcnow(),
                project_id=self.project_id,
                type=event_type,
                actor=actor,
                data=payload,
            )
            handle.write(event.model_dump_json().encode() + b"\n")
        return event

    @staticmethod
    def _last_seq(handle: Any) -> int:
        """Sequence number of the last complete line. Drops a half-written line left by a crash."""
        end = handle.seek(0, os.SEEK_END)
        if end == 0:
            return 0
        tail = b""
        position = end
        while position > 0 and tail.count(b"\n") < 2:
            step = min(1 << 16, position)
            position -= step
            handle.seek(position)
            tail = handle.read(step) + tail
        complete = tail.rfind(b"\n") + 1
        if complete < len(tail):
            handle.truncate(position + complete)
        lines = tail[:complete].splitlines()
        return _seq_of(lines[-1]) if lines else 0

    def last_seq(self) -> int:
        if not self.path.exists():
            return 0
        with file_lock(self._lock_path), open(self.path, "r+b") as handle:
            return self._last_seq(handle)

    def read(self, since: int = 0) -> Iterator[Event]:
        """Events with `seq > since` that exist now, in order."""
        tail = _Tail(self.path, since)
        while batch := tail.read_batch():
            yield from batch

    def of_type(self, event_type: str, since: int = 0) -> list[Event]:
        """Stored events of one type after `since`. Skips the others unread, as a log can be long."""
        mark = f'"type":"{event_type}"'.encode()  # inside a text its quotes would be escaped
        try:
            with open(self.path, "rb") as handle:
                lines = [x for x in handle if mark in x and x.endswith(b"\n") and _seq_of(x) > since]
        except FileNotFoundError:
            return []
        return [e for e in map(Event.model_validate_json, lines) if e.type == event_type]

    async def follow(self, since: int = 0) -> AsyncIterator[Event]:
        """Stored events after `since`, then new ones from any process, without gaps or repeats."""
        tail = _Tail(self.path, since)
        while True:
            batch = await asyncio.to_thread(tail.read_batch)
            for event in batch:
                yield event
            if not batch:
                await asyncio.sleep(POLL_INTERVAL_S)

    def follow_sync(self, since: int, stop: threading.Event) -> Iterator[Event]:
        """Blocking version of `follow`, ending when `stop` is set."""
        tail = _Tail(self.path, since)
        while not stop.is_set():
            batch = tail.read_batch()
            yield from batch
            if not batch:
                stop.wait(POLL_INTERVAL_S)


def replay(events: Iterator[Event], speed: float = 1.0) -> Iterator[Event]:
    """Yield events with their original spacing divided by `speed`. Pauses are capped at 2 s."""
    previous = None
    for event in events:
        if previous is not None and speed > 0:
            time.sleep(min(2.0, max(0.0, (event.ts - previous).total_seconds())) / speed)
        previous = event.ts
        yield event
