"""Tests for scripts/cross_symbol_tick_candidates_check.py (stdlib only)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from cross_symbol_tick_candidates_check import analyse, estimate_time_shift, load_candidate_1s


def _write_csv(path: Path, rows: str) -> Path:
    path.write_text("GmtTime,Bid,Ask,BidVolume,AskVolume\n" + rows, encoding="utf-8")
    return path


def test_loader_aggregates_last_tick_per_second(tmp_path):
    p = _write_csv(tmp_path / "c.csv",
                   "2026-08-03 01:00:00.100,1.1000,1.1002,1,1\n"
                   "2026-08-03 01:00:00.900,1.1010,1.1012,1,1\n"
                   "2026-08-03 01:00:01.100,1.1020,1.1022,1,1\n"
                   "2026-09-15 01:00:00.100,9.9,9.9,1,1\n")
    out = load_candidate_1s(p, "2026-08-01", "2026-08-31")
    assert len(out) == 2  # September row filtered out, no invented seconds
    vals = [out[k] for k in sorted(out)]
    assert vals[0] == (1.1010 + 1.1012) / 2  # last tick of the second wins
    assert vals[1] == (1.1020 + 1.1022) / 2


def test_loader_clock_offset(tmp_path):
    p = _write_csv(tmp_path / "c.csv", "2026-08-03 03:00:05.000,2.0,2.2,1,1\n")
    plain = load_candidate_1s(p, "2026-08-03", "2026-08-03")
    shifted = load_candidate_1s(p, "2026-08-03", "2026-08-03", clock_offset_seconds=7200)
    assert list(shifted)[0] + 7200 == list(plain)[0]


def test_synthetic_lead_is_detected():
    # Gold = candidate shifted by +10s (random-walk steps, seeded).
    import random
    rng = random.Random(7)
    base = 1_700_000_100
    price, cand = 1.10, {}
    for t in range(0, 20000):
        price *= 1.0 + rng.gauss(0, 0.001)
        cand[base + t] = price
    gold = {base + t: 4000.0 * cand[base + t - 10] / 1.10 for t in range(10, 20010)
            if base + t - 10 in cand}
    rep = analyse(gold, cand, expected_sign=+1)
    ll = rep["leadlag_corr"]["w10_fh10"]
    assert ll["cand_to_gold"] is not None and ll["cand_to_gold"] > 0.9
    assert rep["goal1_confirmation"]["60"]["base"]["n"] > 100
    assert rep["early_pullback"]["early_confirmation"]["base_strong"]["fut1200"]["n"] > 50
    assert "cand_holds_trend" in rep["pullback_nonoverlap"]


def test_alignment_scan_finds_shift():
    # Candidate clock is +3600s ahead of gold (file_time = true + 3600);
    # true_time = file_time - 3600, so best shift s = -3600.
    import random as _r
    rng = _r.Random(3)
    base = 1_700_000_100 - (1_700_000_100 % 60)
    price, gold = 4000.0, {}
    for t in range(0, 60000, 60):
        price *= 1.0 + rng.gauss(0, 0.001)
        gold[base + t] = price
    cand = {t + 3600: v * 0.9 for t, v in gold.items()}
    ranked = estimate_time_shift(gold, cand, expected_sign=+1)
    assert abs(ranked[0][0] - (-3600)) <= 300
    assert ranked[0][1] is not None and ranked[0][1] > 0.9
