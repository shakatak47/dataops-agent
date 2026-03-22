import sys
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))


import pytest


@pytest.fixture(autouse=True)
def sqlite_engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db",
                            connect_args={"check_same_thread": False})
    with engine.connect() as conn:
        conn.execute(text("""
            CREATE TABLE orders (
                order_id INTEGER PRIMARY KEY,
                customer_id TEXT,
                order_date TEXT,
                amount REAL,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """))
        conn.execute(text("""
            INSERT INTO orders VALUES
            (1,'C001','2024-11-15',100.0,datetime('now')),
            (2,'C002','2024-11-15',200.0,datetime('now')),
            (3,NULL,  '2024-11-15', 75.0,datetime('now'))
        """))
        conn.commit()
    with patch("dataops_agent.tools.sql_tools.engine", engine):
        yield engine


class TestRunDiagnosticQuery:
    def test_basic_select(self):
        from dataops_agent.tools.sql_tools import run_diagnostic_query
        r = run_diagnostic_query.invoke({"sql": "SELECT order_id FROM orders", "description": "test"})
        assert r["error"] is None
        assert r["row_count"] == 3

    def test_blocks_update(self):
        from dataops_agent.tools.sql_tools import run_diagnostic_query
        r = run_diagnostic_query.invoke({"sql": "UPDATE orders SET amount=0"})
        assert r["error"] is not None
        assert "SAFETY" in r["error"]

    def test_blocks_delete(self):
        from dataops_agent.tools.sql_tools import run_diagnostic_query
        r = run_diagnostic_query.invoke({"sql": "DELETE FROM orders"})
        assert "SAFETY" in r["error"]

    def test_blocks_drop(self):
        from dataops_agent.tools.sql_tools import run_diagnostic_query
        r = run_diagnostic_query.invoke({"sql": "DROP TABLE orders"})
        assert "SAFETY" in r["error"]

    def test_limit_added(self):
        from dataops_agent.tools.sql_tools import run_diagnostic_query
        r = run_diagnostic_query.invoke({"sql": "SELECT * FROM orders"})
        assert "LIMIT" in r["sql"].upper()

    def test_invalid_table_handled(self):
        from dataops_agent.tools.sql_tools import run_diagnostic_query
        r = run_diagnostic_query.invoke({"sql": "SELECT * FROM nonexistent_xyz"})
        assert r["error"] is not None


class TestCheckRowCount:
    def test_counts_all_rows(self):
        from dataops_agent.tools.sql_tools import check_row_count
        r = check_row_count.invoke({"table_name": "orders"})
        assert r["row_count"] == 3

    def test_counts_with_date_filter(self):
        from dataops_agent.tools.sql_tools import check_row_count
        r = check_row_count.invoke({"table_name": "orders",
                                    "date_column": "order_date", "date_value": "2024-11-15"})
        assert r["error"] is None

    def test_nonexistent_table_returns_error(self):
        from dataops_agent.tools.sql_tools import check_row_count
        r = check_row_count.invoke({"table_name": "no_such_table"})
        assert r["error"] is not None


class TestCheckDataFreshness:
    def test_fresh_data_not_stale(self):
        from dataops_agent.tools.sql_tools import check_data_freshness
        r = check_data_freshness.invoke({"table_name": "orders",
                                          "timestamp_column": "created_at",
                                          "max_hours_stale": 25.0})
        assert r["error"] is None
        assert r["is_stale"] is False

    def test_stale_threshold_respected(self):
        from dataops_agent.tools.sql_tools import check_data_freshness
        r = check_data_freshness.invoke({"table_name": "orders",
                                          "timestamp_column": "created_at",
                                          "max_hours_stale": 0.0001})
        assert r["is_stale"] is True
