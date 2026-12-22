import base64
import hmac
import os
import shutil
import threading
import time
from datetime import timedelta
from functools import wraps
from pathlib import Path

import bcrypt
import boto3
import boto3.s3.transfer
import psycopg2
import psycopg2.extras
from botocore.exceptions import ClientError

# pyrefly: ignore [missing-import]
from flask import (
    Flask,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
# pyrefly: ignore [missing-import]
from flask_compress import Compress
# pyrefly: ignore [missing-import]
from flask_limiter import Limiter
# pyrefly: ignore [missing-import]
from flask_limiter.util import get_remote_address
# pyrefly: ignore [missing-import]
from werkzeug.utils import secure_filename
# pyrefly: ignore [missing-import]
from dotenv import load_dotenv

from utils.timing import stage_timer, report_timings
from utils.data_loader import load_dataset
from utils.api import analysis_payload, normalize_preview_rows
from utils.sources import SourceError, available_sources, load_source
from utils.compare import compare_datasets
from utils.explore import ExplorationError, apply_exploration, build_custom_chart_data
from utils.quality import run_data_quality_checks
from utils.saved_analyses import SavedAnalysisStore, render_report_csv, render_report_html
from utils.workspaces import (
    WorkspacePermissionError,
    WorkspaceService,
    can_comment,
    can_edit,
    can_manage_members,
)
from utils.analysis import (
    basic_statistics,
    column_overview,
    generate_text_insights,
    preview_table,
)
from utils.visualization import create_charts

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
load_dotenv(override=True)

# ---------------------------------------------------------------------------
# Logging (all app-level output goes through here, never print())
# ---------------------------------------------------------------------------
# Root handler/format is configured in utils.timing on import; here we pick
# the level and create the app-scoped logger.
import logging

logger = logging.getLogger("clearlytics.app")
logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_FOLDER = BASE_DIR / "uploads"
CHART_FOLDER  = BASE_DIR / "static" / "charts"
SAVED_ANALYSES_DIR = BASE_DIR / "saved_analyses"

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(CHART_FOLDER,  exist_ok=True)
analysis_store = SavedAnalysisStore(SAVED_ANALYSES_DIR)

# Clear local uploads on start (keeps ephemeral hosting clean)
for _f in list(os.listdir(UPLOAD_FOLDER)):
    _fp = UPLOAD_FOLDER / _f
    if _fp.is_file():
        try:
            os.remove(_fp)
        except Exception:
            pass

ALLOWED_EXTENSIONS = {
    ".csv", ".tsv", ".tab",                       # delimited
    ".json", ".ndjson", ".jsonl",                  # json flavors
    ".parquet", ".avro",                          # columnar/big-data
    ".arrow", ".feather", ".ipc",                  # arrow ipc
    ".xlsx", ".xls", ".xlsb", ".ods",              # excel family
}

# ---------------------------------------------------------------------------
# Database (Neon / PostgreSQL)
# ---------------------------------------------------------------------------
DATABASE_URL = os.getenv("DATABASE_URL")  # postgres://user:pass@host/db?sslmode=require


def get_db():
    """Return a fresh psycopg2 connection. Caller must close it."""
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set in .env")
    conn = psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)
    conn.autocommit = False
    return conn


workspace_service = WorkspaceService(get_db)


# ---------------------------------------------------------------------------
# Object Storage (Neon Object Storage, S3-compatible; also works with R2/B2/S3)
# ---------------------------------------------------------------------------
# Neon writes AWS-standard names (AWS_ENDPOINT_URL_S3, AWS_ACCESS_KEY_ID,
# AWS_SECRET_ACCESS_KEY, AWS_REGION) via `neon env pull`; we accept those first
# and fall back to the STORAGE_* names. A valid Neon storage secret is an
# nsk_live_... value — a nak_live_... access key paired with anything else
# signs to SignatureDoesNotMatch.
def _env_first(*names: str, default: str = "") -> str:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return default


STORAGE_ENDPOINT   = _env_first("AWS_ENDPOINT_URL_S3", "STORAGE_ENDPOINT")
STORAGE_ACCESS_KEY = _env_first("AWS_ACCESS_KEY_ID", "STORAGE_ACCESS_KEY")
STORAGE_SECRET_KEY = _env_first("AWS_SECRET_ACCESS_KEY", "STORAGE_SECRET_KEY")
STORAGE_BUCKET     = _env_first("AWS_BUCKET", "STORAGE_BUCKET", default="data")
STORAGE_REGION     = _env_first("AWS_REGION", "STORAGE_REGION", default="ap-southeast-1")


def get_s3():
    """boto3 client for the S3-compatible endpoint (path-style addressing)."""
    kwargs = dict(
        aws_access_key_id=STORAGE_ACCESS_KEY,
        aws_secret_access_key=STORAGE_SECRET_KEY,
        region_name=STORAGE_REGION,
        config=boto3.session.Config(
            s3={"addressing_style": "path"},
            retries={"max_attempts": 2, "mode": "standard"},
            connect_timeout=5,
            read_timeout=10,
        ),
    )
    if STORAGE_ENDPOINT:
        kwargs["endpoint_url"] = STORAGE_ENDPOINT
    return boto3.client("s3", **kwargs)


def _classify_storage_error(err: ClientError) -> str:
    """Map Neon storage auth failures to their documented causes/fixes."""
    code = err.response.get("Error", {}).get("Code", "")
    if code == "SignatureDoesNotMatch":
        return (
            "Storage auth failed: wrong SECRET key (SignatureDoesNotMatch). Neon storage "
            "secrets are nsk_live_... values; reveal/rotate one with "
            "`neon credentials reveal <token_id>` or create a new credential with "
            "storage:read+storage:write scopes, then update AWS_SECRET_ACCESS_KEY."
        )
    if code == "InvalidAccessKeyId":
        return "Storage auth failed: wrong/revoked access key (InvalidAccessKeyId). Check AWS_ACCESS_KEY_ID."
    if code == "AccessDenied":
        return "Storage denied: credential lacks storage:read/storage:write scope or wrong branch lineage."
    return f"Storage error ({code}): {err}"


def storage_upload(local_path: str, object_key: str) -> bool:
    """
    Stream a local file to object storage. Never loads the file into memory:
    boto3 upload_fileobj uses multipart transfer for large payloads.
    Returns True on success.
    """
    if not (STORAGE_ACCESS_KEY and STORAGE_SECRET_KEY):
        logger.info("Storage not configured — skipping upload.")
        return False
    transfer_config = boto3.s3.transfer.TransferConfig(
        multipart_threshold=8 * 1024 * 1024,
        multipart_chunksize=8 * 1024 * 1024,
        max_concurrency=4,
    )
    for attempt in range(1, 4):
        try:
            with open(local_path, "rb") as fh:
                get_s3().upload_fileobj(fh, STORAGE_BUCKET, object_key, Config=transfer_config)
            logger.info("Storage upload OK — %s", object_key)
            return True
        except ClientError as err:
            logger.warning("Storage upload attempt %d/3 failed: %s", attempt, _classify_storage_error(err))
            if attempt < 3:
                time.sleep(2 ** (attempt - 1))
    return False


def storage_download(object_key: str) -> bytes | None:
    if not (STORAGE_ACCESS_KEY and STORAGE_SECRET_KEY):
        return None
    try:
        resp = get_s3().get_object(Bucket=STORAGE_BUCKET, Key=object_key)
        return resp["Body"].read()
    except ClientError as err:
        logger.warning("Storage download failed for '%s': %s", object_key, _classify_storage_error(err))
        return None


def storage_delete(user_id: str, filename: str | None = None) -> bool:
    """
    Delete cloud artifacts for a user.

    - filename given: removes that single object (user_id/filename)
    - filename None : removes every object under the user_id/ prefix
    Returns True if anything was deleted, False when unconfigured/absent.
    """
    if not (STORAGE_ACCESS_KEY and STORAGE_SECRET_KEY):
        return False
    try:
        s3 = get_s3()
        if filename:
            s3.delete_object(Bucket=STORAGE_BUCKET, Key=f"{user_id}/{filename}")
            logger.info("Storage object deleted — %s/%s", user_id, filename)
            return True

        prefix = f"{user_id}/"
        deleted_any = False
        token = None
        while True:
            kwargs = dict(Bucket=STORAGE_BUCKET, Prefix=prefix)
            if token:
                kwargs["ContinuationToken"] = token
            resp = s3.list_objects_v2(**kwargs)
            objects = [{"Key": o["Key"]} for o in resp.get("Contents", [])]
            for i in range(0, len(objects), 1000):
                batch = objects[i:i + 1000]
                s3.delete_objects(
                    Bucket=STORAGE_BUCKET,
                    Delete={"Objects": batch, "Quiet": True},
                )
                deleted_any = True
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")
        if deleted_any:
            logger.info("Storage prefix deleted — %s", prefix)
        return deleted_any
    except ClientError as err:
        logger.warning("Storage delete failed for '%s': %s", user_id, _classify_storage_error(err))
        return False


# ---------------------------------------------------------------------------
# Per-user local upload layout
# ---------------------------------------------------------------------------
# Local copies mirror the storage object layout: uploads/<user_id>/<filename>.
# A shared flat directory let concurrent users clobber each other's files.

def _user_upload_dir(user_id: str):
    user_dir = UPLOAD_FOLDER / user_id
    user_dir.mkdir(parents=True, exist_ok=True)
    return user_dir


def _local_path_for(user_id: str, filename: str):
    return _user_upload_dir(user_id) / filename


def _remove_local_file(user_id: str | None, filename: str | None) -> None:
    """Delete one user-scoped local upload (never touches other users' files)."""
    if not (user_id and filename):
        return
    path = UPLOAD_FOLDER / user_id / filename
    if path.exists():
        try:
            os.remove(path)
        except Exception:
            pass


def _list_user_datasets(user_id: str | None) -> list[str]:
    """Return sorted filenames stored locally for this user."""
    if not user_id:
        return []
    user_dir = UPLOAD_FOLDER / user_id
    if not user_dir.is_dir():
        return []
    return sorted(
        p.name for p in user_dir.iterdir()
        if p.is_file() and allowed_file(p.name)
    )


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def check_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode(), hashed.encode())


# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------
app = Flask(__name__)
Compress(app)
app.config["UPLOAD_FOLDER"] = str(UPLOAD_FOLDER)
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", "change-this-secret-key")
app.config["API_KEY"] = os.getenv("CLEARLYTICS_API_KEY") or os.getenv("API_KEY")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=365)
# Upload size cap; oversized requests are rejected before the handler runs
app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_UPLOAD_MB", "100")) * 1024 * 1024


def _api_requested() -> bool:
    return request.path == "/api" or request.path.startswith("/api/")


def _api_error(message: str, status: int, code: str):
    return jsonify({"error": message, "code": code}), status


@app.errorhandler(413)
def upload_too_large(_err):
    max_mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    if _api_requested():
        return _api_error(
            f"The upload exceeds the {max_mb} MB limit.", 413, "payload_too_large"
        )
    flash(f"That file is too large. The maximum upload size is {max_mb} MB.", "danger")
    return redirect(url_for("index"))


@app.errorhandler(429)
def rate_limited(_err):
    if _api_requested():
        return _api_error("Too many requests. Please try again later.", 429, "rate_limited")
    flash("Too many attempts. Please wait a minute and try again.", "warning")
    return redirect(request.referrer or url_for("login"))


# --- Rate limiting (auth endpoints only; swaps to redis when configured) ---

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri=os.getenv("RATELIMIT_STORAGE_URI", "memory://"),
)


# --- Password policy --------------------------------------------------------

def _password_problems(password: str) -> str | None:
    """Return the first unmet policy requirement, or None when acceptable."""
    if len(password) < 8:
        return "at least 8 characters"
    if not any(c.isdigit() for c in password):
        return "at least one digit"
    if not any(c.isalpha() for c in password):
        return "at least one letter"
    return None


# --- Request access log -----------------------------------------------------

@app.before_request
def _mark_request_start():
    g._req_start = time.perf_counter()


@app.after_request
def _log_request(response):
    duration_ms = (time.perf_counter() - g.get("_req_start", time.perf_counter())) * 1000
    log = logger.debug if request.path.startswith("/static/") else logger.info
    log("%s %s -> %s (%.1f ms)", request.method, request.path, response.status_code, duration_ms)
    return response


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user" not in session:
            flash("Please log in to access this page.", "warning")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def api_auth_required(f):
    """Allow an existing web session or a configured bearer/API key."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user" in session:
            return f(*args, **kwargs)

        expected = app.config.get("API_KEY") or os.getenv("CLEARLYTICS_API_KEY") or os.getenv("API_KEY")
        authorization = request.headers.get("Authorization", "")
        supplied = None
        if authorization.startswith("Bearer "):
            supplied = authorization[7:].strip()
        elif request.headers.get("X-API-Key"):
            supplied = request.headers.get("X-API-Key", "").strip()
        if expected and supplied and hmac.compare_digest(
            str(expected).encode("utf-8"), supplied.encode("utf-8")
        ):
            return f(*args, **kwargs)
        return _api_error(
            "Authentication required. Use a logged-in session or a valid API key.",
            401,
            "authentication_required",
        )
    return decorated


def allowed_file(filename: str) -> bool:
    _, ext = os.path.splitext(filename)
    return ext.lower() in ALLOWED_EXTENSIONS


# ---------------------------------------------------------------------------
# Routes – Auth
# ---------------------------------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
@limiter.limit("5/minute", methods=["POST"])
def login():
    if request.method == "POST":
        email    = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        try:
            conn = get_db()
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE email = %s", (email,))
                user = cur.fetchone()
            conn.close()
        except Exception as err:
            flash(f"Database error: {err}", "danger")
            return redirect(url_for("login"))

        if not user or not check_password(password, user["password_hash"]):
            flash("Invalid email or password.", "danger")
            return redirect(url_for("login"))

        session["user"]  = str(user["id"])
        session["email"] = user["email"]
        session.permanent = True
        flash("Successfully logged in!", "success")
        return redirect(url_for("index"))

    return render_template("login.html")


@app.route("/signup", methods=["GET", "POST"])
@limiter.limit("3/minute", methods=["POST"])
def signup():
    if request.method == "POST":
        email     = request.form.get("email", "").strip().lower()
        password  = request.form.get("password", "")
        full_name = request.form.get("full_name", "").strip()

        policy_problem = _password_problems(password)
        if policy_problem:
            flash(f"Password needs {policy_problem}.", "danger")
            return redirect(url_for("signup"))

        try:
            conn = get_db()
            pw_hash = hash_password(password)
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO users (email, full_name, password_hash) VALUES (%s, %s, %s) RETURNING id",
                    (email, full_name, pw_hash),
                )
                user_id = str(cur.fetchone()["id"])
            conn.commit()
            conn.close()
        except psycopg2.errors.UniqueViolation:
            flash("An account with this email already exists.", "danger")
            return redirect(url_for("login"))
        except Exception as err:
            flash(f"Signup failed: {err}", "danger")
            return redirect(url_for("signup"))

        # Log straight in — no email step
        session["user"]  = user_id
        session["email"] = email
        session.permanent = True
        flash("Account created! Welcome to Clearlytics.", "success")
        return redirect(url_for("index"))

    return render_template("signup.html")


@app.route("/logout")
def logout():
    user_id = session.get("user")
    filename = session.get("last_filename")
    if filename and user_id:
        _remove_local_file(user_id, filename)
        storage_delete(user_id, filename)
    session.clear()
    flash("Logged out successfully.", "success")
    return redirect(url_for("login"))


@app.route("/settings")
@login_required
def settings():
    return render_template("settings.html")


@app.route("/delete-account", methods=["POST"])
@login_required
def delete_account():
    user_id = session.get("user")
    try:
        # Cloud copies must never outlive the account
        storage_delete(user_id)
        # Local per-user directory goes too
        shutil.rmtree(UPLOAD_FOLDER / user_id, ignore_errors=True)

        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()
        conn.close()
        session.clear()
        flash("Your account has been permanently deleted.", "success")
        return redirect(url_for("signup"))
    except Exception as err:
        flash(f"Error deleting account: {err}", "danger")
        return redirect(url_for("settings"))


# ---------------------------------------------------------------------------
# Routes – File upload & dashboard
# ---------------------------------------------------------------------------

@app.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        if "user" not in session:
            flash("Please log in to upload a dataset.", "warning")
            return redirect(url_for("login"))

        file = request.files.get("data_file")
        if file is None or file.filename == "":
            flash("Please select a file to upload.", "warning")
            return redirect(url_for("index"))

        if not allowed_file(file.filename):
            flash("Unsupported file type. Please upload CSV, Excel, or JSON.", "danger")
            return redirect(url_for("index"))

        try:
            # Replace previous dataset (local copy + cloud object) for this user only
            old_filename = session.get("last_filename")
            if old_filename:
                _remove_local_file(session.get("user"), old_filename)
                storage_delete(session.get("user"), old_filename)

            filename   = secure_filename(file.filename)
            local_path = _local_path_for(session.get("user"), filename)

            # Stream the upload to disk in chunks — request memory stays flat
            local_path.parent.mkdir(parents=True, exist_ok=True)
            with open(local_path, "wb") as out:
                while True:
                    chunk = file.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)

            session["last_filename"] = filename

            # Stream to object storage in the background (multipart for large files)
            user_id    = session.get("user", "anonymous")
            object_key = f"{user_id}/{filename}"
            threading.Thread(
                target=storage_upload,
                args=(str(local_path), object_key),
                daemon=False,
            ).start()

            return redirect(url_for("dashboard"))

        except Exception as exc:
            flash(f"Error processing file: {exc}", "danger")
            return redirect(url_for("index"))

    return render_template("index.html", is_authenticated=("user" in session))


def _dashboard_context(df, filename, timings=None):
    """Build the shared dashboard context for files and remote sources."""
    timings = timings if timings is not None else {}
    with stage_timer("analysis (stats + overview + insights)", timings):
        preview_table_html = preview_table(df)
        summary_table = basic_statistics(df)
        column_info_table = column_overview(df)
        text_insights = generate_text_insights(df)
        quality_report = run_data_quality_checks(df)

    with stage_timer("visualization (plotly charts)", timings):
        charts = create_charts(df)

    report_timings(timings)
    return {
        "preview_table": preview_table_html,
        "summary_table": summary_table,
        "column_info_table": column_info_table,
        "text_insights": text_insights,
        "quality": quality_report,
        "all_columns": list(df.columns),
        "numeric_columns": [c for c in df.columns if df.schema[c].is_numeric()],
        "column_types": {c: str(df.schema[c]) for c in df.columns},
        "exploration_state": session.get("exploration_state") or {},
        "charts": charts,
        "row_count": len(df),
        "column_count": df.shape[1],
        "filename": filename,
    }


@app.route("/dashboard")
@login_required
def dashboard():
    filename = session.get("last_filename")
    if not filename:
        flash("No active session found. Please upload a file.", "warning")
        return redirect(url_for("index"))

    local_path = _local_path_for(session.get("user"), filename)

    if not local_path.exists():
        user_id = session.get("user", "anonymous")
        object_key = f"{user_id}/{filename}"
        file_bytes = storage_download(object_key)
        if file_bytes:
            with open(local_path, "wb") as fh:
                fh.write(file_bytes)
        else:
            flash("Your file is no longer available. Please re-upload.", "danger")
            session.pop("last_filename", None)
            return redirect(url_for("index"))

    timings = {}
    try:
        with stage_timer("load_dataset", timings):
            df = load_dataset(file_path=str(local_path))
        context = _dashboard_context(df, filename, timings)
        return render_template("dashboard.html", **context)
    except Exception as exc:
        flash(f"Error loading dashboard: {exc}", "danger")
        return redirect(url_for("index"))


@app.route("/sources", methods=["GET", "POST"])
@login_required
def sources():
    """Browser UI for the same remote connectors exposed by the JSON API."""
    if request.method == "GET":
        return render_template("sources.html")

    source_type = request.form.get("source_type", "").strip().lower()
    try:
        if source_type == "google_sheets":
            spreadsheet_id = request.form.get("spreadsheet_id", "").strip()
            sheet_name = request.form.get("sheet_name", "").strip() or None
            access_token = request.form.get("access_token", "").strip() or None
            config = {
                "type": "google_sheets",
                "spreadsheet_id": spreadsheet_id,
                "sheet_name": sheet_name,
                "access_token": access_token,
            }
            filename = f"{spreadsheet_id} — Google Sheets" if spreadsheet_id else "Google Sheets"
        elif source_type == "postgresql":
            config = {
                "type": "postgresql",
                "dsn": request.form.get("dsn", "").strip() or None,
                "query": request.form.get("query", "").strip() or None,
                "table": request.form.get("table", "").strip() or None,
                "schema": request.form.get("schema", "").strip() or None,
                "max_rows": request.form.get("max_rows", "10000"),
            }
            filename = config["table"] or "PostgreSQL query"
        elif source_type == "s3":
            config = {
                "type": "s3",
                "bucket": request.form.get("bucket", "").strip(),
                "key": request.form.get("key", "").strip(),
                "uri": request.form.get("uri", "").strip() or None,
                "filename": request.form.get("object_filename", "").strip() or None,
            }
            filename = config["key"] or config["uri"] or "S3 object"
        else:
            raise ValueError("Choose Google Sheets, PostgreSQL, or S3.")

        timings = {}
        with stage_timer("load_source", timings):
            df = load_source(config)
        context = _dashboard_context(df, filename, timings)
        return render_template("dashboard.html", **context)
    except Exception as exc:
        flash(f"Error loading source: {exc}", "danger")
        return redirect(url_for("sources"))


@app.route("/compare", methods=["GET", "POST"])
@login_required
def compare():
    """Compare two authorized datasets or uploaded files side-by-side without mutation."""
    user_id = session.get("user")
    available = _list_user_datasets(user_id)

    if request.method == "GET":
        return render_template(
            "compare.html",
            available_datasets=available,
            result=None,
            selected_a=session.get("last_filename") or "",
            selected_b="",
        )

    def _load_side(slot: str, label: str):
        uploaded = request.files.get(f"file_{slot}")
        if uploaded and uploaded.filename:
            fname = secure_filename(uploaded.filename)
            if not fname or not allowed_file(fname):
                raise ValueError(f"Unsupported file type for {label}. Please upload a supported dataset.")
            raw = uploaded.stream.read()
            df = load_dataset(file_content=raw, filename=fname)
            return df, fname

        chosen = (request.form.get(f"existing_{slot}") or "").strip()
        if chosen:
            safe_name = secure_filename(chosen)
            if safe_name != chosen or safe_name not in available:
                raise ValueError(f"Selected file '{chosen}' for {label} was not found in your workspace.")
            path = _local_path_for(user_id, safe_name)
            df = load_dataset(file_path=str(path))
            return df, safe_name

        raise ValueError(f"Please choose a saved dataset or upload a file for {label}.")

    try:
        df_a, name_a = _load_side("a", "Dataset A (baseline)")
        df_b, name_b = _load_side("b", "Dataset B (comparison)")
        result = compare_datasets(df_a, df_b, name_a=name_a, name_b=name_b)
        return render_template(
            "compare.html",
            available_datasets=available,
            result=result,
            selected_a=request.form.get("existing_a", ""),
            selected_b=request.form.get("existing_b", ""),
        )
    except Exception as exc:
        flash(f"Comparison failed: {exc}", "danger")
        return render_template(
            "compare.html",
            available_datasets=available,
            result=None,
            selected_a=request.form.get("existing_a", ""),
            selected_b=request.form.get("existing_b", ""),
        ), 400


@app.route("/api/explore", methods=["POST"])
@login_required
def api_explore():
    filename = session.get("last_filename")
    if not filename:
        return jsonify({"error": "No active dataset in session."}), 400
    local_path = _local_path_for(session.get("user"), filename)
    if not local_path.exists():
        return jsonify({"error": "Active dataset file is unavailable."}), 404

    payload = request.get_json(silent=True) or {}
    try:
        df = load_dataset(file_path=str(local_path))
        filtered_df, meta = apply_exploration(
            df,
            filters=payload.get("filters"),
            search=payload.get("search", ""),
            sort_by=payload.get("sort_by"),
            sort_dir=payload.get("sort_dir", "asc"),
            columns=payload.get("columns"),
            preview_limit=payload.get("preview_limit", 50),
        )
        custom_chart = None
        chart_cfg = payload.get("custom_chart")
        if isinstance(chart_cfg, dict) and chart_cfg.get("x_col"):
            custom_chart = build_custom_chart_data(
                filtered_df,
                chart_type=chart_cfg.get("chart_type", "bar"),
                x_col=chart_cfg.get("x_col"),
                y_col=chart_cfg.get("y_col") or None,
                agg=chart_cfg.get("agg", "mean"),
            )

        session["exploration_state"] = {
            "filters": meta["filters"],
            "search": meta["search"],
            "sort_by": meta["sort_by"],
            "sort_dir": meta["sort_dir"],
            "columns": meta["selected_columns"],
            "custom_chart": chart_cfg if isinstance(chart_cfg, dict) else {},
        }
        quality = run_data_quality_checks(filtered_df)
        return jsonify({"meta": meta, "quality": quality, "custom_chart": custom_chart}), 200
    except ExplorationError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Exploration failed: {exc}"}), 500


@app.route("/api/explore/reset", methods=["POST"])
@login_required
def api_explore_reset():
    session.pop("exploration_state", None)
    return jsonify({"ok": True}), 200


@app.route("/api/quality", methods=["POST"])
@login_required
def api_quality():
    filename = session.get("last_filename")
    if not filename:
        return jsonify({"error": "No active dataset in session."}), 400
    local_path = _local_path_for(session.get("user"), filename)
    if not local_path.exists():
        return jsonify({"error": "Active dataset file is unavailable."}), 404
    payload = request.get_json(silent=True) or {}
    try:
        df = load_dataset(file_path=str(local_path))
        iqr_mult = float(payload.get("iqr_multiplier", 1.5))
        hc_thresh = int(payload.get("high_cardinality_threshold", 50))
        report = run_data_quality_checks(
            df,
            iqr_multiplier=iqr_mult,
            high_cardinality_threshold=hc_thresh,
        )
        return jsonify({"quality": report}), 200
    except Exception as exc:
        return jsonify({"error": f"Quality check failed: {exc}"}), 400


@app.route("/reports")
@login_required
def reports():
    user_id = session.get("user")
    items = analysis_store.list_for_user(user_id)
    editable_workspaces = []
    try:
        editable_workspaces = [
            ws for ws in workspace_service.list_workspaces_for_user(user_id)
            if can_edit(ws.get("role"))
        ]
    except Exception:
        editable_workspaces = []
    return render_template("reports.html", reports=items, workspaces=editable_workspaces)


@app.route("/reports/save", methods=["POST"])
@login_required
def save_report():
    filename = session.get("last_filename")
    if not filename:
        flash("Upload a dataset before saving an analysis.", "warning")
        return redirect(url_for("index"))

    name = (request.form.get("name") or "").strip() or f"Analysis — {filename}"
    user_id = session.get("user")
    local_path = _local_path_for(user_id, filename)
    row_count, col_count = 0, 0
    insights, q_summary = [], {}
    if local_path.exists():
        try:
            df = load_dataset(file_path=str(local_path))
            row_count, col_count = df.height, df.width
            insights = generate_text_insights(df)
            q_summary = run_data_quality_checks(df)["summary"]
        except Exception:
            pass

    exp = session.get("exploration_state") or {}
    record = analysis_store.save(
        user_id,
        name=name,
        filename=filename,
        row_count=row_count,
        column_count=col_count,
        exploration=exp,
        chart_config=exp.get("custom_chart") or {},
        insights=insights,
        quality_summary=q_summary,
    )
    flash(f"Saved analysis '{record['name']}'.", "success")
    return redirect(url_for("reports"))


@app.route("/reports/<analysis_id>")
@login_required
def open_report(analysis_id: str):
    record = analysis_store.get(session.get("user"), analysis_id)
    if not record:
        flash("Saved analysis not found.", "danger")
        return redirect(url_for("reports"))
    if record.get("filename"):
        session["last_filename"] = record["filename"]
    session["exploration_state"] = record.get("exploration") or {}
    return redirect(url_for("dashboard"))


@app.route("/reports/<analysis_id>/rename", methods=["POST"])
@login_required
def rename_report(analysis_id: str):
    new_name = (request.form.get("name") or "").strip()
    try:
        updated = analysis_store.rename(session.get("user"), analysis_id, new_name)
        if not updated:
            flash("Saved analysis not found.", "danger")
        else:
            flash(f"Renamed to '{updated['name']}'.", "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    return redirect(url_for("reports"))


@app.route("/reports/<analysis_id>/delete", methods=["POST"])
@login_required
def delete_report(analysis_id: str):
    if analysis_store.delete(session.get("user"), analysis_id):
        flash("Saved analysis deleted.", "success")
    else:
        flash("Saved analysis not found.", "danger")
    return redirect(url_for("reports"))


@app.route("/reports/<analysis_id>/share", methods=["POST"])
@login_required
def share_report(analysis_id: str):
    record = analysis_store.enable_share(session.get("user"), analysis_id)
    if not record:
        flash("Saved analysis not found.", "danger")
        return redirect(url_for("reports"))
    share_url = url_for("view_shared_report", token=record["share_token"], _external=True)
    flash(f"Share link enabled: {share_url}", "success")
    return redirect(url_for("reports"))


@app.route("/reports/<analysis_id>/revoke", methods=["POST"])
@login_required
def revoke_report(analysis_id: str):
    record = analysis_store.revoke_share(session.get("user"), analysis_id)
    if record:
        flash("Share link revoked. This report is private again.", "success")
    else:
        flash("Saved analysis not found.", "danger")
    return redirect(url_for("reports"))


@app.route("/reports/<analysis_id>/export/<fmt>")
@login_required
def export_report(analysis_id: str, fmt: str):
    record = analysis_store.get(session.get("user"), analysis_id)
    if not record:
        flash("Saved analysis not found.", "danger")
        return redirect(url_for("reports"))
    safe_base = secure_filename(record.get("name") or "analysis") or "analysis"
    if fmt == "html":
        html_doc = render_report_html(record)
        return (
            html_doc,
            200,
            {
                "Content-Type": "text/html; charset=utf-8",
                "Content-Disposition": f'attachment; filename="{safe_base}.html"',
            },
        )
    if fmt == "csv":
        csv_doc = render_report_csv(record)
        return (
            csv_doc,
            200,
            {
                "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": f'attachment; filename="{safe_base}.csv"',
            },
        )
    flash("Unsupported export format.", "warning")
    return redirect(url_for("reports"))


@app.route("/shared/<token>")
def view_shared_report(token: str):
    record = analysis_store.get_by_share_token(token)
    if not record:
        return "Shared report not found or link has been revoked.", 404
    return render_report_html(record), 200, {"Content-Type": "text/html; charset=utf-8"}


# ---------------------------------------------------------------------------
# Routes – Workspaces, Permissions & Comments
# ---------------------------------------------------------------------------

@app.route("/workspaces", methods=["GET", "POST"])
@login_required
def workspaces():
    user_id = session.get("user")
    if request.method == "POST":
        name = request.form.get("name", "")
        description = request.form.get("description", "")
        try:
            ws = workspace_service.create_workspace(user_id, name, description)
            flash(f"Created workspace '{ws['name']}'.", "success")
            return redirect(url_for("workspace_detail", workspace_id=ws["id"]))
        except ValueError as exc:
            flash(str(exc), "warning")
        except Exception as err:
            flash(f"Could not create workspace: {err}", "danger")
        return redirect(url_for("workspaces"))

    try:
        items = workspace_service.list_workspaces_for_user(user_id)
    except Exception as err:
        flash(f"Could not load workspaces: {err}", "danger")
        items = []
    return render_template("workspaces.html", workspaces=items)


@app.route("/workspaces/<workspace_id>")
@login_required
def workspace_detail(workspace_id: str):
    user_id = session.get("user")
    try:
        ws = workspace_service.get_workspace_for_user(workspace_id, user_id)
        if not ws:
            flash("Workspace not found or you do not have access.", "danger")
            return redirect(url_for("workspaces"))
        members = workspace_service.list_members(workspace_id, user_id)
        analyses = workspace_service.list_workspace_analyses(workspace_id, user_id)
        my_saved = analysis_store.list_for_user(user_id) if can_edit(ws.get("role")) else []
    except WorkspacePermissionError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("workspaces"))
    except Exception as err:
        flash(f"Error loading workspace: {err}", "danger")
        return redirect(url_for("workspaces"))

    return render_template(
        "workspace_detail.html",
        workspace=ws,
        members=members,
        analyses=analyses,
        my_saved=my_saved,
        is_owner=can_manage_members(ws.get("role")),
        is_editor=can_edit(ws.get("role")),
        can_comment=can_comment(ws.get("role")),
    )


@app.route("/workspaces/<workspace_id>/delete", methods=["POST"])
@login_required
def delete_workspace(workspace_id: str):
    try:
        workspace_service.delete_workspace(workspace_id, session.get("user"))
        flash("Workspace deleted.", "success")
    except WorkspacePermissionError as exc:
        flash(str(exc), "danger")
    except Exception as err:
        flash(f"Could not delete workspace: {err}", "danger")
    return redirect(url_for("workspaces"))


@app.route("/workspaces/<workspace_id>/members", methods=["POST"])
@login_required
def manage_workspace_member(workspace_id: str):
    email = request.form.get("email", "")
    role = request.form.get("role", "viewer")
    try:
        member = workspace_service.add_or_update_member(
            workspace_id, session.get("user"), email, role
        )
        flash(f"Updated {member['email']} to {member['role']}.", "success")
    except (WorkspacePermissionError, ValueError) as exc:
        flash(str(exc), "warning" if isinstance(exc, ValueError) else "danger")
    except Exception as err:
        flash(f"Could not update member: {err}", "danger")
    return redirect(url_for("workspace_detail", workspace_id=workspace_id))


@app.route("/workspaces/<workspace_id>/members/<target_user_id>/remove", methods=["POST"])
@login_required
def remove_workspace_member(workspace_id: str, target_user_id: str):
    try:
        workspace_service.remove_member(workspace_id, session.get("user"), target_user_id)
        flash("Member removed from workspace.", "success")
    except (WorkspacePermissionError, ValueError) as exc:
        flash(str(exc), "warning" if isinstance(exc, ValueError) else "danger")
    except Exception as err:
        flash(f"Could not remove member: {err}", "danger")
    return redirect(url_for("workspace_detail", workspace_id=workspace_id))


@app.route("/workspaces/<workspace_id>/analyses", methods=["POST"])
@login_required
def add_workspace_analysis(workspace_id: str):
    user_id = session.get("user")
    analysis_id = (request.form.get("analysis_id") or "").strip()
    next_url = request.form.get("next") or url_for("workspace_detail", workspace_id=workspace_id)
    record = analysis_store.get(user_id, analysis_id)
    if not record:
        flash("Saved analysis not found.", "danger")
        return redirect(next_url)
    try:
        workspace_service.add_analysis_to_workspace(
            workspace_id,
            user_id,
            owner_id=user_id,
            analysis_id=record["id"],
            name=record["name"],
            filename=record.get("filename") or "",
        )
        flash(f"Added '{record['name']}' to workspace.", "success")
    except WorkspacePermissionError as exc:
        flash(str(exc), "danger")
    except Exception as err:
        flash(f"Could not add analysis: {err}", "danger")
    return redirect(next_url)


@app.route("/workspaces/<workspace_id>/analyses/<analysis_id>")
@login_required
def workspace_analysis_detail(workspace_id: str, analysis_id: str):
    user_id = session.get("user")
    try:
        ws = workspace_service.get_workspace_for_user(workspace_id, user_id)
        if not ws:
            flash("Workspace not found or you do not have access.", "danger")
            return redirect(url_for("workspaces"))
        item = workspace_service.get_workspace_analysis(workspace_id, user_id, analysis_id)
        if not item:
            flash("Analysis not found in this workspace.", "danger")
            return redirect(url_for("workspace_detail", workspace_id=workspace_id))
        record = analysis_store.get(item["owner_id"], analysis_id)
        comments = workspace_service.list_comments(workspace_id, user_id, analysis_id)
    except WorkspacePermissionError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("workspaces"))
    except Exception as err:
        flash(f"Could not load analysis: {err}", "danger")
        return redirect(url_for("workspace_detail", workspace_id=workspace_id))

    return render_template(
        "workspace_analysis.html",
        workspace=ws,
        item=item,
        record=record,
        comments=comments,
        is_editor=can_edit(ws.get("role")),
        can_comment=can_comment(ws.get("role")),
        current_user_id=user_id,
    )


@app.route("/workspaces/<workspace_id>/analyses/<analysis_id>/open", methods=["POST"])
@login_required
def open_workspace_analysis(workspace_id: str, analysis_id: str):
    user_id = session.get("user")
    try:
        item = workspace_service.get_workspace_analysis(workspace_id, user_id, analysis_id)
        if not item:
            flash("Analysis not found in this workspace.", "danger")
            return redirect(url_for("workspace_detail", workspace_id=workspace_id))
        record = analysis_store.get(item["owner_id"], analysis_id)
        if not record:
            flash("Underlying analysis snapshot is missing.", "danger")
            return redirect(url_for("workspace_detail", workspace_id=workspace_id))
        if record.get("filename"):
            session["last_filename"] = record["filename"]
        session["exploration_state"] = record.get("exploration") or {}
        return redirect(url_for("dashboard"))
    except WorkspacePermissionError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("workspaces"))


@app.route("/workspaces/<workspace_id>/analyses/<analysis_id>/rename", methods=["POST"])
@login_required
def rename_workspace_analysis(workspace_id: str, analysis_id: str):
    new_name = request.form.get("name", "")
    try:
        workspace_service.update_workspace_analysis_name(
            workspace_id, session.get("user"), analysis_id, new_name
        )
        flash("Workspace analysis renamed.", "success")
    except (WorkspacePermissionError, ValueError) as exc:
        flash(str(exc), "warning" if isinstance(exc, ValueError) else "danger")
    except Exception as err:
        flash(f"Could not rename analysis: {err}", "danger")
    return redirect(url_for("workspace_analysis_detail", workspace_id=workspace_id, analysis_id=analysis_id))


@app.route("/workspaces/<workspace_id>/analyses/<analysis_id>/remove", methods=["POST"])
@login_required
def remove_workspace_analysis(workspace_id: str, analysis_id: str):
    try:
        workspace_service.remove_analysis_from_workspace(
            workspace_id, session.get("user"), analysis_id
        )
        flash("Analysis removed from workspace.", "success")
    except WorkspacePermissionError as exc:
        flash(str(exc), "danger")
    except Exception as err:
        flash(f"Could not remove analysis: {err}", "danger")
    return redirect(url_for("workspace_detail", workspace_id=workspace_id))


@app.route("/workspaces/<workspace_id>/analyses/<analysis_id>/comments", methods=["POST"])
@login_required
def add_workspace_comment(workspace_id: str, analysis_id: str):
    user_id = session.get("user")
    author_email = session.get("email") or "member"
    body = request.form.get("body", "")
    try:
        workspace_service.add_comment(
            workspace_id, user_id, author_email, analysis_id, body
        )
        flash("Comment posted.", "success")
    except (WorkspacePermissionError, ValueError) as exc:
        flash(str(exc), "warning" if isinstance(exc, ValueError) else "danger")
    except Exception as err:
        flash(f"Could not post comment: {err}", "danger")
    return redirect(url_for("workspace_analysis_detail", workspace_id=workspace_id, analysis_id=analysis_id))


@app.route("/workspaces/<workspace_id>/analyses/<analysis_id>/comments/<comment_id>/delete", methods=["POST"])
@login_required
def delete_workspace_comment(workspace_id: str, analysis_id: str, comment_id: str):
    try:
        workspace_service.delete_comment(workspace_id, session.get("user"), comment_id)
        flash("Comment deleted.", "success")
    except WorkspacePermissionError as exc:
        flash(str(exc), "danger")
    except Exception as err:
        flash(f"Could not delete comment: {err}", "danger")
    return redirect(url_for("workspace_analysis_detail", workspace_id=workspace_id, analysis_id=analysis_id))


@app.route("/new-file")
@login_required
def new_file():
    user_id = session.get("user")
    filename = session.get("last_filename")
    if filename:
        _remove_local_file(user_id, filename)
        storage_delete(user_id, filename)
    session.pop("last_filename", None)
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Routes – Programmatic sources, uploads & analysis
# ---------------------------------------------------------------------------

def _api_dataset_error(exc: Exception):
    if isinstance(exc, SourceError):
        return _api_error(str(exc), 400, "source_error")
    if isinstance(exc, (ValueError, ImportError)):
        return _api_error(str(exc), 400, "invalid_dataset")
    logger.exception("Programmatic analysis failed")
    return _api_error("The dataset could not be analyzed.", 500, "analysis_failed")


def _api_analysis_response(df, filename=None, source=None, options=None):
    options = options or {}
    try:
        preview_rows = normalize_preview_rows(
            options.get("preview_rows", request.args.get("preview_rows", 20))
        )
        include_charts = options.get("include_charts", True)
        if isinstance(include_charts, str):
            include_charts = include_charts.strip().lower() not in {
                "0", "false", "no", "off"
            }
        else:
            include_charts = bool(include_charts)
        payload = analysis_payload(
            df,
            filename=filename,
            source=source,
            preview_rows=preview_rows,
            include_charts=include_charts,
        )
    except ValueError as exc:
        return _api_error(str(exc), 400, "invalid_analysis_options")
    except Exception:
        logger.exception("API response generation failed")
        return _api_error("The analysis response could not be generated.", 500, "analysis_failed")
    return jsonify(payload), 200


def _api_upload_response():
    file = request.files.get("data_file") or request.files.get("file")
    if file is None or not file.filename:
        return _api_error(
            "Choose a file using the data_file or file multipart field.",
            400,
            "file_required",
        )
    filename = secure_filename(file.filename)
    if not filename or not allowed_file(filename):
        return _api_error(
            "Unsupported file type. Use a format supported by the web uploader.",
            415,
            "unsupported_file_type",
        )
    try:
        df = load_dataset(file_content=file.read(), filename=filename)
    except Exception as exc:
        return _api_dataset_error(exc)
    return _api_analysis_response(df, filename=filename)


@app.route("/api/v1/sources", methods=["GET"])
@app.route("/api/sources", methods=["GET"])
@api_auth_required
def api_sources():
    return jsonify({"sources": available_sources()}), 200


@app.route("/api/v1/upload", methods=["POST"])
@app.route("/api/upload", methods=["POST"])
@api_auth_required
def api_upload():
    return _api_upload_response()


@app.route("/api/v1/analyze", methods=["POST"])
@app.route("/api/analyze", methods=["POST"])
@api_auth_required
def api_analyze():
    if request.files:
        return _api_upload_response()

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _api_error(
            "Send a JSON object containing a source or file_content.",
            400,
            "invalid_json",
        )

    source = payload.get("source")
    if source is None and payload.get("type"):
        # Also accept a flat source object for simple curl commands.
        source = {
            key: value
            for key, value in payload.items()
            if key not in {"preview_rows", "include_charts"}
        }

    try:
        if source is not None:
            df = load_source(source)
            source_metadata = (
                {"type": source.get("type") or source.get("source_type")}
                if isinstance(source, dict)
                else None
            )
            filename = source.get("filename") if isinstance(source, dict) else None
            return _api_analysis_response(
                df, filename=filename, source=source_metadata, options=payload
            )

        encoded = payload.get("file_content")
        if encoded is None:
            return _api_error(
                "Provide a source object or a base64 file_content and filename.",
                400,
                "source_required",
            )
        if not isinstance(encoded, str):
            raise ValueError("file_content must be a base64 string.")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise ValueError("file_content is not valid base64.") from exc
        filename = secure_filename(str(payload.get("filename") or "upload.csv"))
        if not filename or not allowed_file(filename):
            return _api_error(
                "Unsupported or missing filename extension.", 415, "unsupported_file_type"
            )
        df = load_dataset(file_content=raw, filename=filename)
        return _api_analysis_response(df, filename=filename, options=payload)
    except Exception as exc:
        return _api_dataset_error(exc)


@app.route("/health")
def health():
    """Service health including a real database round-trip (SELECT 1)."""
    payload = {"status": "ok", "service": "clearlytics", "storage_probe": "/health/storage"}

    if not DATABASE_URL:
        payload.update(status="degraded", database="unconfigured")
        return payload, 503

    try:
        conn = psycopg2.connect(DATABASE_URL, connect_timeout=3)
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        conn.close()
        payload["database"] = "ok"
        return payload, 200
    except Exception as err:
        logger.warning("Health DB probe failed: %s", err)
        payload.update(status="degraded", database="error", database_detail=str(err)[:300])
        return payload, 503


@app.route("/health/storage")
def health_storage():
    """Probe object storage reachability and credential validity."""
    if not (STORAGE_ACCESS_KEY and STORAGE_SECRET_KEY):
        return {"status": "unconfigured", "bucket": STORAGE_BUCKET}, 503
    try:
        get_s3().head_bucket(Bucket=STORAGE_BUCKET)
        return {"status": "ok", "bucket": STORAGE_BUCKET, "region": STORAGE_REGION}
    except ClientError as err:
        return {"status": "error", "bucket": STORAGE_BUCKET,
                "detail": _classify_storage_error(err)}, 503


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)
