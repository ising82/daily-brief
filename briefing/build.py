"""組合所有資料，輸出 docs/data/latest.json、latest.js 與每日封存。"""
import json
import threading
import time
from datetime import timedelta
from pathlib import Path

from . import earnings, econ, markets, news
from .util import now_tw, weekday_zh

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
ARCHIVE = DATA / "archive"
KEEP_DAYS = 60


def load_config():
    with open(ROOT / "config.json", encoding="utf-8") as f:
        return json.load(f)


def load_latest():
    with open(DATA / "latest.json", encoding="utf-8") as f:
        return json.load(f)


def _write(path, obj, var=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    if var:  # 用 <script> 載入的版本，連 file:// 直接開網頁也能看
        text = f"window.{var}={text};\n"
    path.write_text(text, encoding="utf-8")


def _update_index():
    files = sorted(ARCHIVE.glob("????-??-??.js"), reverse=True)
    for old in files[KEEP_DAYS:]:
        old.unlink()
    _write(DATA / "archive-index.js", [p.stem for p in files[:KEEP_DAYS]], var="BRIEF_INDEX")


def _sort_key(e):
    # 同一天：沒有時間的（休市、截止日）在前，其餘依時間、重要度
    return (e["date"], 1 if e.get("time") else 0, e.get("time", ""), -e["importance"], e["region"])


# 五類資料同時抓，總共最多等 COLLECT_LIMIT 秒；還沒抓完的那類記一筆錯誤、用空資料，
# 其他照常產生網站與推播（排程本身 20 分鐘就會被強制停掉，所以要留時間給後面步驟）。
COLLECT_LIMIT = 8 * 60


def _run_all(jobs, errors):
    results, threads = {}, {}
    t0 = time.monotonic()
    for label, (fn, _empty) in jobs.items():
        def run(label=label, fn=fn):
            start = time.monotonic()
            try:
                results[label] = fn()
                print(f"  ✓ {label}（{time.monotonic() - start:.0f} 秒）", flush=True)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{label}：{e}")
                print(f"  ✗ {label}：{e}", flush=True)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        threads[label] = t
    out = {}
    for label, t in threads.items():
        t.join(max(0, COLLECT_LIMIT - (time.monotonic() - t0)))
        if label in results:
            out[label] = results[label]
        else:
            out[label] = jobs[label][1]
            if t.is_alive():
                msg = f"{label}：超過 {COLLECT_LIMIT // 60} 分鐘沒抓完，這次先跳過"
                errors.append(msg)
                print(f"  ⏱ {msg}", flush=True)
    return out


def build(site_url=""):
    cfg = load_config()
    now = now_tw()
    today = now.date()
    errors = []

    jobs = {
        "經濟日曆": (lambda: econ.collect(cfg, today, errors), []),
        "美股財報": (lambda: earnings.us_earnings(cfg, today, errors), ([], [])),
        "台股法說會": (lambda: earnings.tw_conferences(cfg, today, errors), []),
        "市場行情": (lambda: markets.collect(cfg, errors), []),
        "新聞": (lambda: news.collect(cfg, now, errors), ([], [])),
    }
    got = _run_all(jobs, errors)
    events = got["經濟日曆"]
    us_events, us_results = got["美股財報"]
    tw_events = got["台股法說會"]
    mkts = got["市場行情"]
    items, top_ids = got["新聞"]

    n = int(cfg.get("calendar_days", 7))
    start_s, end_s = today.isoformat(), (today + timedelta(days=n - 1)).isoformat()
    upcoming = sorted((e for e in events + us_events + tw_events if start_s <= e["date"] <= end_s),
                      key=_sort_key)

    # 昨夜已公布（過去 30 小時、有公布值、重要度 ≥ 2）
    since = (now - timedelta(hours=30)).isoformat(timespec="minutes")
    now_s = now.isoformat(timespec="minutes")
    released = sorted((e for e in events
                       if e.get("actual") and e.get("ts") and e["importance"] >= 2
                       and since <= e["ts"] <= now_s), key=lambda e: e["ts"])

    days = [{"date": (today + timedelta(days=i)).isoformat(),
             "weekday": weekday_zh(today + timedelta(days=i))} for i in range(n)]
    data = {
        "version": 1,
        "generated_at": now.isoformat(timespec="seconds"),
        "date": today.isoformat(),
        "weekday": weekday_zh(today),
        "site_url": site_url,
        "days": days,
        "markets": mkts,
        "events": upcoming,
        "released": released,
        "earnings_results": us_results[:20],
        "news": items,
        "top_news": top_ids,
        "errors": errors,
    }
    _write(DATA / "latest.json", data)
    _write(DATA / "latest.js", data, var="BRIEF")
    _write(ARCHIVE / f"{today.isoformat()}.js", data, var="BRIEF")
    _update_index()
    return data
