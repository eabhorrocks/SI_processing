"""Upload one sorted session from its local day folder to the server (last step of the batch).

    python uploadToServer.py <mouse> <acquisitions> <save_date> <base_folder> <n_probes> <use_ks4> <use_ks3> <server_folder>

<base_folder>/<mouse>/<save_date>/ goes to <server_folder>/<mouse>/ephys/<save_date>/Processed_<acq>[_<acq>...]/:
    nidq_processed/          -> nidq_processed/
    lfp/                     -> lfp/
    SpikeSorting/            -> spike_sorting/          (without *bin, *.raw, *.dat)
    probe<N>_preprocessed/   -> probe<N>_preprocessed/  (without *bin, *.raw, *.dat)

The batch upload refuses to write into folders that already exist on the server. To finish an
upload that stopped partway (e.g. the server ran out of space), use reupload_failed.py, which
uses the same rules with resume=True (copy only what is missing or a different size).
"""

import os
import sys
from datetime import datetime
from shutil import copy2, copytree, ignore_patterns

# Recording binaries are not uploaded (the raw data is already on the server)
SKIP_BINARIES = ignore_patterns('*bin', '*.raw', '*.dat')


def processed_folder_name(acquisitions) -> str:
    """'Processed_0' for ['20250902/20250902_0'], 'Processed_0_2' for two acquisitions."""
    return "Processed" + "".join("_" + acq.split('/')[-1].split('_')[-1] for acq in acquisitions)


def upload_plan(day_folder: str, dest_dir: str, n_probes: int):
    """(source, destination, ignore) for each folder that is uploaded."""
    plan = [
        (os.path.join(day_folder, 'nidq_processed'), os.path.join(dest_dir, 'nidq_processed'), None),
        (os.path.join(day_folder, 'lfp'), os.path.join(dest_dir, 'lfp'), None),
        (os.path.join(day_folder, 'SpikeSorting'), os.path.join(dest_dir, 'spike_sorting'), SKIP_BINARIES),
    ]
    for probe in range(int(n_probes)):
        name = f'probe{probe}_preprocessed'
        plan.append((os.path.join(day_folder, name), os.path.join(dest_dir, name), SKIP_BINARIES))
    return plan


def files_to_upload(day_folder: str, dest_dir: str, n_probes: int):
    """(local file, server file, size) for every file the upload copies."""
    out = []
    for src, dst, ignore in upload_plan(day_folder, dest_dir, n_probes):
        for root, dirs, files in os.walk(src):
            skipped = ignore(root, dirs + files) if ignore else set()
            dirs[:] = [d for d in dirs if d not in skipped]
            for name in files:
                if name in skipped:
                    continue
                local = os.path.join(root, name)
                out.append((local, os.path.join(dst, os.path.relpath(local, src)), os.path.getsize(local)))
    return out


def files_still_to_copy(day_folder: str, dest_dir: str, n_probes: int):
    """The files_to_upload entries that are missing on the server or a different size there (a
    copy that stopped partway, e.g. when the server filled up, leaves a shorter file)."""
    return [(local, remote, size) for local, remote, size in files_to_upload(day_folder, dest_dir, n_probes)
            if not os.path.exists(remote) or os.path.getsize(remote) != size]


def upload_session(day_folder: str, dest_dir: str, n_probes: int, resume: bool = False) -> None:
    """Copy the session's outputs to dest_dir. The batch (resume=False) stops if a destination
    folder already exists. resume=True copies only files missing on the server or a different
    size there, so it finishes an upload that stopped partway."""
    if not resume:
        for src, dst, ignore in upload_plan(day_folder, dest_dir, n_probes):
            print('Copying', src, 'to', dst, flush=True)
            copytree(src, dst, ignore=ignore)
        return
    todo = files_still_to_copy(day_folder, dest_dir, n_probes)
    print(f'Copying {len(todo)} file(s), {sum(s for _, _, s in todo) / 1e9:.2f} GB, to {dest_dir}', flush=True)
    for local, remote, _ in todo:
        os.makedirs(os.path.dirname(remote), exist_ok=True)
        copy2(local, remote)


def check_upload(day_folder: str, dest_dir: str, n_probes: int):
    """One line for each file missing on the server or a different size there."""
    return [f'missing on server: {remote}' if not os.path.exists(remote)
            else f'size differs ({os.path.getsize(remote)} on server, {size} local): {remote}'
            for _, remote, size in files_still_to_copy(day_folder, dest_dir, n_probes)]


if __name__ == '__main__':
    startTime = datetime.now()
    print('Start Time:' + startTime.strftime("%m/%d/%Y, %H:%M:%S"))

    mouse = sys.argv[1]
    dates = sys.argv[2].split(',')  # acquisitions, e.g. 20250902/20250902_0,20250902/20250902_1
    save_date = sys.argv[3]
    local_folder = sys.argv[4]
    no_probe = sys.argv[5]
    server_folder = sys.argv[8]  # argv[6] and [7] (use_ks4, use_ks3) are not used here

    day_folder = local_folder + mouse + '/' + save_date
    destDir = server_folder + mouse + '/ephys/' + save_date + '/' + processed_folder_name(dates)

    print('Copying files to server...')
    print('server destination: ', destDir)
    upload_session(day_folder, destDir, int(no_probe))

    print('All Done! Overall it took:')
    print(datetime.now() - startTime)
    print('Please delete local files!')
    sys.exit(0)
