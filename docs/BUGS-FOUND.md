# Bugs found in this system, in the order they were found

Every entry states: what the code did, what the right behaviour was, how it
was found, and — crucially — **whose numbers it invalidated**. An entry without
that last part is useless, because the whole reason these bugs matter is that
they moved reported P&L without moving any money.

Status legend: `FIXED` = code changed and verified · `FOUND` = identified, not
fixed · `SUSPECTED` = mechanism plausible, not reproduced.

---

## B-01 — `usd_per_price_unit` divides by the wrong price for JPY cross pairs

**Status: FOUND.** `src/trade_mcp/multi_symbol_aw_v4.py:104-119`

```python
if cp == "JPY":
    return float(self.contract_size) / max(float(mid_price), 1.0)
```

`mid_price` here is **the symbol's own price**, not USDJPY. For a JPY-quoted
cross the correct conversion is `contract_size / USDJPY`. Dividing by the
symbol's own price is only correct for USDJPY itself, where the two are equal.

Worked example from `docs/OFFLINE-M1-BASKET-FA.md`: contract 100 000, 0.05 lots,
0.16 adverse move, GBPJPY = 210, USDJPY = 160.

| | value of 0.16 move at 0.05 lot |
|---|---|
| dividing by GBPJPY (210) | **$3.81** |
| correct (divide by USDJPY 160) | **$5.00** |

So every GBPJPY/EURJPY/AUDJPY P&L figure in the journal is understated by
roughly 24%, and the position size chosen from a fixed-risk rule is
correspondingly **too large** by the same factor.

**Invalidates:** every per-symbol dollar figure for the yen crosses. The sign
of each trade is unaffected; the magnitude is not. This is the single most
important bug on this list because it is the only one that would also be wrong
in live trading, not just in reporting.

---

## B-02 — `stop_at_entry` records the *moved* stop, not the initial stop

**Status: FIXED.** `src/trade_mcp/m5_candle_trend_engine.py:646`

```python
"stop_at_entry": round(float(b["stop"]), d),
```

`b["stop"]` is mutated in six places during a trade: breakeven lock (lines 979,
997) and trailing stop (984, 1002). The field named `stop_at_entry` therefore
held whatever the stop had become by the time the trade closed.

**Effect:** risk in R was computed against a stop that had already been pulled
in, so `peak R` was inflated and the stop-width table was meaningless for every
winner that had been trailed.

**Fixed by** adding `stop_initial`, captured at open and never mutated.

**Invalidates:** the first stop-width table in `docs/YEK-MOO-FA.md`. Re-run
after the fix in `docs/BAD-BAAD-FA.md`.

---

## B-03 — Peak favourable excursion was never recorded

**Status: FIXED.** `src/trade_mcp/m5_candle_trend_engine.py`

The journal had no field for how far a trade went in your favour before it
closed. This made two questions unanswerable offline:

- did the entry go green at all, or was it red from the start?
- how much of an in-trade peak was handed back?

Without it, "the stop is too tight" and "the entry is wrong" produce identical
journals.

**Fixed by** adding `peak_favorable`. Verified live: rows began carrying the
field at 170 of 803 and climbed from there.

**Invalidates:** every claim of the form "X% of trades never went green" made
before the fix. Those were inferred, not measured.

---

## B-04 — 683 of 848 trades had a peak that never existed

**Status: FOUND.** `scripts/backfill_peak.py` audit

Backfilling `peak_favorable` for trades that closed before the field existed
succeeded for 848 of 890 rows, but agreement with the 165 rows that already had
a real value was only **151/165 = 91.5%**. The 8.5% disagreement is concentrated
in trades where M1 data was missing or sparse.

Downstream, the cohort split that had been reported as decisive —

| cohort | trades | net | p |
|---|---|---|---|
| journal-peak only | 165 | +22.8 | 0.000 |
| all-rebuilt | 848 | −0.7 | 0.847 |

— flipped sign. The "compression" result died on this.

**Invalidates:** `docs/GHANOON-PEAK-FA.md`'s headline. Any conclusion drawn from
a backfilled peak must be re-run with `--require-real-peak`.

---

## B-05 — Runner read code from a different disk than was being edited

**Status: FOUND.**

```
trade_mcp.__file__ = /media/joshua/SATA500/Trade/trade-mcp/src/trade_mcp/__init__.py
```

The driver imported from a stale git clone on a removable disk, not from
`~/trade-mcp-live/src/`. Every "I applied the fix" for some period was applied
to a tree the process never read.

**Effect:** fixes confirmed as present on disk were not in the running process.
Any conclusion of the form "we changed the parameter and nothing happened"
during that window is void — nothing was changed in the code that ran.

**Invalidates:** `docs/TAMIR-IMPORT-FA.md` and any result between the clone
divergence and the fix.

---

## B-06 — The restart banner was unconditional and contradicted its own output

**Status: FIXED.** `scripts/restart_live_drivers.sh`

It printed

```
★ این پروسه‌ها کد قدیمی را در حافظه دارند
```

three lines above a line reporting `peak_favorable: 170`, i.e. above evidence
that the fix *was* live. A warning that always fires is not a warning.

**Effect:** it nearly caused an unnecessary restart mid-session, which would
have discarded a running process and its open paper positions.

**Fixed by** computing the banner from the evidence: `peak_favorable` present →
say the fix is live, do not restart.

**Invalidates:** nothing numerically, but it is on the list because a tool that
lies about state is indistinguishable from a bug in the data.

---

## B-07 — `--exclude` was added to the driver but not the launcher

**Status: FIXED.**

The driver parsed the flag; the launcher printed a fixed command from a
`cat <<'EOF'` heredoc that had no flag in it. So the operator could pass
`--exclude`, see the launcher accept it, copy the printed command, and start a
full run with nothing excluded.

**Effect:** exactly the failure mode where the operator believes a rule is live
and it is not. Combines with B-06 into "all status output is untrustworthy".

**Fixed by** generating the launch line with `echo` so the flag survives, and by
making the launcher print `★` demanding `[exclude] N` in the driver banner.

---

## B-08 — Two live trees, only one of which the driver runs

**Status: FOUND.**

`~/lat-audit` (where downloads land) and `~/trade-mcp-live` (what runs) are
separate. `bash scripts/x.sh` from the live tree fails when `x.sh` was only
ever fetched into the audit tree. This produced a string of `No such file or
directory` results that looked like repository bugs and were not.

**Fixed by** `sync_live.sh`, which previews by default, copies only
`scripts/*.py|*.sh`, `src/trade_mcp/*.py` and `docs/*.md`, takes a timestamped
backup, and never touches `logs/` or `reports/`.

---

## B-09 — My own tool had a lookahead row

**Status: FIXED.** `scripts/loss_concentration.py` v1

One row read `همه‌ی نمادهای ضررده +171.52` — that is, "sum of the losing
symbols" is positive. It was computed by summing the *group* after grouping by
a label derived from the same window, which is circular. It is now labelled
`راه‌حل نیست` (not a solution).

**Invalidates:** any use of that row as evidence that symbol selection works.

---

## B-10 — Half-split test compared one day against one day

**Status: FIXED.** `scripts/session_giveback.py`

The tool reported

```
نیمه‌ی اول  بهترین آستانه = 100
نیمه‌ی دوم همان آستانه → +197.18
✓ در نیمه‌ی دوم هم کمک کرد.
```

But the first four days of the window contain 8 trades and the last four
contain 753. Only **one day in each half** ever reached +100. The test was n=1
against n=1 and printed a tick.

**Fixed by** `scripts/patched_check.py`, which reports how many days actually
touched each threshold and rejects any threshold resting on one or two.

**Invalidates:** the "✓" in `docs/SEH-JALSE-FA.md`.

---

## B-11 — `core` split the halves at the midpoint of the time range

**Status: FIXED.** `scripts/core_preset.py` v1

Same root cause as B-10. Because the early days are nearly empty, the midpoint
of the timestamp range falls almost at the end of the window. The `نیمه۱`
column came out **+0.00 for fifteen of nineteen symbols**, which reads as "these
symbols made nothing in the first half" and actually meant "the first half
contained no trades from them".

**Fixed by** splitting on day boundaries and printing which days are in which
half, plus a warning when the split is degenerate.

**Invalidates:** the `نیمه۱` column of the first `core` run.

---

## B-12 — A guard was written and never run

**Status: FOUND.** (process bug, not code)

A robustness check was built into a script — `cuts` was assembled — and never
executed. The same failure mode as the ATR stop floor, whose calculation was
present and whose result was never used. A guard that does not run in the run
it claims to guard is not a guard.

---

## B-13 — Pooling dependent tests into one vote inverted a verdict

**Status: FIXED.**

"6 of 9 tests pass" was reported. The nine cells were `k=2`, `k=3` and `k=5`
at three cut points. `k=2` nests inside `k=3` nests inside `k=5`; the cuts
overlap ~90%; `k=5` is noise. Six correlated cells are not six pieces of
evidence.

**Fixed by** requiring the *same* answer at the same `k` across independent
cuts, and by printing the per-`k` table instead of a pooled count.

**Invalidates:** every "N of M" summary of the walk-forward from before this.

---

## B-14 — A `p`-value on 33 events

**Status: FOUND.**

`p=0.001` was reported for a cohort of 33 trades. At that size a single trade
moving the result can move `p` by an order of magnitude.

**Rule adopted:** no verdict from a cohort under ~100 trades, stated in the
tool rather than in prose.

---

## How to use this file

Before quoting any number from `docs/`, check whether the document predates the
fix listed here for the mechanism that produced it. The list is ordered by when
the bug was found, not by severity; **B-01 is the one that still matters**,
because it is the only one that would also be wrong with real money.


---

## B-15 … B-27 — باگ‌های موج‌سوار و ابزارهای ۲۰۲۶-۱۲-۰۵

فهرست کامل با متن: `docs/VAZ-OL-JAM-FA.md` بخش ۳.

| # | باگ | فایل |
|---|---|---|
| B-15 | `fetch_range` و `server_now` استفاده شده ولی هرگز تعریف نشده | `scripts/true_replay.py` |
| B-16 | `feed.connect()` اسپک کامل بروکر می‌خواست → `missing_broker_spec` | `scripts/true_replay.py` |
| B-17 | `.env` در مسیر غلط جستجو می‌شد | `scripts/true_replay.py` |
| B-18 | کلیدهای `MCP_*` بدون پیشوند `TRADE_MCP_` خوانده می‌شدند | `scripts/true_replay.py` |
| B-19 | جمع فصل‌ها با کل نمی‌خواند: هر فصل جدا با ۱۰۰ کندل گرم‌کردن همپوشان | `scripts/wave_battery.py` |
| B-20 | شرط عبور به نال ۱ (ضعیف) وصل بود، نه نال ۲ (تیز) | `scripts/wave_battery.py` |
| B-21 | ابزار «✓ بهتر از تصادفی» چاپ می‌کرد در حالی که `p≈20٪` بود | `scripts/wave_rider.py` |
| B-22 | `exit_reason` را `reason` خوانده بودم؛ همه‌ی دلیل‌های خروج `?` شدند | `scripts/entry_lab.py` |
| B-23 | استاپ و تریل هر دو `stop` برچسب می‌خوردند — ۱۴۸ از ۱۴۹ | `scripts/wave_rider.py` |
| B-24 | پوزیشن باز در پایان سری از فهرست معاملات حذف می‌شد | `scripts/wave_rider.py` |
| B-25 | چهار فیلد f-string با کوتیشن دوتایی داخل f-string دوتایی → `SyntaxError` | `scripts/wave_rider.py` |
| B-26 | تست جایگشتی، خودِ کندل را می‌ریخت → فیلتر شیب همیشه رد می‌شد، صفر معامله | `scripts/wave_rider.py` |
| B-27 | دستور اجرا بدون `curl`، پس فایل قدیمی اجرا می‌شد | گفتگو |
| B-28 | **`equity_curve` و `backtest_stack` بعد از `__main__` تعریف شدند → `NameError` در سه اجرا** | `scripts/wave_rider.py` |
| B-29 | **`datetime.timestamp()` روی تاریخ بدون منطقه، منطقه‌ی محلی را فرض کرد → ۳:۳۰ ساعت جابه‌جایی روی ماشین تهران** | `scripts/tick_feed.py` |
| B-30 | «معمول» با میانه‌ی ۳۰ ثانیه → آستانه ۹ برابر پایین → ۹۷۹ سیگنال در روز به‌جای ۱۰۵ | `scripts/spike_engine.py` |
| B-31 | بدون حالت مسلح → هر تیک داخل اسپایک یک سیگنال | `scripts/spike_engine.py` |
| B-32 | `local_atr` صفر برمی‌گرداند → استاپ صفر → معامله در همان تیک استاپ | `scripts/spike_engine.py` |
| B-33 | بدون کف حرکت مطلق → در روز آرام «هر حرکتی ۴ برابر هیچ» | `scripts/spike_engine.py` |
| B-34 | تست آفلاین خودش اسپایک داشت، پس «بازار آرام» واقعاً آرام نبود | `tests/test_spike_engine.py` |
| B-35 | **تریل با هر اوج مثبتی — حتی نصف اسپرد — مسلح می‌شد → ۲۲۰ از ۲۳۴ معامله با برگشت نویزی، میانگین −۴.۵۳** | `scripts/spike_engine.py` |
| B-36 | پر کردن روی خودِ قیمت استاپ، نه قیمت بازار → ضررِ گزارش‌شده خوش‌بینانه | `scripts/spike_engine.py` |
| B-37 | **سربرگ «۴× معمول در 30s» چاپ می‌کرد ولی `trigger_sec` پیش‌فرض CLI ۳۰ بود و دیتاکلاس ۶۰ → «معمول» در ۶۰s حساب می‌شد** | `scripts/spike_engine.py` |
| B-38 | **خروج با زمان ثابت استاپ را هم خاموش می‌کرد** → معامله‌ی بی‌استاپ | `scripts/spike_engine.py` |
| B-39 | در جارو، «trail 0.60» عملاً همان «fixed 120s» شد چون تایم‌اوت دو برابر بود | `scripts/spike_engine.py` |
| B-40 | **`+0.463` مطالعه‌ی ورود محصول باگ بود** — با `--trigger-sec 30`, `--baseline-sec 60` دو تعریف ناسازگار در یک اجرا | `scripts/spike_engine.py` |
| B-41 | **سوگیری انتخاب در سنجش MFE**: سیگنال وقتی شلیک می‌شود که نوسان بالاست، و نوسان بالا خودش MFE می‌سازد — در گام تصادفی خالص `p=۲٪` می‌داد | `scripts/spike_engine.py` |
| B-42 | **«صفر» خط پایه‌ی درستی نیست**: در گام تصادفی، جهت مخالف بهتر است (−0.06 در ۶۰s، −0.44 در ۳۰۰s) → نال باید از مسیر درهم‌ریخته‌ی همان روز بیاید | `scripts/spike_engine.py` |

## حکم

اسپایک روی تیک واقعی XAUUSD_i سنجیده شد و لبه‌ای نداشت. جزئیات و اعداد:
`docs/HOKM-SPIKE-FA.md`. تشخیص با اسکن هم‌خوان، ۹ باگ در مسیر پیدا و رفع شد،
و سنجه‌ی نهایی (زوجی، جهت مخالف، نالِ درهم‌ریخته) هیچ افقی را زیر p=۵٪ نگذاشت.


**درس مشترک B-15…B-27:** `py_compile` تست نیست. هر یک از این‌ها با اجرای واقعی پیدا شد —
و هزینه‌اش را کاربر با اجرای دستی داد.

| B-43 | **زیگزاگ: یک متغیر مشترک برای سقف و کف** → حالت خراب می‌شد، اولین پا هرگز ثبت نمی‌شد، روزِ تک‌موج «صفر موج» می‌شد | `wave_studio.py`, `tick_feed.py` |
| B-44 | **زیگزاگ: اکسترممِ جهت مخالف ریست نمی‌شد** → شکست جعلی فوری، پیوت بعدی گم می‌شد | `wave_studio.py`, `tick_feed.py` |
| B-45 | **زیگزاگ: بافر روی *اندازه‌ی موج* اعمال شد نه *برگشت*** → اسپایک ۱۰ دلاری با آستانه ۱ دلار رد می‌شد | `wave_studio.py`, `tick_feed.py` |
| B-46 | **مدت موج = فاصله‌ی دو پیوت** → اسپایک بعد از خزش، «روند» چندساعته شمرده می‌شد. حالا مدتِ ۸۰٪ حرکت | `wave_studio.py`, `tick_feed.py` |
| B-47 | **انتخاب > ~۱۰۰۰ کندل خطای ۵۰۰**: معامله‌ی باز تا انتهای داده `ts[n]` می‌خواند | `wave_studio.py` |
| B-48 | **تبدیل پیکسل↔زمان با دو عرض مختلف** → انتخاب با موس چند پیکسل جابه‌جا | `wave_studio.py` (JS) |
| B-49 | `load_csv` ستون «Time» را به‌جای تاریخ می‌گرفت → ساعت خورده می‌شد | `wave_studio.py` |
| B-50 | `_parse_ts` سال ۲۰۲۶ را ۱۷۹۶ می‌خواند (قالب روز/ماه/سال) | `wave_studio.py` |
| B-51 | JSONL: `%S` کسر ثانیه (`07:00:00.088`) را نمی‌خورد → همه‌ی تیک‌ها دور ریخته می‌شدند | `wave_studio.py` |
| B-52 | `find_spikes` انتهای باز زیگزاگ را نمی‌بست → چه «۰» و چه بی‌شمار | `tick_feed.py` |
| B-53 | **پورت ۸۷۹۶ که مال استودیوی قهرمان بود را برای اپ جدید برداشتم** — هر اپ پورت خودش را دارد | `wave_studio.py` |
| B-54 | **`load_csv` سرآمد `time_utc` را نمی‌شناخت** → `KeyError: 'date'`، اپ با فایل واقعی مالک بالا نمی‌آمد. تست من `<DATE>/<TIME>` داشت، پس نگرفت | `wave_studio.py` |
| B-55 | **BOM یونیکد ستون اول را `\ufeffdate` می‌کرد** → همان KeyError با فایل واقعی متاتریدر | `wave_studio.py` |
| B-56 | اکسپورت `FILE_ANSI` (cp1252) با `utf-8` خوانده می‌شد → کاراکتر خراب در سرآمد | `wave_studio.py` |
| B-57 | **نمودار «هر n اُمی» کندل می‌کشید، نه تجمیع** → هر کندل open/close از ۷۰ دقیقه فاصله داشت و نمودار یک نوار عمودی شد (اسکرین‌شات مالک) | `wave_studio.py` |
| B-58 | **سقف ۲۰٬۰۰۰ در `candles` تجمیع را دور می‌زد** → یک هفته ۱۰٬۰۸۱ کندل خام می‌ماند و با انتخاب هم‌خوان نبود | `wave_studio.py` |
| B-59 | **کف دلار ثابت ۱ دلار** در طلا بی‌معنی بود → ۱۴۷ «موج» در روز. حالا از توزیع خود داده حساب می‌شود | `wave_studio.py` |
| B-60 | **تشخیص موج با زیگزاگ = ورود بعد از خوابیدن موج.** زیگزاگ پیوت را فقط با *برگشت* تأیید می‌کند؛ پس اسپایکِ ۵۵ دلاری ۱۲-۰۴ (۲۱× میانه‌ی ۲.۶۵) لحظه‌ای که «آرام گرفت» تازه معامله می‌شد. مالک: «نقطه شروع دیر بسته شده». حالا `detect_ignition` روی **خودِ کندل** آستانه می‌گذارد (دامنه یا جهش ≥ mult× میانه‌ی ۶۰ کندل قبل) و `trades_on_bars(entry_mode="ignition")` همان کندل وارد می‌شود | `wave_studio.py` |
| B-61 | **انتخاب و زوم به هم وصل نبودند.** `LASTTS` ذخیره نمی‌شد؛ `zoomIn`/چرخ فقط دور مرکز ویو زوم می‌کردند و ناحیه‌ی کشیده‌شده دور ریخته می‌شد. حالا دکمه‌ی «زوم انتخاب»، دوبار کلیک، کلید Z و `zoomIn` همه روی همان بازه زوم می‌کنند | `wave_studio.py` (JS) |
| B-62 | **صفحه کش می‌شد و کنترل‌ها «کار نمی‌کردند».** سرور هیچ هدر کش نمی‌فرستاد، پس مالک بیلد قدیمی را با `#tf` مرده می‌دید. حالا `no-store` + `X-Studio-Build` + بیلد در هدر | `wave_studio.py` |
| B-63 | **زوم اوت: دایره/خط/برچسب دلاری معامله‌ها اندازه‌ی ثابت داشتند** → صدها نشانه روی هم و کندل‌ها پوشیده. حالا شعاع و ضخامت با زوم مقیاس می‌شوند، برچسب پول زیر آستانه‌ی زوم حذف می‌شود و برچسب‌های هم‌مکان حذف می‌شوند؛ چک‌باکس «معامله‌ها» هم اضافه شد | `wave_studio.py` (JS) |
| B-64 | **مسیر CSV جعلی در دستورِ من** (`~/مسیر/واقعی/...`) → اپ «فایل نیست» داد و مالک به‌حق عصبانی شد. هیچ دستوری نباید جای‌نگهدار قابل‌کپی داشته باشد. حالا `--csv` بدون مسیر خودش `find_csv` را صدا می‌زند، و مسیر غلط → نزدیک‌ترین فایل + دستور آماده‌ی درست چاپ می‌شود | `wave_studio.py` |
| B-65 | **فایل‌یابی خودکار هر فایلی را «داده» گرفت** → `src/trade_mcp.egg-info/SOURCES.txt` انتخاب شد و اپ گفت «خوانده نشد». حالا `looks_like_candles` سرآمد را چک می‌کند (open/high/low/close + ردیف عددی) و `find_csv` کش/پکیج/egg-info/Programs را رد می‌کند و خانه‌ی کاربر را هم می‌گردد | `wave_studio.py` |
| B-66 | **هر بار مسیر CSV در ترمینال می‌شکست** (لینک مارک‌داون داخل دستور، مسیر جای‌نگهدار، `a.csv` که داده نبود). ریشه: من کار را به یک دستورِ کپی‌شدنی گره زده بودم. حالا فایل از **داخل مرورگر** انتخاب می‌شود (`POST /api/load`)، اپ بدون هیچ داده‌ای هم بالا می‌آید، و CSV بدون سرآمد با تشخیص ستون از شکل داده خوانده می‌شود | `wave_studio.py` |
| B-67 | **رابط را دوباره خودم «طراحی» کرده بودم.** مالک: «اون گیت رو ببین عین اون کپی کن». HTML از صفر بازنویسی شد تا ساختار `champions_replay_studio.py` عیناً باشد: header + `.cards` + `#chart{height:56vh}` + `#toolbar` + `.grid` دوستونه + `#tradeList`/`#report` + `.monthly`، همان توکن‌های رنگی و همان فاصله‌ها | `wave_studio.py` (HTML) |

## B-68 … B-75 — نسخه‌ی ۲۰۲۶-۱۲-07.10 (پنجره‌ی نمایشی + صداقت شمارش)

| # | باگ | فایل |
|---|---|---|
| B-68 | **تایم‌فریم‌ها «دکوری» بودند**: چارت همیشه کل بازه را با تایم‌فریم خودکار بار می‌کرد و اگر از سقف ۲۰٬۰۰۰ کندل می‌گذشت، بی‌صدا به تایم‌فریم درشت‌تر می‌رفت. حالا ویو مبتنی بر زمان است و هر زوم/پن/تغییر TF فقط همان بازه را از سرور می‌گیرد؛ M1/M5/M15 برای بازه‌های عادی دقیقاً کار می‌کنند و جایگزینی بزرگ همیشه با `note` صریح و toast اعلام می‌شود (`raw` هم برگردانده می‌شود) | `wave_studio.py` (JS+API) |
| B-69 | **ردیف خراب با ستون زمان ناخوانا، قیمت را به‌جای ts می‌خواند** (`notadate,3650,...` → `ts=3650.0` یعنی ۱۹۷۰؛ متا `from: 3650.0` نشان می‌داد). فالبک ستون ۰/۱ فقط برای فایل‌های بدون سرآمد مجاز شد؛ زمان عددی به بازه‌ی ۱۹۹۰–۲۱۰۰ محدود شد و با هدر شناخته‌شده اگر ستون زمان خوانده نشود ردیف رد می‌شود | `wave_studio.py` |
| B-70 | **`.zero` در HTML استفاده می‌شد ولی هیچ قاعده‌ی CSS برایش نبود** → «روز بی‌موج» که باید نارنجی می‌شد، هرگز دیده نمی‌شد. `tr.zero td{color:#fb923c}` اضافه شد | `wave_studio.py` (CSS) |
| B-71 | **نشانه‌ی ignition با درون‌یابی خطی ایندکس می‌شد**؛ روی کندل‌های نامرتب (گپ آخر هفته / تایم‌فریم تجمیعی) جایش اشتباه بود. حالا `lowerBound` روی کندل‌های همان ویو استفاده می‌شود | `wave_studio.py` (JS) |
| B-72 | **تست‌ها به فایل‌های `/tmp/ud/d1204.csv` و `/tmp/xauusd_m1_year.csv` و `/tmp/cstest/...` ماشینِ مالک وابسته بودند** → روی هر سیستم دیگر بخش ۱۷–۲۲ اصلاً اجرا نمی‌شدند یا با `FileNotFoundError` کرش می‌کردند. حالا همه‌ی fixtureها مصنوعی داخل پوشه‌ی موقت ساخته می‌شوند و بیش از ۱۰۰ بررسی آفلاین همیشه اجرا می‌شود | `tests/test_wave_studio.py` |
| B-73 | **ردیف‌های دورریخته‌شده بی‌صدا گم می‌شدند** — مالک «داده کمتر از متاتریدر» را می‌دید بدون دلیل. حالا `rows/skipped/reasons` شمرده و در خط بالای صفحه و JSON آپلود نمایش داده می‌شود | `wave_studio.py` |
| B-74 | **`find_csv` با `rglob("*")` کل خانه را بدون هرس پیمایش می‌کرد** → روی خانه‌های بزرگ کند بود (skip فقط روی فایل‌ها بود). حالا `os.walk` با هرسِ پوشه‌های کش/پکیج و سقف عمق | `wave_studio.py` |
| B-75 | **HEAD روی سرور جواب ۵۰۱ می‌داد** → پشت proxy/health-check بالا نمی‌آمد. حالا ۲۰۰ با `no-store` و `X-Studio-Build` بدون بدنه | `wave_studio.py` |
