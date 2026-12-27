"""db.py's functions on SQLite, in one file, for when Stat Check runs inside a phone app (docs/ON_A_PHONE.md).
Times are whole microseconds since 1970, in UTC."""
import os, sqlite3, threading
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
us = lambda dt: (dt - EPOCH) // timedelta(microseconds=1)
back = lambda n: EPOCH + timedelta(microseconds=n)
# In brackets, never quotes: SQLite reads an unknown "name" as the text itself, which would hide a missing column.
q = lambda name: "[" + name.replace("]", "") + "]"


@lru_cache(100_000)
def _day(hour, tz):
    return back(hour * 900_000_000).astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d")


class SqliteBackend:
    def __init__(self, DatabaseError, notes):
        self.Error, self.notes, self.local = DatabaseError, notes, threading.local()

    def _conn(self):
        c = getattr(self.local, "c", None)
        if c is None:
            c = sqlite3.connect(os.environ["SQLITE_PATH"], timeout=15, isolation_level=None)
            # Every zone's midnight falls on a quarter hour, so a day is looked up once per quarter hour.
            c.create_function("localday", 2, lambda t, tz: _day(t // 900_000_000, tz), deterministic=True)
            try:
                c.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass  # Another page is opening it right now. The file remembers this, so once is enough.
            c.execute("PRAGMA synchronous=NORMAL")
            self.local.c = c
        return c

    def _run(self, sql, params=(), action="query"):
        try:
            return self._conn().execute(sql, params).fetchall()
        except sqlite3.OperationalError as e:
            if action in ("query", "delete") and ("no such table" in str(e) or "no such column" in str(e)):
                return []
            raise self.Error(action, e)
        except sqlite3.Error as e:
            raise self.Error(action, e)

    @staticmethod
    def _since(span):
        return us(datetime.now(timezone.utc) - span)

    def daily_mean(self, m, field, days, offset_days, bucket_tz, tags=None):
        w, p = [f"{q(field)} IS NOT NULL", "time > ?"], [bucket_tz, self._since(timedelta(days=days + offset_days))]
        if offset_days > 0:
            w.append("time < ?"); p.append(self._since(timedelta(days=offset_days)))
        for k, v in (tags or {}).items():
            w.append(f"{q(k)} = ?"); p.append(v)
        return self._run(f"SELECT localday(time, ?) AS d, avg({q(field)}) FROM {q(m)} WHERE {' AND '.join(w)} GROUP BY d ORDER BY d", p)

    def series(self, m, field, since=None, min_value=None, tag=None, descending=False, limit=None):
        w, p = [f"{q(field)} IS NOT NULL"], []
        if since is not None: w.append("time > ?"); p.append(self._since(since))
        if min_value is not None: w.append(f"{q(field)} >= ?"); p.append(min_value)
        if tag is not None: w.append(f"{q(tag[0])} = ?"); p.append(tag[1])
        end = ""
        if limit is not None: end = " LIMIT ?"; p.append(int(limit))
        return [(back(t), float(v)) for t, v in self._run(
            f"SELECT time, {q(field)} FROM {q(m)} WHERE {' AND '.join(w)} ORDER BY time {'DESC' if descending else 'ASC'}{end}", p)]

    def tag_value_exists(self, m, tag, value):
        return bool(self._run(f"SELECT 1 FROM {q(m)} WHERE {q(tag)} = ? LIMIT 1", (value,)))

    def latest_tag_value(self, m, field, tag):
        r = self._run(f"SELECT {q(tag)} FROM {q(m)} WHERE {q(field)} IS NOT NULL ORDER BY time DESC LIMIT 1")
        return r[0][0] if r else None

    def first_tag_value_since(self, m, field, tag, since):
        r = self._run(f"SELECT {q(tag)} FROM {q(m)} WHERE {q(field)} IS NOT NULL AND time > ? GROUP BY 1 ORDER BY 1 LIMIT 1", (self._since(since),))
        return r[0][0] if r else None

    def write_annotation(self, ts_ns, text, end_date=None):
        self._run(f"CREATE TABLE IF NOT EXISTS {q(self.notes)} (time INTEGER NOT NULL, text, end_date)", action="write")
        self._run(f"INSERT INTO {q(self.notes)} (time, text, end_date) VALUES (?, ?, ?)", (ts_ns // 1000, text, end_date), "write")

    def update_annotation(self, ts_ns, new_ts_ns, text, end_date=None):
        self._run(f"UPDATE {q(self.notes)} SET time = ?, text = ?, end_date = ? WHERE time = ?", (new_ts_ns // 1000, text, end_date, ts_ns // 1000), "write")

    def get_annotation(self, ts_ns):
        return next(iter(self._notes("time = ?", ts_ns // 1000)), None)

    def list_annotations(self, since):
        return self._notes("time > ?", self._since(since))

    def _notes(self, where, value):
        return [(back(t).isoformat().replace("+00:00", "Z"), text, end) for t, text, end in self._run(
            f"SELECT time, text, end_date FROM {q(self.notes)} WHERE {where} ORDER BY time", (value,))]

    def write_points(self, m, points):
        rows = [(int(ts) // 1000, {k: str(v) for k, v in tags.items() if v not in (None, "")}, {k: v for k, v in f.items() if v is not None}) for ts, tags, f in points]
        rows = [r for r in rows if r[2]]
        if not rows: return
        c = self._conn()
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute("CREATE TABLE IF NOT EXISTS [_tags] (m TEXT PRIMARY KEY, tags TEXT)")
            have = {r[1] for r in c.execute(f"PRAGMA table_info({q(m)})")}
            known = [t for t in ((c.execute("SELECT tags FROM [_tags] WHERE m = ?", (m,)).fetchone() or [""])[0]).split(",") if t]
            if not have: c.execute(f"CREATE TABLE {q(m)} (time INTEGER NOT NULL)")
            new = sorted({k for _, t, _ in rows for k in t} - set(known))
            for t in new: c.execute(f"ALTER TABLE {q(m)} ADD COLUMN {q(t)} TEXT NOT NULL DEFAULT ''")
            names = list(dict.fromkeys(k for _, _, f in rows for k in f))
            for n in names:
                if n not in have: c.execute(f"ALTER TABLE {q(m)} ADD COLUMN {q(n)}")
            tags = known + new; key = ", ".join(map(q, ["time", *tags]))
            if not have or new:
                c.execute(f"DROP INDEX IF EXISTS {q(m + '_key')}"); c.execute(f"CREATE UNIQUE INDEX {q(m + '_key')} ON {q(m)} ({key})")
                c.execute("INSERT INTO [_tags] VALUES (?, ?) ON CONFLICT (m) DO UPDATE SET tags = excluded.tags", (m, ",".join(tags)))
            cols = ["time", *tags, *names]
            c.executemany(f"INSERT INTO {q(m)} ({', '.join(map(q, cols))}) VALUES ({', '.join('?' * len(cols))}) ON CONFLICT ({key}) DO UPDATE SET "
                          + ", ".join(f"{q(n)} = COALESCE(excluded.{q(n)}, {q(n)})" for n in names),
                          [[ts, *(t.get(k, "") for k in tags), *(f.get(n) for n in names)] for ts, t, f in rows])
            c.execute("COMMIT")
        except sqlite3.Error as e:
            if c.in_transaction: c.execute("ROLLBACK")
            raise self.Error("write", e)

    def select_rows(self, m, columns, tags, since, start_ns, end_ns, descending, limit):
        w, p = [], []
        for k, v in (tags or {}).items(): w.append(f"{q(k)} = ?"); p.append(v)
        if since is not None: w.append("time > ?"); p.append(self._since(since))
        if start_ns is not None: w.append("time >= ?"); p.append(int(start_ns) // 1000)
        if end_ns is not None: w.append("time <= ?"); p.append(int(end_ns) // 1000)
        sql = f"SELECT time, {', '.join(map(q, columns))} FROM {q(m)}" + (" WHERE " + " AND ".join(w) if w else "") + f" ORDER BY time {'DESC' if descending else 'ASC'}"
        if limit is not None: sql += " LIMIT ?"; p.append(int(limit))
        return [{"time_ns": r[0] * 1000, **{c: (v if v != "" else None) for c, v in zip(columns, r[1:])}} for r in self._run(sql, p)]

    def delete_point(self, m, time_ns, tags):
        self._run(f"DELETE FROM {q(m)} WHERE " + " AND ".join(["time = ?", *(f"{q(k)} = ?" for k in tags)]), (int(time_ns) // 1000, *tags.values()), "delete")

    def distinct_tag_values(self, measurements, tag, since, tags):
        out = set()
        for m in measurements:
            w, p = [f"{q(tag)} <> ''"], []
            for k, v in (tags or {}).items(): w.append(f"{q(k)} = ?"); p.append(v)
            if since is not None: w.append("time > ?"); p.append(self._since(since))
            out.update(r[0] for r in self._run(f"SELECT DISTINCT {q(tag)} FROM {q(m)} WHERE {' AND '.join(w)}", p))
        return sorted(out)

    def tag_summaries(self, m, field, tag, since):
        return {v: (back(t), int(n), float(s)) for v, t, n, s in self._run(
            f"SELECT {q(tag)}, min(time), count({q(field)}), sum({q(field)}) FROM {q(m)} WHERE {q(field)} IS NOT NULL AND time > ? GROUP BY 1", (self._since(since),)) if n}
