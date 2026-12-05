import pytest

from doc_chipper.extractor.server import ExtractorConfig, filesystem_type, resolve_tmpdir

MOUNTS = """\
sysfs /sys sysfs rw 0 0
/dev/sda1 / ext4 rw 0 0
tmpfs /run tmpfs rw 0 0
tmpfs /mnt/with\\040space tmpfs rw 0 0
/dev/sdb1 /run/data xfs rw 0 0
tmpfs /tmp tmpfs rw 0 0
/dev/sdc1 /tmp ext4 rw 0 0
"""


@pytest.fixture
def mounts(tmp_path):
    path = tmp_path / "mounts"
    path.write_text(MOUNTS)
    return str(path)


@pytest.mark.parametrize(
    "path, expected",
    [
        ("/run", "tmpfs"),
        ("/run/doc-chipper", "tmpfs"),
        ("/run/data/x", "xfs"),  # longest prefix wins
        ("/running", "ext4"),  # not under /run
        ("/mnt/with space/x", "tmpfs"),  # \040 decoded
        ("/tmp", "ext4"),  # later mount shadows earlier on the same point
        ("/home", "ext4"),
    ],
)
def test_filesystem_type(mounts, path, expected):
    assert filesystem_type(path, mounts) == expected


def test_unreadable_mounts_is_unknown(tmp_path):
    assert filesystem_type("/", str(tmp_path / "absent")) is None


def test_require_tmpfs_refuses_disk(tmp_path, mounts):
    with pytest.raises(RuntimeError, match="not tmpfs"):
        resolve_tmpdir(ExtractorConfig(tmpdir=str(tmp_path), require_tmpfs=True), mounts)


def test_without_require_tmpfs_disk_only_warns(tmp_path, mounts, caplog):
    base, fstype = resolve_tmpdir(ExtractorConfig(tmpdir=str(tmp_path)), mounts)
    assert base == str(tmp_path.resolve())
    assert fstype == "ext4"
    assert "not tmpfs" in caplog.text


def test_tmpdir_from_environment(tmp_path, monkeypatch, mounts):
    monkeypatch.setenv("DOC_CHIPPER_TMPDIR", str(tmp_path))
    assert resolve_tmpdir(ExtractorConfig(), mounts)[0] == str(tmp_path.resolve())


def test_missing_tmpdir(tmp_path):
    with pytest.raises(RuntimeError, match="does not exist"):
        resolve_tmpdir(ExtractorConfig(tmpdir=str(tmp_path / "nope")))


def test_accepts_real_tmpfs_when_present():
    # /dev/shm is tmpfs on typical Linux hosts; skip elsewhere.
    if filesystem_type("/dev/shm") != "tmpfs":
        pytest.skip("no tmpfs at /dev/shm")
    base, fstype = resolve_tmpdir(ExtractorConfig(tmpdir="/dev/shm", require_tmpfs=True))
    assert fstype == "tmpfs"
