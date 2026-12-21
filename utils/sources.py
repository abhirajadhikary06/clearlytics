"""Read-only remote dataset sources for Clearlytics.

The public functions in this module return Polars DataFrames and never return
credentials to callers. Optional Google authentication dependencies are
imported only when service-account authentication is requested.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Mapping, Optional
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

import polars as pl

from utils.data_loader import load_dataset

logger = logging.getLogger("clearlytics.sources")

GOOGLE_SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
DEFAULT_MAX_ROWS = 100_000
DEFAULT_MAX_BYTES = 100 * 1024 * 1024


class SourceError(ValueError):
    """A safe, user-facing error raised while reading a remote source."""


class SourceConfigurationError(SourceError):
    """Raised when a source is missing required configuration."""


def _positive_int(value: Any, name: str, maximum: int) -> int:
    if isinstance(value, bool):
        raise SourceConfigurationError(f"{name} must be a positive integer.")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as err:
        raise SourceConfigurationError(f"{name} must be a positive integer.") from err
    if parsed < 1 or parsed > maximum:
        raise SourceConfigurationError(f"{name} must be between 1 and {maximum}.")
    return parsed


def _unique_headers(columns: Any) -> list[str]:
    headers: list[str] = []
    used: set[str] = set()
    for index, column in enumerate(columns, start=1):
        base = str(column).strip() if column is not None else ""
        if not base:
            base = f"column_{index}"
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate)
        headers.append(candidate)
    return headers


def _rows_to_frame(rows: Any, columns: Any) -> pl.DataFrame:
    """Convert tuple/dict rows to a DataFrame with safe, unique headers."""
    raw_columns = list(columns or [])
    if not raw_columns:
        raise SourceError("The remote source returned no columns.")
    headers = _unique_headers(raw_columns)
    width = len(headers)
    normalized_rows: list[list[Any]] = []

    for row in rows:
        if isinstance(row, Mapping):
            values = [row.get(column) for column in raw_columns]
        else:
            values = list(row)
        values = values[:width]
        values.extend([None] * (width - len(values)))
        normalized_rows.append(values)

    if not normalized_rows:
        raise SourceError("The remote source returned no rows.")

    try:
        return pl.DataFrame(normalized_rows, schema=headers, orient="row")
    except Exception:
        # Sheets and database drivers can return mixed types in one column.
        # Fall back to Polars' non-strict conversion instead of failing the
        # entire request when a string representation is possible.
        try:
            return pl.DataFrame(
                normalized_rows, schema=headers, orient="row", strict=False
            )
        except Exception as err:
            raise SourceError("The remote source could not be converted to a table.") from err


def _google_access_token(access_token: Optional[str] = None) -> Optional[str]:
    if access_token:
        return str(access_token)
    token = os.getenv("GOOGLE_SHEETS_ACCESS_TOKEN")
    if token:
        return token

    service_account_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    service_account_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE") or os.getenv(
        "GOOGLE_APPLICATION_CREDENTIALS"
    )
    if not service_account_json and not service_account_file:
        return None

    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
    except ImportError as err:
        raise SourceConfigurationError(
            "Google service-account authentication requires google-auth and requests."
        ) from err

    try:
        if service_account_json:
            info = json.loads(service_account_json)
            credentials = service_account.Credentials.from_service_account_info(
                info, scopes=[GOOGLE_SHEETS_SCOPE]
            )
        else:
            credentials = service_account.Credentials.from_service_account_file(
                service_account_file, scopes=[GOOGLE_SHEETS_SCOPE]
            )
        credentials.refresh(Request())
    except Exception as err:
        logger.warning("Google service-account authentication failed: %s", type(err).__name__)
        raise SourceConfigurationError(
            "Google service-account authentication failed."
        ) from err

    if not credentials.token:
        raise SourceConfigurationError("Google service-account authentication returned no token.")
    return credentials.token


def _google_get_json(
    url: str, access_token: Optional[str] = None, api_key: Optional[str] = None
) -> Mapping[str, Any]:
    if api_key:
        separator = "&" if "?" in url else "?"
        url += separator + urllib_parse.urlencode({"key": api_key})
    headers = {"Accept": "application/json"}
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    request = urllib_request.Request(url, headers=headers)
    try:
        with urllib_request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib_error.HTTPError as err:
        raise SourceError(f"Google Sheets API returned HTTP {err.code}.") from err
    except (urllib_error.URLError, OSError) as err:
        raise SourceError("Could not reach the Google Sheets API.") from err

    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as err:
        raise SourceError("Google Sheets API returned invalid JSON.") from err
    if not isinstance(payload, Mapping):
        raise SourceError("Google Sheets API returned an unexpected response.")
    return payload


def _spreadsheet_id(value: Any) -> str:
    if not value:
        raise SourceConfigurationError("A Google spreadsheet ID or URL is required.")
    value = str(value).strip()
    match = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", value)
    if match:
        value = match.group(1)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise SourceConfigurationError("The Google spreadsheet ID or URL is invalid.")
    return value


def _google_range(
    spreadsheet_id: str,
    sheet_name: Optional[str],
    range_name: Optional[str],
    access_token: Optional[str],
    api_key: Optional[str],
) -> str:
    if range_name:
        return str(range_name)
    if sheet_name:
        sheet_name = str(sheet_name)
        if "!" in sheet_name:
            return sheet_name
        return "'" + sheet_name.replace("'", "''") + "'"

    metadata_url = (
        f"https://sheets.googleapis.com/v4/spreadsheets/{urllib_parse.quote(spreadsheet_id, safe='')}"
        "?fields=sheets(properties(title))"
    )
    metadata = _google_get_json(metadata_url, access_token, api_key)
    titles = []
    for sheet in metadata.get("sheets") or []:
        if not isinstance(sheet, Mapping):
            continue
        properties = sheet.get("properties") or {}
        if isinstance(properties, Mapping) and properties.get("title"):
            titles.append(properties["title"])
    if not titles:
        raise SourceError("The Google spreadsheet does not contain a readable sheet.")
    return "'" + str(titles[0]).replace("'", "''") + "'"


def load_google_sheets(
    spreadsheet_id: Optional[str] = None,
    sheet_name: Optional[str] = None,
    range_name: Optional[str] = None,
    access_token: Optional[str] = None,
    api_key: Optional[str] = None,
    max_rows: int = DEFAULT_MAX_ROWS,
    spreadsheet_url: Optional[str] = None,
) -> pl.DataFrame:
    """Load rows from a Google Sheet using the read-only Sheets API.

    Authentication can be an OAuth access token, an API key for a public
    sheet, GOOGLE_SHEETS_ACCESS_TOKEN, or a Google service-account JSON/file.
    If no sheet/range is supplied, the first sheet is used.
    """
    spreadsheet_id = _spreadsheet_id(spreadsheet_id or spreadsheet_url)
    max_rows = _positive_int(max_rows, "max_rows", DEFAULT_MAX_ROWS)
    access_token = _google_access_token(access_token)
    api_key = api_key or os.getenv("GOOGLE_SHEETS_API_KEY")
    if not access_token and not api_key:
        raise SourceConfigurationError(
            "Google Sheets requires an access token, API key, or service-account credentials."
        )

    sheet_range = _google_range(
        spreadsheet_id, sheet_name, range_name, access_token, api_key
    )
    values_url = (
        f"https://sheets.googleapis.com/v4/spreadsheets/{urllib_parse.quote(spreadsheet_id, safe='')}"
        f"/values/{urllib_parse.quote(sheet_range, safe='')}"
        "?majorDimension=ROWS&valueRenderOption=UNFORMATTED"
        "&dateTimeRenderOption=FORMATTED_STRING"
    )
    payload = _google_get_json(values_url, access_token, api_key)
    values = payload.get("values")
    if (
        not isinstance(values, list)
        or len(values) < 2
        or not isinstance(values[0], list)
    ):
        raise SourceError("The Google Sheet returned no data rows.")
    try:
        return _rows_to_frame(values[1 : max_rows + 1], values[0])
    except SourceError:
        raise
    except (TypeError, ValueError) as err:
        raise SourceError("The Google Sheet returned an invalid table.") from err


# Singular alias for callers that prefer it.
load_google_sheet = load_google_sheets


def _validate_select_query(query: str) -> str:
    if not isinstance(query, str) or not query.strip():
        raise SourceConfigurationError("A PostgreSQL SELECT query is required.")
    query = query.strip()
    if query.endswith(";"):
        query = query[:-1].rstrip()
    if ";" in query:
        raise SourceConfigurationError("Only one read-only SELECT statement is allowed.")
    if not re.match(r"^(select|with)\b", query, flags=re.IGNORECASE):
        raise SourceConfigurationError("Only read-only SELECT or WITH queries are allowed.")
    return query


def load_postgresql(
    query: Optional[str] = None,
    table: Optional[str] = None,
    schema: Optional[str] = None,
    dsn: Optional[str] = None,
    max_rows: int = 10_000,
    connection_string: Optional[str] = None,
) -> pl.DataFrame:
    """Load a bounded result from PostgreSQL using a read-only transaction.

    Supply either a schema-qualified table name or a single SELECT/WITH query.
    The DSN can be supplied explicitly or through POSTGRES_URL/POSTGRES_DSN.
    The application's authentication DATABASE_URL is intentionally not reused.
    """
    if bool(query) == bool(table):
        raise SourceConfigurationError("Supply exactly one of query or table.")
    max_rows = _positive_int(max_rows, "max_rows", DEFAULT_MAX_ROWS)
    dsn = dsn or connection_string or os.getenv("POSTGRES_URL") or os.getenv("POSTGRES_DSN")
    if not dsn:
        raise SourceConfigurationError(
            "PostgreSQL requires a DSN or POSTGRES_URL/POSTGRES_DSN configuration."
        )
    safe_query = _validate_select_query(query) if query else None
    if table and (not isinstance(table, str) or not table.strip()):
        raise SourceConfigurationError("A PostgreSQL table name is required.")
    if schema and (not isinstance(schema, str) or not schema.strip()):
        raise SourceConfigurationError("The PostgreSQL schema name is invalid.")

    try:
        import psycopg2
        from psycopg2 import sql
    except ImportError as err:
        raise SourceConfigurationError("PostgreSQL support requires psycopg2.") from err

    try:
        connection = psycopg2.connect(dsn, connect_timeout=10)
    except Exception as err:
        logger.warning("PostgreSQL connection failed: %s", type(err).__name__)
        raise SourceError("Could not connect to PostgreSQL.") from err

    try:
        # This is deliberately read-only even when a caller supplies a DSN with
        # write privileges. The row limit also bounds the returned DataFrame.
        connection.set_session(readonly=True, autocommit=False)
        with connection.cursor() as cursor:
            if table:
                identifier = (
                    sql.Identifier(schema.strip(), table.strip())
                    if schema
                    else sql.Identifier(table.strip())
                )
                statement = sql.SQL("SELECT * FROM {} LIMIT %s").format(identifier)
                params: tuple[Any, ...] = (max_rows,)
            else:
                statement = sql.SQL(
                    "SELECT * FROM ({}) AS clearlytics_source LIMIT %s"
                ).format(sql.SQL(safe_query))
                params = (max_rows,)
            cursor.execute(statement, params)
            columns = [description[0] for description in (cursor.description or [])]
            rows = cursor.fetchmany(max_rows)
    except SourceError:
        raise
    except Exception as err:
        logger.warning("PostgreSQL source query failed: %s", type(err).__name__)
        raise SourceError("PostgreSQL could not read the requested dataset.") from err
    finally:
        try:
            connection.close()
        except Exception:
            logger.debug("PostgreSQL connection close failed", exc_info=True)

    return _rows_to_frame(rows, columns)


load_postgres = load_postgresql


def _s3_client(
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    aws_access_key_id: Optional[str] = None,
    aws_secret_access_key: Optional[str] = None,
    aws_session_token: Optional[str] = None,
):
    try:
        import boto3
        from botocore.config import Config
    except ImportError as err:
        raise SourceConfigurationError("S3 support requires boto3.") from err

    endpoint_url = endpoint_url or os.getenv("AWS_ENDPOINT_URL_S3") or os.getenv(
        "STORAGE_ENDPOINT"
    )
    region_name = region_name or os.getenv("AWS_REGION") or os.getenv("STORAGE_REGION")
    aws_access_key_id = aws_access_key_id or os.getenv("AWS_ACCESS_KEY_ID") or os.getenv(
        "STORAGE_ACCESS_KEY"
    )
    aws_secret_access_key = aws_secret_access_key or os.getenv(
        "AWS_SECRET_ACCESS_KEY"
    ) or os.getenv("STORAGE_SECRET_KEY")
    kwargs: dict[str, Any] = {
        "config": Config(
            s3={"addressing_style": "path"},
            retries={"max_attempts": 2, "mode": "standard"},
            connect_timeout=5,
            read_timeout=30,
        )
    }
    optional = {
        "endpoint_url": endpoint_url,
        "region_name": region_name,
        "aws_access_key_id": aws_access_key_id,
        "aws_secret_access_key": aws_secret_access_key,
        "aws_session_token": aws_session_token or os.getenv("AWS_SESSION_TOKEN"),
    }
    kwargs.update({key: value for key, value in optional.items() if value})
    return boto3.client("s3", **kwargs)


def load_s3(
    bucket: Optional[str] = None,
    key: Optional[str] = None,
    uri: Optional[str] = None,
    filename: Optional[str] = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    client: Any = None,
    endpoint_url: Optional[str] = None,
    region_name: Optional[str] = None,
    aws_access_key_id: Optional[str] = None,
    aws_secret_access_key: Optional[str] = None,
    aws_session_token: Optional[str] = None,
) -> pl.DataFrame:
    """Load an S3 object through the existing Polars file readers.

    ``uri`` may be an s3://bucket/key URI. The object is read with a hard byte
    limit and its key/filename extension determines the Polars reader.
    """
    if uri:
        parsed = urllib_parse.urlparse(uri)
        if parsed.scheme != "s3" or not parsed.netloc:
            raise SourceConfigurationError("S3 URI must use the s3://bucket/key format.")
        bucket = bucket or parsed.netloc
        key = key or parsed.path.lstrip("/")
    if not bucket or not key:
        raise SourceConfigurationError("An S3 bucket and object key are required.")
    max_bytes = _positive_int(max_bytes, "max_bytes", 1024 * 1024 * 1024)

    if client is None:
        client = _s3_client(
            endpoint_url=endpoint_url,
            region_name=region_name,
            aws_access_key_id=aws_access_key_id,
            aws_secret_access_key=aws_secret_access_key,
            aws_session_token=aws_session_token,
        )

    body = None
    try:
        response = client.get_object(Bucket=str(bucket), Key=str(key))
        body = response["Body"]
        chunks: list[bytes] = []
        total = 0
        while total <= max_bytes:
            chunk = body.read(min(1024 * 1024, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > max_bytes:
            raise SourceError(f"S3 object exceeds the {max_bytes}-byte limit.")
        raw = b"".join(chunks)
    except SourceError:
        raise
    except Exception as err:
        logger.warning("S3 object read failed: %s", type(err).__name__)
        raise SourceError("Could not read the requested S3 object.") from err
    finally:
        if body is not None and hasattr(body, "close"):
            try:
                body.close()
            except Exception:
                logger.debug("S3 response body close failed", exc_info=True)

    return load_dataset(file_content=raw, filename=filename or str(key))


load_s3_object = load_s3


def load_source(config: Mapping[str, Any]) -> pl.DataFrame:
    """Dispatch a source configuration to one of the remote loaders.

    Example configurations::

        {"type": "google_sheets", "spreadsheet_id": "...", "sheet": "Data"}
        {"type": "postgresql", "dsn": "...", "query": "SELECT * FROM ..."}
        {"type": "s3", "bucket": "...", "key": "data.csv"}
    """
    if not isinstance(config, Mapping):
        raise SourceConfigurationError("The source must be a JSON object.")
    source_type = config.get("type") or config.get("source_type")
    if not source_type:
        raise SourceConfigurationError("The source type is required.")
    normalized = str(source_type).strip().lower().replace("-", "_")

    if normalized in {"google", "google_sheet", "google_sheets"}:
        return load_google_sheets(
            spreadsheet_id=config.get("spreadsheet_id")
            or config.get("spreadsheet_url")
            or config.get("id")
            or config.get("url"),
            sheet_name=config.get("sheet_name") or config.get("sheet"),
            range_name=config.get("range") or config.get("range_name"),
            access_token=config.get("access_token"),
            api_key=config.get("api_key"),
            max_rows=config.get("max_rows", DEFAULT_MAX_ROWS),
        )

    if normalized in {"postgres", "postgresql"}:
        return load_postgresql(
            query=config.get("query"),
            table=config.get("table"),
            schema=config.get("schema"),
            dsn=config.get("dsn") or config.get("connection_string") or config.get("database_url"),
            max_rows=config.get("max_rows", 10_000),
        )

    if normalized in {"s3", "aws_s3"}:
        options = {
            key: config[key]
            for key in (
                "endpoint_url",
                "region_name",
                "aws_access_key_id",
                "aws_secret_access_key",
                "aws_session_token",
            )
            if config.get(key) is not None
        }
        return load_s3(
            bucket=config.get("bucket"),
            key=config.get("key"),
            uri=config.get("uri") or config.get("s3_uri"),
            filename=config.get("filename"),
            max_bytes=config.get("max_bytes", DEFAULT_MAX_BYTES),
            **options,
        )

    raise SourceConfigurationError(f"Unsupported source type: {source_type}")


load_remote_dataset = load_source


def available_sources() -> list[dict[str, Any]]:
    """Return non-sensitive source availability metadata for API discovery."""
    google_configured = bool(
        os.getenv("GOOGLE_SHEETS_ACCESS_TOKEN")
        or os.getenv("GOOGLE_SHEETS_API_KEY")
        or os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
        or os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE")
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    )
    postgres_configured = bool(os.getenv("POSTGRES_URL") or os.getenv("POSTGRES_DSN"))
    s3_configured = bool(
        os.getenv("AWS_ACCESS_KEY_ID")
        or os.getenv("STORAGE_ACCESS_KEY")
        or os.getenv("AWS_SECRET_ACCESS_KEY")
        or os.getenv("STORAGE_SECRET_KEY")
    )
    return [
        {"type": "google_sheets", "configured": google_configured},
        {"type": "postgresql", "configured": postgres_configured},
        {"type": "s3", "configured": s3_configured},
    ]
