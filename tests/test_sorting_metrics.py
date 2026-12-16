"""Tests for sorting_metrics.py on a small synthetic analyzer (CPU only, seconds)."""

import sys
from pathlib import Path

import pytest
import spikeinterface.full as si

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sorting_metrics import clean_sorting, compute_analyzer_extensions  # noqa: E402

PCA_COLUMNS = {"isolation_distance", "l_ratio", "d_prime", "nn_hit_rate", "nn_miss_rate", "silhouette"}
JOB_KWARGS = dict(n_jobs=1, chunk_duration="1s", progress_bar=False)


@pytest.fixture(scope="module")
def recording_and_sorting():
    return si.generate_ground_truth_recording(durations=[20.0], num_channels=16, num_units=5, seed=0)


def _analyzer(recording_and_sorting):
    recording, sorting = recording_and_sorting
    return si.create_sorting_analyzer(sorting, recording, format="memory", sparse=True)


def test_default_skips_pca(recording_and_sorting):
    analyzer = compute_analyzer_extensions(_analyzer(recording_and_sorting), JOB_KWARGS)
    assert not analyzer.has_extension("principal_components")
    columns = set(analyzer.get_extension("quality_metrics").get_data().columns)
    assert not PCA_COLUMNS & columns
    # what bombcell and the MATLAB analysis read is still there
    assert {"num_spikes", "presence_ratio", "snr", "amplitude_median", "amplitude_cutoff",
            "rp_contamination", "isi_violations_ratio", "firing_rate"} <= columns
    assert analyzer.has_extension("template_metrics") and analyzer.has_extension("spike_amplitudes")


def test_extensions_spikepost_needs(recording_and_sorting):
    """spike_locations (and so the drift metrics) are computed while the recording exists,
    and the parameters match spikepost's defaults so it does not recompute them."""
    analyzer = compute_analyzer_extensions(_analyzer(recording_and_sorting), JOB_KWARGS)
    assert analyzer.get_extension("spike_locations").params["method"] == "center_of_mass"
    assert len(analyzer.get_extension("spike_locations").get_data()) == analyzer.sorting.count_total_num_spikes()
    assert "drift_ptp" in analyzer.get_extension("quality_metrics").get_data().columns
    for name in ("correlograms", "isi_histograms"):
        params = analyzer.get_extension(name).params
        assert (params["window_ms"], params["bin_ms"]) == (100.0, 1.0)
    assert analyzer.get_extension("unit_locations").params["method"] == "monopolar_triangulation"


def test_pca_metrics_on(recording_and_sorting):
    analyzer = compute_analyzer_extensions(_analyzer(recording_and_sorting), JOB_KWARGS, pca_metrics=True)
    assert analyzer.has_extension("principal_components")
    assert {"isolation_distance", "l_ratio"} <= set(analyzer.get_extension("quality_metrics").get_data().columns)


def _with_late_spike(recording, sorting):
    """The sorting plus one spike after the recording's last sample, as Kilosort 4 made for
    M26024 20261216_0."""
    import numpy as np

    spikes = sorting.to_spike_vector().copy()
    late = spikes[-1:].copy()
    late["sample_index"] = recording.get_num_samples() + 10
    return si.NumpySorting(np.concatenate([spikes, late]), sorting.sampling_frequency, sorting.unit_ids)


@pytest.fixture
def old_si_analyzer_check(monkeypatch):
    """SpikeInterface 0.105 drops late spikes in create_sorting_analyzer; the sorting machines'
    older version only warns. Turn the check off to get the older behaviour here (on a version
    without the check, there is nothing to turn off)."""
    import spikeinterface.core.sortinganalyzer as sa

    monkeypatch.setattr(sa, "has_exceeding_spikes", lambda **kwargs: False, raising=False)


def test_late_spike_leaves_amplitudes_short_without_cleaning(recording_and_sorting, old_si_analyzer_check):
    """The cause of the M26024 failure: the late spike gets no amplitude. On the sorting
    machine quality_metrics then raises an IndexError; 0.105 warns and leaves those metrics NaN."""
    recording, sorting = recording_and_sorting
    analyzer = si.create_sorting_analyzer(_with_late_spike(recording, sorting), recording,
                                          format="memory", sparse=True)
    analyzer.compute(["random_spikes", "templates"])
    analyzer.compute("spike_amplitudes", **JOB_KWARGS)
    n_spikes = analyzer.sorting.count_total_num_spikes()
    assert len(analyzer.get_extension("spike_amplitudes").get_data()) == n_spikes - 1


def test_clean_sorting_drops_late_spike(recording_and_sorting, old_si_analyzer_check):
    recording, sorting = recording_and_sorting
    cleaned = clean_sorting(_with_late_spike(recording, sorting), recording)
    assert cleaned.to_spike_vector()["sample_index"].max() < recording.get_num_samples()
    analyzer = si.create_sorting_analyzer(cleaned, recording, format="memory", sparse=True)
    analyzer = compute_analyzer_extensions(analyzer, JOB_KWARGS)
    n_spikes = analyzer.sorting.count_total_num_spikes()
    assert len(analyzer.get_extension("spike_amplitudes").get_data()) == n_spikes
    assert len(analyzer.get_extension("spike_locations").get_data()) == n_spikes
    assert "amplitude_cutoff" in analyzer.get_extension("quality_metrics").get_data().columns
