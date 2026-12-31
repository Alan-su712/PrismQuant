"""合成时序反证，训练段、样本外和图表均不得回写已可见历史。"""
from __future__ import annotations

import numpy as np
import pytest

from quant_system.research_os import hmm_regime as hmm


def _bars(n=240):
    rng = np.random.default_rng(331)
    price = 100.0
    result = []
    for i in range(n):
        old = price
        price *= np.exp(rng.normal(-0.0025, 0.012))
        result.append(dict(t=1514808000 + 3600 * i, o=old, c=price, h=max(old, price) * 1.002,
                           l=min(old, price) * 0.998, v=rng.uniform(400, 900)))
    return result


def _chart(result, stop):
    labels = []
    for segment in result["segments"]:
        assert segment["start_idx"] == len(labels)
        labels.extend([segment["regime"]] * segment["bar_count"])
        assert segment["end_idx"] == len(labels) - 1
    assert labels == result["regimes"]
    return labels[:stop]


@pytest.mark.parametrize("cut", [24, 47, 48, 95, 96, 136, 179, 180, 218])
def test_training_and_frozen_predictions_ignore_later_bars(cut):
    bars = _bars()
    base = hmm.fit_hmm_regimes(bars, train_end=180, causal_only=True, n_iter=6)
    for i, row in enumerate(bars[cut:]):
        for key in ("o", "h", "l", "c"):
            row[key] *= 1.14 if i % 2 else 0.87
    changed = hmm.fit_hmm_regimes(bars, train_end=180, n_iter=6)
    assert base["train_end_idx"] == changed["train_end_idx"] == 180
    assert base["regimes"][:cut] == changed["regimes"][:cut]
    assert base["posteriors"][:cut] == changed["posteriors"][:cut]
    assert _chart(base, cut) == _chart(changed, cut)
    assert [s for s in base["segments"] if s["end_idx"] < cut - 1] == [
        s for s in changed["segments"] if s["end_idx"] < cut - 1
    ]
    assert base["posteriors"][cut:] != changed["posteriors"][cut:]


@pytest.mark.parametrize("prefix", [25, 48, 49, 95, 97, 168, 193])
def test_implicit_cut_preserves_already_visible_output_on_append(prefix):
    bars = _bars()
    small, full = [hmm.fit_hmm_regimes(data, causal_only=True, n_iter=5)
                   for data in (bars[:prefix], bars)]
    assert _chart(small, prefix) == _chart(full, prefix)
    assert small["posteriors"] == full["posteriors"][:prefix]


def test_each_refit_uses_only_mature_observations_and_warmup_is_neutral(monkeypatch):
    calls = []
    original = hmm._baum_welch_diag

    def record(obs, **kwargs):
        calls.append(obs.copy())
        return original(obs, **kwargs)

    monkeypatch.setattr(hmm, "_baum_welch_diag", record)
    bars = _bars()
    result = hmm.fit_hmm_regimes(bars, train_end=180, n_iter=5)
    assert [len(obs) for obs in calls] == [24, 48, 96, 180]
    for obs in calls:
        expected, _, _ = hmm._build_hmm_observations(bars[:len(obs)])
        np.testing.assert_array_equal(obs, expected)
    assert result["warmup_bars"] == 24
    assert result["regimes"][:24] == ["range"] * 24
    assert result["posteriors"][:24] == [dict.fromkeys(hmm.REGIME_LABELS, 0.25)] * 24
    assert result["segments"][0]["end_idx"] == 23
    assert result["segments"][0]["warmup"] is True
    assert all(abs(sum(row.values()) - 1) < 0.001 for row in result["posteriors"])


@pytest.mark.parametrize("fit_end", [24, 96, 180])
def test_frozen_posterior_equals_single_fit_at_exact_training_cut(fit_end):
    bars = _bars()
    result = hmm.fit_hmm_regimes(bars, train_end=fit_end, n_iter=5)
    obs, ret, rv = hmm._build_hmm_observations(bars, fit_end=fit_end)
    train, posterior, matrix, means, variances, _ = hmm._baum_welch_diag(obs[:fit_end], n_iter=5)
    mapping = hmm._map_states_to_semantics(train, ret[:fit_end], rv[:fit_end], means)
    initial = np.maximum(np.mean(posterior, axis=0), 1e-4)
    states, proba = hmm._forward_filter_causal(obs, matrix, means, variances, pi=initial / initial.sum())
    assert result["regimes"][fit_end:] == [mapping[int(x)] for x in states[fit_end:]]
    assert result["posteriors"][fit_end:] == [
        {mapping[j]: round(float(p), 4) for j, p in enumerate(row)} for row in proba[fit_end:]
    ]


@pytest.mark.parametrize("invalid", [23, 240, 241])
def test_explicit_train_boundary_cannot_fall_back_to_full_smoothing(invalid):
    result = hmm.fit_hmm_regimes(_bars(), train_end=invalid)
    assert not result["ok"]
    assert not result["causal_mode"]


def test_old_full_fit_evidence_must_be_recomputed():
    import hashlib

    from quant_system.research_os.two_stage_sim import _validate_precomputed_hmm

    data = _bars()
    result = hmm.fit_hmm_regimes(data, train_end=192, n_iter=5)
    args = dict(candles=data, interval="15m", market="crypto", oos_split=192)
    assert _validate_precomputed_hmm(result, **args)[0]
    # 只复原旧的来源格式，行情和标签均来自本测试的合成数据。
    old = f"m=crypto|iv=15m|te=192|c=1|cfp={result['candles_fingerprint']}|n=240|"
    old += ",".join(result["regimes"])
    result["provenance_hash"] = hashlib.sha256(old.encode("ascii")).hexdigest()[:24]
    assert not _validate_precomputed_hmm(result, **args)[0]


def test_nested_fold_cache_preserves_price_precision(monkeypatch):
    from quant_system.research_os import two_stage_sim

    monkeypatch.setattr(two_stage_sim, "_NESTED_WF_HMM_CACHE", {})
    data = _bars()
    for i, bar in enumerate(data):
        price = 100 + ((i * 7) % 17) * 2.5e-7
        bar.update(c=price, o=price, h=price, l=price)
    args = dict(interval="1h", market="crypto", train_end=192)
    first = two_stage_sim._fit_nested_fold_hmm_cached(data, **args)
    for i, bar in enumerate(data[201:]):
        price = 100 + 4.7e-6 * (i % 2)
        bar.update(c=price, o=price, h=price, l=price)
    second = two_stage_sim._fit_nested_fold_hmm_cached(data, **args)
    direct = hmm.fit_hmm_regimes(data, **args)
    assert first["regimes"][:201] == second["regimes"][:201]
    assert first["regimes"][201:] != second["regimes"][201:]
    assert second["posteriors"] == direct["posteriors"]
