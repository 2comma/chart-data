#!/usr/bin/env python3
"""Trend + Events data for /chart/trend/ and /chart/events/ (same-origin JSON, so the pages work on networks that
only allow 2comma.github.io). Writes data/trend.json and data/events.json. Every value carries its source and as_of;
anything that cannot be fetched is null with a 'reason', never a guess. L's notes (notes/*.json, committed by the publish script) are copied to data/ unchanged.

Optional env FRED_API_KEY (Actions secret of the same name): used for FRED API calls when set; without it the
keyless fredgraph.csv download and the FRED release-calendar page are used instead."""
import csv, datetime as dt, io, json, math, os, re, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo
ET_TZ = ZoneInfo('America/New_York')
def et_iso(day, hh, mm):
    return dt.datetime.fromisoformat(day).replace(hour=hh, minute=mm, tzinfo=ET_TZ).isoformat()

OUT = os.path.join(os.path.dirname(__file__), '..', 'data')
PUBLISHED = os.environ.get('PUBLISHED_BASE', 'https://2comma.github.io/chart-data/data/')
FRED_KEY = (os.environ.get('FRED_API_KEY') or '').strip()
UA = {'User-Agent': 'Mozilla/5.0'}
UTC = dt.timezone.utc
NOW = dt.datetime.now(UTC).replace(microsecond=0)
def iso(t=None): return (t or NOW).isoformat().replace('+00:00', 'Z')
LOG = []
def log(*a):
    s = ' '.join(str(x) for x in a); LOG.append(s); print(s, file=sys.stderr)

def http(url, data=None, headers=None, timeout=25, tries=2, ua=True):
    h = dict(UA) if ua else {'User-Agent': 'curl/8'}
    h.update(headers or {})
    err = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r: return r.read()
        except Exception as e:
            err = e; time.sleep(2 + 3 * i)
    raise RuntimeError('%s: %s' % (url.split('?')[0], err))
def jget(url, **k): return json.loads(http(url, **k))

def load_old(name):
    try: return json.load(open(os.path.join(OUT, name)))
    except Exception: pass
    try: return jget(PUBLISHED + name, tries=1)
    except Exception: return None

def safe(name, fn, old=None):
    """Run one section; on failure keep the last good section (marked stale) or return an error stub."""
    try:
        v = fn(); v.setdefault('ok', True); return v
    except Exception as e:
        log('FAIL', name, repr(e)[:300])
        if old and old.get(name) and old[name].get('ok'):
            o = dict(old[name]); o['stale'] = True; o['stale_reason'] = 'latest fetch failed: %s' % str(e)[:160]; return o
        return {'ok': False, 'reason': 'fetch failed: %s' % str(e)[:200]}

def rnd(x, p=2): return None if x is None else round(x, p)

# ---------------------------------------------------------------- FRED (keyless csv, or API with key)
def fred_series(sid, start=None):
    """[(date 'YYYY-MM-DD', float)] oldest first. API when FRED_API_KEY is set, keyless fredgraph.csv otherwise."""
    if FRED_KEY:
        try:
            q = {'series_id': sid, 'api_key': FRED_KEY, 'file_type': 'json'}
            if start: q['observation_start'] = start
            d = jget('https://api.stlouisfed.org/fred/series/observations?' + urllib.parse.urlencode(q))
            out = [(o['date'], float(o['value'])) for o in d['observations'] if o['value'] not in ('.', '')]
            if out: return out, 'FRED API'
        except Exception as e:
            log('FRED API fallback to csv', sid, str(e)[:120])
    u = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id=' + sid + ('&cosd=' + start if start else '')
    rows = list(csv.reader(io.StringIO(http(u, ua=False, timeout=40).decode())))
    out = []
    for r in rows[1:]:
        try: out.append((r[0], float(r[1])))
        except Exception: pass
    if not out: raise ValueError('FRED %s: no rows' % sid)
    return out, 'FRED (fredgraph.csv)'

def fred_release_dates(rid, years):
    """Scheduled release dates (YYYY-MM-DD) for a FRED release id. API with key, else the FRED calendar page."""
    if FRED_KEY:
        try:
            q = {'release_id': rid, 'api_key': FRED_KEY, 'file_type': 'json', 'include_release_dates_with_no_data': 'true',
                 'realtime_start': '%d-01-01' % years[0], 'realtime_end': '%d-12-31' % years[-1], 'limit': 1000, 'sort_order': 'asc'}
            d = jget('https://api.stlouisfed.org/fred/release/dates?' + urllib.parse.urlencode(q))
            ds = sorted({x['date'] for x in d['release_dates']})
            if ds: return ds, 'FRED API release/dates (release %d)' % rid
        except Exception as e:
            log('FRED release API fallback', rid, str(e)[:120])
    ds = set()
    for y in years:
        h = http('https://fred.stlouisfed.org/releases/calendar?rid=%d&y=%d&view=year' % (rid, y), ua=False, timeout=40).decode('utf-8', 'replace')
        for m in re.finditer(r'(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}), (\d{4})', h):
            d = dt.datetime.strptime('%s %s %s' % m.groups(), '%B %d %Y').date()
            if d.year == y: ds.add(d.isoformat())
    return sorted(ds), 'FRED release calendar (fred.stlouisfed.org/releases/calendar?rid=%d)' % rid

# ---------------------------------------------------------------- Binance daily BTC + RSI divergence
def wilder_rsi(closes, n=14):
    rsi = [None] * len(closes)
    if len(closes) <= n: return rsi
    g = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    l = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag = sum(g[:n]) / n; al = sum(l[:n]) / n
    def val(ag, al): return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    rsi[n] = val(ag, al)
    for i in range(n + 1, len(closes)):
        ag = (ag * (n - 1) + g[i - 1]) / n; al = (al * (n - 1) + l[i - 1]) / n
        rsi[i] = val(ag, al)
    return rsi

DIV_BANDS = [  # (min score, label, meaning) - score is -100..+100
    (60, 'Strong bullish divergence', 'Price made a lower low but momentum (RSI) made a clearly higher low. Sellers are running out of force; historically a common bottoming signal. Wait for price confirmation (a higher low or reclaim) before acting.'),
    (20, 'Bullish divergence', 'Price made a lower low while RSI made a higher low. Downside momentum is fading; a bounce is more likely than usual, but it is an early warning, not a buy signal on its own.'),
    (-19, 'No clear divergence', 'Price and momentum agree. No divergence signal; follow the trend and other indicators.'),
    (-59, 'Bearish divergence', 'Price made a higher high while RSI made a lower high. Upside momentum is fading; a pullback is more likely than usual. Consider tightening stops rather than adding.'),
    (-100, 'Strong bearish divergence', 'Price made a higher high but RSI made a clearly lower high. Buyers are exhausted; historically a common topping signal. Consider taking profit or hedging, and wait for confirmation.'),
]
def div_label(s):
    for lo, lab, mean in DIV_BANDS:
        if s >= lo: return lab, mean
    return DIV_BANDS[-1][1], DIV_BANDS[-1][2]

def divergence():
    k = jget('https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=400')
    # drop the still-open daily candle so every bar is final
    now_ms = int(NOW.timestamp() * 1000)
    bars = [b for b in k if int(b[6]) < now_ms]
    t = [int(b[0]) // 1000 for b in bars]; hi = [float(b[2]) for b in bars]; lo = [float(b[3]) for b in bars]; cl = [float(b[4]) for b in bars]
    rsi = wilder_rsi(cl)
    L, R = 5, 3  # pivot needs 5 bars before and 3 after (so a pivot is confirmed 3 days later)
    n = len(bars)
    def piv(arr, cmp):
        out = []
        for i in range(max(L, 15), n - R):
            w = arr[i - L:i + R + 1]
            if arr[i] == cmp(w): out.append(i)
        return out
    pl, ph = piv(lo, min), piv(hi, max)
    def pair(ps, kind):
        """latest two pivots no more than 60 bars apart, latest one within 20 bars of the last closed bar"""
        if len(ps) < 2: return None
        b = ps[-1]
        if n - 1 - b > 20: return None
        for a in reversed(ps[:-1]):
            if b - a < 5: continue
            if b - a > 60: break
            pa, pb = (lo[a], lo[b]) if kind == 'bull' else (hi[a], hi[b])
            ra, rb = rsi[a], rsi[b]
            if None in (ra, rb): return None
            if kind == 'bull' and pb < pa and rb > ra: return a, b, pa, pb, ra, rb
            if kind == 'bear' and pb > pa and rb < ra: return a, b, pa, pb, ra, rb
            return None
        return None
    def strength(p, kind):
        a, b, pa, pb, ra, rb = p
        gap = abs(rb - ra)
        extreme = (ra < 35) if kind == 'bull' else (ra > 65)
        return min(100, round(gap * 6 + (20 if extreme else 0)))
    def describe(p, kind, developing=False):
        a, b, pa, pb, ra, rb = p
        day = lambda i: dt.datetime.fromtimestamp(t[i], UTC).date().isoformat()
        return {'kind': kind, 'developing': developing, 'from': day(a), 'to': day(b), 'price_from': rnd(pa), 'price_to': rnd(pb),
                'rsi_from': rnd(ra, 1), 'rsi_to': rnd(rb, 1), 'strength': strength(p, kind) // (2 if developing else 1)}
    sig = []
    pb_, pr_ = pair(pl, 'bull'), pair(ph, 'bear')
    if pb_: sig.append(describe(pb_, 'bull'))
    if pr_: sig.append(describe(pr_, 'bear'))
    # developing (unconfirmed): the last closed bar vs the latest confirmed pivot, counted at half weight
    i = n - 1
    if pl and rsi[i] is not None and 0 < i - pl[-1] <= 30 and lo[i] < lo[pl[-1]] and rsi[i] > rsi[pl[-1]] and not pb_:
        sig.append(describe((pl[-1], i, lo[pl[-1]], lo[i], rsi[pl[-1]], rsi[i]), 'bull', True))
    if ph and rsi[i] is not None and 0 < i - ph[-1] <= 30 and hi[i] > hi[ph[-1]] and rsi[i] < rsi[ph[-1]] and not pr_:
        sig.append(describe((ph[-1], i, hi[ph[-1]], hi[i], rsi[ph[-1]], rsi[i]), 'bear', True))
    score = sum(s['strength'] * (1 if s['kind'] == 'bull' else -1) for s in sig)
    score = max(-100, min(100, score))
    lab, mean = div_label(score)
    spark = [[t[j], rnd(cl[j]), rnd(rsi[j], 1)] for j in range(max(0, n - 120), n)]
    return {'score': score, 'label': lab, 'meaning': mean, 'signals': sig, 'rsi14': rnd(rsi[-1], 1), 'close': rnd(cl[-1]),
            'last_bar': dt.datetime.fromtimestamp(t[-1], UTC).date().isoformat(), 'bars': n, 'tf': '1D',
            'bands': [{'min': lo_, 'label': l_, 'meaning': m_} for lo_, l_, m_ in DIV_BANDS],
            'method': 'BTCUSDT daily closed candles from Binance. RSI 14 (Wilder). Swing lows/highs need 5 bars before and 3 after. '
                      'Bullish = price lower low + RSI higher low; bearish = price higher high + RSI lower high; pivots 5-60 bars apart, the latest within 20 bars. '
                      'Strength = RSI gap x 6, +20 when the first pivot is oversold (<35) or overbought (>65), capped at 100. '
                      'An unconfirmed (developing) divergence on the last closed bar counts half. Score = bullish minus bearish, -100..+100.',
            'spark': spark, 'source': 'Binance spot BTCUSDT 1D (data-api.binance.vision)', 'as_of': iso()}

# ---------------------------------------------------------------- Fear & Greed
def fear_greed():
    d = jget('https://api.alternative.me/fng/?limit=0')['data']
    pts = sorted(((int(x['timestamp']), int(x['value']), x['value_classification']) for x in d))
    bands = {}
    for _, v, c in pts:
        b = bands.setdefault(c, [v, v]); b[0] = min(b[0], v); b[1] = max(b[1], v)
    last = pts[-1]
    vals = [v for _, v, _ in pts]
    def avg(k): return rnd(sum(vals[-k:]) / k, 1) if len(vals) >= k else None
    yr = [p for p in pts if p[0] >= last[0] - 365 * 86400]
    return {'value': last[1], 'class': last[2], 'date': dt.datetime.fromtimestamp(last[0], UTC).date().isoformat(),
            'avg_7d': avg(7), 'avg_30d': avg(30), 'prev_day': vals[-2] if len(vals) > 1 else None,
            'min_1y': min(p[1] for p in yr), 'max_1y': max(p[1] for p in yr),
            'history_30d': [[p[0], p[1]] for p in pts[-30:]],
            'bands_observed': sorted([{'class': c, 'min': b[0], 'max': b[1]} for c, b in bands.items()], key=lambda x: x['min']),
            'source': 'alternative.me Crypto Fear & Greed Index (api.alternative.me/fng)', 'as_of': iso()}

# ---------------------------------------------------------------- Market Sentiment AI (card on /chart/trend/)
def _sub(name, fn, old):
    """One metric of the sentiment card; on failure keep the last good value (stale) or null with a reason."""
    try:
        v = fn(); v['ok'] = True; return v
    except Exception as e:
        log('FAIL sentiment.' + name, repr(e)[:300])
        o = (old or {}).get(name) or {}
        if o.get('ok'):
            o = dict(o); o['stale'] = True; o['stale_reason'] = 'latest fetch failed: %s' % str(e)[:160]; return o
        return {'ok': False, 'value': None, 'reason': 'fetch failed: %s' % str(e)[:200]}

def tradfi_fng():
    d = jget('https://production.dataviz.cnn.io/index/fearandgreed/graphdata',
             headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36',
                      'Accept': 'application/json', 'Referer': 'https://www.cnn.com/markets/fear-and-greed'})['fear_and_greed']
    s = float(d['score'])
    return {'value': int(round(s)), 'score': rnd(s, 2), 'class': str(d['rating']).title(), 'prev_close': rnd(d.get('previous_close'), 1),
            'prev_1w': rnd(d.get('previous_1_week'), 1), 'date': str(d.get('timestamp', ''))[:10],
            'source': 'CNN Fear & Greed Index (production.dataviz.cnn.io)', 'as_of': iso()}

def funding_rate():
    try:
        x = jget('https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP')['data'][0]
        return {'value': rnd(float(x['fundingRate']) * 100, 5), 'interval_h': 8, 'next_funding': iso(dt.datetime.fromtimestamp(int(x['fundingTime']) / 1000, UTC)),
                'source': 'OKX BTC-USDT-SWAP funding rate, current 8h period (okx.com/api/v5/public/funding-rate)', 'as_of': iso()}
    except Exception as e:
        log('okx funding failed, trying Hyperliquid', repr(e)[:200])
    m, c = json.loads(http('https://api.hyperliquid.xyz/info', data=b'{"type":"metaAndAssetCtxs"}', headers={'Content-Type': 'application/json'}))
    i = [u['name'] for u in m['universe']].index('BTC')
    return {'value': rnd(float(c[i]['funding']) * 8 * 100, 5), 'interval_h': 8, 'note': 'Hyperliquid hourly rate x 8 (8h-equivalent)',
            'source': 'Hyperliquid BTC perp funding (api.hyperliquid.xyz metaAndAssetCtxs)', 'as_of': iso()}

def crypto_global():
    errs = []
    try:
        d = jget('https://api.coingecko.com/api/v3/global')['data']
        return {'btc_dominance': rnd(d['market_cap_percentage']['btc'], 2), 'total_mcap_usd': d['total_market_cap']['usd'],
                'total_mcap_24h_pct': rnd(d['market_cap_change_percentage_24h_usd'], 2), 'source': 'CoinGecko /api/v3/global', 'as_of': iso()}
    except Exception as e: errs.append(str(e)[:120])
    try:
        d = jget('https://api.coinpaprika.com/v1/global')
        return {'btc_dominance': rnd(float(d['bitcoin_dominance_percentage']), 2), 'total_mcap_usd': d['market_cap_usd'],
                'total_mcap_24h_pct': rnd(float(d['market_cap_change_24h']), 2), 'source': 'CoinPaprika /v1/global (CoinGecko unavailable)', 'as_of': iso()}
    except Exception as e: errs.append(str(e)[:120])
    d = jget('https://api.coinlore.net/api/global/')[0]
    if errs: log('crypto_global fallbacks:', errs)
    return {'btc_dominance': rnd(float(d['btc_d']), 2), 'total_mcap_usd': d['total_mcap'], 'total_mcap_24h_pct': rnd(float(d['mcap_change']), 2),
            'source': 'CoinLore /api/global (CoinGecko and CoinPaprika unavailable)', 'as_of': iso()}

def btc_4h():
    """BTC 4H closed candles: RSI 14 (Wilder) and quote volume of the last 6 bars (24h) vs the 6 before. Price = live last trade."""
    try:
        k = jget('https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=4h&limit=300')
        bars = [(int(r[0]) // 1000, float(r[4]), float(r[7]), int(r[6]) // 1000) for r in k]
        src = 'Binance spot BTCUSDT 4H (data-api.binance.vision)'
    except Exception as e:
        log('binance 4h failed, trying OKX', repr(e)[:200])
        k = jget('https://www.okx.com/api/v5/market/candles?instId=BTC-USDT&bar=4H&limit=300')['data'][::-1]
        bars = [(int(r[0]) // 1000, float(r[4]), float(r[7]), int(r[0]) // 1000 + 4 * 3600 - 1) for r in k]
        src = 'OKX spot BTC-USDT 4H (okx.com/api/v5/market/candles)'
    price = bars[-1][1]
    closed = [b for b in bars if b[3] < NOW.timestamp()]
    rsi = wilder_rsi([b[1] for b in closed])[-1]
    rec = sum(b[2] for b in closed[-6:]); pri = sum(b[2] for b in closed[-12:-6])
    return {'price': rnd(price, 2), 'rsi': rnd(rsi, 1), 'rsi_bar': iso(dt.datetime.fromtimestamp(closed[-1][0], UTC)),
            'chg_24h_pct': rnd((closed[-1][1] / closed[-7][1] - 1) * 100, 2) if len(closed) > 7 else None,
            'vol_recent_usd': rnd(rec, 0), 'vol_prior_usd': rnd(pri, 0), 'volume_trend_pct': rnd((rec / pri - 1) * 100, 1) if pri else None,
            'vol_window': 'last 6 closed 4H bars (24h) vs the 6 before', 'source': src, 'as_of': iso()}

def sentiment(trend, old):
    o = (old or {}).get('sentiment') or {}
    s = {'tradfi_fg': _sub('tradfi_fg', tradfi_fng, o), 'funding': _sub('funding', funding_rate, o),
         'global': _sub('global', crypto_global, o), 'btc_4h': _sub('btc_4h', btc_4h, o)}
    fg = trend.get('fear_greed') or {}
    s['crypto_fg'] = {'ok': bool(fg.get('ok')), 'value': fg.get('value'), 'class': fg.get('class'), 'date': fg.get('date'), 'source': fg.get('source')}
    s['summary'] = sentiment_summary(s)
    s['as_of'] = iso()
    if not any(v.get('ok') for k, v in s.items() if isinstance(v, dict) and k != 'summary'): raise RuntimeError('every sentiment source failed')
    return s

def sentiment_summary(s):
    """Plain rule-based read of the numbers (no model call); the page shows it as the terminal line."""
    b, f, c, t, g = s['btc_4h'], s['funding'], s['crypto_fg'], s['tradfi_fg'], s['global']
    parts, score = [], 0
    if b.get('ok') and b.get('price'): parts.append('BTC trading at $%s.' % format(int(round(b['price'])), ','))
    if f.get('ok') and f.get('value') is not None:
        fr = f['value']
        side = 'longs paying shorts' if fr > 0 else 'shorts paying longs' if fr < 0 else 'flat'
        heat = ' (crowded longs)' if fr >= 0.03 else ' (heavy shorting)' if fr <= -0.01 else ''
        parts.append('Funding %+.4f%%, %s%s.' % (fr, side, heat))
        score += -1 if fr >= 0.03 else 1 if fr <= -0.01 else 0
    if c.get('ok') and c.get('value') is not None:
        x = 'Crypto Fear/Greed %d (%s)' % (c['value'], c['class'])
        if t.get('ok') and t.get('value') is not None: x += ', TradFi %d (%s)' % (t['value'], t['class'])
        parts.append(x + '.')
        score += 1 if c['value'] <= 20 else -1 if c['value'] >= 80 else 0
    if b.get('ok') and b.get('rsi') is not None:
        r = b['rsi']
        z = 'overbought' if r >= 70 else 'oversold' if r <= 30 else 'bullish momentum' if r >= 55 else 'bearish momentum' if r <= 45 else 'neutral momentum'
        parts.append('4H RSI %.1f, %s.' % (r, z))
        score += 1 if r >= 55 and r < 70 else -1 if r > 30 and r <= 45 else 0
    if b.get('ok') and b.get('volume_trend_pct') is not None:
        v = b['volume_trend_pct']
        parts.append('Volume %+d%% vs the prior 24h%s.' % (round(v), ', participation fading' if v <= -10 else ', participation rising' if v >= 10 else ''))
    if g.get('ok') and g.get('total_mcap_24h_pct') is not None:
        m = g['total_mcap_24h_pct']; score += 1 if m >= 1 else -1 if m <= -1 else 0
    bias = 'Bullish' if score >= 2 else 'Bearish' if score <= -2 else 'Lean bullish' if score == 1 else 'Lean bearish' if score == -1 else 'Neutral'
    if parts: parts.append('Bias: %s.' % bias)
    return {'text': ' '.join(parts), 'bias': bias, 'score': score,
            'method': 'Rule-based from the numbers above: +1 each for extreme crypto fear (<=20), heavy shorting (funding <=-0.01%), 4H RSI 55-70, total market cap >=+1% 24h; -1 each for the opposites (greed >=80, funding >=0.03%, RSI 30-45, mcap <=-1%). Not investment advice.'}

# ---------------------------------------------------------------- Halving cycle
HALVING_HEIGHTS = [210000, 420000, 630000, 840000]
def halving(old):
    prev = (old or {}).get('halving') or {}
    known = {h['height']: h for h in prev.get('halvings', []) if h.get('date')}
    hv = []
    for ht in HALVING_HEIGHTS:
        if ht in known: hv.append(known[ht]); continue
        hsh = http('https://mempool.space/api/block-height/%d' % ht).decode().strip()
        b = jget('https://mempool.space/api/block/' + hsh)
        hv.append({'height': ht, 'ts': b['timestamp'], 'date': dt.datetime.fromtimestamp(b['timestamp'], UTC).date().isoformat()})
    tip = int(http('https://mempool.space/api/blocks/tip/height').decode().strip())
    da = jget('https://mempool.space/api/v1/difficulty-adjustment')
    avg_ms = da.get('timeAvg')  # mempool.space average block time this difficulty epoch (ms)
    nxt = (tip // 210000 + 1) * 210000
    left = nxt - tip
    est = None
    if avg_ms:
        secs = left * avg_ms / 1000
        est = {'date': (NOW + dt.timedelta(seconds=secs)).date().isoformat(), 'days': rnd(secs / 86400, 0), 'avg_block_min': rnd(avg_ms / 60000, 2)}
    secs10 = left * 600
    last = hv[-1]
    since = (NOW.date() - dt.date.fromisoformat(last['date'])).days
    # price history (daily average) for cycle statistics
    pr = jget('https://api.blockchain.info/charts/market-price?timespan=all&format=json&sampled=false', timeout=40)['values']
    px = [(dt.datetime.fromtimestamp(v['x'], UTC).date(), float(v['y'])) for v in pr if v['y'] > 0]
    px.sort()
    cycles = []
    for i, h in enumerate(hv):
        hd = dt.date.fromisoformat(h['date'])
        end = dt.date.fromisoformat(hv[i + 1]['date']) if i + 1 < len(hv) else None
        before = [p for p in px if p[0] < hd]
        during = [p for p in px if p[0] >= hd and (end is None or p[0] < end)]
        if not before or not during: continue
        ath_d, ath = max(before, key=lambda p: p[1])
        first = next((p for p in during if p[1] > ath), None)
        # cycle top = highest daily average after the halving that is followed by a drop of 75%+ before the next halving;
        # bear low = the lowest point after that top. Current cycle (or no 75% drop yet): highest so far / lowest since then, unconfirmed.
        sufmin = [None] * len(during); m = None
        for j in range(len(during) - 1, -1, -1):
            sufmin[j] = during[j] if m is None or during[j][1] < m[1] else m; m = sufmin[j]
        cand = sorted(range(len(during)), key=lambda j: -during[j][1])
        top_j = next((j for j in cand if j + 1 < len(during) and sufmin[j + 1][1] <= during[j][1] * 0.25), None)
        confirmed = top_j is not None and end is not None
        if top_j is None: top_j = cand[0]
        top_d, top = during[top_j]
        low = sufmin[top_j + 1] if top_j + 1 < len(during) else None
        current = end is None
        c = {'halving': h['date'], 'height': h['height'], 'complete': not current,
             'prior_ath': rnd(ath), 'prior_ath_date': ath_d.isoformat(),
             'first_new_ath_date': first[0].isoformat() if first else None, 'days_to_new_ath': (first[0] - hd).days if first else None,
             'top_date': top_d.isoformat(), 'top_price': rnd(top), 'days_to_top': (top_d - hd).days,
             'low_date': low[0].isoformat() if low else None, 'low_price': rnd(low[1]) if low else None, 'days_to_low': (low[0] - hd).days if low else None,
             'top_confirmed': confirmed, 'low_confirmed': confirmed,
             'drawdown_pct': rnd((low[1] / top - 1) * 100, 1) if low else None}
        cycles.append(c)
    done = [c for c in cycles if c['complete']]
    def avg(key):
        v = [c[key] for c in done if c[key] is not None]
        return rnd(sum(v) / len(v), 0) if v else None
    return {'halvings': hv, 'last_halving': last['date'], 'days_since': since, 'tip_height': tip, 'next_height': nxt, 'blocks_left': left,
            'est_next': est, 'est_next_10min': {'date': (NOW + dt.timedelta(seconds=secs10)).date().isoformat(), 'days': rnd(secs10 / 86400, 0)},
            'cycles': cycles, 'avg_complete': {'days_to_new_ath': avg('days_to_new_ath'), 'days_to_top': avg('days_to_top'), 'days_to_low': avg('days_to_low'), 'n': len(done)},
            'price_last': rnd(px[-1][1]) if px else None, 'price_last_date': px[-1][0].isoformat() if px else None,
            'definitions': {
                'days_since': 'Days since the last halving (block %d).' % last['height'],
                'first_new_ath': 'First day after the halving whose daily average price is above the highest daily average before the halving.',
                'top': 'Cycle top: the highest daily average price after the halving that was followed by a drop of 75% or more before the next halving (current cycle: highest so far, not confirmed).',
                'low': 'Bear-market low: the lowest daily average price after that top, before the next halving (current cycle: lowest since the top so far, not confirmed).',
                'est_next': 'Blocks left to the next halving x mempool.space\'s average block time this difficulty epoch; the 10-minute figure assumes the target block time.'},
            'source': 'Block heights and times: mempool.space. Prices: Blockchain.com market-price (daily average across major exchanges).', 'as_of': iso()}

# ---------------------------------------------------------------- VIX (from this repo's own snapshot)
def vix():
    d = json.load(open(os.path.join(OUT, 'VIX.json')))
    m = d.get('meta') or {}
    D = (d.get('iv') or {}).get('D') or []
    prev = D[-2][4] if len(D) > 1 else None
    return {'value': m.get('price'), 'prev_close': prev, 'mtime': m.get('mtime'), 'fetched': d.get('fetched'),
            'source': 'Yahoo Finance ^VIX (chart-data snapshot)', 'as_of': iso(dt.datetime.fromtimestamp(d.get('fetched') or 0, UTC))}

# ---------------------------------------------------------------- Treasury yields
TNS = {'a': 'http://www.w3.org/2005/Atom', 'm': 'http://schemas.microsoft.com/ado/2007/08/dataservices/metadata', 'd': 'http://schemas.microsoft.com/ado/2007/08/dataservices'}
def treasury_month(ym):
    x = http('https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month=' + ym)
    root = ET.fromstring(x); rows = []
    for p in root.iter('{%s}properties' % TNS['m']):
        g = lambda k: (p.find('d:' + k, TNS).text if p.find('d:' + k, TNS) is not None else None)
        try:
            rows.append({'date': g('NEW_DATE')[:10], 'y3m': float(g('BC_3MONTH')), 'y2': float(g('BC_2YEAR')), 'y10': float(g('BC_10YEAR')), 'y30': float(g('BC_30YEAR'))})
        except Exception: pass
    return rows
def yields_fred():
    start = (NOW.date() - dt.timedelta(days=75)).isoformat()
    cols = {}
    for k, sid in (('y3m', 'DGS3MO'), ('y2', 'DGS2'), ('y10', 'DGS10'), ('y30', 'DGS30')):
        for d, v in fred_series(sid, start)[0]: cols.setdefault(d, {})[k] = v
    return [dict(date=d, **v) for d, v in sorted(cols.items()) if len(v) == 4]

def yields():
    try: return yields_from(treasury_rows(), 'U.S. Treasury Daily Par Yield Curve Rates (home.treasury.gov XML)')
    except Exception as e:
        log('Treasury failed, FRED backup', e)
        return yields_from(yields_fred(), 'FRED DGS3MO/DGS2/DGS10/DGS30 (Treasury constant-maturity, backup source)')

def treasury_rows():
    rows = []
    d = NOW.date().replace(day=1)
    for k in range(3):  # this month + two before (for 1-month change)
        m = (d.year * 12 + d.month - 1 - k)
        rows += treasury_month('%04d%02d' % (m // 12, m % 12 + 1))
    rows.sort(key=lambda r: r['date'])
    if not rows: raise ValueError('no Treasury rows')
    return rows

def yields_from(rows, src):
    if not rows: raise ValueError('no yield rows')
    last, prev = rows[-1], rows[-2] if len(rows) > 1 else None
    ld = dt.date.fromisoformat(last['date'])
    m1 = next((r for r in reversed(rows) if dt.date.fromisoformat(r['date']) <= ld - dt.timedelta(days=30)), None)
    def ch(a, b): return None if b is None else rnd(a - b, 2)
    out = {'date': last['date'], 'source': src, 'as_of': iso(), 'tenors': {}}
    for k, lab in (('y3m', '3M'), ('y2', '2Y'), ('y10', '10Y'), ('y30', '30Y')):
        out['tenors'][lab] = {'value': last[k], 'ch_1d': ch(last[k], prev and prev[k]), 'ch_1m': ch(last[k], m1 and m1[k])}
    out['spread_10y_2y'] = rnd(last['y10'] - last['y2'], 2)
    out['spread_10y_3m'] = rnd(last['y10'] - last['y3m'], 2)
    out['history'] = [[r['date'], r['y2'], r['y10'], r['y30']] for r in rows[-45:]]
    return out

# ---------------------------------------------------------------- Liquidity
def liquidity():
    out = {'as_of': iso()}
    try:
        s = jget('https://stablecoins.llama.fi/stablecoincharts/all', timeout=40)
        pts = [(int(x['date']), float((x.get('totalCirculatingUSD') or {}).get('peggedUSD') or 0)) for x in s]
        pts = [p for p in pts if p[1] > 0]; pts.sort()
        last = pts[-1]
        def ago(days):
            tgt = last[0] - days * 86400
            c = [p for p in pts if p[0] <= tgt]
            return c[-1][1] if c else None
        def pct(a, b): return None if not b else rnd((a - b) / b * 100, 2)
        out['stablecoins'] = {'total_usd': round(last[1]), 'date': dt.datetime.fromtimestamp(last[0], UTC).date().isoformat(),
                              'ch_7d_usd': round(last[1] - ago(7)) if ago(7) else None, 'ch_7d_pct': pct(last[1], ago(7)),
                              'ch_30d_usd': round(last[1] - ago(30)) if ago(30) else None, 'ch_30d_pct': pct(last[1], ago(30)),
                              'history_90d': [[p[0], round(p[1])] for p in pts[-90:]],
                              'source': 'DefiLlama stablecoins (total USD-pegged supply)', 'ok': True}
    except Exception as e:
        log('FAIL stablecoins', e); out['stablecoins'] = {'ok': False, 'reason': 'fetch failed: %s' % str(e)[:160]}
    try:
        start = (NOW.date() - dt.timedelta(days=400)).isoformat()
        w, src = fred_series('WALCL', start)
        last = w[-1]; prev = w[-2] if len(w) > 1 else None
        y4 = [p for p in w if p[0] <= (dt.date.fromisoformat(last[0]) - dt.timedelta(days=28)).isoformat()]
        y52 = [p for p in w if p[0] <= (dt.date.fromisoformat(last[0]) - dt.timedelta(days=364)).isoformat()]
        out['fed_balance_sheet'] = {'value_musd': last[1], 'date': last[0], 'ch_1w_musd': rnd(last[1] - prev[1], 0) if prev else None,
                                    'ch_4w_musd': rnd(last[1] - y4[-1][1], 0) if y4 else None, 'ch_52w_musd': rnd(last[1] - y52[-1][1], 0) if y52 else None,
                                    'history': [[p[0], p[1]] for p in w[-26:]],
                                    'source': src + ': WALCL, Fed total assets, weekly (Wednesday), millions of US$', 'ok': True}
    except Exception as e:
        log('FAIL WALCL', e); out['fed_balance_sheet'] = {'ok': False, 'reason': 'fetch failed: %s' % str(e)[:160]}
    if not out['stablecoins'].get('ok') and not out['fed_balance_sheet'].get('ok'): raise ValueError('no liquidity data')
    return out

# ---------------------------------------------------------------- Exchange flows (CoinMetrics community, flash)
def flows():
    start = (NOW.date() - dt.timedelta(days=45)).isoformat()
    u = ('https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=FlowInExNtv,FlowOutExNtv,FlowInExUSD,FlowOutExUSD,SplyExNtv'
         '&frequency=1d&page_size=100&start_time=' + start)
    d = jget(u)['data']
    days = []
    for r in d:
        f = lambda k: float(r[k]) if r.get(k) not in (None, '') else None
        i_, o_, iu, ou = f('FlowInExNtv'), f('FlowOutExNtv'), f('FlowInExUSD'), f('FlowOutExUSD')
        days.append({'date': r['time'][:10], 'in_btc': rnd(i_, 1), 'out_btc': rnd(o_, 1), 'net_btc': rnd(i_ - o_, 1) if None not in (i_, o_) else None,
                     'in_usd': round(iu) if iu is not None else None, 'out_usd': round(ou) if ou is not None else None,
                     'net_usd': round(iu - ou) if None not in (iu, ou) else None, 'exch_supply_btc': rnd(f('SplyExNtv'), 0),
                     'status': r.get('FlowInExNtv-status') or r.get('FlowInExUSD-status')})
    days = [x for x in days if x['net_btc'] is not None]
    if not days: raise ValueError('no flow rows')
    last7 = days[-7:]
    s7 = sum(x['net_btc'] for x in last7); s7u = sum(x['net_usd'] or 0 for x in last7)
    sup = [x for x in days if x['exch_supply_btc'] is not None]
    return {'last': days[-1], 'net_7d_btc': rnd(s7, 1), 'net_7d_usd': round(s7u), 'days': days[-30:],
            'exch_supply_btc': sup[-1]['exch_supply_btc'] if sup else None,
            'exch_supply_ch_30d_btc': rnd(sup[-1]['exch_supply_btc'] - sup[-31]['exch_supply_btc'], 0) if len(sup) > 30 else None,
            'source': 'Coin Metrics Community API (FlowInEx/FlowOutEx, SplyEx). "flash" = preliminary figures that Coin Metrics may revise.',
            'as_of': iso()}

# ================================================================ EVENTS
MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']
def fomc_meetings():
    h = http('https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm', timeout=40).decode('utf-8', 'replace')
    txt = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', h))
    out = []
    parts = re.split(r'(\d{4}) FOMC Meetings', txt)
    for i in range(1, len(parts) - 1, 2):
        y = int(parts[i]); body = parts[i + 1]
        for m in re.finditer(r'\b(%s)(?:/(%s))? (\d{1,2})-(\d{1,2})(\*)?(?!\d|,? \d{4})' % ('|'.join(MONTHS), '|'.join(MONTHS)), body):
            m1, m2, d1, d2, sep = m.groups()
            mon = MONTHS.index(m2 or m1) + 1
            try: day2 = dt.date(y, mon, int(d2))
            except ValueError: continue
            out.append({'date': day2.isoformat(), 'label': m.group(0).rstrip('*'), 'sep': bool(sep)})
    seen = set(); res = []
    for o in sorted(out, key=lambda o: o['date']):
        if o['date'] not in seen: seen.add(o['date']); res.append(o)
    if len(res) < 8: raise ValueError('Fed calendar parse found only %d meetings' % len(res))
    return res

def frac(x):
    x = x.strip(); m = re.match(r'^(\d+)(?:-(\d)/(\d))?$', x)
    if not m: raise ValueError(x)
    return int(m.group(1)) + (int(m.group(2)) / int(m.group(3)) if m.group(2) else 0)
def fomc_press(day):
    """Target range from the FOMC statement (monetaryYYYYMMDDa.htm), e.g. 'at 4 to 4-1/4 percent'."""
    u = 'https://www.federalreserve.gov/newsevents/pressreleases/monetary%sa.htm' % day.replace('-', '')
    try: t = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', http(u, timeout=30).decode('utf-8', 'replace')))
    except Exception as e:
        log('FOMC statement', e); return None
    m = re.search(r'target range for the federal funds rate[^.]*?\b(?:at|to) ([\d\-/]+) to ([\d\-/]+) percent', t)
    if not m: return None
    try: return (frac(m.group(1)), frac(m.group(2))), u
    except Exception: return None

def poly(query, title_re):
    """Leading outcomes of the soonest-ending active Polymarket event whose title matches."""
    d = jget('https://gamma-api.polymarket.com/public-search?' + urllib.parse.urlencode({'q': query, 'events_status': 'active', 'limit_per_type': 20}))
    evs = [e for e in d.get('events', []) if re.search(title_re, e.get('title', ''), re.I) and not e.get('closed') and (e.get('endDate') or '') > iso()]
    if not evs: return {'status': 'no market', 'query': query, 'as_of': iso()}
    ev = sorted(evs, key=lambda e: e['endDate'])[0]
    full = jget('https://gamma-api.polymarket.com/events?slug=' + urllib.parse.quote(ev['slug']))
    ev = full[0] if full else ev
    outs = []
    for m in ev.get('markets', []):
        if m.get('closed'): continue
        try: p = float(json.loads(m['outcomePrices'])[0])
        except Exception: continue
        outs.append({'label': m.get('groupItemTitle') or m.get('question'), 'odds': round(p, 4)})
    outs.sort(key=lambda o: -o['odds'])
    if not outs: return {'status': 'no market', 'query': query, 'as_of': iso()}
    return {'status': 'ok', 'title': ev.get('title'), 'market_url': 'https://polymarket.com/event/' + ev['slug'], 'end': ev.get('endDate'),
            'volume_usd': rnd(float(ev.get('volume') or 0), 0), 'outcome': outs[0]['label'], 'odds': outs[0]['odds'], 'outcomes': outs,
            'as_of': iso(), 'source': 'gamma-api.polymarket.com (Yes price = implied probability)'}

def bls(series):
    body = json.dumps({'seriesid': series}).encode()
    d = jget('https://api.bls.gov/publicAPI/v1/timeseries/data/', data=body, headers={'Content-Type': 'application/json'}, ua=False)
    if d.get('status') != 'REQUEST_SUCCEEDED': raise ValueError('BLS: %s %s' % (d.get('status'), d.get('message')))
    out = {}
    for s in d['Results']['series']:
        pts = {}
        for x in s['data']:
            if not x['period'].startswith('M') or x['period'] == 'M13': continue
            try: pts['%s-%s' % (x['year'], x['period'][1:])] = (float(x['value']), any('prelim' in (f.get('text') or '').lower() for f in x.get('footnotes', [])))
            except ValueError: pass
        out[s['seriesID']] = pts
    if not any(out.values()): raise ValueError('BLS returned no data')
    return out, 'BLS Public Data API v1'

FRED_EQUIV = {'CUSR0000SA0': 'CPIAUCSL', 'CUUR0000SA0': 'CPIAUCNS', 'WPSFD4': 'PPIFIS', 'WPUFD4': 'PPIFID', 'CES0000000001': 'PAYEMS', 'LNS14000000': 'UNRATE'}
def fred_macro():
    data = {}
    for s, f in FRED_EQUIV.items():
        rows, _ = fred_series(f, (NOW.date() - dt.timedelta(days=800)).isoformat())
        data[s] = {r[0][:7]: [r[1], None] for r in rows}
    return data

def macro_series(old_cache):
    """With FRED_API_KEY: FRED API every run (same BLS figures, no daily cap). Without it: BLS v1 (~25 queries/day per IP),
    refreshed at most every 3 h or right after a scheduled release, with keyless FRED as the fallback."""
    if FRED_KEY:
        try: return fred_macro(), 'FRED API (BLS series: CPIAUCSL, CPIAUCNS, PPIFIS, PPIFID, PAYEMS, UNRATE)', int(NOW.timestamp())
        except Exception as e: log('FRED macro failed, trying BLS', e)
    ser = list(FRED_EQUIV)
    oc = old_cache or {}
    age = NOW.timestamp() - (oc.get('fetched') or 0)
    due = age > 3 * 3600 or any(oc.get('fetched', 0) < r <= NOW.timestamp() for r in oc.get('release_ts', []))
    if oc.get('data') and not due: return oc['data'], oc['src'], oc['fetched']
    try:
        data, src = bls(ser)
        return {k: {p: list(v) for p, v in d.items()} for k, d in data.items()}, src, int(NOW.timestamp())
    except Exception as e:
        log('BLS failed, trying FRED', e)
    data = {}
    for s, f in FRED_EQUIV.items():
        try:
            rows, _ = fred_series(f, (NOW.date() - dt.timedelta(days=800)).isoformat())
            data[s] = {r[0][:7]: [r[1], None] for r in rows}
        except Exception as e:
            log('FRED', f, e)
    if not data:
        if oc.get('data'): return oc['data'], oc['src'] + ' (cached; refresh failed)', oc['fetched']
        raise ValueError('no BLS or FRED data')
    return data, 'FRED (fredgraph.csv)', int(NOW.timestamp())

def ym_add(ym, k):
    y, m = map(int, ym.split('-')); n = y * 12 + m - 1 + k
    return '%04d-%02d' % (n // 12, n % 12 + 1)
def ym_name(ym): y, m = map(int, ym.split('-')); return '%s %d' % (MONTHS[m - 1][:3], y)
def pct(a, b): return None if a is None or b is None or b == 0 else (a / b - 1) * 100
def fmt_signed(v, p=1, unit='%'): return None if v is None else ('%+.*f%s' % (p, v, unit))

def stat_block(kind, data, ym):
    """Headline numbers for one reference month. Returns (dict, text)."""
    g = lambda s, k: (data.get(s, {}).get(k) or [None])[0]
    if kind == 'CPI':
        mom = pct(g('CUSR0000SA0', ym), g('CUSR0000SA0', ym_add(ym, -1)))
        yoy = pct(g('CUUR0000SA0', ym), g('CUUR0000SA0', ym_add(ym, -12)))
        v = {'mom_pct': rnd(mom, 1), 'yoy_pct': rnd(yoy, 1)}
        parts = [fmt_signed(v['mom_pct']) and fmt_signed(v['mom_pct']) + ' m/m', fmt_signed(v['yoy_pct']) and fmt_signed(v['yoy_pct']) + ' y/y']
    elif kind == 'PPI':
        mom = pct(g('WPSFD4', ym), g('WPSFD4', ym_add(ym, -1)))
        yoy = pct(g('WPUFD4', ym), g('WPUFD4', ym_add(ym, -12)))
        v = {'mom_pct': rnd(mom, 1), 'yoy_pct': rnd(yoy, 1)}
        parts = [fmt_signed(v['mom_pct']) and fmt_signed(v['mom_pct']) + ' m/m', fmt_signed(v['yoy_pct']) and fmt_signed(v['yoy_pct']) + ' y/y']
    else:  # NFP
        a, b = g('CES0000000001', ym), g('CES0000000001', ym_add(ym, -1))
        ch = None if None in (a, b) else round(a - b)
        ur = g('LNS14000000', ym)
        v = {'change_k': ch, 'unemployment_pct': ur}
        parts = [None if ch is None else '%+dk jobs' % ch, None if ur is None else 'unemployment %.1f%%' % ur]
    txt = ', '.join(p for p in parts if p) or None
    return v, txt

def events(old):
    today = NOW.date()
    out = {'generated': iso(), 'events': [], 'notes': []}
    oc = (old or {}).get('_cache', {})
    # FOMC
    try:
        meet = fomc_meetings()
        past = [m for m in meet if m['date'] < today.isoformat() or (m['date'] == today.isoformat() and NOW.hour >= 19)]
        fut = [m for m in meet if m not in past]
        lo, src = fred_series('DFEDTARL', (today - dt.timedelta(days=500)).isoformat())
        hi, _ = fred_series('DFEDTARU', (today - dt.timedelta(days=500)).isoformat())
        rng = {d: [v] for d, v in lo}
        for d, v in hi:
            if d in rng: rng[d].append(v)
        rng = sorted((d, v) for d, v in rng.items() if len(v) == 2)
        def at(day):
            c = [r for r in rng if r[0] <= day]
            return c[-1] if c else None
        last = past[-1] if past else None
        ev = {'id': 'fomc', 'type': 'FOMC', 'name': 'FOMC rate decision', 'units': 'fed funds target range',
              'sources': ['https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm', 'https://fred.stlouisfed.org/series/DFEDTARU'], 'labels': []}
        if last:
            before = at((dt.date.fromisoformat(last['date']) - dt.timedelta(days=1)).isoformat())
            after = at((dt.date.fromisoformat(last['date']) + dt.timedelta(days=1)).isoformat())
            ev['date'] = last['date']; ev['datetime'] = et_iso(last['date'], 14, 0)
            ev['previous'] = '%.2f-%.2f%%' % tuple(before[1]) if before else None
            if after and after[0] > last['date']:
                ev['actual'] = '%.2f-%.2f%%' % tuple(after[1])
                if before:
                    d = round((after[1][1] - before[1][1]) * 100)
                    ev['actual'] += ' (%s)' % ('hold' if d == 0 else '%+d bp' % d)
            else:
                pr = fomc_press(last['date'])
                if pr:
                    ev['actual'] = '%.2f-%.2f%%' % pr[0]
                    if before:
                        d = round((pr[0][1] - before[1][1]) * 100)
                        ev['actual'] += ' (%s)' % ('hold' if d == 0 else '%+d bp' % d)
                    ev['sources'].append(pr[1]); ev['labels'].append('Decision read from the Fed statement (FRED DFEDTARU updates the next business day).')
                else:
                    ev['actual'] = None; ev['labels'].append('Decision not yet in FRED DFEDTARU and the statement could not be read.')
        if fut:
            ev['next_date'] = fut[0]['date']; ev['next_datetime'] = et_iso(fut[0]['date'], 14, 0)
            ev['next_label'] = fut[0]['label'] + (' (with projections)' if fut[0]['sep'] else '')
            ev['next_note'] = 'Statement 2:00 PM ET on the second day; dates are tentative until confirmed by the Fed.'
            mon = MONTHS[int(fut[0]['date'][5:7]) - 1]
            try: ev['polymarket'] = poly('fed decision in %s' % mon, r'^Fed Decision in %s\b' % mon)
            except Exception as e: ev['polymarket'] = {'status': 'error', 'reason': str(e)[:160]}
        ev['range_source'] = src
        out['events'].append(ev)
    except Exception as e:
        log('FAIL FOMC', e); out['events'].append({'id': 'fomc', 'type': 'FOMC', 'ok': False, 'reason': str(e)[:200]})
    # BLS releases
    try:
        data, dsrc, dfetched = macro_series(oc.get('series'))
    except Exception as e:
        log('FAIL BLS', e); data, dsrc, dfetched = {}, None, None
    years = [today.year, today.year + 1]
    spec = [('CPI', 'Consumer Price Index', 10, 'CUSR0000SA0', 'https://www.bls.gov/cpi/', ('%s inflation us monthly', r'^%s Inflation US - Monthly$')),
            ('PPI', 'Producer Price Index (final demand)', 46, 'WPSFD4', 'https://www.bls.gov/ppi/', None),
            ('NFP', 'Nonfarm payrolls (Employment Situation)', 50, 'CES0000000001', 'https://www.bls.gov/ces/', ('how many jobs added in %s', r'^How many jobs added in %s\?$'))]
    rel_ts = []
    for kind, name, rid, key, url, pq in spec:
        ev = {'id': kind.lower(), 'type': kind, 'name': name, 'sources': [url, 'https://fred.stlouisfed.org/releases/calendar?rid=%d' % rid], 'labels': []}
        try:
            try:
                dates, csrc = fred_release_dates(rid, years)
                oc.setdefault('dates', {})[kind] = [dates, csrc]
            except Exception as e:
                cached = (oc.get('dates') or {}).get(kind)
                if not cached: raise
                dates, csrc = cached[0], cached[1] + ' (cached)'
            rel_t = lambda d: dt.datetime.fromisoformat(et_iso(d, 8, 30))  # BLS releases at 8:30 AM ET
            done = [d for d in dates if rel_t(d) <= NOW]
            nxt = [d for d in dates if rel_t(d) > NOW]
            for d in dates:
                ts = rel_t(d).timestamp()
                if ts > NOW.timestamp() - 86400 * 40: rel_ts.append(ts)
            ev['schedule_source'] = csrc
            series = data.get(key) or {}
            months = sorted(series)
            if not months:
                ev['actual'] = None; ev['labels'].append('No data from BLS or FRED right now.')
            else:
                ym = months[-1]
                v, txt = stat_block(kind, data, ym)
                pv, ptxt = stat_block(kind, data, ym_add(ym, -1))
                ev.update({'period': ym_name(ym), 'actual': txt, 'actual_values': v, 'previous': ptxt, 'previous_values': pv, 'previous_period': ym_name(ym_add(ym, -1)),
                           'preliminary': series[ym][1], 'data_source': dsrc, 'data_fetched': iso(dt.datetime.fromtimestamp(dfetched, UTC)) if dfetched else None})
                ev['date'] = done[-1] if done else None
                ev['datetime'] = et_iso(done[-1], 8, 30) if done else None
                ev['next_period'] = ym_name(ym_add(ym, 1))
            if nxt:
                ev['next_date'] = nxt[0]; ev['next_datetime'] = et_iso(nxt[0], 8, 30)
            else:
                ev['next_date'] = None; ev['labels'].append('Next release date not yet on the FRED release calendar (BLS %d schedule).' % years[1])
            if pq and months:
                mon = MONTHS[int(ym_add(months[-1], 1)[5:]) - 1]
                try: ev['polymarket'] = poly(pq[0] % mon.lower(), pq[1] % mon)
                except Exception as e: ev['polymarket'] = {'status': 'error', 'reason': str(e)[:160]}
            elif not pq:
                ev['polymarket'] = {'status': 'no market', 'reason': 'Polymarket has no US PPI market.', 'as_of': iso()}
            ev['units'] = '% change (CPI/PPI: m/m seasonally adjusted, y/y not seasonally adjusted)' if kind != 'NFP' else 'monthly change in payrolls (thousands, seasonally adjusted)'
        except Exception as e:
            log('FAIL', kind, e); ev.update({'ok': False, 'reason': str(e)[:200]})
        out['events'].append(ev)
    if data: oc['series'] = {'data': data, 'src': dsrc, 'fetched': dfetched, 'release_ts': sorted(rel_ts)}
    out['_cache'] = oc
    return out

def main():
    os.makedirs(OUT, exist_ok=True)
    old_t = load_old('trend.json') or {}
    trend = {'generated': iso(), 'fred_key': bool(FRED_KEY)}
    trend['divergence'] = safe('divergence', divergence, old_t)
    trend['fear_greed'] = safe('fear_greed', fear_greed, old_t)
    trend['halving'] = safe('halving', lambda: halving(old_t), old_t)
    trend['vix'] = safe('vix', vix, old_t)
    trend['yields'] = safe('yields', yields, old_t)
    trend['liquidity'] = safe('liquidity', liquidity, old_t)
    trend['flows'] = safe('flows', flows, old_t)
    trend['sentiment'] = safe('sentiment', lambda: sentiment(trend, old_t), old_t)
    trend['log'] = LOG[:]
    json.dump(trend, open(os.path.join(OUT, 'trend.json'), 'w'), separators=(',', ':'))
    old_e = load_old('events.json') or {}
    try:
        ev = events(old_e)
    except Exception as e:
        log('FAIL events', e); ev = old_e or {'generated': iso(), 'events': []}
    ev['log'] = LOG[:]
    json.dump(ev, open(os.path.join(OUT, 'events.json'), 'w'), separators=(',', ':'))
    # L's published notes live in notes/*.json (tracked; data/ is build output). Copy them next to the data.
    nd = os.path.join(os.path.dirname(__file__), '..', 'notes')
    if os.path.isdir(nd):
        for f in os.listdir(nd):
            if f.endswith('.json'): open(os.path.join(OUT, f), 'w').write(open(os.path.join(nd, f)).read())
    print('trend:', {k: (v.get('ok') if isinstance(v, dict) else v) for k, v in trend.items() if k not in ('log',)})
    print('events:', [(e.get('type'), e.get('actual'), e.get('next_date')) for e in ev.get('events', [])])

if __name__ == '__main__':
    main()
