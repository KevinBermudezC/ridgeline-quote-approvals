import shutil
import sqlite3
from contextlib import closing

import pytest

from app.database import DATA, load_export, read_snapshot


def test_pricing_snapshot_is_read_only(tmp_path):
    database = tmp_path / "test.sqlite3"
    load_export(database)
    with read_snapshot(database) as db:
        assert db.in_transaction
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("UPDATE products SET list_price = '0.00'")


def test_import_is_repeatable_and_preserves_decimal_text(tmp_path):
    database = tmp_path / "test.sqlite3"
    load_export(database)
    load_export(database)
    with closing(sqlite3.connect(database)) as db:
        for table, count in {
            "customers": 10,
            "products": 200,
            "contract_prices": 128,
            "approvers": 8,
            "export_metadata": 1,
        }.items():
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (count,)
        product = db.execute(
            "SELECT description, list_price FROM products WHERE part_number = 'RL104165'"
        ).fetchone()
        assert product == ("Deep groove ball bearing 6205-2RS, rubber sealed both sides", "9.30")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_failed_refresh_rolls_back_all_tables(tmp_path):
    database = tmp_path / "test.sqlite3"
    load_export(database)
    source = shutil.copytree(DATA / "reporting_db", tmp_path / "bad_export")
    customers = source / "customers.csv"
    customers.write_text(customers.read_text().replace("Halvorsen Packaging", "Changed"))
    with (source / "contract_prices.csv").open("a") as stream:
        stream.write("C1001,RL104165,NaN,2026-01-01,2026-12-31\n")
    with pytest.raises(ValueError, match="contract_prices.csv"):
        load_export(database, source)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT name FROM customers WHERE customer_id='C1001'").fetchone() == (
            "Halvorsen Packaging",
        )
        assert db.execute("SELECT count(*) FROM contract_prices").fetchone() == (128,)
