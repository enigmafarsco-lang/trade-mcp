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
