import sqlite3
import unittest
import uuid

import psycopg
from psycopg import ClientCursor

DSN = dict(dbname="movies_database", user="app", password="123qwe",
           host="127.0.0.1", port=5432)
SCHEMA = "content"
TABLES = ["genre", "person", "film_work", "genre_film_work", "person_film_work"]


def _u(n):
    """Конвертирует id из SQLite (строка UUID) в объект UUID."""
    if n is None:
        return None
    s = str(n).strip()
    try:
        return uuid.UUID(int=int(s))
    except (ValueError, OverflowError):
        return uuid.UUID(s)


class TestMigration(unittest.TestCase):
    def setUp(self):
        self.s = sqlite3.connect("db.sqlite")
        self.p = psycopg.connect(**DSN, cursor_factory=ClientCursor)

    def tearDown(self):
        self.s.close()
        self.p.close()

    def _cnt_sqlite(self, table):
        cur = self.s.execute(f"SELECT COUNT(*) FROM {table}")
        return cur.fetchone()[0]

    def _cnt_pg(self, table):
        cur = self.p.execute(f'SELECT COUNT(*) FROM "{SCHEMA}"."{table}"')
        return cur.fetchone()[0]

    def test_counts(self):
        """Количество записей в SQLite и PostgreSQL совпадает."""
        for t in TABLES:
            with self.subTest(table=t):
                s_cnt = self._cnt_sqlite(t)
                p_cnt = self._cnt_pg(t)
                self.assertEqual(s_cnt, p_cnt,
                                 f"Несовпадение в {t}: SQLite={s_cnt}, PG={p_cnt}")

    def test_content_genre(self):
        """Содержимое таблицы genre совпадает."""
        s = {r[0] for r in self.s.execute("SELECT name FROM genre").fetchall()}
        p = {r[0] for r in self.p.execute(
            f'SELECT name FROM "{SCHEMA}"."genre"').fetchall()}
        self.assertEqual(s, p, "Содержимое genre не совпадает")

    def test_content_person(self):
        """Содержимое таблицы person совпадает."""
        s = {r[0] for r in self.s.execute("SELECT full_name FROM person").fetchall()}
        p = {r[0] for r in self.p.execute(
            f'SELECT full_name FROM "{SCHEMA}"."person"').fetchall()}
        self.assertEqual(s, p, "Содержимое person не совпадает")

    def test_content_film(self):
        """Содержимое таблицы film_work совпадает."""
        s = {r[0] for r in self.s.execute("SELECT title FROM film_work").fetchall()}
        p = {r[0] for r in self.p.execute(
            f'SELECT title FROM "{SCHEMA}"."film_work"').fetchall()}
        self.assertEqual(s, p, "Содержимое film_work не совпадает")

    def test_links_genre(self):
        """Связи genre_film_work совпадают."""
        s = {(str(_u(r[0])), str(_u(r[1])))
             for r in self.s.execute(
                 "SELECT film_work_id, genre_id FROM genre_film_work").fetchall()}
        p = {(str(r[0]), str(r[1]))
             for r in self.p.execute(
                 f'SELECT film_work_id, genre_id FROM "{SCHEMA}"."genre_film_work"').fetchall()}
        self.assertEqual(s, p, "Связи genre_film_work не совпадают")

    def test_links_person(self):
        """Связи person_film_work совпадают."""
        s = {(str(_u(r[0])), str(_u(r[1])), r[2])
             for r in self.s.execute(
                 "SELECT film_work_id, person_id, role FROM person_film_work").fetchall()}
        p = {(str(r[0]), str(r[1]), r[2])
             for r in self.p.execute(
                 f'SELECT film_work_id, person_id, role FROM "{SCHEMA}"."person_film_work"').fetchall()}
        self.assertEqual(s, p, "Связи person_film_work не совпадают")


if __name__ == "__main__":
    unittest.main()