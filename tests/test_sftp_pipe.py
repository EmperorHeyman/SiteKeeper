"""Uploads and downloads over a real SFTP session, against an awkward server.

Regression first: an upload the server refused part of used to be reported as
a success, and the atomic rename then put the damaged copy over the live file.
"""
import os
import time

import pytest

from sftpserver import Server
from mysql_runner.transfer import sftp_pipe
from mysql_runner.transfer.base import TransferError, WriteRefused

KB = 1024
#: Around every edge: nothing, one byte, a request more or less, the reads
#: sent before the size is known, the write window, and well past all of them.
SIZES = [0, 1, 32 * KB - 1, 32 * KB, 32 * KB + 1, 256 * KB, 256 * KB + 5, 5 * KB * KB + 7]


def noise(size):
    return os.urandom(size)


@pytest.fixture
def server(tmp_path):
    root = tmp_path / "server"
    root.mkdir()
    server = Server(root)
    yield server
    server.close()


@pytest.fixture
def fs(server):
    return server.connect()


@pytest.fixture
def local(tmp_path):
    folder = tmp_path / "local"
    folder.mkdir()
    return folder


def on_server(server, name):
    return open(os.path.join(server.root, name), "rb").read()


def put(server, name, data):
    path = os.path.join(server.root, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


# ----- up -----------------------------------------------------------------
@pytest.mark.parametrize("size", SIZES)
def test_what_goes_up_is_what_was_here(server, fs, local, size):
    data = noise(size)
    (local / "a").write_bytes(data)
    seen = []
    fs.upload(str(local / "a"), "/a", lambda done, total: seen.append((done, total)))
    assert on_server(server, "a") == data
    assert seen == sorted(seen) and (not size or seen[-1] == (size, size))


@pytest.mark.parametrize("size", [10, 90 * KB, 5 * KB * KB])
def test_a_refused_write_is_an_error_not_a_success(server, fs, local, size):
    (local / "a").write_bytes(noise(size))
    server.quirks.fail_write_at = size - 1
    with pytest.raises(WriteRefused, match="disk may be full"):
        fs.upload(str(local / "a"), "/a")
    # and the session is still good for the next file
    server.quirks.fail_write_at = None
    fs.upload(str(local / "a"), "/b")
    assert on_server(server, "b") == (local / "a").read_bytes()


def test_the_first_refused_offset_is_the_one_reported(server, fs, local):
    (local / "a").write_bytes(noise(10 * 32 * KB))
    server.quirks.fail_write_at = 3 * 32 * KB
    with pytest.raises(WriteRefused, match="98,304 bytes"):
        fs.upload(str(local / "a"), "/a")


def test_the_date_goes_with_the_file(server, fs, local):
    (local / "a").write_bytes(b"x" * 100)
    fs.upload(str(local / "a"), "/a", mtime=1_600_000_000.7)
    assert os.path.getmtime(os.path.join(server.root, "a")) == 1_600_000_000


@pytest.mark.parametrize("mtime", [-5.0, 2.0**33])
def test_a_date_sftp_cannot_carry_is_left_off(server, fs, local, mtime):
    (local / "a").write_bytes(b"x")
    fs.upload(str(local / "a"), "/a", mtime=mtime)
    assert not server.quirks.count("date")


def test_a_refused_date_does_not_fail_the_upload(server, fs, local):
    server.quirks.refuse_dates = True
    (local / "a").write_bytes(b"hello")
    fs.upload(str(local / "a"), "/a", mtime=1_600_000_000)
    assert on_server(server, "a") == b"hello"


@pytest.mark.parametrize("start", [1, 32 * KB, 100_000])
def test_an_upload_carries_on_where_it_stopped(server, fs, local, start):
    data = noise(300_000)
    (local / "a").write_bytes(data)
    put(server, "a", data[:start] + b"garbage from a torn block" * 20)
    fs.upload(str(local / "a"), "/a", resume_from=start)
    assert on_server(server, "a") == data


# ----- down ---------------------------------------------------------------
@pytest.mark.parametrize("no_size", [False, True])
@pytest.mark.parametrize("short", [0, 1000])
@pytest.mark.parametrize("size", SIZES)
def test_what_comes_down_is_what_was_there(server, fs, local, size, short, no_size):
    if short and size > KB * KB:
        size = 400_000  # a thousand bytes at a time is slow enough at that
    data = noise(size)
    put(server, "a", data)
    server.quirks.short_reads, server.quirks.no_size = short, no_size
    fs.download("/a", str(local / "a"))
    assert (local / "a").read_bytes() == data


def test_a_small_file_costs_no_second_look(server, fs, local):
    put(server, "a", b"x" * 1000)
    fs.download("/a", str(local / "a"))
    fs.stat("/")  # reads past whatever was still on its way
    assert server.quirks.count("lstat") == 1 and server.quirks.count("fstat") == 1


@pytest.mark.parametrize("start", [1, 100_000, 300_000])
def test_a_download_carries_on_where_it_stopped(server, fs, local, start):
    data = noise(300_000)
    put(server, "a", data)
    (local / "a").write_bytes(data[:start])
    fs.download("/a", str(local / "a"), resume_from=start)
    assert (local / "a").read_bytes() == data


def test_a_file_that_is_not_there_leaves_nothing_here(fs, local):
    with pytest.raises(TransferError):
        fs.download("/nope", str(local / "a"), keep_partial=True)
    assert not (local / "a").exists()


def test_a_cancelled_download_does_not_fetch_the_rest(server, fs, local):
    size = 40 * KB * KB
    put(server, "big", b"\0" * size)
    put(server, "next", b"next")

    def stop(done, _total):
        raise RuntimeError("stop")

    with pytest.raises(TransferError, match="stop"):
        fs.download("/big", str(local / "big"), stop, keep_partial=True)
    fs.download("/next", str(local / "next"))
    assert (local / "next").read_bytes() == b"next"
    assert server.quirks.count("read") < size / (32 * KB) / 2


def test_a_cancelled_upload_leaves_the_session_usable(server, fs, local):
    (local / "big").write_bytes(noise(8 * KB * KB))

    def stop(done, _total):
        if done > KB * KB:
            raise RuntimeError("stop")

    with pytest.raises(TransferError, match="stop"):
        fs.upload(str(local / "big"), "/big", stop)
    fs.remove("/big")  # refused on Windows while the handle is still open
    assert not os.path.exists(os.path.join(server.root, "big"))


@pytest.mark.parametrize("offset,length", [(0, 0), (5, 10), (90_000, 40_000), (199_990, 50), (500_000, 0)])
def test_a_range_is_exactly_that(server, fs, offset, length):
    data = noise(200_000)
    put(server, "log", data)
    wanted = data[offset:offset + length] if length else data[offset:]
    assert fs.read_range("/log", offset, length) == wanted


def test_a_stream_counts_and_delivers(server, fs):
    data = noise(700_000)
    put(server, "a", data)
    got = bytearray()
    assert fs.stream_download("/a", got.extend) == len(data)
    assert bytes(got) == data


def test_a_dead_session_is_an_error_not_a_wait(server, fs, local):
    (local / "a").write_bytes(noise(100))
    put(server, "a", b"x")
    server.drop_everyone()
    started = time.monotonic()
    for attempt in (lambda: fs.upload(str(local / "a"), "/b"),
                    lambda: fs.download("/a", str(local / "b")),
                    lambda: fs.listdir("/"),
                    lambda: fs.stat_ahead("/a")):
        with pytest.raises(TransferError):
            attempt()
    assert time.monotonic() - started < 5 and not fs.alive()


# ----- listing ------------------------------------------------------------
def test_a_walk_finds_everything_and_enters_only_what_is_kept(server, fs):
    for folder in ("a", "a/deep", "b", "skip", "skip/inside"):
        for number in range(3):
            put(server, f"{folder}/f{number}", b"x")
    put(server, "top", b"x")
    files = set()
    for current, entries in fs.walk("/"):
        entries[:] = [entry for entry in entries if entry.name != "skip"]
        files |= {fs.join(current, e.name) for e in entries if not e.is_dir}
    assert files == {"/top"} | {
        f"/{d}/f{n}" for d in ("a", "a/deep", "b") for n in range(3)
    }
    assert not [c for c in server.quirks.calls if c[0] == "list" and "skip" in c[1]]


def test_a_folder_that_will_not_open_is_named(server, fs):
    for folder in ("ok", "secret"):
        put(server, f"{folder}/x", b"x")
    server.quirks.denied = {"/secret"}
    with pytest.raises(TransferError, match="/secret: .*[Pp]ermission denied"):
        list(fs.walk("/"))
    assert [entry.name for entry in fs.listdir("/ok")] == ["x"]


def test_a_folder_of_many_pages_is_listed_whole(server, fs):
    for number in range(350):
        put(server, f"many/f{number:03}", b"")
    assert [e.name for e in fs.listdir("/many")] == [f"f{n:03}" for n in range(350)]


def test_answers_asked_ahead_survive_other_work_in_between(server, fs, local):
    put(server, "a", b"12345")
    (local / "u").write_bytes(noise(200_000))
    there, missing = fs.stat_ahead("/a"), fs.stat_ahead("/nope")
    fs.upload(str(local / "u"), "/u")
    assert there().size == 5 and missing() is None


def test_requests_are_what_every_server_takes():
    assert sftp_pipe.REQUEST <= 32 * KB


# ----- what the reviews turned up -----------------------------------------
def test_a_lost_refusal_is_not_carried_on_past(server, fs, local):
    """Refused, the next megabyte stored, and hung up before saying so."""
    (local / "f").write_bytes(noise(3 * KB * KB))
    server.quirks.fail_write_at, server.quirks.drop_at = 500 * KB, 1500 * KB
    with pytest.raises(TransferError) as caught:
        fs.upload(str(local / "f"), "/f")
    assert not isinstance(caught.value, WriteRefused)
    assert os.path.getsize(os.path.join(server.root, "f")) > 1500 * KB
    assert caught.value.stored is not None and caught.value.stored <= 500 * KB


def test_a_refusal_says_how_much_is_good(server, fs, local):
    (local / "f").write_bytes(noise(400 * KB))
    server.quirks.fail_write_at = 200 * KB
    with pytest.raises(WriteRefused) as caught:
        fs.upload(str(local / "f"), "/f")
    assert caught.value.stored == 192 * KB


def test_a_part_that_is_all_there_still_gets_its_date(server, fs, local):
    data = noise(50 * KB)
    (local / "f").write_bytes(data)
    put(server, "f", data)
    fs.upload(str(local / "f"), "/f", resume_from=len(data), mtime=1_600_000_000)
    assert on_server(server, "f") == data and not server.quirks.count("write")
    assert os.path.getmtime(os.path.join(server.root, "f")) == 1_600_000_000


def test_a_server_with_few_handles_is_listed_all_the_same(server, fs):
    for n in range(20):
        os.makedirs(os.path.join(server.root, f"d{n}"))
        put(server, f"d{n}/f", b"x")
    server.quirks.most_folders = 5
    seen = {path: [e.name for e in entries] for path, entries in fs.walk("/")}
    assert len(seen) == 21 and all(seen[f"/d{n}"] == ["f"] for n in range(20))


def test_names_that_arrive_after_the_end_are_kept(server, fs):
    from paramiko.sftp import CMD_NAME

    for n in range(5):
        put(server, f"f{n}", b"x")
    server.quirks.late = CMD_NAME
    assert [e.name for e in fs.listdir("/")] == [f"f{n}" for n in range(5)]


def test_a_range_is_no_longer_than_asked_when_the_size_comes_late(server, fs):
    from paramiko.sftp import CMD_ATTRS

    data = noise(600 * KB)
    put(server, "f", data)
    server.quirks.no_size, server.quirks.late, server.quirks.late_by = True, CMD_ATTRS, 8
    assert fs.read_range("/f", 0, 300_000) == data[:300_000]


def test_a_session_that_went_quiet_is_not_used_again(server, fs, local):
    (local / "f").write_bytes(b"x")
    fs._sftp.get_channel().settimeout(0.3)
    server.quirks.silent = True
    with pytest.raises(TransferError):
        fs.upload(str(local / "f"), "/f")
    started = time.monotonic()
    assert not fs.alive() and time.monotonic() - started < 0.2


def test_no_answer_is_not_the_answer_no(server, fs):
    assert fs.stat_ahead("/missing")() is None
    ask = fs.stat_ahead("/missing")
    server.drop_everyone()
    fs2 = server.connect()
    server.quirks.silent = True
    fs2._sftp.get_channel().settimeout(0.3)
    with pytest.raises(TransferError):
        fs2.stat_ahead("/missing")()
    del ask


def test_a_link_that_went_without_a_word_is_noticed_soon(server, fs, monkeypatch):
    from mysql_runner.transfer import sftp_client

    monkeypatch.setattr(sftp_client, "PROBE_TIMEOUT", 0.3)
    assert fs.alive() and fs._sftp.get_channel().gettimeout() > 1
    server.quirks.silent = True
    started = time.monotonic()
    assert not fs.alive() and time.monotonic() - started < 2
