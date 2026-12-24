"""Suggested welds and bends: the finders and the whole-run helper (no Qt)."""
from types import SimpleNamespace

import numpy as np

from vdt_studio.processing import detect, weldrun

RATE = 1500.0
MPS = 1.5                                   # tool speed in the test data, m/s


def _data(welds=(), dents=(), stand=(), secs=120, arms=30, seed=2):
    """30 working arms at 1500 Hz, noisy while the tool moves (1.5 m/s).  welds: (time s, height) on every arm; dents:
    (time s, height, arms) on the first few arms; stand: (from s, to s) where the tool does not move (flat arms)."""
    rng = np.random.default_rng(seed)
    n = int(RATE * secs)
    S = 5000 + rng.normal(0, 30, (n, arms)) + 100 * np.arange(arms)
    speed = np.full(n, MPS)
    for a, b in stand:
        i, j = int(a * RATE), int(b * RATE)
        S[i:j] = 5000 + 100 * np.arange(arms) + rng.normal(0, 3, (j - i, arms))
        speed[i:j] = 0.0
    for t, h in welds:
        i = int(t * RATE)
        S[i:i + 30] += (np.hanning(30) * h)[:, None]
    for t, h, k in dents:
        i = int(t * RATE)
        S[i:i + 30, :k] += (np.hanning(30) * h)[:, None]
    return np.arange(n) + 1000, S, np.cumsum(speed) / RATE


def test_welds_are_the_places_where_every_arm_kicks():
    c, S, m = _data(welds=[(8, 600), (16, 600), (24, 250)], dents=[(40, 600, 3)], stand=[(60, 90)])
    out = detect.weld_candidates(c, S, rate=RATE)
    assert [round((x.start - 1000) / RATE) for x in out] == [8, 16, 24]      # the dent on 3 arms and the standing tool: nothing
    assert out[0].score == 100 and 80 < out[2].score < 100
    assert "HIGH: 30/30 live arms" in out[0].info and "MEDIUM" in out[2].info
    assert all(x.kind == "GIRTH_WELD" and x.start == x.end for x in out)


def test_a_double_bump_is_one_weld_and_a_second_bump_close_by_is_weak():
    c, S, m = _data(welds=[(8, 600), (8.4, 500), (16, 600), (18, 250), (24, 600)])
    near = detect.weld_candidates(c, S, rate=RATE)
    assert len(near) == 4                                                     # 0.4 s apart: the same weld
    out = detect.weld_candidates(c, S, metres=m, rate=RATE)
    low = [x for x in out if x.score <= detect.LOW_SCORE]
    assert len(out) == 4 and len(low) == 1 and round((low[0].start - 1000) / RATE) == 18
    assert "3.0 m from a stronger bump" in low[0].info and "LOW" in low[0].info


def test_a_weak_bump_in_a_long_gap_is_suggested_as_a_guess():
    c, S, m = _data(welds=[(8, 600), (16, 600), (24, 600), (32, 100), (48, 600)])
    out = detect.weld_candidates(c, S, metres=m, rate=RATE)
    assert [round((x.start - 1000) / RATE) for x in out] == [8, 16, 24, 32, 48]
    guess = out[3]
    assert guess.score == detect.LOW_SCORE and "LOW" in guess.info and "fills a 36 m gap" in guess.info
    assert all(x.score >= 80 for x in out if x is not guess)
    assert len(detect.weld_candidates(c, S, rate=RATE)) == 4                  # without a distance there is no spacing check


def test_a_bump_while_the_odometer_shows_the_tool_standing_is_weak():
    c, S, m = _data(welds=[(8, 600), (80, 600), (125, 600)], stand=[(50, 110)], secs=140)
    out = detect.weld_candidates(c, S, metres=m, rate=RATE)
    assert [round((x.start - 1000) / RATE) for x in out] == [8, 80, 125]
    assert out[0].score == 100 and out[2].score == 100
    assert out[1].score == detect.LOW_SCORE and "standing still" in out[1].info and "LOW" in out[1].info
    assert detect.weld_candidates(c, S, rate=RATE)[1].score == 100                # no distance: no judgement


def test_a_strong_bump_in_a_long_gap_is_a_normal_weld():
    c, S, m = _data(welds=[(8, 600), (16, 600), (24, 600), (32, 600), (48, 600)])
    out = detect.weld_candidates(c, S, metres=m, rate=RATE)
    assert len(out) == 5 and min(x.score for x in out) >= 80
    c, S, m = _data(welds=[(8, 600), (16, 600), (24, 600), (32, 40), (48, 600)])        # nothing there: no guess
    assert len(detect.weld_candidates(c, S, metres=m, rate=RATE)) == 4


def test_short_or_dead_data_gives_no_welds():
    c, S, m = _data(secs=1)
    assert detect.weld_candidates(c, S, rate=RATE) == []
    assert detect.weld_candidates(c, S[:, :2], rate=RATE) == []


def test_marked_welds_are_left_out_of_the_suggestions():
    cands = [detect.Candidate("GIRTH_WELD", x, x, 90.0, "") for x in (1000, 2000, 5000)]
    marks = [SimpleNamespace(type="GIRTH_WELD", counter=1100), SimpleNamespace(type="BEND_FIELD", counter=5000)]
    kept = weldrun.without_marked(cands, marks, tol=500)
    assert [c.start for c in kept] == [2000, 5000]                  # a bend mark does not count; 1100 is within 500 of 1000
    assert len(weldrun.without_marked(cands, [], tol=500)) == 3


def _bend(metres, verdict, angle=10.0, width=8.0, plane="yaw", stop_s=0.0):
    return SimpleNamespace(metres=metres, verdict=verdict, angle=angle, width=width, plane=plane, stop_s=stop_s,
                           counter=int(metres * 1000) + 300)


def test_bend_suggestions_from_the_turns_along_the_odometer():
    ev = [_bend(100.0, "bend", 110.0, 15.0), _bend(200.0, "possible bend", -5.0), _bend(300.0, "jolt"), _bend(310.0, "run start"),
          _bend(400.0, "gentle turn", 3.0, 1.0), _bend(500.0, "after a long stop", 6.0, 8.0, "pitch", 900.0)]
    out = detect.bend_candidates_from_events(ev, lambda mm: int(mm * 1000))
    assert [round(x.mid / 1000) for x in out] == [100, 200, 400, 500]       # jolts and the run start are not suggested
    assert [x.score >= 40 for x in out] == [True, True, False, False]       # the weak ones are hidden by default in the list
    assert out[0].start == 92500 and out[0].end == 107500                  # the width of the turn around its distance
    assert out[0].mid == 100300                                            # the mark goes to the steepest part, not the middle
    assert out[2].end - out[2].start == 4000                               # at least 4 m
    assert "bend, 110 deg sideways at 100.0 m" in out[0].info and "up or down" in out[3].info and "15 min stop" in out[3].info
    assert out[0].score > out[1].score > out[2].score
    stood = detect.bend_candidates_from_events([_bend(100.0, "after a long stop", 6.0, 8.0)], lambda mm: int(mm * 1000) if mm < 100 else int(mm * 1000) + 600000)
    assert stood[0].end - stood[0].start <= 30 * 1500 and stood[0].start < stood[0].mid < stood[0].end   # not the whole stop


def test_the_turn_finder_ignores_a_busy_log_but_not_a_real_bend():
    n = 60000
    yaw = np.where(np.arange(n) < 20000, 0.0, np.where(np.arange(n) > 23000, 25.0, (np.arange(n) - 20000) / 3000 * 25))
    rng = np.random.default_rng(0)
    yaw = yaw + np.cumsum(rng.normal(0, 0.01, n))                              # a little drift
    c = detect.bend_candidates(np.arange(n), yaw, np.zeros(n))
    assert len(c) == 1 and 18000 < c[0].mid < 25000 and "HORIZONTAL" in c[0].info
    wobble = np.sin(np.arange(n) / 4000.0) * 3.0                               # constant gentle wobbling: the usual level
    assert detect.bend_candidates(np.arange(n), wobble, np.zeros(n)) == []


def _fake_run(nlogs=6):
    import pandas as pd
    cols = [f"A{i}" for i in range(30)]
    frames = {}
    for k in range(nlogs):
        counter, S, m = _data(welds=[(20 + 7 * k, 3000), (70, 3000)], secs=100, seed=k)
        df = pd.DataFrame(S, columns=cols)
        df.insert(0, "COUNTER", counter + k * 1_000_000)
        frames[k + 1] = df
    loads = []

    def load_file(n, columns=None, cache=True):
        loads.append(cache)
        return frames[n]
    run = SimpleNamespace(profile=SimpleNamespace(raw={"sample_rate_hz": RATE}, not_used=[]), sensor_columns=cols,
                          files=[{"n": n} for n in frames], load_file=load_file)
    return run, loads


def _metres(df):
    return (df["COUNTER"].to_numpy() - df["COUNTER"].iloc[0]) / RATE * MPS


def test_the_whole_run_search_gives_the_same_list_in_the_same_order_whatever_the_number_of_workers():
    import threading
    run, loads = _fake_run()
    key = lambda c: [(x.kind, x.start, x.end, x.score, x.info) for x in c]
    one = weldrun.suggest_run(run, _metres, workers=1)
    assert len(one) >= 10 and key(one) == sorted(key(one), key=lambda t: t[1])           # welds found, in the order of the run
    calls = []
    many = weldrun.suggest_run(run, _metres, workers=3, progress=lambda d, t, m: calls.append((threading.get_ident(), d, t, m)))
    assert key(many) == key(one)
    assert {c[0] for c in calls} == {threading.get_ident()}                                # progress comes from the calling thread
    assert [c[1] for c in calls] == list(range(len(run.files) + 1)) and calls[-1][3] == "done"
    assert loads and not any(loads)                                                        # no frame is kept by the job


def test_the_whole_run_search_stops_when_cancelled_and_returns_nothing():
    import threading
    run, _ = _fake_run(8)
    stop = threading.Event()
    seen = []

    def metres(df):
        seen.append(1)
        if len(seen) == 3:
            stop.set()
        return _metres(df)
    assert weldrun.suggest_run(run, metres, workers=3, cancel=stop) == []
    assert len(seen) < 8 or stop.is_set()
    stop2 = threading.Event()
    stop2.set()
    assert weldrun.suggest_run(run, _metres, workers=1, cancel=stop2) == []


def _movavg_as_it_was(x, w):
    c = np.cumsum(np.vstack([np.zeros((1, x.shape[1])), x]), axis=0)
    out = (c[w:] - c[:-w]) / w
    pad = w // 2
    return np.vstack([np.repeat(out[:1], pad, 0), out, np.repeat(out[-1:], x.shape[0] - out.shape[0] - pad, 0)])


def test_the_moving_average_and_the_weld_scan_give_the_same_numbers_as_before():
    rng = np.random.default_rng(12)
    for n, w in ((4000, 301), (4000, 3), (1000, 999), (1000, 1000), (50, 101)):                  # the last: less data than a window
        x = np.asarray(rng.normal(5000, 40, (n, 9)).round(), order="F")
        got, want = detect._movavg(x, w), _movavg_as_it_was(x, w)
        assert got.shape == want.shape and np.array_equal(got, want), (n, w)
    counter, S, _ = _data(welds=[(30, 3000), (70, 3000)], secs=100)
    S[::97, 4] = np.nan                                                                           # a few missing values
    ratio, moving, z = detect.weld_scan(S)
    filled = np.where(np.isnan(S), np.nanmedian(S, axis=0), S)                                    # as before: fill, then scan
    ratio2, moving2, z2 = detect.weld_scan(filled)
    assert np.array_equal(ratio, ratio2) and np.array_equal(moving, moving2) and np.array_equal(z, z2)
    assert not np.isnan(S).all() and len(detect.weld_candidates(counter, S, rate=RATE)) == 2
