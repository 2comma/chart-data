#!/usr/bin/env python3
"""AI panel data for the chart pages' AI button (owner request 2026-12-12).
Writes data/ai-panel.json (analysis, levels, signals, liquidation estimate per ticker) and data/ai/<ID>.json
(15m/1h/4h/1D candles for non-crypto tickers; crypto candles are read live from Binance by the page).
Everything comes from free public data: Binance spot candles (data-api.binance.vision), Yahoo Finance / CNBC
candles, OKX public futures (open interest, funding, long/short account ratio, filled liquidation orders) and
Hyperliquid public perp stats. The liquidation map is an ESTIMATE from public OI and leverage tiers, not a paid feed.
Technical structure only, not financial advice. Never fails the workflow: each ticker and endpoint is isolated."""
import json, math, os, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(__file__))
try:
    import fetch as F
except Exception:
    F = None

OUT = os.path.join(os.path.dirname(__file__), '..', 'data')
UA = {'User-Agent': 'Mozilla/5.0'}
BN = 'https://data-api.binance.vision/api/v3/'
OKX = 'https://www.okx.com/api/v5/'
CRYPTO = [('BTC', 'Bitcoin', 'BTCUSDT'), ('HYPE', 'Hyperliquid', 'HYPEUSDT'), ('SOL', 'Solana', 'SOLUSDT'), ('XRP', 'XRP', 'XRPUSDT')]
# id, name, source, symbol, fmt ('y' = yield in %)
OTHER = [('MSTR', 'Strategy', 'yahoo', 'MSTR', ''), ('STRK', 'Strategy Strike preferred', 'yahoo', 'STRK', ''),
         ('SPCX', 'SpaceX', 'yahoo', 'SPCX', ''), ('TSLA', 'Tesla', 'yahoo', 'TSLA', ''), ('AMZN', 'Amazon', 'yahoo', 'AMZN', ''),
         ('ANT', 'Anthropic', 'yahoo', 'ANT', ''), ('ORCL', 'Oracle', 'yahoo', 'ORCL', ''),
         ('STRC', 'Strategy Stretch preferred', 'yahoo', 'STRC', ''), ('PURR', 'Hyperliquid Strategies', 'yahoo', 'PURR', ''),
         ('DXY', 'US Dollar Index', 'yahoo', 'DX-Y.NYB', 'pts'), ('QQQ', 'Invesco QQQ', 'yahoo', 'QQQ', ''),
         ('GOLD', 'Gold (COMEX futures)', 'yahoo', 'GC=F', ''), ('SILVER', 'Silver futures', 'yahoo', 'SI=F', ''),
         ('VIX', 'Volatility Index', 'yahoo', '^VIX', 'pts'), ('US02Y', 'US 2Y yield', 'cnbc', 'US2Y', 'y'),
         ('US10Y', 'US 10Y yield', 'yahoo', '^TNX', 'y'), ('US30Y', 'US 30Y yield', 'yahoo', '^TYX', 'y')]
YIV = {'15': ('15m', '1mo', 1), '60': ('60m', '3mo', 1), '240': ('60m', '6mo', 4), 'D': ('1d', '2y', 1)}
KEEP = 300
# Newly listed tickers have too little history for the default 30 daily bars; ANT (listed Nov 19, 2026) needs RSI/ATR only.
MIN_DAILY = {'ANT': 20}

def get(url, data=None, tries=3):
    err = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=dict(UA, **({'Content-Type': 'application/json'} if data else {})),
                                         data=json.dumps(data).encode() if data else None)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception as e:
            err = e; time.sleep(1.5 + 2 * i)
    raise err

# ---------------- indicators ----------------
def ema(xs, n):
    if len(xs) < n: return None
    k = 2 / (n + 1); e = sum(xs[:n]) / n
    for x in xs[n:]: e = x * k + e * (1 - k)
    return e
def ema_series(xs, n):
    out = []; k = 2 / (n + 1); e = None
    for i, x in enumerate(xs):
        e = x if e is None else x * k + e * (1 - k); out.append(e)
    return out
def rsi(cl, n=14):
    if len(cl) < n + 2: return None
    g = l = 0.0
    for i in range(1, n + 1):
        d = cl[i] - cl[i - 1]; g += max(d, 0); l += max(-d, 0)
    g /= n; l /= n
    for i in range(n + 1, len(cl)):
        d = cl[i] - cl[i - 1]; g = (g * (n - 1) + max(d, 0)) / n; l = (l * (n - 1) + max(-d, 0)) / n
    return 100.0 if l == 0 else 100 - 100 / (1 + g / l)
def atr(cs, n=14):
    if len(cs) < n + 1: return None
    trs = [max(c[2] - c[3], abs(c[2] - p[4]), abs(c[3] - p[4])) for p, c in zip(cs[:-1], cs[1:])]
    a = sum(trs[:n]) / n
    for t in trs[n:]: a = (a * (n - 1) + t) / n
    return a
def macd_hist(cl):
    if len(cl) < 35: return None, None
    m = [a - b for a, b in zip(ema_series(cl, 12), ema_series(cl, 26))]
    s = ema_series(m, 9)
    return m[-1] - s[-1], m[-2] - s[-2]

def pivots(cs, w):
    hi, lo = [], []
    for i in range(w, len(cs) - w):
        h = cs[i][2]; l = cs[i][3]
        if all(h >= cs[j][2] for j in range(i - w, i + w + 1)): hi.append((cs[i][0], h))
        if all(l <= cs[j][3] for j in range(i - w, i + w + 1)): lo.append((cs[i][0], l))
    return hi, lo

def nice_step(p):
    m = 10 ** math.floor(math.log10(p)) if p > 0 else 1
    return m / 2 if p / m < 2.5 else m

def fmt_px(v, fmt=''):
    if v is None: return '-'
    if fmt == 'y': return '%.3f%%' % v
    d = 0 if v >= 1000 else 2 if v >= 1 else 4 if v >= 0.01 else 6
    return ('' if fmt == 'pts' else '$') + format(round(v, d), ',.%df' % d)

def day_label(t):
    return time.strftime('%b %-d', time.gmtime(t))

def levels(price, h4, d1, fmt, a_d):
    """Support/resistance from swing pivots (4h + daily), daily EMAs and round numbers, merged within ~0.35 ATR."""
    cands = []
    now = time.time()
    for tf, cs, w, wt in (('4h', h4[-300:], 3, 1.0), ('daily', d1[-260:], 3, 1.6)):
        hi, lo = pivots(cs, w)
        for kind, arr in (('high', hi), ('low', lo)):
            for t, v in arr:
                age_d = max(0.0, (now - t) / 86400)
                cands.append({'p': v, 'w': wt * (1.0 + 1.5 * math.exp(-age_d / 20)), 'why': '%s swing %s (%s)' % (tf, kind, day_label(t)), 'kind': 'pivot', 't': t})
    for tf, cs in (('4h', h4[-300:]), ('daily', d1[-260:])):
        if cs:
            mn = min(cs, key=lambda c: c[3]); mx = max(cs, key=lambda c: c[2])
            cands.append({'p': mn[3], 'w': 1.0, 'why': 'lowest %s low in view (%s)' % (tf, day_label(mn[0])), 'kind': 'pivot', 't': mn[0]})
            cands.append({'p': mx[2], 'w': 1.0, 'why': 'highest %s high in view (%s)' % (tf, day_label(mx[0])), 'kind': 'pivot', 't': mx[0]})
    cl = [c[4] for c in d1]
    for n in (20, 50, 200):
        e = ema(cl, n)
        if e: cands.append({'p': e, 'w': 1.2 if n > 20 else 0.8, 'why': '%d-day EMA' % n, 'kind': 'ema'})
    step = nice_step(price)
    base = math.floor(price / step) * step
    for k in range(-3, 5):
        r = base + k * step
        if r > 0 and abs(r / price - 1) < 0.25: cands.append({'p': r, 'w': 0.5, 'why': 'round number', 'kind': 'round'})
    tol = max((a_d or price * 0.02) * 0.35, price * 0.002)
    cands.sort(key=lambda c: c['p'])
    zones = []
    for c in cands:
        if zones and c['p'] - zones[-1]['hi'] <= tol and c['p'] - zones[-1]['lo'] <= 2.5 * tol:
            z = zones[-1]; z['items'].append(c); z['hi'] = c['p']
        else: zones.append({'lo': c['p'], 'hi': c['p'], 'items': [c]})
    out = []
    for z in zones:
        piv = [i for i in z['items'] if i['kind'] == 'pivot']
        tw = sum(i['w'] for i in z['items'])
        p = sum(i['p'] * i['w'] for i in z['items']) / tw
        sc = tw + 0.6 * max(0, len(piv) - 1)
        if not piv and len(z['items']) == 1 and z['items'][0]['kind'] == 'round': sc *= 0.6
        parts = []
        if piv:
            last = max(piv, key=lambda i: i['t'])
            nd = len(set(time.strftime('%Y-%m-%d', time.gmtime(i['t'])) for i in piv))
            parts.append(last['why'] + (', price turned here on %d different days' % nd if nd > 1 else ''))
        for i in z['items']:
            if i['kind'] == 'ema': parts.append('near the ' + i['why'] + ' (' + fmt_px(i['p'], fmt) + ')')
        if any(i['kind'] == 'round' for i in z['items']): parts.append('round-number zone')
        out.append({'price': p, 'score': sc, 'why': '; '.join(dict.fromkeys(parts)), 'touches': len(piv)})
    def pick(side):
        xs = [z for z in out if (z['price'] < price * 0.999 if side == 'S' else z['price'] > price * 1.001)]
        xs.sort(key=lambda z: abs(z['price'] - price))
        xs = xs[:5]
        best = sorted(xs, key=lambda z: -z['score'])[:3]
        best.sort(key=lambda z: abs(z['price'] - price))
        res = []
        for z in best:
            dist = (z['price'] / price - 1) * 100
            st = 'strong' if z['score'] >= 3.2 else 'moderate' if z['score'] >= 1.8 else 'minor'
            res.append({'price': sig(z['price']), 'dist_pct': round(dist, 2), 'strength': st,
                        'why': '%s %s %s, %.1f%% %s price. Why it matters: %s.' % (
                            st.capitalize(), 'support' if side == 'S' else 'resistance', fmt_px(z['price'], fmt), abs(dist),
                            'below' if side == 'S' else 'above', z['why'] or 'prior turning point')})
        return res
    return pick('S'), pick('R')

def sig(v):
    if v is None: return None
    if v == 0: return 0
    d = max(2, 5 - int(math.floor(math.log10(abs(v)))))
    return round(v, d)

def technicals(price, h1, h4, d1, fmt):
    cl = [c[4] for c in d1]; cl4 = [c[4] for c in h4]
    e20, e50, e200 = ema(cl, 20), ema(cl, 50), ema(cl, 200)
    r_d, r_4 = rsi(cl), rsi(cl4)
    mh, mh_prev = macd_hist(cl)
    a_d = atr(d1)
    votes, sigs = [], []
    def vote(v, text): votes.append(v); sigs.append(text)
    if e50:
        vote(1 if price > e50 else -1, 'Price is %s the 50-day EMA (%s)' % ('above' if price > e50 else 'below', fmt_px(e50, fmt)))
    if e20 and e50:
        vote(1 if e20 > e50 else -1, '20-day EMA is %s the 50-day EMA (short-term trend %s)' % ('above' if e20 > e50 else 'below', 'up' if e20 > e50 else 'down'))
    if e200:
        vote(1 if price > e200 else -1, 'Price is %s the 200-day EMA (%s), the long-term trend line' % ('above' if price > e200 else 'below', fmt_px(e200, fmt)))
    if r_d is not None:
        v = 1 if r_d > 55 else -1 if r_d < 45 else 0
        zone = ' (overbought)' if r_d >= 70 else ' (oversold)' if r_d <= 30 else ''
        vote(v, 'Daily RSI %.0f%s: momentum %s' % (r_d, zone, 'positive' if v > 0 else 'negative' if v < 0 else 'neutral'))
    if r_4 is not None:
        v = 1 if r_4 > 55 else -1 if r_4 < 45 else 0
        vote(v, '4h RSI %.0f: short-term momentum %s' % (r_4, 'positive' if v > 0 else 'negative' if v < 0 else 'neutral'))
    if mh is not None:
        vote(1 if mh > 0 else -1, 'Daily MACD histogram %s and %s' % ('positive' if mh > 0 else 'negative', 'rising' if mh > mh_prev else 'falling'))
    if len(cl) >= 8:
        ch7 = (price / cl[-8] - 1) * 100
        vote(1 if ch7 > 1 else -1 if ch7 < -1 else 0, '7-day change %+.1f%%' % ch7)
    return {'e20': e20, 'e50': e50, 'e200': e200, 'rsi_d': r_d, 'rsi_4h': r_4, 'atr_d': a_d}, votes, sigs

def bias_conf(votes):
    n = len(votes) or 1; bull = votes.count(1); bear = votes.count(-1); net = bull - bear
    if net >= 2: b, agree = 'BULLISH', bull
    elif net <= -2: b, agree = 'BEARISH', bear
    else: b, agree = 'NEUTRAL', n - abs(net) - min(bull, bear) if False else n - max(bull, bear)
    return b, round(100 * agree / n), {'bull': bull, 'bear': bear, 'neutral': votes.count(0), 'checks': n}

# ---------------- liquidation estimate (crypto) ----------------
TIERS = [(10, 0.35), (25, 0.30), (50, 0.20), (100, 0.15)]
MMR = 0.005
def liq_map(price, h1, long_share, oi_usd, fmt):
    """Estimate where leveraged positions would be force-closed. Each 1h candle of the last 14 days is treated as new
    positions opened at its typical price, sized by its traded volume and faded with a 3-day half-life. Each is split
    across 10x/25x/50x/100x and long/short (OKX account ratio). Positions whose liquidation price was already traded
    through are dropped (already liquidated). Remaining notional is binned into 0.5% price bins within +/-12%."""
    cs = h1[-336:]
    if len(cs) < 48: return None
    bw = price * 0.005; rng = 24
    bins = {}
    # running extremes after each candle
    n = len(cs); minlo = [0] * n; maxhi = [0] * n
    lo, hi = float('inf'), 0
    for i in range(n - 1, -1, -1):
        minlo[i] = lo; maxhi[i] = hi
        lo = min(lo, cs[i][3]); hi = max(hi, cs[i][2])
    t_now = cs[-1][0]
    for i, c in enumerate(cs[:-1]):
        entry = (c[2] + c[3] + c[4]) / 3; vol = c[5]
        decay = 0.5 ** (((t_now - c[0]) / 3600) / 72)
        for lev, w in TIERS:
            for side, share in (('long', long_share), ('short', 1 - long_share)):
                lp = entry * (1 - 1 / lev + MMR) if side == 'long' else entry * (1 + 1 / lev - MMR)
                if side == 'long' and (minlo[i] <= lp or lp >= price): continue
                if side == 'short' and (maxhi[i] >= lp or lp <= price): continue
                k = int(math.floor((lp - price) / bw))
                if k < -rng or k >= rng: continue
                b = bins.setdefault((side, k), {'v': 0.0, 'lev': {}, 'emin': 1e18, 'emax': 0, 'tsum': 0.0})
                v = vol * w * share * decay
                b['v'] += v; b['lev'][lev] = b['lev'].get(lev, 0) + v
                b['emin'] = min(b['emin'], entry); b['emax'] = max(b['emax'], entry); b['tsum'] += v * c[0]
    if not bins: return None
    tot = sum(b['v'] for b in bins.values())
    vmax = max(b['v'] for b in bins.values())
    rows = []
    for k in range(rng - 1, -rng - 1, -1):
        side = 'short' if k >= 0 else 'long'
        b = bins.get((side, k))
        lo_p = price + k * bw
        rows.append({'p': sig(lo_p + bw / 2), 'side': side, 'rel': round(b['v'] / vmax, 3) if b else 0,
                     'share': round(100 * b['v'] / tot, 1) if b else 0})
    # clusters: local peaks
    clusters = []
    for side in ('short', 'long'):
        ks = sorted([k for (s, k) in bins if s == side], key=lambda k: -bins[(side, k)]['v'])
        taken = []
        for k in ks:
            if any(abs(k - t) <= 2 for t in taken): continue
            b = bins[(side, k)]
            if b['v'] / vmax < 0.12: break
            taken.append(k)
            if len(taken) >= 3: pass
            p = price + (k + 0.5) * bw
            rel = b['v'] / vmax
            size = 'LARGE' if rel >= 0.66 else 'MEDIUM' if rel >= 0.33 else 'SMALL'
            top = sorted(b['lev'].items(), key=lambda x: -x[1])[:2]
            levs = '/'.join('%dx' % l for l, _ in sorted(top))
            dist = (p / price - 1) * 100
            when = time.strftime('%b %-d', time.gmtime(b['tsum'] / b['v']))
            if side == 'long':
                expl = ('%s long-liquidation cluster ~%s (%.1f%% below price). Mostly estimated %s longs opened around %s-%s (average around %s). '
                        'If price drops here, exchanges force-sell these longs, which can speed up the move down; once cleared, selling pressure often eases.') % (
                        size.capitalize(), fmt_px(p, fmt), abs(dist), levs, fmt_px(b['emin'], fmt), fmt_px(b['emax'], fmt), when)
            else:
                expl = ('%s short-liquidation cluster ~%s (%.1f%% above price). Mostly estimated %s shorts opened around %s-%s (average around %s). '
                        'If price rises here, exchanges force-buy these shorts back (a short squeeze), which can speed up the move up; once cleared, buying pressure often eases.') % (
                        size.capitalize(), fmt_px(p, fmt), abs(dist), levs, fmt_px(b['emin'], fmt), fmt_px(b['emax'], fmt), when)
            clusters.append({'price': sig(p), 'side': side, 'size': size, 'rel': round(rel, 3), 'share': round(100 * b['v'] / tot, 1),
                             'dist_pct': round(dist, 2), 'lev': levs, 'why': expl})
            if len(taken) >= 3: break
    clusters.sort(key=lambda c: -c['price'])
    near = lambda side: sum(b['v'] for (s, k), b in bins.items() if s == side and abs(k) * 0.5 <= 5)
    up, dn = near('short'), near('long')
    if up > 1.25 * dn: d = 'UPSIDE LIQUIDITY'
    elif dn > 1.25 * up: d = 'DOWNSIDE LIQUIDITY'
    else: d = 'BALANCED'
    return {'rows': rows, 'clusters': clusters, 'bias': d, 'short_within5': round(100 * up / tot, 1), 'long_within5': round(100 * dn / tot, 1),
            'bin_pct': 0.5, 'range_pct': 12}

def okx_ctx(ccy):
    out = {}
    inst = ccy + '-USDT-SWAP'
    try:
        d = get(OKX + 'public/open-interest?instId=' + inst)['data'][0]; out['okx_oi_usd'] = float(d['oiUsd'])
    except Exception as e: print(ccy, 'okx oi', e, file=sys.stderr)
    try:
        d = get(OKX + 'public/funding-rate?instId=' + inst)['data'][0]; out['okx_funding'] = float(d['fundingRate'])
    except Exception as e: print(ccy, 'okx funding', e, file=sys.stderr)
    try:
        d = get(OKX + 'rubik/stat/contracts/long-short-account-ratio?ccy=%s&period=1H' % ccy)['data']; out['okx_ls'] = float(d[0][1])
    except Exception as e: print(ccy, 'okx ls', e, file=sys.stderr)
    try:
        d = get(OKX + 'rubik/stat/contracts/open-interest-volume?ccy=%s&period=1H' % ccy)['data']
        if len(d) > 24: out['okx_oi_chg24'] = round((float(d[0][1]) / float(d[24][1]) - 1) * 100, 2)
    except Exception as e: print(ccy, 'okx oi hist', e, file=sys.stderr)
    try:
        ct = float(get(OKX + 'public/instruments?instType=SWAP&instId=' + inst)['data'][0]['ctVal'])
        det = get(OKX + 'public/liquidation-orders?instType=SWAP&uly=%s-USDT&state=filled&limit=100' % ccy)['data'][0]['details']
        cut = (time.time() - 86400) * 1000; L = S = 0.0; n = 0; oldest = None
        for x in det:
            if int(x['ts']) < cut: continue
            usd = float(x['sz']) * ct * float(x['bkPx']); n += 1
            oldest = min(oldest or int(x['ts']), int(x['ts']))
            if x['posSide'] == 'long': L += usd
            else: S += usd
        out['okx_liq'] = {'long_usd': round(L), 'short_usd': round(S), 'orders': n, 'since': int(oldest / 1000) if oldest else None}
    except Exception as e: print(ccy, 'okx liq', e, file=sys.stderr)
    return out

def hl_ctx():
    try:
        m, c = get('https://api.hyperliquid.xyz/info', data={'type': 'metaAndAssetCtxs'})
        names = [u['name'] for u in m['universe']]
        return {n: c[i] for i, n in enumerate(names)}
    except Exception as e:
        print('hyperliquid', e, file=sys.stderr); return {}

def bn_klines(sym, iv, limit):
    rows = get(BN + 'klines?symbol=%s&interval=%s&limit=%d' % (sym, iv, limit))
    return [[int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])] for r in rows]

def usd(v):
    if v is None: return '-'
    a = abs(v)
    if a >= 1e9: return '$%.2fB' % (v / 1e9)
    if a >= 1e6: return '$%.1fM' % (v / 1e6)
    if a >= 1e3: return '$%.0fK' % (v / 1e3)
    return '$%.0f' % v

def build(tid, name, kind, price, prev24, h1, h4, d1, fmt, src, extra=None):
    tech, votes, sigs = technicals(price, h1, h4, d1, fmt)
    sup, res = levels(price, h4, d1, fmt, tech['atr_d'])
    liq = None; fut = None
    if kind == 'crypto' and extra is not None:
        fut = extra
        ls = fut.get('okx_ls')
        long_share = min(0.65, max(0.35, ls / (1 + ls))) if ls else 0.5
        fut['long_share_used'] = round(long_share, 3)
        liq = liq_map(price, h1, long_share, fut.get('oi_usd_total'), fmt)
        f = fut.get('okx_funding')
        if f is not None:
            sigs.append('Funding %+.4f%% per 8h on OKX: %s' % (f * 100, 'longs are paying shorts (long-heavy)' if f > 0.0001 else 'shorts are paying longs (short-heavy)' if f < -0.00002 else 'close to neutral'))
        if fut.get('okx_oi_chg24') is not None:
            sigs.append('OKX open interest %+.1f%% over 24h (%s)' % (fut['okx_oi_chg24'], 'new leverage coming in' if fut['okx_oi_chg24'] > 2 else 'leverage leaving' if fut['okx_oi_chg24'] < -2 else 'roughly flat'))
        if ls:
            sigs.append('OKX long/short account ratio %.2f (%s)' % (ls, 'crowded long' if ls > 2 else 'crowded short' if ls < 0.7 else 'mixed'))
        lq = fut.get('okx_liq')
        if lq and lq['orders']:
            sigs.append('Real OKX liquidations, latest %d orders: %s longs vs %s shorts' % (lq['orders'], usd(lq['long_usd']), usd(lq['short_usd'])))
    bias, conf, tally = bias_conf(votes)
    ch24 = (price / prev24 - 1) * 100 if prev24 else None
    # plain-English summary
    p = fmt_px(price, fmt)
    s = '%s is at %s' % (tid, p)
    if ch24 is not None: s += ', %s %.1f%% over %s' % ('up' if ch24 >= 0 else 'down', abs(ch24), '24 hours' if kind == 'crypto' else 'the previous close')
    s += '. '
    trend = []
    if tech['e50']: trend.append('%s its 50-day EMA (%s)' % ('above' if price > tech['e50'] else 'below', fmt_px(tech['e50'], fmt)))
    if tech['e200']: trend.append('%s the 200-day EMA (%s)' % ('above' if price > tech['e200'] else 'below', fmt_px(tech['e200'], fmt)))
    if trend: s += 'It trades ' + ' and '.join(trend) + '. '
    s += 'Technical structure reads %s (%d of %d checks bullish, %d bearish). ' % (bias.lower(), tally['bull'], tally['checks'], tally['bear'])
    if sup: s += 'Nearest support is %s (%.1f%% below)' % (fmt_px(sup[0]['price'], fmt), abs(sup[0]['dist_pct']))
    if res: s += ('; ' if sup else '') + 'nearest resistance is %s (%.1f%% above)' % (fmt_px(res[0]['price'], fmt), abs(res[0]['dist_pct']))
    if sup or res: s += '. '
    if liq and liq['clusters']:
        L = [c for c in liq['clusters'] if c['side'] == 'long']; S = [c for c in liq['clusters'] if c['side'] == 'short']
        bL = max(L, key=lambda c: c['rel']) if L else None; bS = max(S, key=lambda c: c['rel']) if S else None
        bits = []
        if bS: bits.append('the biggest estimated short-liquidation pool sits near %s above price' % fmt_px(bS['price'], fmt))
        if bL: bits.append('the biggest long-liquidation pool near %s below' % fmt_px(bL['price'], fmt))
        s += 'On the estimated liquidation map, ' + ' and '.join(bits) + '. '
    s += 'This is a read of chart structure and liquidity, not a trade recommendation.'
    doc = {'id': tid, 'name': name, 'kind': kind, 'fmt': fmt, 'price': sig(price), 'chg24_pct': round(ch24, 2) if ch24 is not None else None,
           'bias': bias, 'confidence': conf, 'tally': tally, 'analysis': s, 'support': sup, 'resistance': res, 'signals': sigs[:9],
           'tech': {k: sig(v) for k, v in tech.items()}, 'src': src, 'last_bar': (h1 or d1)[-1][0], 'liquidation': liq, 'futures': fut}
    return doc

def crypto(hl):
    out = {}
    for tid, name, sym in CRYPTO:
        try:
            h1 = bn_klines(sym, '1h', 600); h4 = bn_klines(sym, '4h', 400); d1 = bn_klines(sym, '1d', 400)
            price = h1[-1][4]; prev = h1[-25][4] if len(h1) > 25 else None
            fut = okx_ctx(tid)
            hc = hl.get(tid)
            if hc:
                try:
                    fut['hl_oi_usd'] = round(float(hc['openInterest']) * float(hc['markPx'])); fut['hl_funding_1h'] = float(hc['funding'])
                except Exception: pass
            tot = (fut.get('okx_oi_usd') or 0) + (fut.get('hl_oi_usd') or 0)
            fut['oi_usd_total'] = round(tot) if tot else None
            fut['okx_oi_usd'] = round(fut['okx_oi_usd']) if fut.get('okx_oi_usd') else None
            out[tid] = build(tid, name, 'crypto', price, prev, h1, h4, d1, '', {'candles': 'Binance spot ' + sym, 'futures': 'OKX public API + Hyperliquid'}, fut)
            print(tid, 'ok', out[tid]['bias'], out[tid]['confidence'], 'clusters', len((out[tid]['liquidation'] or {}).get('clusters', [])))
        except Exception as e:
            print(tid, 'FAILED', e, file=sys.stderr)
        time.sleep(0.3)
    return out

def yahoo_iv(sym):
    iv = {}
    for k, (yiv, rng, n) in YIV.items():
        try:
            r = F.yahoo(sym, yiv, rng); iv[k] = F.resample(F.candles(r), n)[-KEEP:]
            if k == 'D': iv['_meta'] = r.get('meta', {})
        except Exception as e:
            print(sym, k, e, file=sys.stderr)
        time.sleep(0.3)
    return iv

def cnbc_iv():
    iv = {}
    try:
        cs5 = F.cnbc('5D')
        iv['15'] = F.resample([c[:] for c in cs5], 1, 900)[-KEEP:]
        iv['60'] = F.resample([c[:] for c in cs5], 1, 3600)[-KEEP:]
        iv['240'] = F.resample([c[:] for c in cs5], 1, 14400)[-KEEP:]
    except Exception as e: print('US2Y intraday', e, file=sys.stderr)
    try: iv['D'] = F.cnbc('1Y')[-KEEP:]
    except Exception as e: print('US2Y daily', e, file=sys.stderr)
    return iv

def others():
    out = {}
    os.makedirs(os.path.join(OUT, 'ai'), exist_ok=True)
    for tid, name, srcn, sym, fmt in OTHER:
        try:
            iv = cnbc_iv() if srcn == 'cnbc' else yahoo_iv(sym)
            meta = iv.pop('_meta', {})
            d1 = iv.get('D') or []; h4 = iv.get('240') or []; h1 = iv.get('60') or []
            if len(d1) < MIN_DAILY.get(tid, 30): raise ValueError('not enough daily candles (%d)' % len(d1))
            price = meta.get('regularMarketPrice') or (h1 or d1)[-1][4]
            # previous close = last daily close before the latest session
            last_day = time.strftime('%Y-%m-%d', time.gmtime((meta.get('regularMarketTime') or d1[-1][0]) - 5 * 3600))
            prev = None
            for c in reversed(d1):
                if time.strftime('%Y-%m-%d', time.gmtime(c[0] - 5 * 3600 + 12 * 3600)) < last_day: prev = c[4]; break
            src = {'candles': ('CNBC ' if srcn == 'cnbc' else 'Yahoo Finance ') + sym}
            doc = build(tid, name, 'other', price, prev, h1, h4 or d1, d1, fmt, src)
            doc['candles_url'] = 'ai/%s.json' % tid
            if meta.get('regularMarketTime'): doc['last_trade'] = meta['regularMarketTime']
            json.dump({'id': tid, 'src': src['candles'], 'fetched': int(time.time()), 'iv': {k: [c[:5] for c in v] for k, v in iv.items()}},
                      open(os.path.join(OUT, 'ai', tid + '.json'), 'w'), separators=(',', ':'))
            out[tid] = doc
            print(tid, 'ok', doc['bias'], doc['confidence'], 'S', len(doc['support']), 'R', len(doc['resistance']))
        except Exception as e:
            print(tid, 'FAILED', e, file=sys.stderr)
    return out

def main():
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, 'ai-panel.json')
    old = {}
    try: old = json.load(open(path)).get('tickers', {})
    except Exception:
        try: old = get('https://2comma.github.io/chart-data/data/ai-panel.json', tries=1).get('tickers', {})
        except Exception: old = {}
    t = {}
    try: t.update(crypto(hl_ctx()))
    except Exception as e: print('crypto block failed', e, file=sys.stderr)
    if F:
        try: t.update(others())
        except Exception as e: print('other block failed', e, file=sys.stderr)
    now = int(time.time())
    for k, v in t.items(): v['generated'] = now
    for k, v in old.items():  # keep last good copy of a ticker that failed this run (its 'generated' shows the age)
        if k not in t: t[k] = v; v['stale'] = True
    doc = {'generated': now, 'version': 1,
           'method': {'levels': 'Swing pivots on 4h and daily candles, merged with 20/50/200-day EMAs and round numbers; ranked by touches and recency.',
                      'confidence': 'Share of 7 technical checks (price vs 50/200-day EMA, 20 vs 50 EMA, daily and 4h RSI, daily MACD histogram, 7-day change) that agree with the bias.',
                      'liquidation': 'Estimated from public futures OI & leverage tiers: 14 days of 1h Binance spot candles as entries, volume-weighted, 3-day half-life, split 10x/25x/50x/100x (35/30/20/15%) and long/short by OKX account ratio (clamped 35-65%); positions already traded through are removed. Not a paid liquidation feed (e.g. Coinglass).'},
           'tickers': t}
    json.dump(doc, open(path, 'w'), separators=(',', ':'))
    print('ai-panel', len(t), 'tickers')

if __name__ == '__main__':
    try: main()
    except Exception as e: print('ai_panel failed', e, file=sys.stderr)
