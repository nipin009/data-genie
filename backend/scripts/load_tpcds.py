"""Load the TPC-DS retail warehouse into Postgres as Data Genie's dataset.

TPC-DS is the industry-standard decision-support benchmark (tpc.org): a retailer
selling through stores, catalogs and the web, modelled as a snowflake schema of
7 fact tables and 17 dimensions, 24 tables and 425 columns with real-warehouse
naming (ss_sold_date_sk, cd_marital_status ...). Scale factor 1 is about 19
million rows; the data is generated locally by DuckDB's official dsdgen port,
so nothing is downloaded but the DuckDB extension.

    createdb -h /tmp tpcds
    python -m scripts.load_tpcds --sf 1 --database-url "postgresql://$USER@/tpcds?host=/tmp"

Then point the app at it (see README, "Dataset"):
    DATABASE_URL=postgresql+psycopg2://$USER@/tpcds?host=/tmp
    TABLE_PREFIX=
    SEMANTIC_LAYER_PATH=backend/semantic/tpcds.yaml

The loader adds the primary and foreign keys defined by the TPC-DS
specification (section 2) and indexes every fact-table key, so the join
validator sees the real relationship graph and joins are fast. Postgres checks
every foreign key while adding it; a violation stops the load.
"""
import argparse
import os
import sys
import tempfile
import time

PRIMARY_KEYS = {
    "call_center": ["cc_call_center_sk"], "catalog_page": ["cp_catalog_page_sk"],
    "customer": ["c_customer_sk"], "customer_address": ["ca_address_sk"],
    "customer_demographics": ["cd_demo_sk"], "date_dim": ["d_date_sk"],
    "household_demographics": ["hd_demo_sk"], "income_band": ["ib_income_band_sk"],
    "item": ["i_item_sk"], "promotion": ["p_promo_sk"], "reason": ["r_reason_sk"],
    "ship_mode": ["sm_ship_mode_sk"], "store": ["s_store_sk"], "time_dim": ["t_time_sk"],
    "warehouse": ["w_warehouse_sk"], "web_page": ["wp_web_page_sk"], "web_site": ["web_site_sk"],
    "store_sales": ["ss_item_sk", "ss_ticket_number"], "store_returns": ["sr_item_sk", "sr_ticket_number"],
    "catalog_sales": ["cs_item_sk", "cs_order_number"], "catalog_returns": ["cr_item_sk", "cr_order_number"],
    "web_sales": ["ws_item_sk", "ws_order_number"], "web_returns": ["wr_item_sk", "wr_order_number"],
    "inventory": ["inv_date_sk", "inv_item_sk", "inv_warehouse_sk"],
}

_D, _T, _I, _C = "date_dim", "time_dim", "item", "customer"
_CD, _HD, _CA = "customer_demographics", "household_demographics", "customer_address"
# (table, [columns], referenced table) -- referenced columns are its primary key.
FOREIGN_KEYS = [
    # dimensions
    ("customer", ["c_current_cdemo_sk"], _CD), ("customer", ["c_current_hdemo_sk"], _HD),
    ("customer", ["c_current_addr_sk"], _CA), ("customer", ["c_first_shipto_date_sk"], _D),
    ("customer", ["c_first_sales_date_sk"], _D), ("household_demographics", ["hd_income_band_sk"], "income_band"),
    ("store", ["s_closed_date_sk"], _D), ("call_center", ["cc_closed_date_sk"], _D),
    ("call_center", ["cc_open_date_sk"], _D), ("catalog_page", ["cp_start_date_sk"], _D),
    ("catalog_page", ["cp_end_date_sk"], _D), ("promotion", ["p_start_date_sk"], _D),
    ("promotion", ["p_end_date_sk"], _D), ("promotion", ["p_item_sk"], _I),
    ("web_page", ["wp_creation_date_sk"], _D), ("web_page", ["wp_access_date_sk"], _D),
    ("web_page", ["wp_customer_sk"], _C), ("web_site", ["web_open_date_sk"], _D),
    ("web_site", ["web_close_date_sk"], _D),
    # store channel
    ("store_sales", ["ss_sold_date_sk"], _D), ("store_sales", ["ss_sold_time_sk"], _T),
    ("store_sales", ["ss_item_sk"], _I), ("store_sales", ["ss_customer_sk"], _C),
    ("store_sales", ["ss_cdemo_sk"], _CD), ("store_sales", ["ss_hdemo_sk"], _HD),
    ("store_sales", ["ss_addr_sk"], _CA), ("store_sales", ["ss_store_sk"], "store"),
    ("store_sales", ["ss_promo_sk"], "promotion"),
    ("store_returns", ["sr_returned_date_sk"], _D), ("store_returns", ["sr_return_time_sk"], _T),
    ("store_returns", ["sr_item_sk"], _I), ("store_returns", ["sr_customer_sk"], _C),
    ("store_returns", ["sr_cdemo_sk"], _CD), ("store_returns", ["sr_hdemo_sk"], _HD),
    ("store_returns", ["sr_addr_sk"], _CA), ("store_returns", ["sr_store_sk"], "store"),
    ("store_returns", ["sr_reason_sk"], "reason"),
    ("store_returns", ["sr_item_sk", "sr_ticket_number"], "store_sales"),
    # catalog channel
    ("catalog_sales", ["cs_sold_date_sk"], _D), ("catalog_sales", ["cs_sold_time_sk"], _T),
    ("catalog_sales", ["cs_ship_date_sk"], _D), ("catalog_sales", ["cs_bill_customer_sk"], _C),
    ("catalog_sales", ["cs_bill_cdemo_sk"], _CD), ("catalog_sales", ["cs_bill_hdemo_sk"], _HD),
    ("catalog_sales", ["cs_bill_addr_sk"], _CA), ("catalog_sales", ["cs_ship_customer_sk"], _C),
    ("catalog_sales", ["cs_ship_cdemo_sk"], _CD), ("catalog_sales", ["cs_ship_hdemo_sk"], _HD),
    ("catalog_sales", ["cs_ship_addr_sk"], _CA), ("catalog_sales", ["cs_call_center_sk"], "call_center"),
    ("catalog_sales", ["cs_catalog_page_sk"], "catalog_page"), ("catalog_sales", ["cs_ship_mode_sk"], "ship_mode"),
    ("catalog_sales", ["cs_warehouse_sk"], "warehouse"), ("catalog_sales", ["cs_item_sk"], _I),
    ("catalog_sales", ["cs_promo_sk"], "promotion"),
    ("catalog_returns", ["cr_returned_date_sk"], _D), ("catalog_returns", ["cr_returned_time_sk"], _T),
    ("catalog_returns", ["cr_item_sk"], _I), ("catalog_returns", ["cr_refunded_customer_sk"], _C),
    ("catalog_returns", ["cr_refunded_cdemo_sk"], _CD), ("catalog_returns", ["cr_refunded_hdemo_sk"], _HD),
    ("catalog_returns", ["cr_refunded_addr_sk"], _CA), ("catalog_returns", ["cr_returning_customer_sk"], _C),
    ("catalog_returns", ["cr_returning_cdemo_sk"], _CD), ("catalog_returns", ["cr_returning_hdemo_sk"], _HD),
    ("catalog_returns", ["cr_returning_addr_sk"], _CA), ("catalog_returns", ["cr_call_center_sk"], "call_center"),
    ("catalog_returns", ["cr_catalog_page_sk"], "catalog_page"), ("catalog_returns", ["cr_ship_mode_sk"], "ship_mode"),
    ("catalog_returns", ["cr_warehouse_sk"], "warehouse"), ("catalog_returns", ["cr_reason_sk"], "reason"),
    ("catalog_returns", ["cr_item_sk", "cr_order_number"], "catalog_sales"),
    # web channel
    ("web_sales", ["ws_sold_date_sk"], _D), ("web_sales", ["ws_sold_time_sk"], _T),
    ("web_sales", ["ws_ship_date_sk"], _D), ("web_sales", ["ws_item_sk"], _I),
    ("web_sales", ["ws_bill_customer_sk"], _C), ("web_sales", ["ws_bill_cdemo_sk"], _CD),
    ("web_sales", ["ws_bill_hdemo_sk"], _HD), ("web_sales", ["ws_bill_addr_sk"], _CA),
    ("web_sales", ["ws_ship_customer_sk"], _C), ("web_sales", ["ws_ship_cdemo_sk"], _CD),
    ("web_sales", ["ws_ship_hdemo_sk"], _HD), ("web_sales", ["ws_ship_addr_sk"], _CA),
    ("web_sales", ["ws_web_page_sk"], "web_page"), ("web_sales", ["ws_web_site_sk"], "web_site"),
    ("web_sales", ["ws_ship_mode_sk"], "ship_mode"), ("web_sales", ["ws_warehouse_sk"], "warehouse"),
    ("web_sales", ["ws_promo_sk"], "promotion"),
    ("web_returns", ["wr_returned_date_sk"], _D), ("web_returns", ["wr_returned_time_sk"], _T),
    ("web_returns", ["wr_item_sk"], _I), ("web_returns", ["wr_refunded_customer_sk"], _C),
    ("web_returns", ["wr_refunded_cdemo_sk"], _CD), ("web_returns", ["wr_refunded_hdemo_sk"], _HD),
    ("web_returns", ["wr_refunded_addr_sk"], _CA), ("web_returns", ["wr_returning_customer_sk"], _C),
    ("web_returns", ["wr_returning_cdemo_sk"], _CD), ("web_returns", ["wr_returning_hdemo_sk"], _HD),
    ("web_returns", ["wr_returning_addr_sk"], _CA), ("web_returns", ["wr_web_page_sk"], "web_page"),
    ("web_returns", ["wr_reason_sk"], "reason"),
    ("web_returns", ["wr_item_sk", "wr_order_number"], "web_sales"),
    # inventory
    ("inventory", ["inv_date_sk"], _D), ("inventory", ["inv_item_sk"], _I),
    ("inventory", ["inv_warehouse_sk"], "warehouse"),
]
FACTS = {"store_sales", "store_returns", "catalog_sales", "catalog_returns", "web_sales", "web_returns", "inventory"}


def _pg_type(duck_type: str) -> str:
    t = duck_type.upper()
    return {"INTEGER": "integer", "BIGINT": "bigint", "VARCHAR": "varchar", "DATE": "date"}.get(
        t, t.lower() if t.startswith("DECIMAL") else "text")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sf", type=float, default=1.0, help="TPC-DS scale factor (1 = ~19M rows, ~1 GB raw)")
    ap.add_argument("--database-url", default=os.getenv("TPCDS_DATABASE_URL", ""),
                    help="Owner connection (libpq URL), e.g. postgresql://user@/tpcds?host=/tmp")
    ap.add_argument("--replace", action="store_true", help="Drop existing TPC-DS tables first")
    ap.add_argument("--grant-to", default="", help="Read-only role to grant SELECT to (e.g. datagenie_query)")
    args = ap.parse_args()
    if not args.database_url:
        sys.exit("--database-url (or TPCDS_DATABASE_URL) is required")
    import duckdb
    import psycopg2

    url = args.database_url.replace("postgresql+psycopg2://", "postgresql://")
    pg = psycopg2.connect(url)
    pg.autocommit = True
    cur = pg.cursor()
    started = time.time()

    print(f"generating TPC-DS sf={args.sf} with DuckDB dsdgen ...", flush=True)
    duck = duckdb.connect()
    duck.execute("INSTALL tpcds; LOAD tpcds")
    duck.execute(f"CALL dsdgen(sf={args.sf})")
    tables = [t for (t,) in duck.execute("SHOW TABLES").fetchall()]
    assert set(tables) == set(PRIMARY_KEYS), sorted(set(tables) ^ set(PRIMARY_KEYS))
    print(f"  generated in {time.time() - started:.0f}s", flush=True)

    if args.replace:
        cur.execute("DROP TABLE IF EXISTS " + ", ".join(tables) + " CASCADE")
    with tempfile.TemporaryDirectory() as tmp:
        for table in sorted(tables, key=lambda t: t in FACTS):
            cols = duck.execute(f"DESCRIBE {table}").fetchall()
            ddl = ", ".join(f"{name} {_pg_type(typ)}" + (" NOT NULL" if name in PRIMARY_KEYS[table] else "")
                            for name, typ, *_ in cols)
            cur.execute(f"CREATE TABLE {table} ({ddl})")
            path = os.path.join(tmp, f"{table}.csv")
            duck.execute(f"COPY {table} TO '{path}' (FORMAT csv, HEADER false, DELIMITER '|', NULLSTR '')")
            t0 = time.time()
            with open(path) as f:
                cur.copy_expert(f"COPY {table} FROM STDIN WITH (FORMAT csv, DELIMITER '|', NULL '')", f)
            os.remove(path)
            rows = duck.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"  {table:<24} {rows:>11,} rows  {len(cols):>3} cols  {time.time() - t0:5.1f}s", flush=True)
    duck.close()

    print("primary keys ...", flush=True)
    for table, cols in PRIMARY_KEYS.items():
        cur.execute(f"ALTER TABLE {table} ADD CONSTRAINT {table}_pkey PRIMARY KEY ({', '.join(cols)})")
    print("foreign keys (each one is checked against the data) ...", flush=True)
    for i, (table, cols, ref) in enumerate(FOREIGN_KEYS, start=1):
        cur.execute(f"ALTER TABLE {table} ADD CONSTRAINT {table}_fk{i} FOREIGN KEY ({', '.join(cols)}) "
                    f"REFERENCES {ref} ({', '.join(PRIMARY_KEYS[ref])})")
    print("indexes on fact-table keys ...", flush=True)
    for table, cols, _ref in FOREIGN_KEYS:
        if table in FACTS and len(cols) == 1 and PRIMARY_KEYS[table][0] != cols[0]:
            cur.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_{cols[0]} ON {table} ({cols[0]})")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_date_dim_d_date ON date_dim (d_date)")
    cur.execute("CREATE INDEX IF NOT EXISTS ix_date_dim_year_moy ON date_dim (d_year, d_moy)")
    print("analyze ...", flush=True)
    cur.execute("ANALYZE")
    if args.grant_to:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (args.grant_to,))
        if cur.fetchone():
            cur.execute(f"GRANT USAGE ON SCHEMA public TO {args.grant_to}")
            cur.execute(f"GRANT SELECT ON {', '.join(tables)} TO {args.grant_to}")
            print(f"granted SELECT to {args.grant_to} (narrow it with scripts/grants.py)")
    cur.execute("SELECT pg_size_pretty(pg_database_size(current_database()))")
    print(f"done in {time.time() - started:.0f}s; database size {cur.fetchone()[0]}; "
          f"{len(PRIMARY_KEYS)} tables, {len(FOREIGN_KEYS)} foreign keys")


if __name__ == "__main__":
    main()
