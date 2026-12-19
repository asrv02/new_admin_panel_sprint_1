from __future__ import annotations
import logging
import sqlite3
import uuid
import re
from dataclasses import dataclass, fields
from datetime import date, datetime, timezone

import psycopg
from psycopg import ClientCursor
from psycopg.rows import dict_row

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[logging.StreamHandler(),
              logging.FileHandler("install_log.txt", encoding="utf-8")],
)
logger = logging.getLogger("migrator")

SQLITE_DB = "db.sqlite"
DSN = dict(dbname="movies_database", user="app", password="123qwe",
           host="127.0.0.1", port=5432)
SCHEMA = "content"          # <-- таблицы в схеме content
BATCH_SIZE = 500            # пакетная загрузка (доп. условие)


# ---------- dataclass (критерий №3) — поля = колонки PostgreSQL ----------
@dataclass
class Genre:
    id: uuid.UUID; name: str; description: str
    created: datetime; modified: datetime

@dataclass
class Person:
    id: uuid.UUID; full_name: str; created: datetime; modified: datetime

@dataclass
class Filmwork:
    id: uuid.UUID; title: str; description: str; creation_date: date
    rating: float | None; type: str; certificate: str; file_path: str | None
    created: datetime; modified: datetime

@dataclass
class GenreFilmWork:
    id: uuid.UUID; film_work_id: uuid.UUID; genre_id: uuid.UUID; created: datetime

@dataclass
class PersonFilmWork:
    id: uuid.UUID; film_work_id: uuid.UUID; person_id: uuid.UUID
    role: str; created: datetime


def _u(n):
    """Конвертирует id из SQLite в UUID. Работает и с int, и с hex-строкой."""
    if n is None:
        return None
    if isinstance(n, int):
        return uuid.UUID(int=n)
    s = str(n).strip()
    try:
        # пробуем как целое число (если id был int в SQLite)
        return uuid.UUID(int=int(s))
    except (ValueError, OverflowError):
        # иначе считаем, что это hex-строка UUID
        return uuid.UUID(s)

def _ts(v):
    """datetime для NOT NULL-колонок created/modified. Устойчив к Python 3.9."""
    if v is None:
        return datetime.now(timezone.utc)
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc)
    s = str(v).strip().replace("Z", "+00:00")
    # 1) пробуем как есть
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        pass
    # 2) чиним "+00" -> "+00:00" и "+0000" -> "+00:00"
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    s = re.sub(r"([+-]\d{2})$", r"\1:00", s)
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        pass
    # 3) чиним пробел между датой и временем
    try:
        return datetime.fromisoformat(s.replace(" ", "T", 1))
    except ValueError:
        pass
    # 4) последний шанс — парсим без tz и навешиваем UTC
    try:
        dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
        return dt.replace(tzinfo=timezone.utc)
    except ValueError:
        logger.warning("Не распарсил datetime: %r — подставил now()", v)
        return datetime.now(timezone.utc)

def _dt(v):
    """date для creation_date. Устойчив к Python 3.9."""
    if v is None:
        return date.today()
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc).date()
    s = str(v).strip()
    # берём только YYYY-MM-DD из начала строки
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    # если вдруг это чистое число (unix timestamp)
    try:
        return datetime.fromtimestamp(int(s), tz=timezone.utc).date()
    except (ValueError, OSError):
        logger.warning("Не распарсил date: %r — подставил today()", v)
        return date.today()


class SqliteLoader:
    def __init__(self, conn): self.conn = conn

    def _rows(self, table):
        try:
            cur = self.conn.execute(f"SELECT * FROM {table}")
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
        except sqlite3.Error:
            logger.exception("Ошибка чтения %s из SQLite", table)
            raise

    def load_all(self):
        g = self._rows("genre")
        p = self._rows("person")
        f = self._rows("film_work")
        gf = self._rows("genre_film_work")
        pf = self._rows("person_film_work")

        genres = [Genre(_u(r["id"]), r["name"], r.get("description") or "",
                        _ts(r.get("created_at")), _ts(r.get("updated_at"))) for r in g]
        persons = [Person(_u(r["id"]), r["full_name"],
                          _ts(r.get("created_at")), _ts(r.get("updated_at"))) for r in p]
        films = [Filmwork(_u(r["id"]), r["title"], r.get("description") or "",
                          _dt(r.get("creation_date")),
                          float(r["rating"]) if r.get("rating") not in (None, "") else None,
                          r.get("type") or "movie", "", r.get("file_path"),
                          _ts(r.get("created_at")), _ts(r.get("updated_at"))) for r in f]
        gfw = [GenreFilmWork(_u(r["id"]), _u(r["film_work_id"]), _u(r["genre_id"]),
                             _ts(r.get("created_at"))) for r in gf]
        pfw = [PersonFilmWork(_u(r["id"]), _u(r["film_work_id"]), _u(r["person_id"]),
                              r["role"], _ts(r.get("created_at"))) for r in pf]
        logger.info("Прочитано SQLite: genre=%d person=%d film_work=%d "
                    "genre_film_work=%d person_film_work=%d",
                    len(genres), len(persons), len(films), len(gfw), len(pfw))
        return {"genre": genres, "person": persons, "film_work": films,
                "genre_film_work": gfw, "person_film_work": pfw}


class PostgresSaver:
    def __init__(self, conn): self.conn = conn

    def _insert(self, table, records):
        if not records:
            logger.warning("%s пуста — пропуск", table)
            return 0
        cols = [f.name for f in fields(records[0])]
        col_list = ", ".join(cols)
        one = "(" + ", ".join(["%s"] * len(cols)) + ")"
        total = 0
        for i in range(0, len(records), BATCH_SIZE):
            if self.conn.closed:
                raise psycopg.OperationalError(
                    f"PG соединение закрылось перед пакетом в {table}.")
            chunk = records[i:i + BATCH_SIZE]
            values_clause = ", ".join([one] * len(chunk))
            # ON CONFLICT DO NOTHING без target — сработает по любому unique constraint
            sql = (f"INSERT INTO {SCHEMA}.{table} ({col_list}) "
                   f"VALUES {values_clause} ON CONFLICT DO NOTHING")
            params = []
            for r in chunk:
                params.extend(getattr(r, c) for c in cols)
            try:
                cur = self.conn.execute(sql, params)
                total += cur.rowcount
                logger.info("%s.%s: пакет %d–%d -> вставлено %d",
                            SCHEMA, table, i, i + len(chunk), cur.rowcount)
            except psycopg.Error:
                logger.exception("Ошибка записи пакета в %s", table)
                raise
        logger.info("%s.%s: итого = %d", SCHEMA, table, total)
        return total

    def save_all(self, data):
        # порядок важен: сначала сущности, потом связующие (внешние ключи)
        for t in ("genre", "person", "film_work",
                  "genre_film_work", "person_film_work"):
            self._insert(t, data[t])
            self.conn.commit()  # коммит после каждой таблицы
            logger.info("%s.%s: закоммичено", SCHEMA, t)
        logger.info("Все данные закоммичены в PostgreSQL.")


def load_from_sqlite(sqlite_conn, pg_conn):
    """Основной метод загрузки данных из SQLite в Postgres."""
    data = SqliteLoader(sqlite_conn).load_all()
    PostgresSaver(pg_conn).save_all(data)


if __name__ == "__main__":
    # менеджеры контекста => соединения открыты ОДИН раз и гарантированно закрыты
    with sqlite3.connect(SQLITE_DB) as s, psycopg.connect(**DSN) as p:
        try:
            load_from_sqlite(s, p)
            logger.info("Миграция завершена успешно.")
        except Exception:
            logger.critical("Миграция прервана непредвиденной ошибкой.")
            raise