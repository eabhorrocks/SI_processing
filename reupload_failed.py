"""Finish uploads that failed, from the batch's _failed folders (e.g. after the server ran out of space).

    python reupload_failed.py --dry-run          # show what is in <base_folder>/_failed and what would be copied
    python reupload_failed.py M26024             # upload M26024's failed sessions
    python reupload_failed.py --delete M26024    # ... and delete each local copy once its server copy checks out
    python reupload_failed.py <path to one _failed folder>

When a session fails, the batch moves its local day folder to <base_folder>/_failed/<mouse>_<day>_<time>
(one folder per acquisition day, all with the same <time>). This script finds those sessions,
reads their acquisitions from the raw copies inside (<day>/<day>_<n>/), and uploads them to
<server_folder>/<mouse>/ephys/<save_date>/Processed_<n>... with uploadToServer.py's rules,
copying only files that are missing on the server or a different size there.

Only sessions whose sorting finished are uploaded (sorters/<sorter>/spikes.csv for every probe,
the last thing runSpikeSorting.py writes). A session that failed before that is listed and left
alone: rerun it in the batch. Each session's server copy is checked file by file (sizes) after
copying; --delete removes the local copy only when that check passes.

base_folder and server_folder come from machine_config.sh (and machine.local.sh), as in the
batch; --base and --server override them.
"""

from __future__ import annotations

import argparse
import errno
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from uploadToServer import check_upload, files_still_to_copy, processed_folder_name, upload_plan, upload_session

REPO = Path(__file__).resolve().parent
FAILED_NAME = re.compile(r"^(?P<mouse>.+?)_(?P<day>\d{8})_(?P<stamp>\d{8}-\d{6}(?:_\d+)?)$")
SERVER_FULL = {errno.ENOSPC, errno.EDQUOT}
MARGIN_BYTES = 1e9  # leave this much free on the server


@dataclass
class Session:
    mouse: str
    stamp: str
    folders: list[Path] = field(default_factory=list)  # every day folder of the session
    day_folder: Path | None = None  # the one with SpikeSorting/ (the entry's first day)
    acquisitions: list[str] = field(default_factory=list)  # e.g. ['20261216/20261216_3']
    n_probes: int = 0
    problem: str = ""  # why it will not be uploaded

    @property
    def save_date(self) -> str:
        return FAILED_NAME.match(self.day_folder.name)["day"]

    def dest_dir(self, server: str) -> str:
        return os.path.join(server, self.mouse, "ephys", self.save_date, processed_folder_name(self.acquisitions))

    def label(self) -> str:
        acqs = ",".join(self.acquisitions) or "?"
        return f"{self.mouse} {acqs} ({self.stamp})"


def machine_paths() -> tuple[str, str]:
    """base_folder and server_folder as the batch sees them."""
    script = 'source "$1" && printf "%s\\n%s\\n" "$base_folder" "$server_folder"'
    out = subprocess.run(["bash", "-c", script, "_", str(REPO / "machine_config.sh")],
                         capture_output=True, text=True, check=True)
    base, server = out.stdout.splitlines()[:2]
    return base, server


def find_sessions(failed_dir: Path) -> list[Session]:
    groups: dict[tuple[str, str], Session] = {}
    days: dict[tuple[str, str], list[tuple[str, Path]]] = defaultdict(list)
    for folder in sorted(p for p in failed_dir.iterdir() if p.is_dir()):
        m = FAILED_NAME.match(folder.name)
        if m:
            key = (m["mouse"], m["stamp"])
            groups.setdefault(key, Session(m["mouse"], m["stamp"]))
            days[key].append((m["day"], folder))
    for key, session in groups.items():
        session.folders = [folder for _, folder in days[key]]
        acqs = []
        for day, folder in days[key]:
            for sub in folder.iterdir():
                n = re.fullmatch(rf"{day}_(\d+)", sub.name)
                if sub.is_dir() and n:
                    acqs.append((day, int(n[1]), f"{day}/{sub.name}"))
        session.acquisitions = [a for _, _, a in sorted(acqs)]
        with_sorting = [folder for _, folder in days[key] if (folder / "SpikeSorting").is_dir()]
        if len(with_sorting) != 1 or not acqs:
            session.problem = "no SpikeSorting folder or raw copy: the session failed early; rerun it in the batch"
            continue
        session.day_folder = with_sorting[0]
        session.n_probes = len([p for p in session.day_folder.iterdir()
                                if re.fullmatch(r"probe\d+_preprocessed", p.name)])
        unfinished = [p for p in range(session.n_probes)
                      if not list((session.day_folder / "SpikeSorting" / f"probe{p}" / "sorters").glob("*/spikes.csv"))]
        if session.n_probes == 0 or unfinished:
            session.problem = "sorting did not finish: rerun it in the batch"
            continue
        missing = [os.path.basename(src) for src, _, _ in upload_plan(str(session.day_folder), "", session.n_probes)
                   if not os.path.isdir(src)]
        if missing:
            session.problem = f"no {', '.join(missing)} in the local copy, so the upload would be incomplete"
    sessions = list(groups.values())
    # Two finished copies of the same session: which one to upload is the user's call
    copies = defaultdict(list)
    for s in sessions:
        if not s.problem:
            copies[(s.mouse, tuple(s.acquisitions))].append(s)
    for same in copies.values():
        if len(same) > 1:
            for s in same:
                s.problem = ("another finished copy of this session is in _failed "
                             f"({', '.join(o.stamp for o in same if o is not s)}); pass the folder to upload")
    return sessions


def select(sessions: list[Session], targets: list[str]) -> list[Session]:
    if not targets:
        return sessions
    chosen = []
    for target in targets:
        path = Path(target)
        if path.is_dir():
            match = [s for s in sessions if any(path.resolve() == f.resolve() for f in s.folders)]
            for s in match:  # naming the folder settles which copy to upload
                if s.problem.startswith("another finished copy"):
                    s.problem = ""
        else:
            match = [s for s in sessions if s.mouse == target]
        if not match:
            sys.exit(f"Nothing in _failed matches {target}")
        chosen += [s for s in match if s not in chosen]
    return chosen


def free_bytes(path: str) -> int:
    while not os.path.exists(path):
        path = os.path.dirname(path)
    return shutil.disk_usage(path).free


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("targets", nargs="*", help="mouse IDs or _failed folders (default: everything in _failed)")
    ap.add_argument("--dry-run", action="store_true", help="only show what would be copied")
    ap.add_argument("--delete", action="store_true", help="delete each local copy once its server copy checks out")
    ap.add_argument("--base", help="base_folder (default: from machine_config.sh)")
    ap.add_argument("--server", help="server_folder (default: from machine_config.sh)")
    args = ap.parse_args(argv)

    if not (args.base and args.server):
        base, server = machine_paths()
        args.base, args.server = args.base or base, args.server or server
    failed_dir = Path(args.base) / "_failed"
    if not failed_dir.is_dir():
        print(f"No {failed_dir}: nothing to upload")
        return 0
    sessions = select(find_sessions(failed_dir), args.targets)

    print(f"Server: {args.server}\nLocal:  {failed_dir}\n")
    to_upload = []
    for s in sessions:
        if s.problem:
            print(f"SKIP   {s.label()}: {s.problem}\n       {', '.join(str(f) for f in s.folders)}")
            continue
        todo = files_still_to_copy(str(s.day_folder), s.dest_dir(args.server), s.n_probes)
        print(f"{'UPLOAD' if todo else 'DONE  '} {s.label()} -> {s.dest_dir(args.server)}: "
              f"{len(todo)} file(s), {sum(x[2] for x in todo) / 1e9:.2f} GB to copy")
        to_upload.append(s)
    print(f"\nServer free space: {free_bytes(args.server) / 1e9:.1f} GB")
    if args.dry_run:
        return 0

    failed = []
    for i, s in enumerate(to_upload):
        dest = s.dest_dir(args.server)
        need = sum(x[2] for x in files_still_to_copy(str(s.day_folder), dest, s.n_probes))
        if need and free_bytes(args.server) < need + MARGIN_BYTES:
            print(f"\nNot enough space on the server for {s.label()} ({need / 1e9:.2f} GB needed, "
                  f"{free_bytes(args.server) / 1e9:.2f} GB free). Stopping.")
            failed += to_upload[i:]
            break
        print(f"\n{s.label()}")
        try:
            upload_session(str(s.day_folder), dest, s.n_probes, resume=True)
        except OSError as e:
            print(f"FAILED: {e}")
            if e.errno in SERVER_FULL:
                print("The server is full. Stopping.")
                failed += to_upload[i:]
                break
            failed.append(s)
            continue
        problems = check_upload(str(s.day_folder), dest, s.n_probes)
        if problems:
            print(f"FAILED check: {len(problems)} file(s) wrong on the server, e.g. {problems[0]}")
            failed.append(s)
            continue
        print("Server copy checks out")
        if args.delete:
            for folder in s.folders:
                print(f"Deleting local copy: {folder}")
                shutil.rmtree(folder)

    skipped = [s for s in sessions if s.problem]
    print(f"\n--- {len(to_upload) - len(failed)} uploaded or already complete, {len(failed)} failed, "
          f"{len(skipped)} skipped ---")
    for s in failed:
        print(f"    FAILED {s.label()}")
    for s in skipped:
        print(f"    SKIPPED {s.label()}: {s.problem}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
