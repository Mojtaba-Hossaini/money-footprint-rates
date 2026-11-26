"""Daily rate feed for the Money Footprint app.

Reads public price pages of Iranian markets (tgju, Nobitex, Wallex), checks
them against each other and against the previous run, and writes:

- data/latest.json: the newest value of every asset with its fetch time.
- data/history/<CODE>.json: up to 366 daily closes (Tehran day) as two
  parallel arrays `t` (unix seconds, start of the Tehran day) and `c`.

Standard library only, so the GitHub runner needs no install step.
Values are decimal strings; rial prices are turned into toman by an exact
division by ten (never a float).
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import statistics
import sys
import time
import urllib.request
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
HISTORY = DATA / "history"

USER_AGENT = "money-footprint-rates/1 (+https://github.com/Mojtaba-Hossaini/money-footprint-rates)"
TIMEOUT_SECONDS = 30
HISTORY_ROWS = 366
MAX_DECIMALS = 8
# A new value further than this factor from the previous one is treated as
# a broken source, not a market move; the previous value is kept.
MAX_JUMP = Decimal(2)
# Sources of the same asset further apart than this are reported.
MAX_SPREAD = Decimal("0.10")
TEHRAN_OFFSET_SECONDS = 3 * 3600 + 1800  # Iran has had no daylight saving since 2022.

TGJU_LATEST = "https://call1.tgju.org/ajax.json"
TGJU_HISTORY = "https://api.tgju.org/v1/market/indicator/summary-table-data/{key}?length={rows}"
NOBITEX_STATS = "https://apiv2.nobitex.ir/market/stats?srcCurrency=usdt&dstCurrency=rls"
WALLEX_DEPTH = "https://api.wallex.ir/v1/depth?symbol=USDTTMN"

# code, tgju key, quote, rial (True = tgju quotes it in rial, feed gives toman).
ITEMS: list[tuple[str, str, str, bool]] = [
    ("USD", "price_dollar_rl", "IRT", True),
    ("EUR", "price_eur", "IRT", True),
    ("GBP", "price_gbp", "IRT", True),
    ("AED", "price_aed", "IRT", True),
    ("TRY", "price_try", "IRT", True),
    ("CNY", "price_cny", "IRT", True),
    ("CAD", "price_cad", "IRT", True),
    ("AUD", "price_aud", "IRT", True),
    ("IQD", "price_iqd", "IRT", True),
    ("AFN", "price_afn", "IRT", True),
    ("GOLD18", "geram18", "IRT", True),
    ("COIN-IMAMI", "sekee", "IRT", True),
    ("COIN-HALF", "nim", "IRT", True),
    ("COIN-QUARTER", "rob", "IRT", True),
    ("USDT", "crypto-tether-irr", "IRT", True),
    ("XAU", "ons", "USD", False),
    ("XAG", "silver", "USD", False),
    ("BRENT", "oil_brent", "USD", False),
    ("BTC", "crypto-bitcoin", "USD", False),
    ("ETH", "crypto-ethereum", "USD", False),
    ("BNB", "crypto-binance-coin", "USD", False),
    ("XRP", "crypto-ripple", "USD", False),
    ("SOL", "crypto-solana", "USD", False),
    ("TRX", "crypto-tron", "USD", False),
    ("DOGE", "crypto-dogecoin", "USD", False),
]


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def fetch_json(url: str) -> object:
    last_error: Exception | None = None
    for attempt in range(2):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as error:  # noqa: BLE001 - reported and retried once
            last_error = error
            log(f"fetch failed ({attempt + 1}/2) {url}: {error}")
            time.sleep(3)
    raise RuntimeError(f"unreachable: {url}") from last_error


def parse_number(text: object) -> Decimal | None:
    """A positive decimal from `2,928,900`, `3,567.16` or a JSON number."""
    if isinstance(text, bool) or text is None:
        return None
    raw = str(text).strip().replace(",", "")
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value


def to_text(value: Decimal) -> str:
    """Plain decimal text with at most MAX_DECIMALS places, no exponent."""
    quantum = Decimal(1).scaleb(-MAX_DECIMALS)
    if -value.as_tuple().exponent > MAX_DECIMALS:  # type: ignore[operator]
        value = value.quantize(quantum, rounding=ROUND_HALF_EVEN)
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def to_feed_unit(value: Decimal, rial: bool) -> Decimal:
    return value / 10 if rial else value


def tehran_day_start(date_text: str) -> int:
    """Unix seconds of 00:00 Tehran on a Gregorian `YYYY/MM/DD` day."""
    day = dt.datetime.strptime(date_text.strip(), "%Y/%m/%d").replace(tzinfo=dt.timezone.utc)
    return int(day.timestamp()) - TEHRAN_OFFSET_SECONDS


def today_tehran_start(now: int) -> int:
    local = now + TEHRAN_OFFSET_SECONDS
    return local - local % 86400 - TEHRAN_OFFSET_SECONDS


def tgju_latest_values(root: object) -> dict[str, Decimal]:
    current = root.get("current", {}) if isinstance(root, dict) else {}
    values: dict[str, Decimal] = {}
    for code, key, _quote, rial in ITEMS:
        entry = current.get(key)
        value = parse_number(entry.get("p")) if isinstance(entry, dict) else None
        if value is not None:
            values[code] = to_feed_unit(value, rial)
    return values


def nobitex_usdt(root: object) -> Decimal | None:
    try:
        value = parse_number(root["stats"]["usdt-rls"]["latest"])  # type: ignore[index]
    except (KeyError, TypeError):
        return None
    return value / 10 if value is not None else None


def wallex_usdt(root: object) -> Decimal | None:
    try:
        return parse_number(root["result"]["ask"][0]["price"])  # type: ignore[index]
    except (KeyError, IndexError, TypeError):
        return None


def combine(code: str, candidates: list[Decimal]) -> Decimal | None:
    """Median of the sources that answered; a wide spread is reported."""
    if not candidates:
        return None
    low, high = min(candidates), max(candidates)
    if (high - low) / low > MAX_SPREAD:
        log(f"warning: {code} sources disagree: {[to_text(c) for c in candidates]}")
    return Decimal(statistics.median(candidates))


def accept(code: str, new: Decimal, previous: Decimal | None) -> bool:
    if previous is None:
        return True
    ratio = new / previous
    if ratio > MAX_JUMP or ratio < 1 / MAX_JUMP:
        log(f"warning: {code} jumped from {to_text(previous)} to {to_text(new)}; kept the previous value")
        return False
    return True


def tgju_history_rows(root: object, rial: bool) -> dict[int, str]:
    """Daily closes of tgju's history table: [open, low, high, close, ..., date, jalali]."""
    rows: dict[int, str] = {}
    data = root.get("data", []) if isinstance(root, dict) else []
    for row in data:
        if not isinstance(row, list) or len(row) < 7:
            continue
        close = parse_number(row[3])
        try:
            day = tehran_day_start(str(row[6]))
        except ValueError:
            continue
        if close is not None:
            rows[day] = to_text(to_feed_unit(close, rial))
    return rows


def read_json(path: pathlib.Path) -> dict:
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        log(f"warning: unreadable {path.name}: {error}")
        return {}
    return loaded if isinstance(loaded, dict) else {}


def write_json(path: pathlib.Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


def merge_history(old: dict, fresh: dict[int, str], today: int, latest: str | None) -> dict[int, str]:
    rows: dict[int, str] = {}
    for t, c in zip(old.get("t", []), old.get("c", [])):
        if isinstance(t, int) and isinstance(c, str):
            rows[t] = c
    rows.update(fresh)
    if latest is not None:
        rows[today] = latest  # today's open candle; the app skips it until the day closes
    kept = sorted(rows)[-HISTORY_ROWS:]
    return {t: rows[t] for t in kept}


def run(now: int | None = None) -> int:
    now = int(time.time()) if now is None else now
    previous = read_json(DATA / "latest.json").get("rates", {})

    tgju = tgju_latest_values(fetch_json(TGJU_LATEST))
    if not tgju:
        log("error: tgju answered without any known price")
        return 1

    usdt = [tgju["USDT"]] if "USDT" in tgju else []
    for name, url, reader in (("nobitex", NOBITEX_STATS, nobitex_usdt), ("wallex", WALLEX_DEPTH, wallex_usdt)):
        try:
            value = reader(fetch_json(url))
        except RuntimeError:
            value = None
        if value is None:
            log(f"warning: {name} gave no USDT price")
        else:
            usdt.append(value)
    combined = combine("USDT", usdt)
    if combined is not None:
        tgju["USDT"] = combined

    rates: dict[str, dict] = {}
    for code, _key, quote, _rial in ITEMS:
        old = previous.get(code) if isinstance(previous.get(code), dict) else None
        old_value = parse_number(old.get("v")) if old else None
        new = tgju.get(code)
        if new is not None and accept(code, new, old_value):
            rates[code] = {"v": to_text(new), "t": now, "q": quote}
        elif old is not None:
            rates[code] = old  # its old time lets the app see it is stale
        else:
            log(f"warning: no value for {code}")

    write_json(DATA / "latest.json", {"schema": 1, "generatedAt": now, "rates": rates})

    today = today_tehran_start(now)
    for code, key, quote, rial in ITEMS:
        path = HISTORY / f"{code}.json"
        try:
            fresh = tgju_history_rows(fetch_json(TGJU_HISTORY.format(key=key, rows=HISTORY_ROWS + 4)), rial)
        except RuntimeError:
            fresh = {}
        latest = rates.get(code, {}).get("v") if rates.get(code, {}).get("t") == now else None
        merged = merge_history(read_json(path), fresh, today, latest)
        write_json(path, {"code": code, "quote": quote, "t": list(merged), "c": list(merged.values())})
        time.sleep(1)  # be gentle with the source

    log(f"done: {len(rates)} rates")
    return 0


if __name__ == "__main__":
    sys.exit(run())
