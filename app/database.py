"""Import the read-only reporting export into a separate SQLite database."""

import csv
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
DATABASE = ROOT / "ridgeline.sqlite3"

# TEXT preserves decimal prices exactly. Dates use ISO format for lexical comparisons.
TABLES = {
    "customers": """
        customer_id TEXT PRIMARY KEY NOT NULL, name TEXT, region TEXT, pricing_tier TEXT
    """,
    "products": """
        part_number TEXT PRIMARY KEY NOT NULL, description TEXT, category TEXT, unit TEXT NOT NULL,
        list_price TEXT NOT NULL, status TEXT, replaced_by TEXT, primary_warehouse TEXT
    """,
    "contract_prices": """
        customer_id TEXT NOT NULL REFERENCES customers,
        part_number TEXT NOT NULL REFERENCES products,
        contract_price TEXT NOT NULL, valid_from TEXT NOT NULL, valid_to TEXT NOT NULL,
        PRIMARY KEY (customer_id, part_number, valid_from),
        CHECK (valid_from <= valid_to)
    """,
    "approvers": """
        approver_id TEXT PRIMARY KEY NOT NULL, name TEXT, role TEXT, region TEXT,
        backup_approver_id TEXT, out_of_office_from TEXT, out_of_office_to TEXT
    """,
}


@contextmanager
def read_snapshot(database: Path) -> Iterator[sqlite3.Connection]:
    """Keep all lookups for a single quote in the same read-only transaction."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        yield db


def _load_table(db: sqlite3.Connection, table: str, path: Path) -> None:
    columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
    placeholders = ", ".join("?" for _ in columns)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if sorted(reader.fieldnames or []) != sorted(columns):
            raise ValueError(f"{path.name}: unexpected CSV headers")
        for row in reader:
            try:
                if None in row or None in row.values():
                    raise ValueError("incorrect number of columns")
                for field in ("list_price", "contract_price"):
                    if field in row:
                        price = Decimal(row[field])
                        if not price.is_finite() or price < 0:
                            raise ValueError(f"invalid {field}")
                for field in ("valid_from", "valid_to"):
                    if field in row:
                        row[field] = date.fromisoformat(row[field]).isoformat()
                db.execute(
                    f"INSERT INTO {table} VALUES ({placeholders})",
                    [row[column] or None for column in columns],
                )
            except (ValueError, InvalidOperation, sqlite3.IntegrityError) as exc:
                raise ValueError(f"{path.name} row {reader.line_num}: {exc}") from exc


def load_export(database: Path, source: Path = DATA / "reporting_db") -> None:
    """Replace all reference tables together, keeping the old snapshot on failure."""
    metadata = json.loads((source / "export_metadata.json").read_text(encoding="utf-8"))
    exported_at = datetime.fromisoformat(metadata["exported_at"])
    if exported_at.tzinfo is None:
        raise ValueError("exported_at requires a timezone")

    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        for name, schema in TABLES.items():
            db.execute(f"CREATE TABLE IF NOT EXISTS {name} ({schema})")
        for name in reversed(TABLES):
            db.execute(f"DELETE FROM {name}")
        for name in TABLES:
            _load_table(db, name, source / f"{name}.csv")
        db.execute("CREATE TABLE IF NOT EXISTS export_metadata (exported_at TEXT NOT NULL)")
        db.execute("DELETE FROM export_metadata")
        db.execute("INSERT INTO export_metadata VALUES (?)", (exported_at.isoformat(),))
