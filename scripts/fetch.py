#!/usr/bin/env python3
"""Fetch OHLC candles server-side and write same-origin JSON for /chart/lite.
Output: data/<ID>.json  {id, src, sym, fetched, meta:{price,prev,state,exch,tz}, iv:{"5":[[t,o,h,l,c],...],...}}
plus data/index.json summarising freshness. Times are unix seconds (UTC)."""
import json, os, sys, time, urllib.request, urllib.error

OUT = os.path.join(os.path.dirname(__file__), '..', 'data')
UA = {'User-Agent': 'Mozilla/5.0'}  # Yahoo 429s full browser UAs from servers; the short form works
TICKERS = [  # id, Yahoo symbol, source label
    ('MSTR', 'MSTR'), ('STRK', 'STRK'), ('SPCX', 'SPCX'), ('TSLA', 'TSLA'), ('AMZN', 'AMZN'),
    ('STRC', 'STRC'), ('PURR', 'PURR'), ('QQQ', 'QQQ'), ('DXY', 'DX-Y.NYB'), ('GOLD', 'GC=F'),
    ('SILVER', 'SI=F'), ('VIX', '^VIX'), ('US10Y', '^TNX'), ('US30Y', '^TYX'),
]
# app interval -> (yahoo interval, range, resample factor)
IVS = {'5': ('5m', '5d', 1), '15': ('15m', '1mo', 1), '60': ('60m', '3mo', 1),
       '240': ('60m', '6mo', 4), 'D': ('1d', '2y', 1), 'W': ('1wk', '10y', 1)}
MAX = 400

def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                return json.load(r)
        except Exception as e:
            err = e; time.sleep(2 + 3 * i)
    raise err

def yahoo(sym, iv, rng):
    host = ['query1', 'query2']
    last = None
    for h in host:
        try:
            d = get(f'https://{h}.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(sym)}?interval={iv}&range={rng}&includePrePost=false')
            r = d['chart']['result'][0]; return r
        except Exception as e:
            last = e
    raise last

def candles(r):
    ts = r.get('timestamp') or []
    q = (r.get('indicators') or {}).get('quote') or [{}]
    q = q[0]
    out = []
    for i, t in enumerate(ts):
        o, h, l, c = (q.get(k, [None] * len(ts))[i] for k in ('open', 'high', 'low', 'close'))
        if None in (o, h, l, c): continue
        out.append([int(t), round(o, 6), round(h, 6), round(l, 6), round(c, 6)])
    out.sort(key=lambda x: x[0])
    dedup = []
    for c in out:
        if dedup and dedup[-1][0] == c[0]: dedup[-1] = c
        else: dedup.append(c)
    return dedup

def resample(cs, n, sec=None):
    if n == 1 and not sec: return cs
    sec = sec or 3600 * n
    out = []
    for c in cs:
        b = c[0] - c[0] % sec
        if out and out[-1][0] == b:
            x = out[-1]; x[2] = max(x[2], c[2]); x[3] = min(x[3], c[3]); x[4] = c[4]
        else: out.append([b, c[1], c[2], c[3], c[4]])
    return out

# US 2Y: Yahoo has no usable cash 2Y series, so use CNBC's chart feed (US2Y, ~1 min behind).
CNBC = 'https://ts-api.cnbc.com/harmony/app/charts/{}.json?symbol=US2Y'
def cnbc(rng):
    bars = get(CNBC.format(rng))['barData']['priceBars']
    out = []
    for b in bars:
        try: out.append([int(b['tradeTimeinMills']) // 1000] + [round(float(b[k]), 6) for k in ('open', 'high', 'low', 'close')])
        except Exception: pass
    out.sort(key=lambda x: x[0]); return out

def us2y(now, old):
    doc = {'id': 'US02Y', 'src': 'CNBC', 'sym': 'US2Y', 'fetched': now, 'meta': {}, 'iv': {}}
    ok = 0
    plan = {'5': ('5D', 300), '15': ('5D', 900), '60': ('5D', 3600), '240': ('5D', 14400), 'D': ('1Y', None), 'W': ('5Y', None)}
    cache = {}
    for k, (rng, sec) in plan.items():
        try:
            if rng not in cache: cache[rng] = cnbc(rng)
            cs = cache[rng]
            if sec and sec > 300: cs = resample([c[:] for c in cs], 1, sec)
            if not cs: raise ValueError('no candles')
            doc['iv'][k] = cs[-MAX:]; ok += 1
        except Exception as e:
            print(f'US02Y {k}: {e}', file=sys.stderr)
            if old and k in old.get('iv', {}): doc['iv'][k] = old['iv'][k]
    last = (doc['iv'].get('5') or doc['iv'].get('D') or [[None] * 5])[-1]
    doc['meta'] = {'price': last[4], 'mtime': last[0], 'exch': 'CNBC (US Treasury 2Y)', 'cur': '%', 'delay': 0}
    return doc, ok

PUBLISHED = os.environ.get('PUBLISHED_BASE', 'https://2comma.github.io/chart-data/data/')
def load_old(tid):
    path = os.path.join(OUT, tid + '.json')
    try: return json.load(open(path))
    except Exception: pass
    try: return get(PUBLISHED + tid + '.json', tries=1)
    except Exception: return None

def main():
    os.makedirs(OUT, exist_ok=True)
    now = int(time.time()); idx = {'generated': now, 'tickers': {}}; failures = 0
    for tid, sym in TICKERS:
        path = os.path.join(OUT, tid + '.json')
        old = load_old(tid)
        doc = {'id': tid, 'src': 'Yahoo Finance', 'sym': sym, 'fetched': now, 'meta': {}, 'iv': {}}
        ok = 0
        for k, (yiv, rng, n) in IVS.items():
            try:
                r = yahoo(sym, yiv, rng)
                cs = resample(candles(r), n)[-MAX:]
                if not cs: raise ValueError('no candles')
                doc['iv'][k] = cs; ok += 1
                if k == 'D' or not doc['meta']:
                    m = r.get('meta', {})
                    doc['meta'] = {'price': m.get('regularMarketPrice'), 'prev': m.get('chartPreviousClose') if k != 'D' else None,
                                   'mtime': m.get('regularMarketTime'), 'exch': m.get('fullExchangeName') or m.get('exchangeName'),
                                   'cur': m.get('currency'), 'delay': m.get('exchangeDataDelayedBy', 0)}
            except Exception as e:
                print(f'{tid} {k}: {e}', file=sys.stderr)
                if old and k in old.get('iv', {}): doc['iv'][k] = old['iv'][k]  # keep last good
            time.sleep(0.3)
        if ok == 0:
            failures += 1
            if old: doc = old  # keep previous file untouched; its 'fetched' shows staleness
        json.dump(doc, open(path, 'w'), separators=(',', ':'))
        idx['tickers'][tid] = {'fetched': doc.get('fetched'), 'mtime': doc.get('meta', {}).get('mtime'), 'ok': ok}
        print(tid, 'ok', ok, '/', len(IVS))
    path = os.path.join(OUT, 'US02Y.json')
    old = load_old('US02Y')
    doc, ok = us2y(now, old)
    if ok == 0 and old: doc = old
    json.dump(doc, open(path, 'w'), separators=(',', ':'))
    idx['tickers']['US02Y'] = {'fetched': doc.get('fetched'), 'mtime': doc.get('meta', {}).get('mtime'), 'ok': ok}
    print('US02Y ok', ok, '/ 6')
    json.dump(idx, open(os.path.join(OUT, 'index.json'), 'w'), separators=(',', ':'), indent=None)
    if failures == len(TICKERS): sys.exit('all tickers failed')

if __name__ == '__main__':
    main()
