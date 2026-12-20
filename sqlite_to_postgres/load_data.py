from __future__ import annotations

import contextlib
import logging
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass, fields
from datetime import date, datetime, timezone

import psycopg
from psycopg import ClientCursor


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("install_log.txt", encoding="utf-8"),
    ],
)
logger = logging.getLogger("migrator")


SQLITE_DB = "db.sqlite"


DSN = dict(
    dbname=os.environ.get("DB_NAME", "movies_database"),
    user=os.environ.get("DB_USER", "app"),
    password=os.environ.get("DB_PASSWORD", "123qwe"),
    host=os.environ.get("DB_HOST", "127.0.0.1"),
    port=int(os.environ.get("DB_PORT", "5432")),
)

SCHEMA = "content"
BATCH_SIZE = 500


@dataclass
class Genre:
    id: uuid.UUID
    name: str
    description: str
    created: datetime
    modified: datetime


@dataclass
class Person:
    id: uuid.UUID
    full_name: str
    created: datetime
    modified: datetime


@dataclass
class Filmwork:
    id: uuid.UUID
    title: str
    description: str
    creation_date: date | None  # Замечание №2: разрешён None
    rating: float | None
    type: str
    certificate: str
    file_path: str | None
    created: datetime
    modified: datetime


@dataclass
class GenreFilmWork:
    id: uuid.UUID
    film_work_id: uuid.UUID
    genre_id: uuid.UUID
    created: datetime


@dataclass
class PersonFilmWork:
    id: uuid.UUID
    film_work_id: uuid.UUID
    person_id: uuid.UUID
    role: str
    created: datetime


def _u(n):
    if n is None:
        return None
    if isinstance(n, int):
        return uuid.UUID(int=n)
    s = str(n).strip()
    try:
        return uuid.UUID(int=int(s))
    except (ValueError, OverflowError):
        return uuid.UUID(s)


def _ts(v):
    if v is None:
        return datetime.now(timezone.utc)
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc)
    s = str(v).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        pass
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    s = re.sub(r"([+-]\d{2})$", r"\1:00", s)
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(s.replace(" ", "T", 1))
    except ValueError:
        pass
    try:
        dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
        return dt.replace(tzinfo=timezone.utc)
    except ValueError:
        logger.warning("Не распарсил datetime: %r — подставил now()", v)
        return datetime.now(timezone.utc)


def _dt(v):
    if v is None:
        return None 
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc).date()
    s = str(v).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    try:
        return datetime.fromtimestamp(int(s), tz=timezone.utc).date()
    except (ValueError, OSError):
        logger.warning("Не распарсил date: %r — возвращаю None", v)
        return None


class SqliteLoader:
    def __init__(self, conn):
        self.conn = conn

    def _iter_rows(self, table):
        cur = self.conn.cursor()
        try:
            cur.execute(f"SELECT * FROM {table}")
            cols = [c[0] for c in cur.description]
            while True:
                rows = cur.fetchmany(BATCH_SIZE)
                if not rows:
                    break
                for r in rows:
                    yield dict(zip(cols, r))
        finally:
            cur.close()

    def iter_genres(self):
        for r in self._iter_rows("genre"):
            yield Genre(
                _u(r["id"]), r["name"], r.get("description") or "",
                _ts(r.get("created_at")), _ts(r.get("updated_at")),
            )

    def iter_persons(self):
        for r in self._iter_rows("person"):
            yield Person(
                _u(r["id"]), r["full_name"],
                _ts(r.get("created_at")), _ts(r.get("updated_at")),
            )

    def iter_films(self):
        for r in self._iter_rows("film_work"):
            yield Filmwork(
                _u(r["id"]), r["title"], r.get("description") or "",
                _dt(r.get("creation_date")),  # может быть None
                float(r["rating"]) if r.get("rating") not in (None, "") else None,
                r.get("type") or "movie", "", r.get("file_path"),
                _ts(r.get("created_at")), _ts(r.get("updated_at")),
            )

    def iter_genre_film_works(self):
        for r in self._iter_rows("genre_film_work"):
            yield GenreFilmWork(
                _u(r["id"]), _u(r["film_work_id"]), _u(r["genre_id"]),
                _ts(r.get("created_at")),
            )

    def iter_person_film_works(self):
        for r in self._iter_rows("person_film_work"):
            yield PersonFilmWork(
                _u(r["id"]), _u(r["film_work_id"]), _u(r["person_id"]),
                r["role"], _ts(r.get("created_at")),
            )


class PostgresSaver:
    def __init__(self, conn):
        self.conn = conn

    def _insert_batch(self, table, records):
        if not records:
            return 0
        cols = [f.name for f in fields(records[0])]
        col_list = ", ".join(cols)
        one = "(" + ", ".join(["%s"] * len(cols)) + ")"
        values_clause = ", ".join([one] * len(records))
        sql = (f"INSERT INTO {SCHEMA}.{table} ({col_list}) "
               f"VALUES {values_clause} ON CONFLICT DO NOTHING")
        params = []
        for r in records:
            params.extend(getattr(r, c) for c in cols)
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.rowcount

    def save_table(self, table, iter_records):
        batch = []
        total = 0
        for rec in iter_records:
            batch.append(rec)
            if len(batch) >= BATCH_SIZE:
                total += self._insert_batch(table, batch)
                batch = []
        if batch:
            total += self._insert_batch(table, batch)
        self.conn.commit()
        logger.info("%s.%s: итого = %d", SCHEMA, table, total)

    def save_all(self, loader):
        for table, it in (
            ("genre", loader.iter_genres()),
            ("person", loader.iter_persons()),
            ("film_work", loader.iter_films()),
            ("genre_film_work", loader.iter_genre_film_works()),
            ("person_film_work", loader.iter_person_film_works()),
        ):
            self.save_table(table, it)
        logger.info("Все данные закоммичены в PostgreSQL.")


def load_from_sqlite(sqlite_conn, pg_conn):
    loader = SqliteLoader(sqlite_conn)
    PostgresSaver(pg_conn).save_all(loader)


if __name__ == "__main__":
    with contextlib.closing(sqlite3.connect(SQLITE_DB)) as s, \
         psycopg.connect(**DSN) as p:
        try:
            load_from_sqlite(s, p)
            logger.info("Миграция завершена успешно.")
        except Exception:
            logger.critical("Миграция прервана непредвиденной ошибкой.")
            raise