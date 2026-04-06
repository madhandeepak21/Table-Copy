import argparse
import pandas as pd
from sqlalchemy import create_engine, text
from datetime import datetime
import rsa
import os
import sys

# ============================================================
# PROD → TEST Table Copy Script  |  ROMI Automation
# Phase 1: Manual parameter-driven testing
# Phase 2 (next): SNOW API integration
#
# Usage:
#   python copy_prod_to_test.py \
#       --prod_server <host> --prod_sid <sid> \
#       --test_server <host> --test_sid <sid> \
#       --table <TABLE_NAME> \
#       --schema <BATCHMGR|SCPOMGR> \
#       --creds_file <path/to/encrypted.creds>
# ============================================================

TIMESTAMP = datetime.now().strftime('%Y%m%d_%H%M%S')


def log(message):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}")


# ------------------------------------------------------------
# Credentials
# ------------------------------------------------------------

def decrypt_credentials(enc_file_path, private_key_path='_utilkey.pem'):
    """Decrypt credentials at runtime — never stored in plain text."""
    log("Decrypting credentials...")
    with open(private_key_path, 'rb') as f:
        private_key = rsa.PrivateKey.load_pkcs1(f.read())
    with open(enc_file_path, 'rb') as f:
        encrypted = f.read()
    decrypted = rsa.decrypt(encrypted, private_key).decode('ascii')
    parts = decrypted.split('/')
    if len(parts) != 2:
        raise ValueError("Credentials file format invalid. Expected: user/password")
    return parts[0], parts[1]


# ------------------------------------------------------------
# DB Connection
# ------------------------------------------------------------

def get_engine(server, sid, user, password, label='DB'):
    """Create a SQLAlchemy engine for the given server/SID."""
    dsn = f"{server}/{sid}"
    log(f"Connecting to {label}: {dsn}")
    engine = create_engine(f'oracle+cx_oracle://{user}:{password}@{dsn}')
    # Validate connection immediately
    with engine.connect() as conn:
        conn.execute(text("SELECT 1 FROM DUAL"))
    log(f"  {label} connection OK.")
    return engine


# ------------------------------------------------------------
# Helpers
# ------------------------------------------------------------

def table_exists(engine, schema, table):
    query = text("""
        SELECT COUNT(*) FROM all_tables
        WHERE owner = :schema AND table_name = :table
    """)
    with engine.connect() as conn:
        result = conn.execute(query, {
            "schema": schema.upper(),
            "table": table.upper()
        })
        return result.fetchone()[0] > 0


def get_row_count(engine, schema, table):
    with engine.connect() as conn:
        result = conn.execute(text(f"SELECT COUNT(*) FROM {schema}.{table}"))
        return result.fetchone()[0]


# ------------------------------------------------------------
# Core Steps
# ------------------------------------------------------------

def step1_create_backup(prod_engine, schema, table):
    """
    Create backup of source table in PROD.
    Pattern: CREATE TABLE <TABLE>_BKP_DDMMYYYY AS SELECT * FROM <TABLE>
    """
    bkp_table = f"{table}_BKP_{datetime.now().strftime('%d%m%Y')}"
    log(f"[STEP 1/5] Creating PROD backup → {schema}.{bkp_table}")

    if table_exists(prod_engine, schema, bkp_table):
        log(f"  Old backup found — dropping it first.")
        with prod_engine.connect() as conn:
            conn.execute(text(f"DROP TABLE {schema}.{bkp_table}"))

    with prod_engine.connect() as conn:
        conn.execute(text(
            f"CREATE TABLE {schema}.{bkp_table} AS SELECT * FROM {schema}.{table}"
        ))

    log(f"  Backup created: {bkp_table}")
    return bkp_table


def step2_verify_backup(prod_engine, schema, table, bkp_table):
    """
    Verify backup row count matches source exactly.
    Abort if mismatch — do not proceed to TEST.
    """
    log(f"[STEP 2/5] Verifying backup row count...")
    source_count = get_row_count(prod_engine, schema, table)
    backup_count = get_row_count(prod_engine, schema, bkp_table)

    log(f"  Source : {source_count} rows")
    log(f"  Backup : {backup_count} rows")

    if source_count != backup_count:
        raise ValueError(
            f"Row count mismatch — Source: {source_count} | Backup: {backup_count}. Aborting."
        )

    log(f"  Verified OK — counts match.")
    return source_count



def step3_fetch_from_prod(prod_engine, schema, bkp_table):
    log(f"[STEP 3/5] Fetching data from PROD backup...")
    query = text(f"SELECT * FROM {schema}.{bkp_table}")   # ✅ FIX
    with prod_engine.connect() as conn:
        df = pd.read_sql_query(query, conn)
    df.columns = df.columns.str.upper()
    log(f" Fetched {len(df)} rows x {len(df.columns)} columns.")
    return df




def step4_push_to_test(test_engine, schema, table, df):
    log(f"[STEP 4/5] Pushing data to TEST → {schema}.{table}")

    # Truncate target first (DDL → auto-commit in Oracle)
    log(f" Truncating {schema}.{table} on TEST...")
    with test_engine.connect() as conn:
        conn.execute(text(f"TRUNCATE TABLE {schema}.{table}"))

    CHUNK_SIZE = 5000
    total = len(df)
    inserted = 0
    last_percent = -1

    # ✅ BEGIN TRANSACTION (auto-commit on success)
    with test_engine.begin() as conn:
        for i in range(0, total, CHUNK_SIZE):
            chunk = df.iloc[i:i + CHUNK_SIZE]
            chunk.to_sql(
                name = table.lower(),
                con = conn,
                schema = schema.lower(),
                if_exists = 'append',
                index = False
            )
            inserted += len(chunk)
            percent = int((inserted / total) * 100)
            
    
            # ✅ Update same console line only when % changes
            if percent != last_percent:
                sys.stdout.write(f"\rProgress: {percent}% completed")
                sys.stdout.flush()
                last_percent = percent
                
    
    # ✅ Final output (new line + row count ONCE)
    sys.stdout.write(
        f"\rProgress: 100% completed\n"
        f"All {total} rows pushed to TEST successfully.\n"
    )
    sys.stdout.flush()
            
        
            

    log(f" All {total} rows pushed to TEST successfully.")



def step5_drop_backup(prod_engine, schema, bkp_table):
    """
    Drop backup table from PROD after successful copy.
    Mirrors manual: DROP TABLE <TABLE>_BKP_DDMMYYYY
    """
    log(f"[STEP 5/5] Dropping PROD backup → {schema}.{bkp_table}")
    with prod_engine.connect() as conn:
        conn.execute(text(f"DROP TABLE {schema}.{bkp_table}"))
    log(f"  Backup dropped.")


def create_table_on_test(prod_engine, test_engine, schema, table):
    """
    Create table on TEST using PROD table structure.
    Uses Oracle DBMS_METADATA to extract exact DDL.
    """
    log(f"TEST table {schema}.{table} not found. Creating it from PROD...")

    ddl_query = text("""
        SELECT DBMS_METADATA.GET_DDL('TABLE', :table, :schema)
        FROM dual
    """)

    with prod_engine.connect() as prod_conn:
        ddl = prod_conn.execute(
            ddl_query,
            {"table": table.upper(), "schema": schema.upper()}
        ).scalar()

    if not ddl:
        raise RuntimeError(f"Failed to fetch DDL for {schema}.{table} from PROD.")

    # Execute DDL on TEST (DDL auto‑commits in Oracle)
    with test_engine.connect() as test_conn:
        test_conn.execute(text(ddl))

    log(f"TEST table {schema}.{table} created successfully.")


# ------------------------------------------------------------
# Main
# ------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description='ROMI: Copy table from PROD DB to TEST DB.'
    )

    # Connection details — passed as parameters (Phase 1)
    # Phase 2: these will come from SNOW API case fields
    parser.add_argument('--prod_server', required=True, help='PROD DB server hostname/IP')
    parser.add_argument('--prod_sid',    required=True, help='PROD DB SID')
    parser.add_argument('--test_server', required=True, help='TEST DB server hostname/IP')
    parser.add_argument('--test_sid',    required=True, help='TEST DB SID')

    # Table details
    parser.add_argument('--table',  required=False,
                        help='Table name to copy from PROD to TEST')
    parser.add_argument('--schema', required=False, default='BATCHMGR',
                        help='Schema name — BATCHMGR (default) or SCPOMGR')

    # Credentials -- separate enc files for PROD and TEST (same user, different passwords)
    parser.add_argument('--prod_creds',  required=True,
                        help='Path to encrypted credentials file for PROD (.enc)')
    parser.add_argument('--test_creds',  required=True,
                        help='Path to encrypted credentials file for TEST (.enc)')
    parser.add_argument('--private_key', required=False, default='_utilkey.pem',
                        help='Path to private key file (default: _utilkey.pem in current folder)')

    args = parser.parse_args()

    # Validate schema
    if args.schema.upper() not in ('BATCHMGR', 'SCPOMGR'):
        raise ValueError(f"Invalid schema '{args.schema}'. Use BATCHMGR or SCPOMGR.")
        
    schema = args.schema.upper()
    
    if args.table:
        table = args.table.strip().upper()
    else:
        table = input("Enter table name to copy from PROD to TEST: ").strip().upper()
        
    if not table:
        raise ValueError("Table name cannot be empty.")
    


    schema = args.schema.upper()

    log("=" * 60)
    log(f"  PROD to TEST Copy")
    log(f"  Table  : {schema}.{table}")
    log(f"  PROD   : {args.prod_server}/{args.prod_sid}")
    log(f"  TEST   : {args.test_server}/{args.test_sid}")
    log(f"  Run ID : {TIMESTAMP}")
    log("=" * 60)

    # Decrypt credentials separately for PROD and TEST (runtime only -- never stored)
    prod_user, prod_password = decrypt_credentials(args.prod_creds, args.private_key)
    test_user, test_password = decrypt_credentials(args.test_creds, args.private_key)

    # Connect to both DBs separately
    prod_engine = get_engine(args.prod_server, args.prod_sid, prod_user, prod_password, label='PROD')
    test_engine = get_engine(args.test_server, args.test_sid, test_user, test_password, label='TEST')

    # Pre-flight checks
    if not table_exists(prod_engine, schema, table):
        raise ValueError(f"Table {schema}.{table} not found on PROD. Check the table name.")

    
    # Ensure table exists on TEST (auto-create with confirmation)
    if not table_exists(test_engine, schema, table):
        confirm = input(
            f"Table {schema}.{table} does not exist on TEST.\n"
            f"Do you want to create it from PROD structure? (yes/no): "
        ).strip().lower()

        if confirm != "yes":
            raise RuntimeError(
                f"Operation cancelled. TEST table {schema}.{table} was not created.")

    create_table_on_test(prod_engine, test_engine, schema, table)

    if not table_exists(test_engine, schema, table):
        create_table_on_test(prod_engine, test_engine, schema, table)

    bkp_table = None

    try:
        bkp_table = step1_create_backup(prod_engine, schema, table)
        step2_verify_backup(prod_engine, schema, table, bkp_table)
        df = step3_fetch_from_prod(prod_engine, schema, bkp_table)
        step4_push_to_test(test_engine, schema, table, df)
        step5_drop_backup(prod_engine, schema, bkp_table)

        log("=" * 60)
        log(f"  SUCCESS: {schema}.{table} copied to TEST.")
        log(f"  Run ID : {TIMESTAMP}")
        log("=" * 60)

    except Exception as e:
        log(f"FAILED: {e}")

        # Cleanup backup if it was created before failure
        if bkp_table:
            try:
                log("Cleaning up backup table after failure...")
                step5_drop_backup(prod_engine, schema, bkp_table)
            except Exception as cleanup_err:
                log(f"Cleanup failed: {cleanup_err} — drop {schema}.{bkp_table} manually on PROD.")

        raise


if __name__ == "__main__":
    main()
