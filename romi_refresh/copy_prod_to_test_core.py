import pandas as pd
from sqlalchemy import create_engine, text
from datetime import datetime
import rsa


# ============================================================
# LOGGER
# ============================================================

def _build_logger(ui_logger=None):
    def log(message):
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        line = f"[{ts}] {message}"
        print(line)
        if ui_logger:
            ui_logger(line)
    return log


# ============================================================
# CREDENTIALS
# ============================================================

def decrypt_credentials(enc_file_path, private_key_path="_utilkey.pem"):
    with open(private_key_path, "rb") as f:
        private_key = rsa.PrivateKey.load_pkcs1(f.read())

    with open(enc_file_path, "rb") as f:
        encrypted = f.read()

    decrypted = rsa.decrypt(encrypted, private_key).decode("ascii")
    parts = decrypted.split("/")

    if len(parts) != 2:
        raise ValueError("Invalid credential format (expected user/password)")

    return parts[0], parts[1]


# ============================================================
# DB CONNECTION
# ============================================================

def get_engine(server, sid, user, password, label):
    dsn = f"{server}/{sid}"
    engine = create_engine(f"oracle+cx_oracle://{user}:{password}@{dsn}")

    with engine.connect() as conn:
        conn.execute(text("SELECT 1 FROM DUAL"))

    return engine


# ============================================================
# HELPERS
# ============================================================

def table_exists(engine, schema, table):
    query = text("""
        SELECT COUNT(*)
        FROM all_tables
        WHERE owner = :schema
          AND table_name = :table
    """)
    with engine.connect() as conn:
        res = conn.execute(
            query,
            {"schema": schema.upper(), "table": table.upper()}
        ).fetchone()
    return res[0] > 0


def get_row_count(engine, schema, table):
    with engine.connect() as conn:
        return conn.execute(
            text(f"SELECT COUNT(*) FROM {schema}.{table}")
        ).fetchone()[0]


# ============================================================
# CORE STEPS
# ============================================================

def step1_create_backup(prod_engine, schema, table, log):
    bkp_table = f"{table}_BKP_{datetime.now().strftime('%d%m%Y')}"
    log(f"[STEP 1/5] Creating PROD backup {schema}.{bkp_table}")

    if table_exists(prod_engine, schema, bkp_table):
        with prod_engine.connect() as conn:
            conn.execute(text(f"DROP TABLE {schema}.{bkp_table}"))

    with prod_engine.connect() as conn:
        conn.execute(text(
            f"CREATE TABLE {schema}.{bkp_table} "
            f"AS SELECT * FROM {schema}.{table}"
        ))

    return bkp_table


def step2_verify_backup(prod_engine, schema, table, bkp_table, log):
    log("[STEP 2/5] Verifying backup row count")

    source_count = get_row_count(prod_engine, schema, table)
    backup_count = get_row_count(prod_engine, schema, bkp_table)

    if source_count != backup_count:
        raise RuntimeError("Row count mismatch between source and backup")


def step3_fetch_from_prod(prod_engine, schema, bkp_table, log):
    log("[STEP 3/5] Fetching data from PROD backup")

    with prod_engine.connect() as conn:
        df = pd.read_sql_query(
            text(f"SELECT * FROM {schema}.{bkp_table}"), conn
        )

    df.columns = df.columns.str.upper()
    return df


def step4_push_to_test(test_engine, schema, table, df, log):
    log("[STEP 4/5] Pushing data to TEST")

    with test_engine.connect() as conn:
        conn.execute(text(f"TRUNCATE TABLE {schema}.{table}"))

    chunk_size = 5000
    total = len(df)

    with test_engine.begin() as conn:
        for i in range(0, total, chunk_size):
            chunk = df.iloc[i:i + chunk_size]
            chunk.to_sql(
                name=table.lower(),
                con=conn,
                schema=schema.lower(),
                if_exists="append",
                index=False
            )
            percent = int(((i + len(chunk)) / total) * 100)
            log(f"Inserted {i + len(chunk)}/{total} rows ({percent}%)")


def step5_drop_backup(prod_engine, schema, bkp_table, log):
    log("[STEP 5/5] Dropping PROD backup table")

    with prod_engine.connect() as conn:
        conn.execute(text(f"DROP TABLE {schema}.{bkp_table}"))


def create_table_on_test(prod_engine, test_engine, schema, table, log):
    log(f"Creating TEST table {schema}.{table} from PROD definition")

    ddl_query = text("""
        SELECT DBMS_METADATA.GET_DDL('TABLE', :table, :schema)
        FROM dual
    """)

    with prod_engine.connect() as conn:
        ddl = conn.execute(
            ddl_query,
            {"table": table.upper(), "schema": schema.upper()}
        ).scalar()

    if not ddl:
        raise RuntimeError("Failed to fetch DDL from PROD")

    with test_engine.connect() as conn:
        conn.execute(text(ddl))


# ============================================================
# MAIN ENTRY POINT
# ============================================================

def run_copy(
    prod_server,
    prod_sid,
    test_server,
    test_sid,
    schema,
    table,
    prod_creds,
    test_creds,
    create_if_missing,
    private_key="_utilkey.pem",
    ui_logger=None
):
    log = _build_logger(ui_logger)
    run_id = datetime.now().strftime('%Y%m%d_%H%M%S')

    log("=" * 60)
    log("PROD → TEST DATABASE COPY")
    log(f"Table  : {schema}.{table}")
    log(f"Run ID : {run_id}")
    log("=" * 60)

    prod_user, prod_pwd = decrypt_credentials(prod_creds, private_key)
    test_user, test_pwd = decrypt_credentials(test_creds, private_key)

    prod_engine = get_engine(prod_server, prod_sid, prod_user, prod_pwd, "PROD")
    test_engine = get_engine(test_server, test_sid, test_user, test_pwd, "TEST")

    if not table_exists(prod_engine, schema, table):
        raise RuntimeError("Source table does not exist on PROD")

    if not table_exists(test_engine, schema, table):
        if create_if_missing:
            log("TEST table not found — creating as requested")
            create_table_on_test(prod_engine, test_engine, schema, table, log)
        else:
            raise RuntimeError(
                "TEST table does not exist and creation was not allowed"
            )

    bkp_table = None
    try:
        bkp_table = step1_create_backup(prod_engine, schema, table, log)
        step2_verify_backup(prod_engine, schema, table, bkp_table, log)
        df = step3_fetch_from_prod(prod_engine, schema, bkp_table, log)
        step4_push_to_test(test_engine, schema, table, df, log)
        step5_drop_backup(prod_engine, schema, bkp_table, log)
        log("✅ DATABASE REFRESH COMPLETED SUCCESSFULLY")

    except Exception:
        if bkp_table:
            step5_drop_backup(prod_engine, schema, bkp_table, log)
        raise