# Clearlytics

Clearlytics is a web application for quick data exploration. Upload a dataset (CSV, TSV, JSON, NDJSON, Excel, Parquet, Avro, or Arrow/Feather) and get summary statistics, structure overviews, narrative insights, and interactive 3D charts — all wrapped in a clean, plain interface with dark mode support.

---

## Key Features

*   **Simple Authentication**: Email/password login with bcrypt hashing and secure Flask sessions. Accounts activate immediately on signup.
*   **Adaptive Visualization**: Charts are chosen automatically from the dataset's shape — correlation heatmaps and scatters for numeric-heavy data, time-series lines when temporal columns exist, and bar/donut charts for categorical fields, plus a 3D scatter when three or more numeric columns are present.
*   **Narrative Insights**: Automated max/min/avg and trend summaries for numeric columns.
*   **Plain UI/UX**: Neutral palette with a blue accent, subtle borders, and full dark mode support.
*   **Multi-Format Data Engine**: Native support for `.csv`, `.tsv`, `.json`, `.ndjson`, `.xlsx`, `.xls`, `.xlsb`, `.ods`, `.parquet`, `.avro`, `.arrow`/`.feather`/`.ipc` with multithreaded Polars parsing; multi-sheet Excel workbooks are merged into one frame with a `source_sheet` column.
*   **Cloud Dataset Archival**: Non-blocking background uploads to S3-compatible object storage (Neon Object Storage, R2, B2, or AWS S3).
*   **Remote Sources and JSON API**: Analyze Google Sheets, read-only PostgreSQL queries/tables, and S3 objects, or upload files programmatically.

---

## Technology Stack

| Layer | Technology |
| :--- | :--- |
| **Backend** | Flask (Python 3.12+), Flask-Compress, Gunicorn |
| **Frontend** | Jinja2, Bootstrap 5.3 |
| **Data Processing** | Polars, NumPy |
| **Visualization** | Plotly (WebGL Engine) |
| **Database & Auth** | Neon (PostgreSQL) + bcrypt |
| **Object Storage** | S3-compatible API via boto3 |
| **Design System** | Custom plain-theme CSS tokens |

---

## Project Structure

```text
/
├── app.py              # Main Flask server (Routing & logic)
├── utils/              # Calculation, insights, and viz engines
├── static/             # Plain-theme CSS and theme JS
├── templates/          # Jinja2 HTML templates (Auth, Dashboard, Settings)
├── scripts/            # Benchmarks and setup/diagnostic utilities
├── sql/                # Database schema (neon_setup.sql)
├── tests/              # Pytest suite (loader formats, adaptive charts, policy, health)
├── .github/workflows/ # CI: pytest on push and pull requests
├── uploads/            # Transient local copies of uploaded files
├── requirements.txt    # Python dependencies
├── Procfile            # Cloud deployment entrypoint (gunicorn)
└── .env                # Environment secrets and credentials
```

---

## Local Setup Instructions

### 1. Prerequisites
- **Python 3.12+** installed.
- A **Neon** project (PostgreSQL + Object Storage) created.

### 2. Clone the Repository
```bash
git clone <your-repository-url>
cd clearlytics
```

### 3. Backend Setup
Create a virtual environment and install the required Python packages:
```bash
# Create virtual environment
python -m venv venv

# Activate virtual environment
# On Windows:
venv\Scripts\activate
# On macOS/Linux:
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 4. Environment Configuration
Create a `.env` file in the root directory and populate it with your credentials:
```env
DATABASE_URL="postgresql://user:password@host.neon.tech/dbname?sslmode=require"

STORAGE_ENDPOINT="https://<branch-id>.storage.<region>.aws.neon.tech"
STORAGE_ACCESS_KEY="nak_live_..."
STORAGE_SECRET_KEY="nsk_live_..."
STORAGE_BUCKET="data"
STORAGE_REGION="ap-southeast-1"

FLASK_SECRET_KEY="your_random_secret_key"
```

### 5. Database Setup
Run the queries in `sql/neon_setup.sql` against your Neon database — or simply run `python scripts/setup_database.py`.

You can also verify object storage credentials and connectivity with `python scripts/setup_storage.py` (exit code 0 means uploads/downloads will work).

### 6. Tests
Install dev dependencies and run the suite:
```bash
pip install -r requirements-dev.txt
pytest
```
CI runs the same suite on every push and pull request via `.github/workflows/ci.yml`.

---

## Running the Application

```bash
python app.py
```

The application will typically be available at `http://127.0.0.1:5000`.

For production:
```bash
gunicorn app:app --bind 0.0.0.0:$PORT
```

---

## Remote Sources and JSON API

Log in and open `/sources` to use the Google Sheets, PostgreSQL, and S3 forms in the browser. Successful submissions open the standard dashboard with the remote dataset's analysis.

The API accepts the same file formats as the web uploader and returns JSON-safe previews, column statistics, narrative insights, and Plotly chart specifications.

### Authentication

Use an existing logged-in browser session, or set `CLEARLYTICS_API_KEY` and send it as a bearer token or `X-API-Key` header. API requests without either method receive a JSON `401` response.

### Programmatic upload

`POST /api/v1/upload` (alias: `/api/upload`) accepts multipart field `data_file` or `file`:

```bash
curl -X POST http://127.0.0.1:5000/api/v1/upload \
  -H "Authorization: Bearer $CLEARLYTICS_API_KEY" \
  -F "data_file=@data.csv"
```

For JSON-only clients, `POST /api/v1/analyze` also accepts base64 content:

```json
{
  "file_content": "aWQsdmFsdWUKMSwxMAoyLDIwCg==",
  "filename": "data.csv",
  "preview_rows": 20,
  "include_charts": true
}
```

### Remote sources

`POST /api/v1/analyze` (alias: `/api/analyze`) accepts a `source` object. A flat object with `type` at the top level is also accepted.

Google Sheets (use an OAuth access token, a public-sheet API key, or service-account credentials):

```json
{
  "source": {
    "type": "google_sheets",
    "spreadsheet_id": "your-spreadsheet-id",
    "sheet": "Sheet1"
  }
}
```

Set `GOOGLE_SHEETS_ACCESS_TOKEN`, `GOOGLE_SHEETS_API_KEY`, `GOOGLE_SERVICE_ACCOUNT_JSON`, or `GOOGLE_SERVICE_ACCOUNT_FILE`. If `sheet` is omitted, the first sheet is read. `range` can be supplied instead of `sheet`.

PostgreSQL (a single read-only `SELECT`/`WITH` query or a table):

```json
{
  "source": {
    "type": "postgresql",
    "dsn": "postgresql://user:password@host/database",
    "query": "SELECT * FROM sales",
    "max_rows": 10000
  }
}
```

Use `table` and optional `schema` instead of `query` for a table. The DSN can instead come from `POSTGRES_URL` or `POSTGRES_DSN`; the authentication database URL is deliberately not reused. Connections are read-only and results are row-limited.

S3 (the key extension selects the existing Polars reader):

```json
{
  "source": {
    "type": "s3",
    "bucket": "your-bucket",
    "key": "datasets/sales.csv"
  }
}
```

An `s3://bucket/key` URI can be supplied as `uri`. S3 uses the standard AWS credential chain and the existing `AWS_*`/`STORAGE_*` endpoint settings; `max_bytes` defaults to 100 MB.

All analysis endpoints accept `preview_rows` (0–100, default 20) and `include_charts` (default true). `GET /api/v1/sources` lists supported source types and whether environment configuration is present, without exposing credentials.

## Contributing
Contributions are welcome! Please feel free to submit a Pull Request or open an issue for any bugs or feature requests.
