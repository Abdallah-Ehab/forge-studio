import asyncio
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from forge_core.errors import ValidationFailed
from forge_core.events import EventLog

WRITER = """
import sys
from pathlib import Path
from forge_core.events import EventLog
log = EventLog(Path(sys.argv[1]), "demo")
for i in range(int(sys.argv[3])):
    log.append("agent.message", {"text": f"{sys.argv[2]}-{i}"}, "agent")
"""


def _writer(path: Path, name: str, count: int) -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-c", WRITER, str(path), name, str(count)])


@pytest.fixture
def events(tmp_path: Path) -> EventLog:
    return EventLog(tmp_path / "events.jsonl", "demo")


def _say(events: EventLog, text: str) -> None:
    events.append("agent.message", {"text": text}, "agent")


def test_replay_is_deterministic(events: EventLog) -> None:
    for i in range(20):
        _say(events, str(i))
    everything = list(events.read())
    assert [e.seq for e in everything] == list(range(1, 21))
    assert list(events.read()) == everything
    assert list(EventLog(events.path, "demo").read(since=12)) == everything[12:]
    assert list(events.read(since=99)) == []
    assert events.last_seq() == 20


def test_long_events(events: EventLog) -> None:
    for size in (10, 200_000, 3_000_000, 10):
        _say(events, "x" * size)
    assert [(e.seq, len(e.data["text"])) for e in events.read()] == [
        (1, 10), (2, 200_000), (3, 3_000_000), (4, 10),
    ]  # fmt: skip


def test_invalid_event_is_not_written(events: EventLog) -> None:
    with pytest.raises(ValidationFailed):
        events.append("agent.message", {}, "agent")
    assert list(events.read()) == []


@pytest.mark.parametrize("before", [0, 1, 3])
def test_half_written_line_is_dropped(events: EventLog, before: int) -> None:
    for i in range(before):
        _say(events, str(i))
    with open(events.path, "ab") as handle:
        handle.write(b'{"seq":99,"ts"')
    assert [e.seq for e in events.read()] == list(range(1, before + 1))
    _say(events, "after")
    assert [e.seq for e in events.read()] == list(range(1, before + 2))


async def test_two_processes_and_a_follower(events: EventLog) -> None:
    _say(events, "first")
    writers = [_writer(events.path, name, 100) for name in "ab"]
    seen = []

    async def collect() -> None:
        async for event in events.follow(since=1):
            seen.append(event)
            if len(seen) == 210:
                return

    task = asyncio.create_task(collect())
    for i in range(10):
        await asyncio.to_thread(_say, events, f"local-{i}")
    await asyncio.wait_for(task, 30)
    assert [w.wait() for w in writers] == [0, 0]
    assert [e.seq for e in seen] == list(range(2, 212))
    for name, count in (("a", 100), ("b", 100), ("local", 10)):
        texts = [e.data["text"] for e in seen if e.data["text"].startswith(f"{name}-")]
        assert texts == [f"{name}-{i}" for i in range(count)]
    assert seen == list(events.read(since=1))


def test_follow_sync_stops(events: EventLog) -> None:
    _say(events, "one")
    stop = threading.Event()
    got = []
    for event in events.follow_sync(0, stop):
        got.append(event.seq)
        stop.set()
    assert got == [1]
