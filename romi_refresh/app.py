import streamlit as st
from copy_prod_to_test_core import run_copy
import tempfile


# ============================================================
# FIXED ENVIRONMENT CONFIG (NO USER INPUT)
# ============================================================

PROD_SERVER = "tsbe471503001"
PROD_SID = "TSM2BAL5"

TEST_SERVER = "tsbe471503001"
TEST_SID = "DVHD76M6"


# ============================================================
# PAGE CONFIG
# ============================================================

st.set_page_config(
    page_title="Azure Database Refresh - Oracle",
    page_icon="🔄",
    layout="centered"
)

st.title("Azure Database Refresh - Oracle")
st.caption("PROD → TEST Oracle Database Refresh")
st.divider()


# ============================================================
# LOG AREA
# ============================================================

log_box = st.empty()
log_lines = []


def ui_logger(message):
    log_lines.append(message)
    log_box.text("\n".join(log_lines[-30:]))


# ============================================================
# FILE SAVE HELPER
# ============================================================

def save_uploaded_file(uploaded_file):
    tmp = tempfile.NamedTemporaryFile(delete=False)
    tmp.write(uploaded_file.read())
    tmp.close()
    return tmp.name


# ============================================================
# FORM
# ============================================================

with st.form("db_refresh_form"):

    st.subheader("Request Details")
    st.text_input("Opened By", value="Madhan P", disabled=True)
    requested_for = st.text_input("Requested For *")

    st.divider()
    st.subheader("Source (PROD)")
    st.text_input("Source Server Name", value=PROD_SERVER, disabled=True)
    st.text_input("Source DB (SID)", value=PROD_SID, disabled=True)
    prod_creds = st.file_uploader("PROD Credentials (.enc) *", type=["enc"])

    st.divider()
    st.subheader("Target (TEST)")
    st.text_input("Target Server Name", value=TEST_SERVER, disabled=True)
    st.text_input("Target DB (SID)", value=TEST_SID, disabled=True)
    test_creds = st.file_uploader("TEST Credentials (.enc) *", type=["enc"])

    st.divider()
    st.subheader("Table Details")
    schema = st.selectbox("Schema *", ["BATCHMGR", "SCPOMGR"])
    table = st.text_input("Table Name *")

    create_if_missing = st.checkbox(
        "Create TEST table if it does not exist",
        value=True
    )

    private_key = st.file_uploader("Private Key (.pem)", type=["pem"])

    submit = st.form_submit_button("🚀 Start Database Refresh")


# ============================================================
# EXECUTION
# ============================================================

if submit:
    if not all([
        requested_for,
        table,
        prod_creds,
        test_creds
    ]):
        st.error("Please fill all mandatory fields (*)")

    else:
        st.info("Database refresh started…")

        prod_creds_path = save_uploaded_file(prod_creds)
        test_creds_path = save_uploaded_file(test_creds)

        if private_key:
            private_key_path = save_uploaded_file(private_key)
        else:
            private_key_path = "_utilkey.pem"

        try:
            run_copy(
                prod_server=PROD_SERVER,
                prod_sid=PROD_SID,
                test_server=TEST_SERVER,
                test_sid=TEST_SID,
                schema=schema,
                table=table.upper(),
                prod_creds=prod_creds_path,
                test_creds=test_creds_path,
                create_if_missing=create_if_missing,
                private_key=private_key_path,
                ui_logger=ui_logger
            )

            st.success("✅ Database refresh completed successfully")

        except Exception as e:
            st.error(f"❌ Failed: {e}")