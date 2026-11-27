"""Runs last: after every integration test, the original collection must be byte-for-byte untouched
(same files, sizes and modification times) and nothing generated inside MEDIA_ROOT."""
from tests.conftest import media_snapshot


def test_media_root_unmodified(server, media_root):
    assert media_snapshot(media_root) == server.media_snapshot


def test_generated_files_stay_in_data_dir(server):
    if server.tmp is None:
        return
    data = server.tmp / "data"
    if data.exists():
        for p in data.rglob("*"):
            assert p.resolve().is_relative_to(data.resolve())
