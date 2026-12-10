# chart-data

Snapshot candles for [2comma.github.io/chart/lite](https://2comma.github.io/chart/lite/), published at
https://2comma.github.io/chart-data/data/<TICKER>.json by the `snapshot` workflow (every 10 min in US
market hours, hourly otherwise). Sources: Yahoo Finance chart API (stocks, ETFs, DXY, gold, silver, VIX,
10Y/30Y yields) and CNBC (US 2Y yield). Data is deployed as a Pages artifact, not committed.

JSON: `{id, src, sym, fetched, meta:{price,mtime,exch,cur,delay}, iv:{"5"|"15"|"60"|"240"|"D"|"W": [[t,o,h,l,c],...]}}`, unix seconds.
