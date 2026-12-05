"""Environment-variable names and store/collection names shared across tickets.

NOT FOR DEPLOYMENT: this is a local hackathon CLI. Provider keys are read from environment variables by the
adapter that needs them (section 16.1, 22.9) and never logged, committed or written to run cards.
The outcome-store path variable is set only for the evaluator process (section 4.5).
"""
from __future__ import annotations

# Non-secret paths/config
DESK_DECISION_DB = "DESK_DECISION_DB"        # decision store (SQLite file path)
DESK_OUTCOME_DB = "DESK_OUTCOME_DB"          # outcome store: evaluator process ONLY
DESK_RELEASED_LABELS = "DESK_RELEASED_LABELS"  # released-labels file A9 writes and A4 reads
DESK_RUNS_DIR = "DESK_RUNS_DIR"              # default ./runs
DESK_LAKE_DIR = "DESK_LAKE_DIR"              # default ./data/lake (A2)

# Secret names (values read only by their adapter; never echoed)
SECRET_VARS = (
    "DATABENTO_API_KEY", "APCA_API_KEY_ID", "APCA_API_SECRET_KEY", "LLM_API_KEY", "TYPESAFE_API_KEY",
    "MONGODB_URI_DECISION", "MONGODB_URI_EVAL", "MONGODB_URI_VIEWER", "YDC_API_KEY",
    "ARCHIL_MOUNT_TOKEN_LAKE", "ARCHIL_MOUNT_TOKEN_ORACLE",
)
NON_SECRET_VARS = ("SEC_USER_AGENT", "MODEL_ID")

# Decision-store collections (section 11.2). Journal is a separate append-only table.
DECISION_COLLECTIONS = (
    "runs", "events", "sources", "claims", "research_jobs", "move_forecasts", "opportunities", "snapshots",
    "intents", "broker_events", "models", "evidence_chunks",
)
# Outcome-store collections (evaluator only)
OUTCOME_COLLECTIONS = ("labels", "actual_releases", "evaluations", "released_labels")

# Run directory files (section 16.3)
RUN_FILES = {
    "run_card": "run.json",
    "manifest": "manifest.csv",
    "sources": "sources.csv",
    "decisions": "decisions.csv",          # decisions.parquet also written when pyarrow is present
    "decisions_parquet": "decisions.parquet",
    "fills": "fills.csv",
    "journal": "journal.csv",
    "events_log": "events.jsonl",          # structured events (section 12.1)
    "nav": "nav.csv",
    "move_forecasts": "move_forecasts.parquet",
    "missingness": "missingness.csv",
    "extraction_eval": "extraction_eval.csv",
    "scorecard_json": "scorecard.json",
    "scorecard_md": "scorecard.md",
    "stress": "stress.json",
    "prospective_dir": "prospective",
    "event_rows": "event_rows.csv",        # per-event 'one sized position if admitted' rows (18.4)
}

RUN_FILES["opportunities"] = "opportunities.jsonl"   # canonical JSON OpportunityPlan per line (A8 writes)
RUN_FILES["labels_dir_note"] = "labels never live in the run dir; they stay in the outcome store"

# Column contracts for run-directory CSVs (writers: A8 replay; readers: A9, A10, A11, A13).
# Decimal -> canonical string, datetime -> canonical UTC string, tuples -> '|'-joined, bool -> 'true'/'false'.
RUN_COLUMNS = {
    "decisions.csv": [
        "run_id", "account_id", "arm", "policy", "event_id", "issuer", "partition", "snapshot_id", "v", "limit",
        "proposed_quantity", "authorized_quantity", "action", "primary_reason", "flags", "entry_frame",
        "entry_price", "exit_quantity", "exit_proceeds_cents", "entry_cost_cents", "realized_pnl_cents",
        "research_cost_usd", "nav_complete",
    ],
    "journal.csv": [
        "seq", "event_id", "run_id", "account_id", "ts", "kind", "cash_delta_cents", "reserved_delta_cents",
        "position_key", "quantity", "price", "fee_cents", "ref", "issuer", "note", "cash_after_cents",
        "reserved_after_cents",
    ],
    "fills.csv": [
        "broker_event_id", "intent_id", "account_id", "kind", "side", "frame_end", "quantity", "price",
        "sequence", "flags",
    ],
    "nav.csv": [  # observed valuation grid: decision and exit frames only (18.5)
        "account_id", "ts", "cash_cents", "reserved_cents", "inventory_bid_cents", "nav_cents", "nav_complete",
    ],
    "event_rows.csv": [  # 'one sized position if admitted' per account x event, independent of cash path (18.4)
        "account_id", "arm", "policy", "event_id", "issuer", "release_date", "admitted", "closed", "quantity",
        "pnl_cents", "research_cost_cents", "r_pkg",
    ],
}
