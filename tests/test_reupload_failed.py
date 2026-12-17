"""Tests for reupload_failed.py and the upload rules it shares with uploadToServer.py, on fake
_failed folders and a fake server (plain files, seconds)."""

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import reupload_failed  # noqa: E402


def make_session(failed_dir: Path, mouse="M26024", day="20261216", acqs=(3,), stamp="20261217-031502",
                 finished=True, sorting=True):
    """A session's local day folder as finish_session leaves it in _failed."""
    folder = failed_dir / f"{mouse}_{day}_{stamp}"
    for acq in acqs:
        raw = folder / f"{day}_{acq}" / f"{mouse}_{day}_{acq}_g0"
        raw.mkdir(parents=True)
        (raw / f"{mouse}_{day}_{acq}_g0_t0.nidq.bin").write_bytes(b"raw" * 10)
    if sorting:
        files = {
            "nidq_processed/sync.txt": b"nidq" * 5,
            "lfp/lfp_traces.bin": b"l" * 40,  # lfp/ is uploaded whole
            "SpikeSorting/probe0/sorters/kilosort4/metrics/extensions/spike_amplitudes/amplitudes.npy": b"a" * 100,
            "SpikeSorting/probe0/sorters/kilosort4/temp_wh.dat": b"w" * 50,  # not uploaded
            "SpikeSorting/probe0/sorters/kilosort4/recording.bin": b"r" * 50,  # not uploaded
            "probe0_preprocessed/provenance.json": b"{}",
            "probe0_preprocessed/traces_cached_seg0.raw": b"p" * 50,  # not uploaded
        }
        if finished:
            files["SpikeSorting/probe0/sorters/kilosort4/spikes.csv"] = b"unit_index,sample_index\n0,1\n"
        for rel, data in files.items():
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_bytes(data)
    return folder


def uploaded(server: Path, mouse="M26024", day="20261216", processed="Processed_3") -> set[str]:
    root = server / mouse / "ephys" / day / processed
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


EXPECTED = {
    "nidq_processed/sync.txt",
    "lfp/lfp_traces.bin",
    "spike_sorting/probe0/sorters/kilosort4/metrics/extensions/spike_amplitudes/amplitudes.npy",
    "spike_sorting/probe0/sorters/kilosort4/spikes.csv",
    "probe0_preprocessed/provenance.json",
}


@pytest.fixture
def dirs(tmp_path):
    base, server = tmp_path / "temp_data", tmp_path / "SUBJECTS"
    (base / "_failed").mkdir(parents=True)
    server.mkdir()
    return base, server


def run(dirs, *args):
    base, server = dirs
    return reupload_failed.main([*args, "--base", str(base), "--server", str(server)])


def test_dry_run_copies_nothing(dirs):
    base, server = dirs
    make_session(base / "_failed")
    assert run(dirs, "--dry-run") == 0
    assert not any(server.rglob("*"))


def test_finishes_partial_upload_then_deletes_local_copy(dirs, capsys):
    base, server = dirs
    folder = make_session(base / "_failed")
    dest = server / "M26024" / "ephys" / "20261216" / "Processed_3"
    # what a copy cut short by a full server leaves: one complete file, one shorter one
    (dest / "nidq_processed").mkdir(parents=True)
    (dest / "nidq_processed" / "sync.txt").write_bytes(b"NIDQ" * 5)  # same size, so left alone
    partial = dest / "spike_sorting/probe0/sorters/kilosort4/metrics/extensions/spike_amplitudes/amplitudes.npy"
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"a" * 30)

    assert run(dirs, "--delete", "M26024") == 0
    assert uploaded(server) == EXPECTED  # recording binaries are not uploaded
    assert partial.stat().st_size == 100
    assert (dest / "nidq_processed" / "sync.txt").read_bytes() == b"NIDQ" * 5  # not copied again
    assert not folder.exists()
    assert "Server copy checks out" in capsys.readouterr().out


def test_keeps_local_copy_without_delete(dirs):
    base, server = dirs
    folder = make_session(base / "_failed")
    assert run(dirs) == 0
    assert uploaded(server) == EXPECTED
    assert folder.exists()


def test_unfinished_sorting_is_left_alone(dirs, capsys):
    base, server = dirs
    unfinished = make_session(base / "_failed", acqs=(0,), stamp="20261216-225339", finished=False)
    early = make_session(base / "_failed", acqs=(1,), stamp="20261216-230000", sorting=False)
    assert run(dirs, "--delete") == 0
    assert not any(server.rglob("*"))
    assert unfinished.exists() and early.exists()
    out = capsys.readouterr().out
    assert "sorting did not finish" in out and "failed early" in out


def test_two_finished_copies_wait_for_a_choice(dirs, capsys):
    base, server = dirs
    older = make_session(base / "_failed", stamp="20261217-010000")
    newer = make_session(base / "_failed", stamp="20261217-040000")
    assert run(dirs) == 0
    assert not any(server.rglob("*"))
    assert "another finished copy" in capsys.readouterr().out
    assert run(dirs, "--delete", str(newer)) == 0
    assert uploaded(server) == EXPECTED
    assert older.exists() and not newer.exists()


def test_acquisitions_across_days_name_the_processed_folder(dirs):
    base, server = dirs
    make_session(base / "_failed", mouse="M25066", day="20250617", acqs=(0,), stamp="20261217-050000")
    make_session(base / "_failed", mouse="M25066", day="20250618", acqs=(2,), stamp="20261217-050000",
                 sorting=False)
    assert run(dirs, "M25066") == 0
    assert uploaded(server, mouse="M25066", day="20250617", processed="Processed_0_2") == EXPECTED


def test_missing_output_folder_is_not_uploaded(dirs, capsys):
    base, server = dirs
    folder = make_session(base / "_failed")
    for f in (folder / "lfp").iterdir():
        f.unlink()
    (folder / "lfp").rmdir()
    assert run(dirs, "--delete") == 0
    assert not any(server.rglob("*"))
    assert folder.exists()
    assert "no lfp in the local copy" in capsys.readouterr().out


def test_stops_when_server_has_no_room(dirs, monkeypatch, capsys):
    base, server = dirs
    folder = make_session(base / "_failed")
    monkeypatch.setattr(reupload_failed, "free_bytes", lambda path: 10)
    assert run(dirs, "--delete") == 1
    assert not any(server.rglob("*"))
    assert folder.exists()
    assert "Not enough space" in capsys.readouterr().out


def test_batch_upload_is_unchanged(tmp_path):
    """uploadToServer.py's command line, as the batch calls it: same layout, and it still refuses
    to write into a Processed folder that is already on the server."""
    base, server = tmp_path / "temp_data", tmp_path / "SUBJECTS"
    day_folder = base / "M26024" / "20261216"  # where the batch keeps the session before upload
    day_folder.parent.mkdir(parents=True)
    make_session(base, stamp="20261217-031502").rename(day_folder)
    server.mkdir()
    cmd = [sys.executable, str(REPO / "uploadToServer.py"), "M26024", "20261216/20261216_3", "20261216",
           f"{base}/", "1", "true", "false", f"{server}/"]
    assert subprocess.run(cmd, capture_output=True, text=True).returncode == 0
    assert uploaded(server) == EXPECTED
    again = subprocess.run(cmd, capture_output=True, text=True)
    assert again.returncode != 0 and "FileExistsError" in again.stderr
