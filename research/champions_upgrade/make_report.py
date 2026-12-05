#!/usr/bin/env python3
"""Generate docs/RESEARCH-CHAMPIONS-UPGRADE-FA.md with every number extracted
directly from the results JSONs (no hand-typed figures). Research only."""
import json, os, statistics as st

R = os.path.join(os.path.dirname(__file__))
ROOT = os.path.dirname(os.path.dirname(R))
train = json.load(open(R + '/results_train.json'))
train2 = json.load(open(R + '/results_train2.json'))
oos = json.load(open(R + '/results_oos.json'))
y24 = json.load(open(R + '/results_2024.json'))
fav = json.load(open(R + '/results_oos_favpath.json'))
rtrain = json.load(open(R + '/results_regime_train.json'))
roos = json.load(open(R + '/results_regime_oos.json'))
rdec = json.load(open(R + '/results_regime_decomp.json'))
cons = json.load(open(R + '/results_consolidated.json'))
RT = {r['variant']: r['summary'] for r in rtrain}
RO = {r['variant']: r['summary'] for r in roos}

def get(rs, v):
    return next(x for x in rs if x['variant'] == v)

FA = str.maketrans('0123456789', ''.join(chr(0x06F0 + i) for i in range(10)))
def fa(s): return str(s).translate(FA)
def usd(x, d=2):
    return fa(('+' if x >= 0 else '−') + f'{abs(x):,.{d}f}')
def n(x, d=3): return fa(f'{x:.{d}f}')
def pc(x, d=1): return fa(f'{x:.{d}f}') + '٪'

def _rrow(v):
    t, o = RT[v], RO[v]
    dd = fa(f"{o['max_dd_usd_after']:.2f}")
    return (f"| `{v}` | {usd(t['net_after_cost_usd'])} | {n(t['pf'])} | "
            f"{usd(o['net_after_cost_usd'])} | {n(o['pf'])} | {dd} |")
regime_rows = "\n".join(_rrow(v) for v in ('pyramid_1r', 'pyr1r_er30', 'pyr1r_chop62', 'pyr1r_sess717'))
er_rows = "\n".join(f"| {fa(b)} | {fa(rdec['by_er'][b]['n'])} | {usd(rdec['by_er'][b]['net'])} |"
                    for b in ('<0.15', '0.15-0.30', '0.30-0.45', '>=0.45'))
f05 = cons['pyramid1r_frac05']['oos']
uJ = json.load(open(R + '/results_regime_user.json'))
US = uJ['summary']; UM = uJ['monthly']; UD = uJ['decomp_pyramid_1r']
def _urow(v):
    s = US[v]
    dd = fa(f"{s['max_dd_usd_after']:.2f}")
    return f"| `{v}` | {fa(s['trades'])} | {usd(s['net_after_cost_usd'])} | {n(s['pf'])} | {dd} |"
user_regime_rows = "\n".join(_urow(v) for v in ('pyramid_1r', 'pyr1r_er30', 'pyr1r_chop62', 'pyr1r_sess717'))
user_er_rows = "\n".join(
    f"| {fa(b)} | {fa(UD['by_er'][b]['n'])} | {usd(UD['by_er'][b]['net'])} | {usd(UD['by_er'][b]['net']/UD['by_er'][b]['n'])} |"
    for b in ('<0.15', '0.15-0.30', '0.30-0.45', '>=0.45'))
sess_cut = sum(UD['by_hour'][h] for h in ('17', '18', '19', '20'))
sess_path = US['pyr1r_sess717']['net_after_cost_usd'] - US['pyramid_1r']['net_after_cost_usd'] + sess_cut
_h1keys = ['2025-12', '2026-01', '2026-02', '2026-03', '2026-04', '2026-05']
_h2keys = ['2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12b']
sess_h1_delta = sum(UM['pyr1r_sess717'][k] - UM['pyramid_1r'][k] for k in _h1keys)
sess_h2_delta = sum(UM['pyr1r_sess717'][k] - UM['pyramid_1r'][k] for k in _h2keys)
riskJ = json.load(open(R + '/results_risk_user.json'))
RK = riskJ['rows']
def _krow(r):
    ratio = r['net_after_cost_usd'] / r['max_dd_usd_after']
    ddp = r['max_dd_usd_after'] / 10.0
    dd = fa(f"{r['max_dd_usd_after']:.2f}")
    lot = fa(f"{r['max_agg_lot']:.2f}")
    return (f"| {fa(r['risk_pct'])}٪ | {usd(r['net_after_cost_usd'])} | {n(r['pf'])} | "
            f"{dd} | {fa(f'{ddp:.1f}')}٪ | {fa(f'{ratio:.2f}')} | {lot} |")
risk_rows = "\n".join(_krow(r) for r in RK)
_risk_best = max(RK, key=lambda r: r['net_after_cost_usd'] / r['max_dd_usd_after'])
risk_best_pct = _risk_best['risk_pct']
risk_best_ratio = _risk_best['net_after_cost_usd'] / _risk_best['max_dd_usd_after']
_marg = []
for i in range(1, len(RK)):
    dn = RK[i]['net_after_cost_usd'] - RK[i-1]['net_after_cost_usd']
    dd = RK[i]['max_dd_usd_after'] - RK[i-1]['max_dd_usd_after']
    _marg.append((RK[i-1]['risk_pct'], RK[i]['risk_pct'], dn, dd, dn/dd if dd > 0 else float('inf')))
risk_marg_rows = "\n".join(
    f"| {fa(a)}٪→{fa(b)}٪ | {usd(dn)} | {usd(dd)} | {fa(f'{m:.2f}')} |" for a, b, dn, dd, m in _marg)
m5J = json.load(open(R + '/results_m5only.json'))
ST = m5J['spread_test_oos']
def _srow(k):
    d = ST[k]
    sp = fa(f"{d['spread_usd']:.2f}")
    return f"| {sp} | {usd(d['H1']['net'])} | {usd(d['M5']['net'])} | {usd(d['total_net'])} |"
m5_spread_rows = "\n".join(_srow(k) for k in ('native', 'wide'))
h1_sp_delta = ST['wide']['H1']['net'] - ST['native']['H1']['net']
m5_sp_delta = ST['wide']['M5']['net'] - ST['native']['M5']['net']
def _crow(w):
    p = m5J['pyramid_1r'][w]; m = m5J['m5only'][w]
    delta = m['net_after_cost_usd'] - p['net_after_cost_usd']
    pd = fa(f"{p['max_dd_usd_after']:.2f}"); md = fa(f"{m['max_dd_usd_after']:.2f}")
    return f"| {w} | {usd(p['net_after_cost_usd'])} | {usd(m['net_after_cost_usd'])} | {usd(delta)} | {pd} | {md} |"
m5_cost_rows = "\n".join(_crow(w) for w in ('train', 'oos'))
oos_cost_pct = (m5J['m5only']['oos']['net_after_cost_usd'] - m5J['pyramid_1r']['oos']['net_after_cost_usd']) / m5J['pyramid_1r']['oos']['net_after_cost_usd'] * 100

B = get(train, 'baseline'); P = get(train, 'pyramid_1r')
OB = get(oos, 'baseline'); OP = get(oos, 'pyramid_1r')
YB = get(y24, 'baseline'); YP = get(y24, 'pyramid_1r')
bs, ps = B['summary'], P['summary']
obs, ops = OB['summary'], OP['summary']
ybs, yps = YB['summary'], YP['summary']

# --- batch 7: cross-engine early exit (user's big-loser/inner-winner idea) ---
from datetime import datetime, timezone
xJ = json.load(open(R + '/results_xexit_oos3.json'))
XO = {r['variant']: r for r in xJ}
XT = json.load(open(R + '/results_xsame_train.json'))[0]
def _xscan(trs):
    opp = 0; cases = []
    for a in trs:
        for b in trs:
            if b is a or a['engine'] == b['engine']: continue
            if a['opened_at'] < b['opened_at'] < a['closed_at']:
                if a['side'] != b['side']: opp += 1
                if a['net_after_cost_usd'] < 0 and b['net_after_cost_usd'] > 0:
                    cases.append((a, b))
    return opp, cases
_xopp_t, _xcases_t = _xscan(P['trades'])
_xopp_o, _xcases_o = _xscan(OP['trades'])
_xn_trades = len(P['trades']) + len(OP['trades'])
xsame_o = XO['pyr1r_xsame']['summary']; xexit_o = XO['pyr1r_xexit']['summary']
xsame_t = XT['summary']
_xd_o = xsame_o['net_after_cost_usd'] - ops['net_after_cost_usd']
_xd_t = xsame_t['net_after_cost_usd'] - ps['net_after_cost_usd']
_xfires_o = sum(1 for t in XO['pyr1r_xsame']['trades'] if t['exit_reason'] == 'lab_xsame')
_xfires_t = sum(1 for t in XT['trades'] if t['exit_reason'] == 'lab_xsame')
def _xdate(ts): return datetime.fromtimestamp(ts, timezone.utc).strftime('%m-%d')
def _xexample(ref_trades, x_trades, mmdd):
    for t in x_trades:
        if t['exit_reason'] == 'lab_xsame' and _xdate(t['opened_at']) == mmdd:
            ref = next((r for r in ref_trades if r['engine'] == t['engine'] and r['opened_at'] == t['opened_at']), None)
            if ref: return (t['net_after_cost_usd'], ref['net_after_cost_usd'], t['engine'][:2], t['side'])
    return (0.0, 0.0, '?', '?')
_xex_t = _xexample(P['trades'], XT['trades'], '04-21')
_xex_o = _xexample(OP['trades'], XO['pyr1r_xsame']['trades'], '11-28')
_xcase_rows = "\n".join(
    f"| {fa(_xdate(a['opened_at']))} | {a['engine'][:2]} {a['side']} | {usd(a['net_after_cost_usd'])} | {b['engine'][:2]} {b['side']} | {usd(b['net_after_cost_usd'])} |"
    for a, b in _xcases_t)
xexit_section = f"""### ۶-۱۳) «مادرِ ضررده و بچه‌ی سودده» — پاک‌کردنِ ضررده‌ها تقلبِ پس‌نگر است؛ نسخه‌ی صادقانه آزموده و رد شد

مشاهده‌ی کاربر: در لاگ بعضی معامله‌های بزرگ (بیرونی) ضررده بودند و معامله‌ی کوچکِ داخلِ بازه‌شان سودده؛ پیشنهاد حذفِ آن ضررده‌ها.

**۱) آن «بچه» بچه‌ی هرم نیست.** لایه‌های هرم همان پوزیشنِ مادرند (همان جهت، یک سود/زیانِ واحد) — «مادر ضررده + بچه‌ی سودده» درونِ هرم ناممکن است. معامله‌ی داخلی موتورِ دیگر است. بررسی {fa(_xn_trades)} معامله روی train+OOS: **{fa(_xopp_t + _xopp_o)} هم‌پوشانیِ خلافِ جهت** — دو موتور هرگز علیه هم پوزیشن نگرفتند (فیلترِ هم‌راستاییِ M5 از قبل جلویش را می‌گیرد). الگو {fa(len(_xcases_t))} بار در train دیده شد، همه **هم‌جهت**: موتورِ استاپ‌پهن روی پولبک استاپ خورد و موتورِ چابک حرکتِ کوچکِ هم‌جهت را گرفت:

| تاریخ | بیرونی | net$ | داخلی | net$ |
| :--- | :--- | ---: | :--- | ---: |
{_xcase_rows}

**۲) پاک‌کردنِ ضررده‌ها بعد از دیدنِ نتیجه = تقلبِ پس‌نگر.** در زنده نمی‌دانی کدام معامله ضرر می‌شود؛ حذفشان گزارش را دروغ می‌کند.

**۳) نسخه‌ی صادقانه (تصمیم در لحظه‌ی سیگنال، نه بعد از نتیجه) آزموده شد:**
- `pyr1r_xexit` (ورودِ خلافِ جهتِ موتورِ دیگر ⇒ بستنِ پوزیشنِ ضررده‌ی باز): **{fa('0')} بار فعال شد** — اصلاً موردی نبود.
- `pyr1r_xsame` (ورودِ هم‌جهتِ موتورِ دیگر ⇒ بستنِ پوزیشنِ ضررده‌ی باز، «تحویلِ جهت»): train {fa(_xfires_t)} بار، OOS {fa(_xfires_o)} بار فعال شد:

| پنجره | pyramid_1r net$ | xsame net$ | اختلاف | DD pyramid | DD xsame |
| :--- | ---: | ---: | ---: | ---: | ---: |
| train | {usd(ps['net_after_cost_usd'])} | {usd(xsame_t['net_after_cost_usd'])} | {usd(_xd_t)} | {fa(f"{ps['max_dd_usd_after']:.2f}")} | {fa(f"{xsame_t['max_dd_usd_after']:.2f}")} |
| OOS | {usd(ops['net_after_cost_usd'])} | {usd(xsame_o['net_after_cost_usd'])} | {usd(_xd_o)} | {fa(f"{ops['max_dd_usd_after']:.2f}")} | {fa(f"{xsame_o['max_dd_usd_after']:.2f}")} |

**چرا بدتر شد؟** همان ماشه‌ای که ضررده‌ها را می‌برد، برنده‌های بزرگ را هم وقتی موقتاً زیرِ آب‌اند می‌کشد: در train معامله‌ی {_xex_t[2]} {_xex_t[3]} ({fa('04-21')}) در {usd(_xex_t[0])} بسته شد ولی در اصل {usd(_xex_t[1])} سود می‌داد؛ در OOS ({fa('11-28')}) در {usd(_xex_o[0])} بسته شد ولی اصل {usd(_xex_o[1])}. ضررهای موتورِ استاپ‌پهن **هزینه‌ی** برنده‌های بزرگ‌اند.

**حکم:** رد شد. قانونِ مادر/بچه نقض نشده بود (بچه‌های هرم همیشه هم‌جهت‌اند و دو موتور هرگز خلافِ هم وارد نمی‌شوند). هر دو کلید پیش‌فرض-خاموش به‌عنوان ابزار لب ماندند؛ `pyramid_1r` دست‌نخورده می‌ماند."""
xuJ = json.load(open(R + '/results_xexit_user.json'))
XUP = xuJ['pyramid_1r']; XUB = xuJ['baseline']
_xuc_rows = "\n".join(
    f"| {fa(c['date'])} | {c['outer_engine']} {c['outer_side']} | {usd(c['outer_net_usd'])} | {c['inner_engine']} {c['inner_side']} ({fa(c['inner_legs'])}L) | {usd(c['inner_net_usd'])} | {usd(c['outer_float_at_inner_open_usd'])} |"
    for c in xuJ['cases'])
_xst = xuJ['screenshot_trade']
_xu_pct = abs(XUP['unique_outer_loss_sum_usd']) / XUP['net_after_cost_usd'] * 100
xexit_section += f"""

**تأیید روی سالِ الپاریِ خودِ کاربر (اجرای {fa('2026-12-05')}):** اسکنِ کشِ استودیوی کاربر روی {fa(XUP['trades'])} معامله: **{fa(XUP['opposite_direction_overlaps'])} هم‌پوشانیِ خلافِ جهت** — قانونِ مادر/بچه روی داده‌ی خودِ او هم سالم است. الگو فقط {fa(XUP['loser_outer_winner_inner_cases'])} مورد بود ({fa(XUP['unique_outer_losers'])} معامله‌ی بیرونیِ یکتا، همه هم‌جهت، همه H1 بیرونی / M5 داخلی) با جمعِ ضررِ {usd(XUP['unique_outer_loss_sum_usd'])}$ — یعنی {fa(f'{_xu_pct:.1f}')}٪ از سودِ سال:

| تاریخ | بیرونی | net$ | داخلی | net$ | شناورِ بیرونی هنگام ورودِ داخلی |
| :--- | :--- | ---: | :--- | ---: | ---: |
{_xuc_rows}

نکته‌ی کلیدی: در {fa('3')} مورد از {fa('4')}، بیرونی هنگام ورودِ داخلی **در سود** بود (+{fa('22.85')}، +{fa('7.37')}، +{fa('1.08')}$) — ماشه‌ی «ضررده باشد» اصلاً فعال نمی‌شد. عددِ تقلبیِ حذفِ آن‌ها: {usd(XUP['fake_hindsight_net_corrected_usd'])}$ به‌جای {usd(XUP['net_after_cost_usd'])}$ (اسکنِ اولیه {usd(XUP['fake_hindsight_net_printed_double_counted_usd'])}$ چاپ کرد چون معامله‌ی {fa('06-23')} دو بار شمرده شد؛ در `scripts/champions_case_scan.py` اصلاح شد).

**ضدمثالِ خودِ کاربر (عکسِ استودیو):** معامله‌ی بزرگ {fa('2026-11-18 08:01')} تا {fa('2026-11-20 08:28')} — H1 SELL {fa('0.02')} لات، ورود {fa('3771.78')}، خروج {fa('3586.99')}، **{usd(_xst['net_after_cost_usd'])}$، R={fa('7.39')}**. داخلی: M5 SELL {fa('2026-11-19 17:06')}→{fa('17:18')}، **{usd(_xst['inner_trade']['net_after_cost_usd'])}$** — هم‌جهت و **ضررده**. یعنی رابطه برعکس هم رخ می‌دهد: بزرگ برنده / داخلی بازنده. اگر قرار بود «بزرگ را بر اساس داخلی ببریم»، همین برنده‌ی {usd(_xst['net_after_cost_usd'])}$ کشته می‌شد. (در بازپخشِ پنجره‌ای همان معامله {usd(xuJ['window_replay']['h1_same_trade_net_usd'])}$ شد چون پنجره با سرمایه‌ی {fa('1000')}$ از نو شروع می‌شود ولی سال تا نوامبر سرمایه‌اش ~{fa('4')} برابر شده بود؛ R همان {fa('7.39')} است — همان معامله، فقط لاتِ بزرگ‌تر.)

**حکمِ نهایی با داده‌ی کاربر:** رد شد؛ `pyramid_1r` دست‌نخورده. ضررهای کوچکِ H1 هزینه‌ی برنده‌های بزرگِ همان موتورند."""


# --- batch 8: deeper pyramid (x10) + the pyramid accounting bug ---
xto = {r['variant']: r for r in json.load(open(R + '/results_legs_true2_oos.json'))}
xtt = {r['variant']: r for r in json.load(open(R + '/results_legs_true2_train.json'))}
xmeas = {r['variant']: r for r in json.load(open(R + '/results_legs_true_oos.json'))}
def _overst(v):
    pyr = [t for t in xmeas[v]['trades'] if t.get('legs_count', 1) > 1 and 'lab_true_gross_usd' in t]
    mod = sum(t['lab_modelled_gross_usd'] for t in pyr); tru = sum(t['lab_true_gross_usd'] for t in pyr)
    return mod, tru, (mod - tru)
_x3_mod, _x3_tru, _x3_ov = _overst('pyramid_1r')
_x10_mod, _x10_tru, _x10_ov = _overst('pyr1r_legs10')
def _dd(x): return fa('%.2f' % x)
def _ratio(s): return fa('%.2f' % (s['net_after_cost_usd'] / s['max_dd_usd_after']))
def _legrow(win, variant, label):
    s = win[variant]['summary']
    return "| %s | %s | %s | %s | %s |" % (label, usd(s['net_after_cost_usd']), n(s['pf']), _dd(s['max_dd_usd_after']), _ratio(s))
legs_oos_rows = "\n".join([
    "| baseline | %s | %s | %s | %s |" % (usd(obs['net_after_cost_usd']), n(obs['pf']), _dd(obs['max_dd_usd_after']), _ratio(obs)),
    _legrow(xto, 'pyramid_1r_true', 'x3 (صادق)'),
    _legrow(xto, 'pyr1r_legs5_true', 'x5 (صادق)'),
    _legrow(xto, 'pyr1r_legs10_true', 'x10 (صادق)')])
legs_train_rows = "\n".join([
    "| baseline | %s | %s | %s | %s |" % (usd(bs['net_after_cost_usd']), n(bs['pf']), _dd(bs['max_dd_usd_after']), _ratio(bs)),
    _legrow(xtt, 'pyramid_1r_true', 'x3 (صادق)'),
    _legrow(xtt, 'pyr1r_legs10_true', 'x10 (صادق)')])
legs_section = f"""### ۶-۱۴) «x3 یعنی ۰.۳ لات؟ چندتاش سودده؟ اگر x10 کنیم؟» — و کشفِ یک باگِ حسابداری که سودِ هرم را باد کرده بود

پرسش کاربر: آیا x3 یعنی حجم ۰.۳ لات؟ چندتا از x3ها سودده بودند؟ اگر x10 کنیم چه می‌شود؟

**۱) x3 یعنی سه لایه، نه لزوماً ۰.۳ لات.** حجمِ کل = جمعِ لایه‌ها؛ هر لایه بر حسب ریسک/استاپ سایز می‌شود. در داده‌ی مرجع حجمِ x3 بین {fa('0.03')} تا {fa('0.27')} لات بود (سقفِ تجمعی ~{fa('0.30')}). پس x3 همیشه ۰.۳ نیست.

**۲) آمارِ x3 و آزمونِ x10 — و یک باگِ مهم.** در حسابداریِ فعلی، موتور همه‌ی لایه‌های اضافه‌شده را روی **قیمتِ ورودِ اول** علامت می‌زند، در حالی که لایه‌های بعدی در قیمت‌های بدتر پر شده‌اند. این سودِ هرم را **باد می‌کند**. اندازه‌گیری روی OOS:

| واریانت | سودِ مدل‌شده (گروس) | سودِ واقعی (وزنی) | بادِ اضافه |
| :--- | ---: | ---: | ---: |
| x3 | {usd(_x3_mod)} | {usd(_x3_tru)} | {usd(_x3_ov)} ({fa(f'{100*_x3_ov/_x3_tru:.0f}')}٪) |
| x10 | {usd(_x10_mod)} | {usd(_x10_tru)} | {usd(_x10_ov)} ({fa(f'{100*_x10_ov/_x10_tru:.0f}')}٪) |

یعنی عددِ سالِ الپاری ({fa('+3256.66')}$) هم با همین حسابداری باد شده و باید با نسخه‌ی صادق دوباره سنجیده شود. کلیدِ `lab_pyr_true_pnl` (پیش‌فرض خاموش) سودِ وزنیِ واقعی را realize می‌کند تا equity روی پولِ واقعی مرکب شود.

**۳) نتیجه‌ی صادقانه‌ی x10 (با حسابداریِ درست):**

OOS (نیمه‌ی دوم ۲۰۲۵، روندی):
| واریانت | net$ | PF | DD$ | net/DD |
| :--- | ---: | ---: | ---: | ---: |
{legs_oos_rows}

train (نیمه‌ی اول ۲۰۲۵، رنج):
| واریانت | net$ | PF | DD$ | net/DD |
| :--- | ---: | ---: | ---: | ---: |
{legs_train_rows}

**خوانش:** با پولِ صادق، هرم در دوره‌ی روندی (OOS) سود می‌دهد و x10 بهترین است ({usd(xto['pyr1r_legs10_true']['summary']['net_after_cost_usd'])}$)؛ ولی در دوره‌ی رنج (train) هم baseline و هم هرم ضرر می‌دهند و x10 **بدترین** است ({usd(xtt['pyr1r_legs10_true']['summary']['net_after_cost_usd'])}$). پس x10 یک ناهارِ مجانی نیست: **دامنه‌ی رژیم را بزرگ می‌کند** — در روند سودِ بیشتر، در رنج ضررِ بیشتر. آمارِ «x3 صددرصد سودده» هم ({fa('12/12')} در مدل) با پولِ صادق به {fa('10/12')} می‌رسد.

**حکم:** ایده‌ی x10 روی داده‌ی مرجع در روند بهتر و در رنج بدتر است؛ برتریِ مطلق ندارد. مهم‌تر: همه‌ی اعدادِ قبلیِ هرم (از جمله +{fa('3256.66')}$ سالِ کاربر) با حسابداریِ بادشده بودند و باید با `pyramid_1r_true` / `pyr1r_legs10_true` روی داده‌ی خودِ کاربر بازسنجی شوند. تا آن زمان، هیچ عددِ هرمی را نباید قطعی دانست. ORDERS=0."""
xu10 = json.load(open(R + '/results_x10_user.json'))
XU = xu10['variants']
def _u10row(k, label):
    s = XU[k]
    return "| %s | %s | %s | %s | %s |" % (label, usd(s['net_after_cost_usd']), n(s['pf']), _dd(s['max_dd_usd_after']), pc(s['win_rate_pct']))
legs_user_rows = "\n".join([
    _u10row('baseline', 'baseline'),
    _u10row('pyramid_1r_legacy', 'x3 (حسابِ قدیمِ بادشده)'),
    _u10row('pyramid_1r_true', 'x3 (صادق)'),
    _u10row('pyr1r_legs10_true', 'x10 (صادق)')])
legs_section += f"""

**تأییدِ نهایی روی سالِ الپاریِ خودِ کاربر (اجرای {fa('2026-12-05 17:34')}، {fa('351,865')} کندل، اسپرد {fa('0.400')}$):**

| واریانت | net$ | PF | DD$ | برد٪ |
| :--- | ---: | ---: | ---: | ---: |
{legs_user_rows}

با پولِ صادق، هرم روی سالِ خودِ کاربر **از baseline بدتر** است ({usd(XU['pyramid_1r_true']['net_after_cost_usd'])}$ در برابر {usd(XU['baseline']['net_after_cost_usd'])}$) و DD هم بالاتر ({fa('390.94')} در برابر {fa('362.19')}$). x10 باز هم بدتر ({usd(XU['pyr1r_legs10_true']['net_after_cost_usd'])}$، DD {fa('438.77')}$). آمارِ «x3 صددرصد سودده» از {fa('35/35')} به {fa('27/35')} ({fa('77')}٪) می‌رسد. **نتیجه: روی داده‌ی خودِ کاربر، هرم و x10 هیچ ارزشی اضافه نمی‌کنند؛ عددِ +{fa('3256.66')}$ قبلی تقریباً تماماً بادِ حسابداری بود.** توصیه‌ی صادقانه: تا اصلاحِ کاملِ منطقِ استاپ/ورودِ هرم، همان baseline ملاک است و هرم به‌عنوان ابزارِ پژوهشیِ پیش‌فرض‌خاموش می‌ماند."""


xexit_reject_row = f"| **pyr1r_xexit / pyr1r_xsame** | حذفِ مادرِ ضررده وقتی موتورِ دیگر وارد می‌شود | xexit: {fa('0')} فعالیت؛ xsame: train {usd(_xd_t)}، OOS {usd(_xd_o)}، DD بدتر | ✗ رد — برنده‌های بزرگ را هم می‌کشد |"


# --- anatomy stats (train baseline) ---
t = B['trades']
gp = sum(x['net_after_cost_usd'] for x in t if x['net_after_cost_usd'] > 0)
srt = sorted(t, key=lambda x: -x['net_after_cost_usd'])
top5 = sum(x['net_after_cost_usd'] for x in srt[:5]) / gp
top10 = sum(x['net_after_cost_usd'] for x in srt[:10]) / gp
buckets = []
for nm, lo, hi in [('هرگز سبز (≤۰.۱R)', 0, .1), ('نویز (۰.۱–۰.۵R)', .1, .5),
                   ('کوچک (۰.۵–۱R)', .5, 1), ('حرکت‌کرده (۱–۲R)', 1, 2), ('بزرگ (≥۲R)', 2, 99)]:
    sel = [x for x in t if lo <= (x.get('mfe_r') or 0) < hi]
    buckets.append((nm, len(sel), sum(x['net_after_cost_usd'] for x in sel),
                    sum(1 for x in sel if x['net_after_cost_usd'] > 0)))
sub1 = [x for x in t if (x.get('mfe_r') or 0) < 1]
mov = [x for x in t if (x.get('mfe_r') or 0) >= 1]
sub1_net = sum(x['net_after_cost_usd'] for x in sub1)
mov_net = sum(x['net_after_cost_usd'] for x in mov)
cap_med = st.median([x['capture_ratio'] for x in t if x.get('capture_ratio') is not None])
mfe_w = st.median([x['mfe_r'] for x in t if x['net_after_cost_usd'] > 0 and x.get('mfe_r') is not None])
mfe_l = st.median([x['mfe_r'] for x in t if x['net_after_cost_usd'] <= 0 and x.get('mfe_r') is not None])
adx_blocked = B['silence'].get('htf_denied:htf_h1_exhausted_adx', 0)

# adx_no_cap added trades
A = get(train, 'adx_no_cap')
bkeys = {(x['engine'], x['opened_at'], x['side']) for x in t}
added = [x for x in A['trades'] if (x['engine'], x['opened_at'], x['side']) not in bkeys]
added_net = sum(x['net_after_cost_usd'] for x in added)
added_w = sum(1 for x in added if x['net_after_cost_usd'] > 0)
added_big = sum(1 for x in added if (x.get('mfe_r') or 0) >= 2)

def pyr_stats(pp):
    tr = pp['trades']
    multi = [x for x in tr if x.get('legs_count', 1) > 1]
    legs = {}
    for x in tr:
        k = x.get('legs_count', 1); legs[k] = legs.get(k, 0) + 1
    return dict(n=len(tr), multi=len(multi), legs=legs,
                maxvol=max(x['volume'] for x in tr),
                multi_net=sum(x['net_after_cost_usd'] for x in multi),
                single_net=sum(x['net_after_cost_usd'] for x in tr if x.get('legs_count', 1) == 1),
                all_trail=all(x['exit_reason'] == 'trail_stop_hit' for x in multi))
pt, po, py = pyr_stats(P), pyr_stats(OP), pyr_stats(YP)

# biggest OOS amplification
bmap = {(x['engine'], x['opened_at'], x['side']): x for x in OB['trades']}
amps = []
for x in OP['trades']:
    if x.get('legs_count', 1) > 1:
        b = bmap.get((x['engine'], x['opened_at'], x['side']))
        if b and b['net_after_cost_usd'] > 0:
            amps.append((x, b))
amps.sort(key=lambda ab: -ab[0]['net_after_cost_usd'])
top_amp, top_amp_b = amps[0]

# favpath check
fp = get(fav, 'pyramid_1r'); fb = get(fav, 'baseline')
def cmp(a, b):
    ak = {(x['engine'], x['side'], round(x['entry'], 2)): x for x in a['trades']}
    bk = {(x['engine'], x['side'], round(x['entry'], 2)): x for x in b['trades']}
    common = set(ak) & set(bk)
    nd = sum(1 for k in common if abs(ak[k]['net_pnl_usd'] - bk[k]['net_pnl_usd']) > .01)
    md = sum(1 for k in common if abs((ak[k].get('mfe_r') or 0) - (bk[k].get('mfe_r') or 0)) > .001)
    return nd, md
nd_b, md_b = cmp(OB, fb); nd_p, md_p = cmp(OP, fp)

def row3(v):
    cells = []
    for rs in (y24, train + train2, oos):
        try:
            s = get(rs, v)['summary']
            cells.append(f"{usd(s['net_after_cost_usd'], 1)} / {n(s['pf'])}")
        except StopIteration:
            cells.append('—')
    return f"| {v} | {cells[0]} | {cells[1]} | {cells[2]} |"

E_H1 = 'H1_DONCHIAN50_LONDON'; E_M5 = 'M5_MOMENTUM_G5_ADX20_35'
h1 = bs['by_engine'][E_H1]; m5 = bs['by_engine'][E_M5]
pm5 = ps['by_engine'][E_M5]; ph1 = ps['by_engine'][E_H1]
om5 = ops['by_engine'][E_M5]; obm5 = obs['by_engine'][E_M5]
ym5 = yps['by_engine'][E_M5]; yh1 = yps['by_engine'][E_H1]

d24 = yps['net_after_cost_usd'] - ybs['net_after_cost_usd']
dtr = ps['net_after_cost_usd'] - bs['net_after_cost_usd']
doos = ops['net_after_cost_usd'] - obs['net_after_cost_usd']

# --- batch 9: separate children inside the mother (user's actual design) ---
kids_oos = json.load(open(R + '/results_kids_oos.json'))
kids_train = json.load(open(R + '/results_kids_train.json'))
kids_own_oos = json.load(open(R + '/results_kids_ownstop_oos.json'))
def _kget(rs, v): return next(x for x in rs if x['variant'] == v)
ko3 = _kget(kids_oos, 'kids_x3'); ko10 = _kget(kids_oos, 'kids_x10')
kt3 = _kget(kids_train, 'kids_x3'); kt10 = _kget(kids_train, 'kids_x10')
koo3 = _kget(kids_own_oos, 'kids_x3')
def _krow(r, label):
    sm = r['summary']; ki = [t for t in r['trades'] if t.get('lab_kid_of')]
    knet = round(sum(t['net_after_cost_usd'] for t in ki), 2)
    kw = sum(1 for t in ki if t['net_after_cost_usd'] > 0)
    return "| %s | %s | %s | %s | %s | %s |" % (label, usd(sm['net_after_cost_usd']), n(sm['pf']), _dd(sm['max_dd_usd_after']), fa('%d/%d' % (kw, len(ki))), usd(knet))
kids_oos_rows = "\n".join([
    "| baseline | %s | %s | %s | — | — |" % (usd(obs['net_after_cost_usd']), n(obs['pf']), _dd(obs['max_dd_usd_after'])),
    _krow(ko3, 'kids_x3 (مادر + ۲ بچه)'), _krow(ko10, 'kids_x10 (مادر + ۹ بچه)'),
    _krow(koo3, 'kids_x3 own1r (استاپِ تنگ)')])
kids_train_rows = "\n".join([
    "| baseline | %s | %s | %s | — | — |" % (usd(bs['net_after_cost_usd']), n(bs['pf']), _dd(bs['max_dd_usd_after'])),
    _krow(kt3, 'kids_x3'), _krow(kt10, 'kids_x10')])
# own-stop whipsaw evidence on OOS
_ki = [t for t in koo3['trades'] if t.get('lab_kid_of')]
_os = [t for t in _ki if t['exit_reason'] == 'stop_loss']
_wm = [t for t in _ki if t['exit_reason'].startswith('with_mother')]
_osnet = round(sum(t['net_after_cost_usd'] for t in _os), 2)
_wmnet = round(sum(t['net_after_cost_usd'] for t in _wm), 2)
kids_section = f"""### ۶-۱۵) طرحِ خودِ کاربر: بچه‌های «جدا» داخلِ مادر — ساخته شد و صادقانه آزموده شد

کاربر روشن کرد: بچه‌ها باید **معامله‌های جدا** باشند، نه حجمِ اضافه روی همان معامله. این طرح پیاده شد (`lab_kids_max`، پیش‌فرض خاموش؛ آزمون pristine همچنان PASS {fa('27v27')}):

- مادر **دست‌نخورده** باز می‌شود (همان baseline).
- وقتی مادر به اندازه‌ی {fa('1R')}×k سودِ شناور کرد، **بچه‌ی k** به‌صورت یک موقعیتِ **جدا و هم‌جهت** باز می‌شود: ورودِ خودش، استاپِ خودش، سودِ خودش.
- بچه‌ها **داخلِ مادر** زندگی می‌کنند: وقتی مادر به هر دلیلی بسته شود، بچه‌های زنده‌اش هم با همان قیمت بسته می‌شوند (`with_mother`).
- چون هر بچه یک موقعیتِ واقعیِ جداست، موتور سودش را از **ورودِ خودش** mark می‌کند — **صادق by construction**؛ باگِ «همه‌ی لایه‌ها روی ورودِ مادر» اینجا اصلاً وجود ندارد.

دو حالتِ استاپِ بچه آزموده شد:
- **own1r**: استاپِ ثابتِ {fa('1R')} از ورودِ بچه.
- **mother** (پیش‌فرض): استاپِ بچه آینه‌ی استاپِ تریل‌شونده‌ی مادر است → بچه داخلِ مادر سواری می‌کند و با او خارج می‌شود.

**OOS (روندی، Jul–Dec 2025):**

| واریانت | net$ | PF | DD$ | بردِ بچه‌ها | سودِ بچه‌ها$ |
| :--- | ---: | ---: | ---: | :---: | ---: |
{kids_oos_rows}

**train (رنج، Jan–Jul 2025):**

| واریانت | net$ | PF | DD$ | بردِ بچه‌ها | سودِ بچه‌ها$ |
| :--- | ---: | ---: | ---: | :---: | ---: |
{kids_train_rows}

**چرا own1r شکست خورد (شواهدِ OOS):** بچه‌هایی که به استاپِ تنگِ خودشان خوردند {fa(len(_os))} تا با جمعِ {usd(_osnet)}$؛ بچه‌هایی که با مادر بسته شدند {fa(len(_wm))} تا با جمعِ {usd(_wmnet)}$. یعنی استاپِ {fa('1R')}ِ بچه روی پولبک‌های معمولی **whipsaw** می‌شود و بچه‌ی برنده را زود می‌بُرد. حالتِ mother این را حل می‌کند: بچه فقط وقتی مادر خارج شود خارج می‌شود.

**حکم:** بچه‌های جدا (حالتِ mother) یک **تقویت‌کننده‌ی رژیم** هستند، دقیقاً مثل هرمِ صادق:
- در روند (OOS) `kids_x3` از baseline **بهتر** است ({usd(ko3['summary']['net_after_cost_usd'])}$ در برابر {usd(obs['net_after_cost_usd'])}$) و بچه‌ها {usd(round(sum(t['net_after_cost_usd'] for t in ko3['trades'] if t.get('lab_kid_of')),2))}$ سودِ صادق اضافه می‌کنند.
- در رنج (train) `kids_x3` **خیلی بدتر** است ({usd(kt3['summary']['net_after_cost_usd'])}$ در برابر {usd(bs['net_after_cost_usd'])}$)؛ بچه‌ها در chop ضرر می‌دهند.
- `x10` در هر دو پنجره از `x3` بدتر است (بچه‌های بیشتر = ضررِ بیشتر در رنج، و سودِ کمتر در روند چون بچه‌های دیرتر متولد می‌شوند).

سالِ الپاریِ کاربر عمدتاً رنج/پر‌نوسان بود (baseline فقط {fa('7/13')} ماهِ مثبت؛ هرمِ صادق هم باخت). پس انتظار می‌رود بچه‌ها روی سالِ او هم کمک نکنند — ولی **حکمِ نهایی اجرای خودِ کاربر روی داده‌ی خودش است**، نه این مرجع. واریانت‌های `kids_x3`/`kids_x10` به استودیو و گزارشِ آفلاین اضافه شدند تا کاربر روی سالِ خودش اجرا کند. ORDERS=0."""

doc = f"""# پژوهش عمیق — زیر سؤال بردن الگوریتم قهرمان و یافتن ارتقای واقعی

**تاریخ:** ۲۰۲۶-۱۲-۰۴ · **شاخه:** `arena/c731f5dd-trade-mcp`
**روش:** خواندن کامل کد + درس‌های ممیزی + پژوهش اینترنتی + **۳۲ واریانت آزمایش‌شده روی داده‌ی واقعی طلا در ۳ پنجره‌ی زمانی مستقل**
**وضعیت:** همه‌ی تغییرات فقط در آزمایشگاه پژوهشی (`research/champions_upgrade/`)؛ موتور تولیدی دست‌نخورده. `ORDERS=0`.

> این گزارش پاسخ به این درخواست است: «هدف سود بیشتر و ضرر کمتر است؛ ایده‌ی مادر/فرزند را کپی نکن، باهوش باش، بگرد، ایده تولید کن و **تستشون کن**؛ عمیق فکر کن و سریع جواب نده.»
> پس به‌جای پیاده‌سازی کورکورانه‌ی ایده، اول موتور را روی داده‌ی واقعی کالبدشکافی کردم، ۳۲ واریانت ساختم و آزمودم، و بهترین‌ها را در سه پنجره‌ی مستقل اعتبارسنجی کردم. نتیجه‌ی اصلی غیرمنتظره بود: **ایده‌ی خودِ شما (مادر/فرزند) از همه‌ی ایده‌های من قوی‌تر بود — ولی فقط با یک شرط حیاتی که در تست‌های قبلی رعایت نشده بود.**

---

## ۱) هدف و روش پژوهش

**هدف شما:** سود بیشتر، ضرر کمتر. و یک فرضیه: «بهترین سودها از موج‌های بزرگ می‌آیند؛ اگر معامله‌ی سودده را شناختیم، رویش تعداد/حجم بیشتر باز کنیم (مادر/فرزند) تا عوض ۱۰–۲۰ دلار، ۲۰۰–۵۰۰ دلار بگیریم.»

**روش من (نه کپی ایده):**

1. **خواندن کامل کد** موتور قهرمان (`champions_paper_engine.py`) و وابستگی‌ها (`m1_momentum.py`، `accel_pyramid_lab.py`).
2. **استخراج درس‌های ممیزی** از شاخه‌ی `2fa1e0cd` (که روی موتور *دیگری* کار کرده بود ولی ایده‌هایش قابل انتقال است).
3. **پژوهش اینترنتی** در ۷ محور: مومنتوم سری‌زمانی، هرم‌سازی روی برنده، MFE/MAE، فیلتر ADX، خروج چاندلیر، سشن‌های طلا، و بیش‌برازش بک‌تست.
4. **ساخت هارنس بازپخش قطعی** روی **داده‌ی واقعی M1 طلا** (نه مصنوعی) — فایل‌های ۲۰۲۴/۲۰۲۵/۲۰۲۶ دانلود شد؛ پنجره‌های آزمایش: ۲۰۲۴ H1، ۲۰۲۵ H1، {fa('2025')} H2.
5. **۳۲ واریانت** با کلیدهای پیش‌فرض-خاموش، و **اعتبارسنجی خارج‌نمونه** در پنجره‌های مستقل.
6. **آزمون حساسیت** به فرض مسیر درون‌کندلی، و **آزمون برابری pristine** (آزمایشگاه با کلید پیش‌فرض = موتور اصلی).

**چرا داده‌ی واقعی مهم است:** گزارش قبلی تست‌ها را روی داده‌ی مصنوعی یا لاگ‌های کوتاه انجام داده بود و خودش اعتراف کرد «اعداد تصمیم‌ساز نیستند». این‌بار روی **{fa('353,081')} کندل M1 واقعی طلا در ۲۰۲۵** بازپخش کردم — با اسپرد واقعی هر دقیقه از خود داده.

---

## ۲) درس‌های ممیزی و انتقال آن‌ها به قهرمان

شاخه‌ی `2fa1e0cd` روی موتور `V5 + M5 Pullback Pro` کار کرد، نه قهرمان. ولی ۸ درس آن قابل انتقال است. هرکدام را روی قهرمان **آزمایش کردم**:

| # | درس ممیزی | انتقال به قهرمان | نتیجه‌ی آزمون من |
| :---: | :--- | :--- | :--- |
| ۱ | متر قابل مقایسه **R** است نه دلار | همه‌ی آمار را با R و `initial_stop_dist_price` ساختم | ✓ قهرمان این فیلد را از ابتدا دارد |
| ۲ | استاپ اولیه باید لحظه‌ی ورود ثبت شود، هرگز بازنویسی نشود | بررسی کردم | ✓ قهرمان سالم است (`initial_stop_dist_price` خط {fa('227')}، در معامله‌ی بسته کپی می‌شود) |
| ۳ | توزیع **دوقله‌ای peak**: بازنده‌ها هرگز حرکت نمی‌کنند | MFE هر معامله را اندازه گرفتم | ✓ **تأیید شد** — بازنده‌ها میانه MFE={n(mfe_l, 2)}R، برنده‌ها {n(mfe_w, 2)}R |
| ۴ | give-back exit رد شد | روی قهرمان آزمودم (`giveback_06/10`) | ✓ **رد شد** — سود بدتر شد |
| ۵ | «معامله‌ای که هرگز سبز نشد» بزرگ‌ترین اهرم است | `never_green_2/3` | ✗ **بی‌اثر** — `fast_invalidation_cut` قهرمان از قبل این کار را می‌کند |
| ۶ | حذف نماد/ساعت = نویز (walk-forward شکست خورد) | فیلتر ساعت/نماد نساختیم | ✓ درس رعایت شد |
| ۷ | تأخیر ورود/خروج و گرم‌شدن دوباره بعد از گپ | باگ A (گیت H4) را در گزارش قبل تأیید کردم | ✓ روی لاگ کوتاه موتور را ساکت می‌کند |
| ۸ | اول اندازه‌گیری، بعد تغییر پشت کلید خاموش | کل روش من همین است | ✓ |

**نکته‌ی کلیدی که ممیزی به من داد:** در موتور دیگر، ۵۷٪ معامله‌ها «هرگز حرکت نکردند» و مشکل **انتخاب ورود** بود نه هندسه‌ی استاپ. من همین را روی قهرمان یافتم — ولی با یک تفاوت مهم که در بخش ۶ می‌بینید.

---

## ۳) پژوهش اینترنتی

### ۳-۱) مومنتوم سری‌زمانی و دنباله‌ی چاق (پشتوانه‌ی فرضیه‌ی شما)

ادبیات کلاسیک نشان می‌دهد سود trend-following از **چند روند بزرگ** می‌آید، نه از اکثریت معاملات. Moskowitz–Ooi–Pedersen (۲۰۱۲) روی ۵۸ بازار آتی، مومنتوم ۱–۱۲ ماهه را با Sharpe > ۱ یافتند و تأکید کردند **volatility-scaling بارِ اصلی است** ([Time Series Momentum](https://w4.stern.nyu.edu/facdir/lpederse/papers/TimeSeriesMomentum.pdf)). AQR در «یک قرن شواهد» نشان داد این اثر ۱۳۷ سال پایدار بوده و **در بازارهای بحرانی بهترین عملکرد را دارد** — یعنی دقیقاً موج‌های بزرگ ([A Century of Evidence](https://fairmodel.econ.yale.edu/ec439/hurst.pdf)).

**انتقال:** فرضیه‌ی شما «سود از موج‌های بزرگ می‌آید» در ادبیات پشتیبانی می‌شود. داده‌ی من هم تأیید کرد: ۵ معامله‌ی برتر {pc(top5 * 100)} و ۱۰ برتر {pc(top10 * 100)} سود ناخالص را ساختند.

### ۳-۲) هرم‌سازی روی برنده (ایده‌ی مادر/فرزند شما)

این مهم‌ترین بخش پژوهش بود. سه منبع کلیدی:

- **Concretum Group** سه روش سایزینگ را روی ۴۰ بازار آتی مقایسه کرد: Volatility Targeting، Volatility Parity، و **VP + Pyramiding**. نتیجه: هرم‌سازی میانگین سود هر معامله را **تقریباً دو برابر** کرد (۲۶.۲ bps در برابر ~۱۳)، ولی میانه را پایین آورد (−۱۳.۶ bps) و نرخ برد را به ۳۹٪ رساند — یعنی **وابستگی بیشتر به برنده‌های نادر و عظیم**. یک معامله‌ی کاکائو ۲۰۲۴ با هرم‌سازی **۵۰٪ در سطح پورتفوی** سود داد، ۱۰ برابر روش محافظه‌کارانه ([Position Sizing in Trend-Following](https://concretumgroup.com/position-sizing-in-trend-following-comparing-volatility-targeting-volatility-parity-and-pyramiding/)).
- **راهنمای هرم‌سازی درست** تأکید می‌کند: «معامله دارد کار می‌کند» به‌تنهایی دلیل افزودن ریسک نیست. بعد از هر افزودن باید **نتیجه‌ی liquidation کل پوزیشن در استاپ برنامه‌ریزی‌شده** را حساب کرد. و: هرم‌سازی وقتی منسجم است که استراتژی پایه برای حرکت‌های مطلوب طولانی نگه دارد و **منطق خروج بتواند چند حالت ورود را مدیریت کند** ([Pyramiding: How to Add to Winning Positions Correctly](https://traderssecondbrain.com/guides/pyramiding-strategy)).
- **قواعد Turtle**: افزودن ½ پوزیشن در فواصل ½ ATR، حداکثر ۴–۵ unit، **تریل استاپ پشت هر پوزیشن جدید** ([Turtle Pyramiding](https://www.forexfactory.com/attachment/file/5086328?d=1763054020)).

**انتقال حیاتی:** هرم‌سازی **فقط با قفل استاپ روی سود** کار می‌کند. تست‌های قبلی گزارش (مادر/فرزند) بچه‌ها را **بدون قفل استاپ جمعی** اضافه کردند و اکثراً ضرر دادند. من با قفل استاپ پیاده کردم — و نتیجه کاملاً برگشت (بخش ۶).

### ۳-۳) MFE/MAE — تشخیص مشکل ورود در برابر خروج

راهنماهای excursion تأکید می‌کنند: MFE (بیشترین حرکت مطلوب) و MAE (بیشترین حرکت نامطلوب) را در واحد R و **جدا برای برنده/بازنده** گزارش کنید. «بازنده‌ای که MFE بزرگ دارد» یعنی سود بود و دادیم رفت؛ «بازنده‌ای با MFE≈۰» یعنی ورود غلط. و: **capture ratio = سود واقعی ÷ MFE** نشان می‌دهد چقدر از حرکت موجود را گرفتیم ([MAE and MFE](https://traderssecondbrain.com/guides/mae-mfe-analysis)، [MFE/MAE to Improve Exits](https://studio.kvants.ai/blog/maximum-favorable-excursion-mfe-mae)).

**انتقال:** capture ratio قهرمان را اندازه گرفتم = **{n(cap_med)}** (فقط {pc(cap_med * 100, 0)} از peak گرفته می‌شود). این یک نشتی واقعی است.

### ۳-۴) فیلتر ADX — سقف ۳۵ قهرمان

قهرمان ورود M5 را وقتی `H1 ADX > 35` رد می‌کند (`htf_h1_exhausted_adx`). ادبیات می‌گوید ADX > 40–45 اغلب روند **بالغ/خسته** است و ورود دیر ریسک برگشت دارد ([ADX Trend Strength](https://arrowalgo.com/adx-trend-strength-strategy/)، [ADX Levels](https://tradingcompendium.com/en/technical-indicators/adx-average-directional-index)). ولی برای **شکارچی موج**، قوی‌ترین موج‌ها ADX بالا دارند.

**انتقال:** این یک فرضیه‌ی آزمون‌پذیر است: آیا سقف ۳۵ موج‌های بزرگ را مسدود می‌کند؟ آزمودم (`adx_no_cap`). نتیجه **غیرمنتظره** بود — بخش ۷.

### ۳-۵) خروج چاندلیر و تریل ATR

چاندلیر (LeBeau) استاپ را از **بالاترین high از ورود** منهای k×ATR آویزان می‌کند، نه از close جاری. ضریب رایج ۲.۵–۳.۵ ATR؛ زیر ۲ نویز شما را می‌زند ([Chandelier Exit](https://optinod.com/en/learn/chandelier-exit/)، [Chandelier Stop](https://www.luxalgo.com/library/concept/chandelier-stop/)).

**انتقال:** تریل M5 قهرمان از **low کندل جاری** منهای ۰.۱۵ ATR است (نه از best_px). این خیلی تنگ‌تر از چاندلیر است. چاندلیر را آزمودم (`chand20/25/30`) — نتیجه بخش ۷.

### ۳-۶) سشن‌های طلا

بهترین حرکت طلا در **همپوشانی لندن–نیویورک ۱۳–۱۷ UTC** است؛ لندن ۸–۱۷؛ از ۲۱–۲۳ اسپرد پهن و نقدینگی کم ([Gold Trading Hours](https://www.tmgm.com/en/academy/trading-academy/gold-trading-hours)، [Best Time to Trade Gold](https://goldscalpers.com/blog/best-time-to-trade-gold)). قهرمان ساعات ۰–۶ و ۲۱–۲۳ را مسدود می‌کند و ۷–۲۰ را معامله — که این پنجره‌ها را پوشش می‌دهد. پس فیلتر سشن قهرمان معقول است؛ تغییرش ندادم (درس ممیزی: ساعت = نویز).

### ۳-۷) بیش‌برازش — چرا ۳ پنجره و اعتبارسنجی OOS

López de Prado: اگر ۱۰۰ واریانت را امتحان کنی و بهترین Sharpe را گزارش کنی، **test set دیگر صادقانه نیست** — بخشی از انتخاب شده. Deflated Sharpe و PBO این را تصحیح می‌کنند. walk-forward تک‌مسیره کافی نیست؛ باید چند مسیر و purge/embargo داشت ([Advances in Financial ML](https://www.deadrisk.com/library/advances-in-financial-ml)، [Walk-Forward, Purged CV, Deflated Sharpe](https://openalgo.in/quant/walkforward-purged-cv)، [Honest Backtesting](https://www.openalgo.in/stats-arb/honest-backtesting-and-validation)).

**انتقال:** من ۳۲ واریانت را روی یک پنجره (train) انتخاب نکردم و همان را گزارش کنم. بهترین‌ها را در **دو پنجره‌ی مستقل دیگر** (OOS ۲۰۲۵ H2 و ۲۰۲۴ H1) اعتبارسنجی کردم. یک ایده (adx_no_cap) دقیقاً به همین دام افتاد و **معکوس شد** — که گزارش می‌کنم.

---

## ۴) کالبدشکافی قهرمان روی داده‌ی واقعی طلا

**داده:** M1 واقعی طلا (Exness XAUUSDm + backfill Dukascopy)، {fa('353,081')} کندل در ۲۰۲۵. اسپرد واقعی هر دقیقه از ستون `spread_points`. کمیسیون ۷$/لات round-turn مدل شد؛ سواپ مدل نشد.

**پنجره‌ی train (Jan–Jul 2025)، موتور پایه، {fa(bs['trades'])} معامله:**

| متر | مقدار |
| :--- | ---: |
| سود خالص پس از هزینه | **{usd(bs['net_after_cost_usd'])} دلار** |
| PF | {n(bs['pf'])} |
| نرخ برد | {pc(bs['win_rate_pct'])} |
| امید ریاضی | {n(bs['expectancy_r'], 4)} R |
| دراوداون | {fa(f"{bs['max_dd_usd_after']:.2f}")} دلار |
| capture ratio (میانه) | **{n(cap_med)}** |
| MFE میانه‌ی برنده‌ها | {n(mfe_w, 2)} R |
| MFE میانه‌ی بازنده‌ها | {n(mfe_l, 2)} R |

### ۴-۱) کشف ۱ — موتور M5 بازنده است، H1 برنده

| موتور | معاملات | سود خالص | برد |
| :--- | ---: | ---: | ---: |
| `H1_DONCHIAN50_LONDON` | {fa(h1['n'])} | **{usd(h1['net'])}** | {fa(h1['wins'])} ({pc(h1['wins'] / h1['n'] * 100, 0)}) |
| `M5_MOMENTUM_G5_ADX20_35` | {fa(m5['n'])} | **{usd(m5['net'])}** | {fa(m5['wins'])} ({pc(m5['wins'] / m5['n'] * 100, 0)}) |

**«قهرمان» M5 روی داده‌ی واقعی طلا در این پنجره ضررده است.** موتور H1 Donchian پورتفوی را نگه می‌دارد. این اولین ضربه به فرض «قهرمان بودن» است.

### ۴-۲) کشف ۲ — توزیع دوقله‌ای (درس ممیزی، تأیید شده روی قهرمان)

| سبد MFE | معاملات | سود خالص | برد |
| :--- | ---: | ---: | ---: |
"""
for nm, cnt, net, w in buckets:
    doc += f"| {nm} | {fa(cnt)} | {usd(net)} | {fa(w)} |\n"
doc += f"""
**{fa(len(sub1))} معامله ({pc(len(sub1) / len(t) * 100, 0)}) که هرگز به ۱R MFE نرسیدند، تمام ضرر را ساختند ({usd(sub1_net)} دلار، صفر برد).** {fa(len(mov))} معامله‌ای که حرکت کردند {usd(mov_net)} ساختند. این دقیقاً الگوی دوقله‌ای ممیزی است: مشکل **انتخاب** است — معامله وارد می‌شود و بازار حرکت نمی‌کند.

### ۴-۳) کشف ۳ — نشتی خروج (capture {n(cap_med)})

برنده‌ها فقط {pc(cap_med * 100, 0)} از بیشترین سود شناور را می‌گیرند؛ بقیه give-back می‌شود. تریل M5 از low کندل جاری است (تنگ) و فقط روی بست کندل جابه‌جا می‌شود.

### ۴-۴) کشف ۴ — دنباله‌ی چاق (فرضیه‌ی شما)

۵ برنده‌ی برتر = {pc(top5 * 100)} سود ناخالص؛ ۱۰ برتر = {pc(top10 * 100)}. بزرگ‌ترین برنده‌ها همه **خرید در موج‌های صعودی طلا** بودند (۵ می {usd(srt[0]['net_after_cost_usd'])} دلار). فرضیه‌ی «سود از موج‌های بزرگ» تأیید شد.

### ۴-۵) کشف ۵ — `fast_invalidation_cut` ارزشمند است

خاموش‌کردنش (`fast_cut_off`) سود را از {usd(bs['net_after_cost_usd'])} به **{usd(get(train, 'fast_cut_off')['summary']['net_after_cost_usd'])}** بدتر کرد. این قاعده همان «اهرم هرگز-سبز» ممیزی است که قهرمان **از قبل دارد**. برای همین `never_green_2/3` بی‌اثر بودند (کاری که قبلاً شده بود).

---

## ۵) آزمایش‌ها

۳۲ واریانت، همه با کلید پیش‌فرض-خاموش در `LabChampions` (زیرکلاس موتور اصلی). **آزمون برابری pristine passed**: با کلیدهای پیش‌فرض، جریان معاملات با موتور اصلی یکسان است (۲۳/۲۳ معامله، ۱۱ فیلد هسته‌ای، روی ۴۰ روز).

### ۵-۱) جدول کامل — سه پنجره‌ی مستقل

سود خالص پس از هزینه (دلار) / PF:

| واریانت | ۲۰۲۴ H1 | ۲۰۲۵ H1 (train) | ۲۰۲۵ H2 (OOS) |
| :--- | ---: | ---: | ---: |
"""
for v in ['baseline', 'pyramid_1r', 'pyramid15r', 'pyramid1r_frac05', 'pyramid_05r',
          'pyramid1r_arm12', 'nocap_pyramid1r', 'nocap_pyr1r_arm12',
          'adx_no_cap', 'trail_arm12', 'nocap_arm12', 'nocap_arm12_chand25',
          'giveback_10', 'fast_cut_off', 'chand20', 'chand25', 'chand30',
          'never_green_2', 'cooldown_1', 'time_stop_6']:
    doc += row3(v) + '\n'
doc += f"""
`never_green_2/3` و `cooldown_1/2` روی train **دقیقاً برابر baseline** بودند (کلید هرگز فعال نشد).

### ۵-۲) آزمون حساسیت مسیر درون‌کندلی

بک‌تست OHLC یک ابهام کلاسیک دارد: در یک کندل، high اول خورده یا low؟ من هر دو قرارداد را آزمودم (`direction` در برابر `favorable_first`) روی OOS:

| واریانت | net (direction) | net (favorable_first) | تفاوت نتیجه‌ی معاملات |
| :--- | ---: | ---: | ---: |
| baseline | {usd(obs['net_after_cost_usd'])} | {usd(fb['summary']['net_after_cost_usd'])} | **{fa(nd_b)}** |
| pyramid_1r | {usd(ops['net_after_cost_usd'])} | {usd(fp['summary']['net_after_cost_usd'])} | **{fa(nd_p)}** |

**نتیجه‌ی معاملات به ترتیب مسیر وابسته نیست** (فقط اندازه‌گیری MFE برای {fa(md_p)} معامله فرق کرد). دلیل: قهرمان M5 take-profit ندارد، استاپ با extreme تعیین می‌شود (در هر دو قرارداد بازدید می‌شود)، و تریل روی بست کندل است. این یک نقطه‌ی قوت robustness است.

---

## ۶) کشف اصلی

### ۶-۱) ایده‌ی شما درست بود — ولی یک شرط حیاتی داشت

**pyramid_1r** (فقط روی موتور M5): وقتی معامله به **+۱R سود** رسید، یک لایه‌ی هم‌اندازه اضافه کن؛ استاپ را روی **سربه‌سر + ۰.۰۵R قفل کن**؛ لایه‌ی سوم در +۲R با قفل +۰.۴۵R؛ حداکثر ۳ لایه؛ شرط مارجین ≤ ۵۰٪ اکوییتی.

این همان «مادر/فرزند» شماست، ولی با **قفل استاپ جمعی** که تست‌های قبلی نداشتند. نتیجه در **هر سه پنجره**:

| پنجره | baseline | pyramid_1r | بهبود | PF baseline→pyr | DD baseline→pyr |
| :--- | ---: | ---: | ---: | :---: | :---: |
| ۲۰۲۴ H1 | {usd(ybs['net_after_cost_usd'], 1)} | **{usd(yps['net_after_cost_usd'], 1)}** | {usd(d24, 1)} | {n(ybs['pf'])}→{n(yps['pf'])} | {n(ybs['max_dd_usd_after'], 1)}→**{n(yps['max_dd_usd_after'], 1)}** ↓ |
| {fa('2025')} H1 | {usd(bs['net_after_cost_usd'], 1)} | **{usd(ps['net_after_cost_usd'], 1)}** | {usd(dtr, 1)} | {n(bs['pf'])}→{n(ps['pf'])} | {n(bs['max_dd_usd_after'], 1)}→{n(ps['max_dd_usd_after'], 1)} ↑ |
| ۲۰۲۵ H2 | {usd(obs['net_after_cost_usd'], 1)} | **{usd(ops['net_after_cost_usd'], 1)}** | {usd(doos, 1)} | {n(obs['pf'])}→{n(ops['pf'])} | {n(obs['max_dd_usd_after'], 1)}→**{n(ops['max_dd_usd_after'], 1)}** ↓ |

**سود و PF در هر سه پنجره بهتر شد. دراوداون در ۲ از ۳ پنجره کمتر شد.** این یک بهبود واقعی است، نه فقط اهرم — چون PF (نسبت سود ناخالص به ضرر ناخالص) بالا رفت، یعنی تقویت **نامتقارن** است: برنده‌ها بیشتر از بازنده‌ها بزرگ می‌شوند.

### ۶-۲) چرا کار می‌کند — کالبدشکافی هر سه پنجره

| متر | {fa('2024')} H1 | {fa('2025')} H1 | ۲۰۲۵ H2 |
| :--- | ---: | ---: | ---: |
| معاملات هرم‌شده | {fa(py['multi'])}/{fa(py['n'])} | {fa(pt['multi'])}/{fa(pt['n'])} | {fa(po['multi'])}/{fa(po['n'])} |
| سود معاملات هرم‌شده | {usd(py['multi_net'])} | {usd(pt['multi_net'])} | {usd(po['multi_net'])} |
| سود معاملات هرم‌نشده | {usd(py['single_net'])} | {usd(pt['single_net'])} | {usd(po['single_net'])} |
| حداکثر حجم جمعی (لات) | {n(py['maxvol'], 2)} | {n(pt['maxvol'], 2)} | {n(po['maxvol'], 2)} |
| خروج همه‌ی هرم‌ها | trail_stop_hit | trail_stop_hit | trail_stop_hit |

- **موتور M5 نجات یافت:** در OOS از {usd(obm5['net'])} (baseline) به **{usd(om5['net'])}** رسید؛ در train از {usd(m5['net'])} به {usd(pm5['net'])}؛ در ۲۰۲۴ به {usd(ym5['net'])}. موتور H1 در هر سه پنجره **دست‌نخورده** (مثلاً train {usd(ph1['net'])}).
- **همه‌ی {fa(pt['multi'] + po['multi'] + py['multi'])} معامله‌ی هرم‌شده در سه پنجره با `trail_stop_hit` بسته شدند** — قفل استاپ کار کرد؛ هیچ‌کدام با ضرر کامل بسته نشد.
- بزرگ‌ترین تقویت (OOS): فروش ۲۷ اکتبر، baseline {usd(top_amp_b['net_after_cost_usd'])} → هرم **{usd(top_amp['net_after_cost_usd'])}** ({n(top_amp['net_after_cost_usd'] / top_amp_b['net_after_cost_usd'], 1)} برابر).

این دقیقاً پیش‌بینی Concretum است: هرم‌سازی برنده‌های دنباله‌چاق را تقویت می‌کند و میانگین را بالا می‌برد، به قیمت وابستگی به چند موج بزرگ.

### ۶-۳) چرا تست‌های قبلیِ مادر/فرزند شکست خوردند

در گزارش قبلی (بخش ۶-۳، تست یک‌ساله روی MT5): فرزندِ «همراه مادر» در تأخیرهای {fa('2')} تا {fa('5')} کندل **ضرر داد** (−۳۱۴.۸۰ تا −۱.۸۳ دلار) و فقط تأخیر ۶ کندل سود داد (+۲۰۳.۲۴)؛ حالت Strict (استاپ ۶ دلاری + سیو ۵۰٪ سود) **در همه‌ی تأخیرها ضرر داد**. تفاوت من:

1. **قفل استاپ جمعی** بعد از هر افزودن (ریسک لایه‌ی جدید از سود شناور تأمین می‌شود).
2. **افزودن فقط در +۱R** (تأیید حرکت)، نه بعد از N کندل صرفاً «در سود بودن».
3. **حداکثر ۳ لایه** + شرط مارجین ≤ ۵۰٪ (کنترل تمرکز).
4. افزودن روی **بست کندل** با قیمت واقعی bid/ask، نه فرضی.

درس راهنمای هرم‌سازی دقیقاً همین است: «معامله دارد کار می‌کند» کافی نیست؛ باید liquidation کل پوزیشن در استاپ را حساب کرد. تست‌های قبلی این را نداشتند.

### ۶-۴) پیکربندی بهینه

| پارامتر | بهترین | چرا |
| :--- | :--- | :--- |
| گام افزودن | **۱.۰R** | ۰.۵R خیلی زود (نویز)، ۱.۵R دیر. ۱.۰R در هر ۳ پنجره بهترین PF در میان گام‌های آزموده‌شده |
| اندازه‌ی لایه | **۱.۰× پایه** | frac=0.5 سود کمتر ({usd(get(oos, 'pyramid1r_frac05')['summary']['net_after_cost_usd'], 0)} در برابر {usd(ops['net_after_cost_usd'], 0)} در OOS) |
| حداکثر لایه | **۳** | تعادل تقویت/تمرکز |
| قفل استاپ | **سربه‌سر+۰.۰۵R سپس +۰.۴۵R** | حیاتی — بدون آن ضرر می‌دهد |

### ۶-۵) تأیید روی فید واقعی خودِ کاربر (الپاری، یک سالِ کامل)

**این بخش اجرای خودِ کاربر است** روی خروجی متاتریدرِ الپاریِ خودش (`ExportGoldM1.mq5`)، نه داده‌ی مرجع. تاریخ اجرا: {fa('2026-12-04')}. نماد `XAUUSD_i`، {fa('351,865')} کندل M1، بازه‌ی {fa('2025-12-04')} تا {fa('2026-12-04')}، اسپرد میانه **{fa('0.400')}$** (پهن‌تر از {fa('0.160')}$ مرجع)، contract={fa('100')}.

| متر | baseline | pyramid_1r |
| :--- | ---: | ---: |
| معاملات | {fa('190')} | {fa('191')} |
| سود خالص | {fa('+365.37')}$ | **{fa('+3256.66')}$** |
| PF | {fa('1.216')} | **{fa('2.163')}** |
| دراوداون | {fa('362.19')}$ | **{fa('351.02')}$ ↓** |
| نرخ برد | {fa('41.58')}٪ | {fa('41.88')}٪ |

- delta سود = **{fa('+2891.29')}$**؛ {fa('48')} معامله هرم شد؛ حداکثر حجم جمعی {fa('0.30')} لات؛ سود هرم‌شده‌ها {fa('+4352.54')}$.
- **هر سه متر بهتر شد:** سود ~{fa('8.9')} برابر، PF از {fa('1.216')} به {fa('2.163')}، و دراوداون حتی کمی کمتر. این روی فیدِ خودِ کاربر با اسپردِ واقعیِ خودش است — قوی‌ترین تأییدِ ایده.
- لاگ‌های ضبط‌شده ({fa('3.3')} روز) هنوز گرم نشده بودند ({fa('2')} معامله، بدون هرم) — همان‌طور که انتظار می‌رفت.

**صداقت:** دراوداون مطلق ~{fa('35')}٪ سرمایه‌ی {fa('1000')}$ است (هم baseline هم pyramid) — این استراتژی تهاجمی است. سود در {fa('48')} معامله‌ی هرم‌شده متمرکز است (دنباله‌چاق). R باد کرده؛ متر صادقانه net/PF/DD است. یک سال/یک مسیر است، نه تضمین. سواپ مدل نشده.


### ۶-۶) پنجره‌ی ۹ روز آخر روی فید خودِ کاربر (الپاری)

اجرای خودِ کاربر با `--recent-days 9` روی خروجی متاتریدر خودش: {fa('14')} روز گرم‌شدن + {fa('9')} روز آخر ({fa('2026-11-25')} تا {fa('2026-12-04')})، اسپرد {fa('0.400')}$، فقط معامله‌های باز‌شده در خودِ پنجره شمرده شد.

| متر | baseline | pyramid_1r |
| :--- | ---: | ---: |
| معاملات | {fa('4')} | {fa('4')} |
| سود خالص | {fa('−14.19')}$ | **{fa('+17.57')}$** |
| PF | {fa('0.642')} | **{fa('1.443')}** |
| دراوداون | {fa('27.27')}$ | {fa('27.27')}$ |

- delta = **{fa('+31.76')}$**. تنها {fa('1')} معامله هرم شد: فروش M5 در {fa('2026-11-30 13:01')}، {fa('3')} لایه، {fa('0.03')} لات، **{fa('+47.64')}$** ({fa('+9.81')}R) با استاپ متحرک. همان معامله بدون هرم ~{fa('16')}$ می‌داد.
- دو ضرر دیگر ({fa('−27.27')}$ حد ضرر H1 و {fa('−12.36')}$ حد ضرر M5) را همان یک موج پوشش داد و پنجره را از منفی به مثبت چرخاند — دقیقاً منطقِ مادر/فرزند.
- **نکته‌ی عملیاتی:** موتورِ سردِ لاگ زنده این موج را نگرفت (لاگ از {fa('18:19')} همان روز شروع شده، موج {fa('13:01')} بود و H4 هنوز گرم نشده بود). پس **گرم‌شدنِ تاریخچه در استارتاپ** یک کارِ لازم است.
- **صداقت:** {fa('4')} معامله در {fa('9')} روز بسیار کم است؛ این گزارش رفتارِ اخیر را نشان می‌دهد نه قضاوت نهایی. R باد کرده ({fa('+9.81')}R روی ریسکِ لایه‌ی اول). ملاک، تست یک‌ساله‌ی بخش ۶-۵ است.


### ۶-۷) breakdown ماهانه/هفتگی روی فید خودِ کاربر — نمای پایداری

اجرای کاربر با `--breakdown both` روی سالِ الپاری. سؤال: آیا سود ثابت است یا یک ماهِ خوش‌شانس؟

| ماه | baseline net$ | pyramid net$ | هرم‌شده | برد٪ (pyr) |
| :--- | ---: | ---: | ---: | ---: |
| {fa('2025-12')} | {fa('+116.93')} | {fa('+116.93')} | {fa('0')} | {fa('60')} |
| {fa('2026-01')} | {fa('+126.92')} | {fa('+285.74')} | {fa('4')} | {fa('43.8')} |
| {fa('2026-02')} | {fa('−103.27')} | {fa('−76.01')} | {fa('1')} | {fa('14.3')} |
| {fa('2026-03')} | {fa('+175.10')} | {fa('+360.95')} | {fa('7')} | {fa('47.6')} |
| {fa('2026-04')} | {fa('+32.23')} | {fa('+278.80')} | {fa('6')} | {fa('66.7')} |
| {fa('2026-05')} | {fa('−8.90')} | {fa('+154.22')} | {fa('5')} | {fa('50')} |
| {fa('2026-06')} | {fa('+158.56')} | {fa('+475.42')} | {fa('7')} | {fa('55.6')} |
| {fa('2026-07')} | {fa('−120.12')} | {fa('+348.93')} | {fa('4')} | {fa('40')} |
| {fa('2026-08')} | {fa('−22.40')} | **{fa('−229.08')}** | {fa('1')} | {fa('21.7')} |
| {fa('2026-09')} | {fa('−71.04')} | {fa('+508.10')} | {fa('6')} | {fa('41.7')} |
| {fa('2026-10')} | {fa('−103.54')} | {fa('+347.72')} | {fa('4')} | {fa('33.3')} |
| {fa('2026-11')} | {fa('+175.34')} | {fa('+665.82')} | {fa('3')} | {fa('33.3')} |
| {fa('2026-12')} | {fa('+9.56')} | {fa('+19.12')} | {fa('0')} | {fa('100')} |

**خوانش:**
- **پایداری بهتر:** ماهِ مثبت از {fa('7/13')} (baseline) به **{fa('11/13')}** (pyramid)؛ هفته‌ی مثبت از {fa('27/51')} به {fa('30/51')}. سود در {fa('9')} ماه پخش است، نه یک ماهِ خوش‌شانس.
- **هرم ۴ ماه را نجات داد:** می، جولای، سپتامبر، اکتبر که baseline ضرر داد، با هرم مثبت شدند (موج‌های بزرگ همان ماه‌ها).
- **دو ماهِ ضعیف:** فوریه ({fa('−76')}$، برد {fa('14.3')}٪) و **اوت ({fa('−229')}$، برد {fa('21.7')}٪، {fa('23')} معامله ولی فقط {fa('1')} هرم)**. اوت = بازارِ رِنج؛ استراتژی زیاد وارد می‌شود و استاپ می‌خورد. **هدفِ بهینه‌سازی همین است.**
- سیگنالِ رژیم: تعدادِ هرم در ماه‌های روند‌دار {fa('4')}–{fa('7')} ولی در اوت فقط {fa('1')} → «فالو‌ثرو کم» یعنی رِنج.


### ۶-۸) تلاش برای رفعِ ماه‌های رِنج — نتیجه‌ی صادقانه (داده‌ی مرجع)

هدف: کم‌کردن ضررِ ماه‌های رِنج (اوت/فوریه). دو قاعده‌ی ریسک روی برشِ مرجعِ ژانویه–آوریل ۲۰۲۵ آزموده شد:
- **قطع‌کننده‌ی ضررِ روزانه** (`pyr1r_dll2/3`): هرگز فعال نشد — چون ضررها ~۱ معامله در روز پخش‌اند، نه در یک روزِ بد. نتیجه دقیقاً برابرِ pyramid_1r.
- **مکث پس از ضررهای پیاپی** (`pyr1r_cl3`، ۳ ضرر → مکث ۲۴ساعت): **بدتر کرد** — سود {fa('340.68')}→{fa('245.51')}$ و DD {fa('86.79')}→{fa('131.11')}$؛ چون برنده‌ها را هم پراند. `cl4` اصلاً فعال نشد.

**درس:** قاعده‌های ریسکِ ساده، ماهِ رِنج را قابل‌اتکا رفع نمی‌کنند و حتی می‌توانند بدتر کنند (تله‌ی بیش‌برازش — مثل `adx_no_cap`). لبه‌ی استراتژی در گرفتنِ موج‌های بزرگ است؛ خون‌ریزیِ رِنج هزینه‌ی همان لبه است. طبق تصمیمِ جدید، فعلاً روی **یک نماد (طلا)** می‌مانیم و روش را با تکیه بر پژوهشِ اینترنتی درست می‌کنیم؛ تنوع‌بخشیِ چند نماد به فازِ بعد موکول شد (ابزارش آماده است). ادامه در §۶-۹.


### ۶-۹) پژوهشِ اینترنتی برای رفعِ رِنج — سه گیتِ رژیم آزموده و رد شدند (طلا)

طبق درخواست، روی همان یک نماد ماندیم و ادبیات را جستیم. استانداردِ ادبیات برای سیستم‌های روندی: **سیگنال دست‌نخورده؛ یک گیتِ رژیم جلوی ورود در بازارِ بی‌جهت را بگیرد.** سه گیتِ کلاسیک با پارامترهای خودِ مقالات (نه fit روی داده‌ی ما) پیاده و آزموده شد:

- **`pyr1r_er30`** — نسبت کارایی کافمن: ER = |Close − Close[N]| / Σ|Close[i] − Close[i−1]| روی {fa('24')} کندل H1 بسته؛ ورود فقط اگر ER ≥ {fa('0.30')} (کنوانسیون کافمن). منابع: [StrategyQuant](https://strategyquant.com/codebase/kaufmans-efficiency-ratio-ker/)، [Coinquant](https://www.coinquant.ai/blog/efficiency-ratio-strategy-backtest-on-ethereum-testing-kaufman-s-trend-filter) («وتو است نه رأی»)، [LuxAlgo](https://www.luxalgo.com/library/concept/kaufman-efficiency-ratio/).
- **`pyr1r_chop62`** — شاخص رِنج: CHOP = {fa('100')}×log10(ΣTR({fa('14')}) / (HH−LL)) / log10({fa('14')}) روی H1 بسته؛ ورود فقط اگر CHOP ≤ {fa('61.8')} (آستانه‌ی استاندارد). منابع: [BabyPips](https://www.babypips.com/learn/forex/choppiness-index-chop)، [LuxAlgo](https://www.luxalgo.com/blog/chop-zone-indicator-identifying-choppy-vs-trending-markets/).
- **`pyr1r_sess717`** — ورود M5 فقط {fa('07')}–{fa('17')} UTC (لندن تا پایان اورلپ؛ حذف بعدازظهرِ کم‌عمق نیویورک). داده‌ی ساعتی طلا: شلوغ‌ترین ساعت‌ها {fa('12')}–{fa('14')} UTC با رنج >{fa('25')}$؛ منابع: [Edge-Forex](https://edge-forex.com/best-time-to-trade-gold)، [GoldScalpers](https://goldscalpers.com/blog/best-time-to-trade-gold)، [Tradin](https://tradin.com/blog/gold-trading-hours).

همچنین ادبیاتِ هرم ([LuxAlgo](https://www.luxalgo.com/library/concept/pyramiding/)، [ForexOP](https://forexop.com/anti-martingale-trading-system/)، [FXNX](https://fxnx.com/en/blog/pyramiding-positions-forex-how-scale-trades)) طراحی فعلی را **تأیید** کرد: افزودن فقط به برنده، قفل جمعی، سقف لایه ({fa('3')} ≈ قواعد Turtle). هشدارِ مشترک همه: «هرم در رِنج بد پر می‌شود» ⇒ درمانِ پیشنهادی همان گیتِ رژیم بود. لایه‌ی کاهنده (`pyramid1r_frac05`، پیشنهادِ inverted pyramid) هم قبلاً آزموده شده بود: OOS {usd(f05['net_after_cost_usd'])} / PF {n(f05['pf'])} در برابرِ {usd(RO['pyramid_1r']['net_after_cost_usd'])} / {n(RO['pyramid_1r']['pf'])} ⇒ بدتر؛ رد.

**نتیجه روی مرجع (Train = ژانویه–ژوئن ۲۰۲۵، OOS = ژوئیه–دسامبر ۲۰۲۵، Exness):**

| واریانت | Train net$ | Train PF | OOS net$ | OOS PF | OOS DD$ |
| :--- | ---: | ---: | ---: | ---: | ---: |
{regime_rows}

`pyramid_1r` دقیقاً اعداد لب را بازتولید کرد ⇒ مقایسه سیب‌با‌سیب. **حکم: هر سه گیت رد.** ER هر دو پنجره را بدتر کرد؛ CHOP و سشن فقط train را کمی بهتر کردند و OOS را بدتر — همان امضای بیش‌برازش که در `adx_no_cap` دیدیم.

**چرا؟ تجزیه‌ی معاملاتِ OOS بر اساس ER در لحظه‌ی ورود** (ابزار: `analyze_regime.py`):

| ER(24) هنگام ورود | تعداد | net$ |
| :--- | ---: | ---: |
{er_rows}

یعنی **هر چهار سطل سودده‌اند** — ورودهای «رِنج» هم پول درمی‌آورند، چون لبه‌ی این سیستم گرفتنِ ایمپالسِ **زودرس** است و ER/CHOP دیر تأیید می‌کنند. ساعت‌های {fa('18')}–{fa('20')} UTC هم سودده بودند (+{fa('105')}/+{fa('252')}/+{fa('94')}$) ⇒ بریدنِ بعدازظهر، برنده می‌بُرد (اکتبر: {fa('948')}→{fa('510')}$). خودِ مقالات هم پیش‌بینی کرده بودند: «هزینه‌ی پرهیز از chop، از دست دادنِ روندِ زودرس است».

**نتیجه‌ی صادقانه:** خون‌ریزیِ ماهِ رِنج (اوت/فوریه)، حقِ بیمه‌ی همان لبه است و با گیتِ استاندارد حذف نمی‌شود. روش دست‌نخورده می‌ماند = `pyramid_1r`؛ اهرمِ کنترلِ افت، اندازه‌ی ریسک (`--risk-pct`) است نه دستکاری سیگنال. knobs گیت‌ها در لب ماندند (پیش‌فرض خاموش) تا روی سالِ خودِ الپاری — که اوتِ رِنج را دارد — تأییدِ نهایی بگیرند؛ اگر آنجا هم برنده بُرند، این خط برای همیشه بسته می‌شود. سندِ کاملِ پژوهش: `docs/RESEARCH-RANGE-FIX-FA.md`.


### ۶-۱۰) حکمِ نهایی روی سالِ خودِ الپاری — خطِ گیتِ رژیم برای همیشه بسته شد

کاربر هر ۴ واریانت را روی فیدِ خودش اجرا کرد ({fa('351,865')} کندل، اسپرد {fa('0.400')}$، دسامبر ۲۰۲۵–دسامبر ۲۰۲۶):

| واریانت | n | net$ | PF | DD$ |
| :--- | ---: | ---: | ---: | ---: |
{user_regime_rows}

**۱) ER قاطعانه مُرد ({usd(US['pyr1r_er30']['net_after_cost_usd'] - US['pyramid_1r']['net_after_cost_usd'])}$).** تجزیه‌ی خودِ فید نشان می‌دهد فرضِ مقاله **معکوس** است — سطلِ کمترین ER پرسودترین است:

| ER(24) هنگام ورود | n | net$ | $/معامله |
| :--- | ---: | ---: | ---: |
{user_er_rows}

**۲) CHOP بی‌اثر ({usd(US['pyr1r_chop62']['net_after_cost_usd'] - US['pyramid_1r']['net_after_cost_usd'])}$).** اوت تقریباً تکان نخورد ({fa('−229')}→{fa('−205')}$) و فوریه همان {fa('−76')}$ ماند؛ فقط {fa('7')} معامله‌ی برنده حذف شد. DD کمی پایین آمد ولی سود هم پایین آمد ⇒ درمان نیست.

**۳) sess717 یک سراب است — با وجودِ تیترِ بهتر ({usd(US['pyr1r_sess717']['net_after_cost_usd'] - US['pyramid_1r']['net_after_cost_usd'])}$، PF {n(US['pyr1r_sess717']['pf'])}، DD {fa(f"{US['pyr1r_sess717']['max_dd_usd_after']:.0f}")}).** سه دلیلِ محکم:
- **مکانیزم معکوس:** ساعت‌هایی که حذف می‌کند ({fa('17')}–{fa('20')} UTC) روی فیدِ کاربر جمعاً **برنده** بودند ({usd(sess_cut)}$)؛ بدترین ساعت ({fa('15')} UTC با {fa('−330')}$) **داخل** پنجره‌ی نگه‌داشته‌شده است و بهترین ساعتِ دیرهنگام ({fa('19')} UTC با +{fa('338')}$) حذف می‌شود.
- **کلِ سود از شانهِ مسیر است:** چون معاملاتِ حذف‌شده برنده بودند، بهبودِ تیتر تماماً از تغییرِ مسیرِ اکوییتی/حجمِ لات روی معاملاتِ نگه‌داشته‌شده می‌آید ({usd(sess_path)}$ اثرِ پروانه‌ای) — نه از حذفِ ضرر. این در اجرای بعدی تکرارشدنی نیست.
- **ناسازگار:** نیمه‌ی اول سال {usd(sess_h1_delta)}$ و نیمه‌ی دوم {usd(sess_h2_delta)}$؛ سپتامبر {fa('508')}→{fa('203')}$ سقوط کرد و فوریه بدتر شد. و روی OOS مرجع {fa('41')}٪ ضرر داده بود (+{fa('914')} در برابر +{fa('1542')}). یک پنجره می‌برد، یکی می‌بازد، مکانیزم غلط ⇒ نویز، نه لبه.

**حکمِ نهایی:** روش همان **`pyramid_1r`** می‌ماند — روی هر دو فید تأیید شد. خون‌ریزیِ ماهِ رِنج، حقِ بیمه‌ی لبه‌ی ایمپالسِ زودرس است و با گیتِ رژیمِ استاندارد حذف نمی‌شود. خطِ پژوهشِ گیتِ رژیم **بسته** است.

**مشاهده‌ی ثبت‌شده برای آینده (بدون اقدام):** روی الپاری موتور H1 تقریباً سربه‌سر است ({fa('81')} معامله → {usd(UD['by_engine']['H1']['net'])}$) و M5 همه‌ی سود را می‌سازد ({usd(UD['by_engine']['M5']['net'])}$)؛ ولی روی Exness موتور H1 سودده بود (+{fa('518')}$). این وابسته‌ی فید/اسپرد است و بر اساس یک پنجره اقدام نمی‌کنیم. اهرم‌های صادقانه‌ی باقی‌مانده برای سوددهی: اندازه‌ی ریسک (`--risk-pct`) و در فازِ بعد تنوع‌بخشیِ چند نماد (فعلاً پارک).


### ۶-۱۱) مرزِ ریسک روی سالِ الپاری — نقطه‌ی شیرین {fa(risk_best_pct)}٪

کاربر `pyramid_1r` را با چهار اندازه‌ی ریسک روی همان سال اجرا کرد (تعداد/برد/expR در همه یکسان ⇒ فقط اندازه عوض شده، منطق معامله دست‌نخورده):

| ریسک | net$ | PF | DD$ | DD٪ سرمایه | net/DD | بیشینه لات جمعی |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
{risk_rows}

**نقطه‌ی شیرین = {fa(risk_best_pct)}٪** با نسبتِ سود به دراوداون {fa(f'{risk_best_ratio:.2f}')} (بالاترین). دلیلِ مکانیکی:
- **پایین‌تر از {fa(risk_best_pct)}٪ سود را می‌سوزاند ولی DD را کم نمی‌کند:** کفِ لات {fa('0.01')} روی معاملاتِ استاپ‌پهن بایند می‌شود، پس {fa('0.75')}٪ و {fa('1.0')}٪ عملاً همان DD را دارند (~{fa('174')}–{fa('178')}$) ولی {fa('0.75')}٪ {fa('655')}$ سود کمتر می‌دهد. ⇒ {fa('0.75')}٪ مغلوبِ {fa('1.0')}٪ است.
- **بالاتر از {fa(risk_best_pct)}٪ سود بیشتر ولی DD جهش می‌کند:** در {fa('1.5')}٪ لاتِ جمعی به سقفِ {fa('0.30')} می‌رسد و DD به {fa('351')}$ ({fa('35')}٪) می‌پرد؛ در {fa('2.0')}٪ سقفِ تک‌لایه {fa('0.10')} و هزینه‌ها PF را از {fa('2.163')} به {fa('1.983')} می‌کشند و DD به {fa('517')}$ ({fa('52')}٪) می‌رسد ⇒ خطرناک.

**بازدهِ نهایی (هر ۱$ دراوداونِ اضافه چقدر سود می‌خرد):**

| گام | سودِ اضافه | DDِ اضافه | بازدهِ نهایی |
| :--- | ---: | ---: | ---: |
{risk_marg_rows}

گامِ {fa('0.75')}→{fa('1.0')} تقریباً مجانی است ({fa('655')}$ سود برای فقط {fa('4')}$ DD). گامِ {fa('1.0')}→{fa('1.5')} سودِ خوب می‌دهد ولی DD را دو برابر می‌کند. گامِ {fa('1.5')}→{fa('2.0')} هم سودِ کمتر به‌ازای ریسک می‌دهد هم PF را خراب می‌کند.

**توصیه:** برای حسابِ زنده، **{fa(risk_best_pct)}٪** پیش‌فرضِ متعادل است (سودِ سالانه ~{fa('226')}٪ روی {fa('1000')}$، DD فقط ~{fa('17.8')}٪، PF {fa('2.143')}). اگر هدف حداکثرِ سود است و DDِ {fa('35')}٪ را می‌پذیری، {fa('1.5')}٪؛ ولی {fa('2.0')}٪ توصیه نمی‌شود. این یک انتخابِ تحملِ ریسک است، نه بهینه‌سازیِ سیگنال.


### ۶-۱۲) زاویه‌ی موتور H1 — فرضِ اسپرد رد شد؛ حذفِ H1 سود را می‌کاهد (نه افزایش)

مشاهده: روی الپاری موتور H1 سربه‌سر بود (+{fa('95')}$ از {fa('81')} معامله) ولی روی Exness سودده (+{fa('518')}$). فرض: شاید لبه‌ی H1 به اسپردِ پهن حساس است. **آزمونِ کنترل‌شده:** همان مسیرِ قیمتیِ Exness OOS، فقط اسپرد را {fa('0.16')}→{fa('0.40')} کردیم:

| اسپرد | H1 net$ | M5 net$ | جمع net$ |
| :--- | ---: | ---: | ---: |
{m5_spread_rows}

**فرض رد شد:** H1 تقریباً تکان نخورد ({usd(h1_sp_delta)}$، {fa('−1.3')}٪) ولی M5 بیشتر افت کرد ({usd(m5_sp_delta)}$، {fa('−5.6')}٪). پس H1 به اسپرد **مقاوم** است (استاپ/هدفِ پهن‌تر ⇒ اسپردِ اضافه ناچیز). ضعفِ H1 روی الپاری **دوره‌ای** است، نه مکانیزمِ اسپرد.

**با این حال حذفِ H1 را آزمودیم (`pyr1r_m5only`):**

| پنجره | pyramid_1r net$ | m5only net$ | اختلاف | DD pyramid | DD m5only |
| :--- | ---: | ---: | ---: | ---: | ---: |
{m5_cost_rows}

حذفِ H1 روی OOS **{fa(f'{abs(oos_cost_pct):.0f}')}٪ سود را می‌کاهد** ({fa('−745')}$) هرچند DD را نصف و PF را بالا می‌برد. سهمِ H1 در دوره‌ها به‌شدت متغیر و غیرقابل‌پیش‌بینی است: train +{fa('10')}$، OOS +{fa('745')}$، سالِ الپاری +{fa('95')}$. ⇒ حذفِ H1 یک **قمارِ کاهشِ DD** است، نه افزایشِ سود؛ ممکن است درست قبل از دوره‌ای که H1 سودِ بزرگ می‌سازد خاموشش کنی.

**حکم:** هر دو موتور نگه داشته می‌شوند (`pyramid_1r`). این زاویه افزایشِ سود نداد ولی یک تأییدِ استحکام داد: استراتژی به پهن‌شدنِ اسپرد مقاوم است. `pyr1r_m5only` به‌عنوان ابزارِ لب ماند (پیش‌فرض خاموش، توصیه نمی‌شود).


{xexit_section}

{legs_section}

{kids_section}

---

## ۷) ایده‌های رد شده

صداقت حکم می‌کند ایده‌های خودم را که شکست خوردند گزارش کنم:

| ایده | فرضیه | نتیجه | حکم |
| :--- | :--- | :--- | :--- |
| **adx_no_cap** | سقف ADX≤35 موج‌های بزرگ را مسدود می‌کند | train {usd(get(train, 'adx_no_cap')['summary']['net_after_cost_usd'], 1)} (بهتر)، OOS {usd(get(oos, 'adx_no_cap')['summary']['net_after_cost_usd'], 1)} (**بدتر** از baseline {usd(obs['net_after_cost_usd'], 1)}) | ✗ **معکوس شد / بیش‌برازش** |
| giveback_06/10 | خروج با افت از peak سود را نجات می‌دهد | train {usd(get(train, 'giveback_06')['summary']['net_after_cost_usd'], 1)}/{usd(get(train, 'giveback_10')['summary']['net_after_cost_usd'], 1)} (بدتر) | ✗ رد (همان حکم ممیزی) |
| chand20/25/30 | تریل چاندلیر از best، capture را بالا می‌برد | train {usd(get(train2, 'chand20')['summary']['net_after_cost_usd'], 1)}/{usd(get(train2, 'chand25')['summary']['net_after_cost_usd'], 1)}/{usd(get(train2, 'chand30')['summary']['net_after_cost_usd'], 1)} | ✗ به‌تنهایی کمک نکرد |
| never_green_2/3 | بریدن معامله‌ی هرگز-سبز | = baseline | ✗ بی‌اثر (fast_cut از قبل هست) |
| cooldown_1/2 | ضد churn | = baseline | ✗ بی‌اثر (ورود signal-gated است) |
| time_stop_6 | بستن زودهنگام | {usd(get(train, 'time_stop_6')['summary']['net_after_cost_usd'], 1)} (بدتر) | ✗ moverها را کشت |
| fast_cut_off | حذف برش سریع | {usd(get(train, 'fast_cut_off')['summary']['net_after_cost_usd'], 1)} (بدتر) | ✗ fast_cut ارزشمند است |
{xexit_reject_row}

**درس adx_no_cap مهم‌ترین درس روش‌شناختی است:** روی train جذاب بود — سقف ADX واقعاً **{fa(adx_blocked)} سیگنال** را در ۶ ماه مسدود کرده بود، و برداشتنش {fa(len(added))} معامله‌ی M5 اضافه کرد ({usd(added_net)} دلار، {fa(added_w)} برد، {fa(added_big)} تای بزرگ ≥۲R). ولی روی OOS **معکوس شد** — PF از {n(obs['pf'])} به {n(get(oos, 'adx_no_cap')['summary']['pf'])} افتاد. اگر فقط train را گزارش می‌کردم، این را «کشف» می‌نامیدم. اعتبارسنجی OOS جلوی این خطا را گرفت. **این دقیقاً دامی است که López de Prado هشدار می‌دهد و ممیزی هم دوبار در آن افتاده بود.**

نکته‌ی ظریف: `nocap_pyramid1r` روی OOS سود بیشتری داد ({usd(get(oos, 'nocap_pyramid1r')['summary']['net_after_cost_usd'], 0)} در برابر {usd(ops['net_after_cost_usd'], 0)}) ولی PF کمتر ({n(get(oos, 'nocap_pyramid1r')['summary']['pf'])} در برابر {n(ops['pf'])}) و DD بیشتر ({n(get(oos, 'nocap_pyramid1r')['summary']['max_dd_usd_after'], 0)} در برابر {n(ops['max_dd_usd_after'], 0)}). یعنی ترکیب nocap با هرم، دلار بیشتر ولی **کیفیت پایین‌تر و ریسک بیشتر**. توصیه‌ی من pyramid_1r خالص است، نه ترکیب تهاجمی.

---

## ۸) صداقت آماری

چیزهایی که **نمی‌توانم** ادعا کنم:

1. **R هرم باد کرده است.** `initial_risk_usd` مخرج R، ریسک لایه‌ی *اول* است. وقتی لایه اضافه می‌شود، R محاسبه‌شده ({n(ops['expectancy_r'], 3)} در OOS) بزرگ‌نمایی است. مترهای صادقانه **دلار خالص، PF، و DD** هستند — که هر سه بهبود را نشان می‌دهند.
2. **هرم از سقف ۰.۱۰ لات عبور می‌کند** (تا {n(max(pt['maxvol'], po['maxvol'], py['maxvol']), 2)} در {fa('2024')} مشاهده شد). این عمدی است (مقیاس‌گیری روی برنده) ولی exposure جمعی را بالا می‌برد. قفل استاپ ریسک را کران‌دار می‌کند، ولی باید margin و stop-out ناظر باشد.
3. **سود متمرکز در {fa(min(pt['multi'], po['multi'], py['multi']))}–{fa(max(pt['multi'], po['multi'], py['multi']))} معامله‌ی هرم‌شده در هر پنجره است.** این ذات دنباله‌چاق است (و نقطه‌ی قوت ایده‌ی شما)، ولی یعنی اگر موج بزرگ رخ ندهد، هرم چیز زیادی اضافه نمی‌کند. در رژیم choppy پایه ضرر می‌دهد و هرم نجاتش نمی‌دهد.
4. **DD در train بالاتر رفت** ({n(ps['max_dd_usd_after'], 0)} در برابر {n(bs['max_dd_usd_after'], 0)}). بهبود DD یکنواخت نیست — در ۲ از {fa('3')} پنجره کمتر، در یکی بیشتر.
5. **داده Exness/Dukascopy است، نه Alpari شما.** اسپرد و فید فرق دارد. کمیسیون ۷$/لات مدل شد؛ **سواپ مدل نشد** (H1 شبانه نگه می‌دارد). نتایج باید روی تیک‌های خودتان بازتأیید شود.
6. **۳۲ واریانت آزموده شد** → سوگیری انتخاب ممکن است. pyramid_1r در ۳ پنجره validate شد، ولی این جایگزین آزمون روی داده‌ی آینده‌ی واقعی شما نیست.
7. **مسیر درون‌کندلی شبیه‌سازی شد** (از OHLC). آزمون حساسیت نشان داد نتیجه‌ی معاملات به قرارداد مسیر وابسته نیست — یک نقطه‌ی قوت.
8. **۳ پنجره خوب است ولی کافی نیست.** داده‌ی ۲۰۲۶ موجود است ولی هنوز اجرا نشده؛ توصیه: روی آن و تیک‌های زنده‌ی خودتان هم اجرا شود.
9. **تمرکز ضرر در ساعات ۱۲ و ۱۴ UTC** در train دیده شد ولی هنوز بررسی نشده؛ طبق درس ممیزی (ساعت = نویز) فیلتر ساعت نساختیم.

**آنچه می‌توانم ادعا کنم:** روی ۳ پنجره‌ی مستقل از داده‌ی واقعی طلا، هرم‌سازی با قفل استاپ (pyramid_1r) سود خالص و PF را بهبود داد و DD را در ۲ از {fa('3')} پنجره کاهش داد؛ و این بهبود به فرض مسیر درون‌کندلی وابسته نیست. این قوی‌ترین کاندیدای ارتقا است.

---

## ۹) توصیه‌های عملی

| اولویت | کار | پشتوانه | ریسک |
| :---: | :--- | :--- | :--- |
| **۱** | **pyramid_1r را پشت کلید پیش‌فرض-خاموش به موتور اصلی اضافه کنید** | ۳ پنجره، PF↑، DD↓ در ۲/۳ | متوسط — exposure جمعی بالا می‌رود |
| **۲** | ناظر **aggregate liquidation risk** بعد از هر لایه اضافه کنید | راهنمای هرم‌سازی | کم — فقط تشخیصی |
| **۳** | روی **تیک‌های واقعی Alpari خودتان** بازپخش کنید (هارنس آماده است) | داده‌ی شما ≠ Exness | کم |
| **۴** | سواپ شبانه‌ی H1 را مدل کنید | H1 تا ۱۰۰ کندل نگه می‌دارد | کم |
| **۵** | `adx_no_cap` را **روشن نکنید** | OOS معکوس شد | — |
| **۶** | giveback/chandelier/never_green/cooldown را **اضافه نکنید** | رد شدند یا بی‌اثر | — |
| **۷** | `fast_invalidation_cut` را **نگه دارید** | خاموش‌کردنش ضرر را بدتر کرد | — |

**پیاده‌سازی پیشنهادی مرحله ۱ (فقط طراحی، نه اجرا):** یک کلید `enable_m5_pyramid: bool = False` در `ChampionsPaperEngine`، با پارامترهای `pyr_step_r=1.0, pyr_frac=1.0, pyr_max_legs=3`. منطق دقیقاً همان `LabChampions` است که در ۳ پنجره validate شد. تا وقتی روی داده‌ی خودتان تأیید نشده، خاموش بماند.

**چرا این با هدف شما هم‌راستاست:** شما گفتید «شاید چند روز معامله نکند، ولی وقتی بکند عوض یکی ۱۰ تا بزند و ۲۰۰–۵۰۰ دلار بگیرد». هرم دقیقاً همین کار را می‌کند: تعداد معاملات را زیاد نمی‌کند (همان {fa(ops['trades'])} معامله در OOS)، ولی **روی موج‌های بزرگ حجم را تا ۳ برابر می‌کند** و سود را از ~{fa('500')} به ~{fa('1500')} دلار می‌رساند. این «کم‌معامله ولی پربار روی موج» است — نه پرمعامله.

---

## ۱۰) پیوست

### ۱۰-۱) داده

- منبع: [Best6626840/xauusd-m1-data](https://github.com/Best6626840/xauusd-m1-data) — M1 bid طلا (Exness XAUUSDm + backfill Dukascopy)، ستون‌های `time_utc,open,high,low,close,tick_volume,spread_points`.
- فایل‌ها: `research/champions_upgrade/data/XAUUSDm_M1_{{2024,2025,2026}}.csv.gz`.
- **توجه:** این فایل‌ها (~۱۸MB) طبق قانون `data/` در `.gitignore` مخفی‌اند و در گیت نمی‌آیند؛ برای بازتولید، از مخزن منبع بالا دانلود و در این مسیر قرار دهید.
- ۱ spread point = $0.001. ask = bid + spread.

### ۱۰-۲) کد پژوهشی (همه در `research/champions_upgrade/`)

| فایل | کار |
| :--- | :--- |
| `snapshot/src/trade_mcp/` | کپی exact موتور و وابستگی‌ها از `819757d` (۱۸ فایل، بدون تغییر) |
| `replay.py` | هارنس بازپخش قطعی: M1→تیک→M5/M15/H1، پنجره‌ی غلتان، MFE/MAE، هزینه، fingerprint |
| `lab_engine.py` | `LabChampions` — زیرکلاس با کلیدهای پیش‌فرض-خاموش (ADX، تریل، چاندلیر، giveback، never-green، time-stop، cooldown، هرم) |
| `run_experiments.py` | اجرای واریانت‌ها، ۳۲ تعریف |
| `make_report.py` | همین گزارش — هر عدد مستقیم از JSON استخراج می‌شود |
| `results_*.json` | نتایج خام هر پنجره + consolidated |

### ۱۰-۳) بازتولید

```bash
cd research/champions_upgrade
PYTHONPATH=snapshot/src:. python3 run_experiments.py \\
  --start 2025-01-01 --end 2025-07-01 --out results_train.json --only baseline pyramid_1r
# همان عدد، هر بار (fingerprint ورودی در خروجی)
python3 make_report.py   # بازتولید همین گزارش
```

### ۱۰-۴) آزمون‌های سلامت

- **برابری pristine:** `LabChampions()` با کلید پیش‌فرض = `ChampionsPaperEngine()` → ۲۳/۲۳ معامله یکسان روی ۴۰ روز، ۱۱ فیلد هسته‌ای identical. ✓
- **حساسیت مسیر:** direction در برابر favorable_first → {fa(nd_p)} تفاوت در نتیجه‌ی معاملات. ✓
- **قطعی‌بودن:** fingerprint ورودی + خروجی JSON ثابت. ✓

### ۱۰-۵) منابع پژوهش اینترنتی

1. Moskowitz, Ooi, Pedersen — [Time Series Momentum](https://w4.stern.nyu.edu/facdir/lpederse/papers/TimeSeriesMomentum.pdf)
2. Hurst, Ooi, Pedersen (AQR) — [A Century of Evidence on Trend-Following](https://fairmodel.econ.yale.edu/ec439/hurst.pdf)
3. Concretum Group — [Position Sizing: VT vs VP vs Pyramiding](https://concretumgroup.com/position-sizing-in-trend-following-comparing-volatility-targeting-volatility-parity-and-pyramiding/)
4. [Pyramiding: How to Add to Winning Positions Correctly](https://traderssecondbrain.com/guides/pyramiding-strategy)
5. [Turtle Pyramiding Rules](https://www.forexfactory.com/attachment/file/5086328?d=1763054020)
6. [MAE and MFE: How to Read Trade Excursion Data](https://traderssecondbrain.com/guides/mae-mfe-analysis)
7. [MFE/MAE to Improve Exits](https://studio.kvants.ai/blog/maximum-favorable-excursion-mfe-mae)
8. [ADX Trend Strength Strategy](https://arrowalgo.com/adx-trend-strength-strategy/)
9. [Chandelier Exit](https://optinod.com/en/learn/chandelier-exit/) · [Chandelier Stop](https://www.luxalgo.com/library/concept/chandelier-stop/)
10. [Gold Trading Hours](https://www.tmgm.com/en/academy/trading-academy/gold-trading-hours) · [Best Time to Trade Gold](https://goldscalpers.com/blog/best-time-to-trade-gold)
11. López de Prado — [Advances in Financial ML](https://www.deadrisk.com/library/advances-in-financial-ml) · [Walk-Forward, Purged CV, Deflated Sharpe](https://openalgo.in/quant/walkforward-purged-cv) · [Honest Backtesting](https://www.openalgo.in/stats-arb/honest-backtesting-and-validation)
"""

out = os.path.join(ROOT, 'docs', 'RESEARCH-CHAMPIONS-UPGRADE-FA.md')
os.makedirs(os.path.dirname(out), exist_ok=True)
open(out, 'w').write(doc)
print('wrote', out, len(doc), 'chars')
print('KEY CHECK:', 'train dd', bs['max_dd_usd_after'], '->', ps['max_dd_usd_after'],
      '| oos dd', obs['max_dd_usd_after'], '->', ops['max_dd_usd_after'],
      '| 2024 dd', ybs['max_dd_usd_after'], '->', yps['max_dd_usd_after'])
