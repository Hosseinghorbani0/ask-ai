"""Exercise short writes and failed viewer launches without opening native applications."""

from io import BytesIO
from pathlib import Path

import pytest

from ask_ai import media
from ask_ai.media import AudioObject, ImageObject, MediaError, MediaObject, TempFileManager, VideoObject

PAYLOAD = b"example media bytes"


def test_short_writes_finish_and_caller_retains_stream():
    class Short(BytesIO):
        flushes = 0

        def write(self, data):
            return super().write(data[:3])

        def flush(self):
            self.flushes += 1

    stream = Short()
    assert MediaObject(PAYLOAD).save(stream) == Path("stream")
    assert stream.getvalue() == PAYLOAD
    assert not stream.closed and stream.flushes == 1


@pytest.mark.parametrize("count", [None, 0, -1, True, 999])
def test_writer_must_make_valid_progress(count):
    class Stalled(BytesIO):
        calls = 0

        def write(self, data):
            self.calls += 1
            if self.calls > 1:
                raise AssertionError("must not spin on invalid writes")
            return count

    stream = Stalled()
    with pytest.raises(MediaError):
        MediaObject(PAYLOAD).save(stream)
    assert stream.calls == 1
    assert not stream.closed


def test_save_and_read_from_disk_and_base64(tmp_path):
    data = MediaObject(PAYLOAD)
    path = tmp_path / "nested" / "saved.bin"
    assert data.save(path) == path.resolve()
    assert MediaObject.from_file(path).bytes == PAYLOAD
    assert MediaObject.from_base64(data.to_base64()) == data


@pytest.fixture
def temp_files(monkeypatch, tmp_path):
    create = media.tempfile.NamedTemporaryFile
    monkeypatch.setattr(TempFileManager, "_tracked_files", set())
    monkeypatch.setattr(media.tempfile, "NamedTemporaryFile", lambda **kw: create(dir=tmp_path, **kw))
    yield tmp_path
    TempFileManager.cleanup()


def test_failed_temporary_write_does_not_leave_media_behind(temp_files, monkeypatch):
    create = media.tempfile.NamedTemporaryFile

    def broken(**kwargs):
        stream = create(**kwargs)

        def fail(data):
            stream.file.write(data[:2])
            raise OSError("disk full")

        stream.write = fail
        return stream

    monkeypatch.setattr(media.tempfile, "NamedTemporaryFile", broken)
    with pytest.raises(MediaError):
        TempFileManager.create_temp_file(PAYLOAD, ".bin")
    assert not list(temp_files.iterdir())
    assert not TempFileManager._tracked_files


@pytest.mark.parametrize("kind", ["image", "audio", "video"])
def test_failed_launch_removes_only_its_own_file(temp_files, monkeypatch, kind):
    keep = TempFileManager.create_temp_file(PAYLOAD, ".bin")

    def fail(*args):
        raise MediaError("viewer unavailable")

    monkeypatch.setattr(media, "_open_file_with_os", fail)
    monkeypatch.setattr(ImageObject, "to_pil", fail)
    monkeypatch.setattr(media.platform, "system", lambda: "test")
    with pytest.raises(MediaError):
        if kind == "image":
            ImageObject(PAYLOAD).show()
        elif kind == "audio":
            AudioObject(PAYLOAD).play()
        else:
            VideoObject(PAYLOAD).play()
    assert list(temp_files.iterdir()) == [keep]
    assert TempFileManager._tracked_files == {keep}
    assert keep.read_bytes() == PAYLOAD


def test_successful_launch_retains_file_until_idempotent_cleanup(temp_files, monkeypatch):
    opened = []
    monkeypatch.setattr(media, "_open_file_with_os", opened.append)
    VideoObject(PAYLOAD).play()
    assert opened[0].read_bytes() == PAYLOAD
    TempFileManager.cleanup()
    TempFileManager.cleanup()
    assert not opened[0].exists()
    assert not TempFileManager._tracked_files


def test_unlink_failure_keeps_file_tracked_for_retry(temp_files, monkeypatch):
    path = TempFileManager.create_temp_file(PAYLOAD, ".bin")
    unlink = Path.unlink

    def busy(item, *args, **kwargs):
        if item == path:
            raise PermissionError("in use")
        return unlink(item, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "unlink", busy)
        TempFileManager.cleanup()
        assert path in TempFileManager._tracked_files and path.exists()
    TempFileManager.cleanup()
    assert not path.exists()


def test_interrupt_cleans_up_and_propagates(temp_files):
    with pytest.raises(KeyboardInterrupt):
        with TempFileManager.for_viewer(PAYLOAD, ".bin") as path:
            assert path.exists()
            raise KeyboardInterrupt
    assert not path.exists()
    assert TempFileManager._tracked_files == set()
