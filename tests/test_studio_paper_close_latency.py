"""Offline regression tests: history cannot block manual paper close processing."""
import json
import sys
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import daytrade_multi_symbol_live as live
import record_multi_ticks_live as recorder


def test_slow_history_does_not_block_close(tmp_path, monkeypatch):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    class Client:
        def connect(self): pass
        def close(self): finished.set()
    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return []
    monkeypatch.setattr(live, '_fetch_m1_bars_4h', slow)
    monkeypatch.setattr(live, 'analyze_scale_free_m1_context', lambda *a, **k: {'ok': True})
    worker = live._BackgroundM1Refresh(lambda: SimpleNamespace(client=Client()), ['NAS100_i'])
    calls = []
    eng = SimpleNamespace(realized_pnl_usd=0, waves_closed=[], _has_open_position=lambda: not calls)
    def close(*a, **k):
        calls.append((a,k))
        return [{'type':'CLOSE_ALL','wave':{'exit_reason':'STUDIO_PAPER_CLOSE'}}]
    eng.close_open = close
    monkeypatch.setattr(live, '_print_trade_event', lambda *a, **k: None)
    queue = live.PaperCloseQueue(tmp_path)
    queue.requests.write_text(json.dumps({'id':'r1','symbol':'NAS100_i','ts':100}) + '\n')
    journal = (tmp_path / 'trades.jsonl').open('w+', encoding='utf-8')
    args = dict(queue=queue, engines={'NAS100_i':eng}, quotes={}, monitored={'NAS100_i'},
                active_syms=['NAS100_i'], trades_fh=journal, now_ts=101, engine_started_unix=90)
    try:
        worker.submit('NAS100_i',datetime.now(),100)
        assert entered.wait(2)
        worker.submit('NAS100_i',datetime.now(),101)
        assert worker._jobs.qsize() == 0  # deduplicated in-flight job
        assert worker.collect() == {}  # never waits for the blocked reader
        assert not live._apply_studio_paper_closes(**args)
        assert not queue.results.exists()  # missing quote must not consume the request
        args['quotes']={'NAS100_i':{'bid':100,'ask':101}}
        assert live._apply_studio_paper_closes(**args)
        assert not release.is_set()  # close executed while history was STILL blocked
        assert len(calls)==1
        journal.seek(0)
        assert json.loads(journal.read())['reason']=='STUDIO_PAPER_CLOSE'
        assert not live._apply_studio_paper_closes(**args)
        assert len(calls)==1
    finally:
        journal.close()
        worker.close()
        release.set()
        assert finished.wait(2)


def test_quote_loop_skips_slow_missing_watch_symbols(monkeypatch):
    monkeypatch.setattr(recorder, '_fetch_all_symbols_rows', lambda *a, **k: [])
    class Feed:
        def _call(self, *a, **k):
            raise AssertionError('individual fallback must not block engine close loop')
    assert recorder._fetch_batch_quotes(Feed(), ['NAS100_i','BROKEN'], individual_fallback=False)=={}


def test_first_live_quote_loop_does_not_wait_for_all_symbols_history(tmp_path, monkeypatch):
    """Real startup/record/engine loop behind a fake read-only terminal; no order API."""
    from datetime import timezone
    from contextlib import nullcontext

    held, release, seen_fast = threading.Event(), threading.Event(), threading.Event()
    subscriptions, snapshots, engines_started = [], [], []
    threads = []

    class Client:
        def connect(self): pass
        def close(self): pass
        def call_tool(self, tool, params):
            assert tool == 'add_marketwatch_symbol' and params['symbol'] == 'BRENTF7_i'
            subscriptions.append(params['symbol'])
            return {'ok': True}

    monkeypatch.setattr(live, 'ROOT', tmp_path)
    monkeypatch.setattr(live, 'ReadOnlyNativeFeed', lambda *a, **k:SimpleNamespace(client=Client(), chart_clock=None))
    monkeypatch.setattr(live, 'loopback_native', nullcontext)
    monkeypatch.setattr(live.signal, 'signal', lambda *a:None)
    monkeypatch.setattr(live, '_server_now', lambda f:(1800000000, datetime.fromtimestamp(1800000000, timezone.utc)))
    monkeypatch.setattr(live, '_fetch_all_symbols_rows', lambda *a,**k:[])
    def quotes(feed, syms, *, individual_fallback):
        assert not individual_fallback
        q = {s:{'bid':2000, 'ask':2001} for s in syms if s!='BRENTF7_i'}
        if seen_fast.is_set(): q['BRENTF7_i']={'bid':95, 'ask':95.5}
        return q
    monkeypatch.setattr(live, '_fetch_batch_quotes', quotes)
    def history(feed, *, symbol, **kw):
        threads.append(threading.current_thread().name)
        if symbol=='US30_i': held.set(); release.wait(4)
        return []  # actual cold-start path; don't manufacture bars or signals
    monkeypatch.setattr(live, '_fetch_m1_bars_4h', history)
    original = live.build_symbol_engine
    def build(sym, **kw):
        engines_started.append((sym,kw['mid_price']))
        return original(sym, **kw)
    monkeypatch.setattr(live, 'build_symbol_engine', build)
    def write(path, snap):
        snapshots.append(snap)
        s = snap['symbols']
        if (held.is_set() and not release.is_set() and s['US30_i']['initial_history_pending']
                and not s['NAS100_i']['initial_history_pending'] and s['NAS100_i']['ticks_recorded'] >= 2
                and subscriptions):
            seen_fast.set()
        if seen_fast.is_set() and s['BRENTF7_i']['ticks_recorded']:
            release.set()
    monkeypatch.setattr(live, '_write_atomic_json',write)
    try:
        assert live.main(['--symbols','US30_i','NAS100_i','BRENTF7_i','--record','--minutes','0.025',
                          '--poll-seconds','.02','--report-seconds','.02']) == 0
        assert seen_fast.is_set() and release.is_set()
        assert subscriptions == ['BRENTF7_i'] and threads and set(threads) == {'paper-m1-history'}
        assert [p for s,p in engines_started if s=='BRENTF7_i'] == [95.25]
        assert any(s['symbols']['BRENTF7_i']['radar']['status']=='NO_QUOTE' for s in snapshots)
        assert all(s['orders_submitted']==0 for s in snapshots)
    finally:
        release.set()
