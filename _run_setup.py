import psycopg2
import os
from dotenv import load_dotenv

load_dotenv(override=True)

url = os.getenv("DATABASE_URL")
if not url:
    raise SystemExit("DATABASE_URL not set")

with open("neon_setup.sql") as f:
    sql = f.read()

conn = psycopg2.connect(url)
conn.autocommit = True
cur = conn.cursor()

print("Running neon_setup.sql ...")
cur.execute(sql)
print("Done.")

cur.execute(
    "SELECT table_name FROM information_schema.tables "
    "WHERE table_schema = 'public' ORDER BY table_name"
)
tables = [r[0] for r in cur.fetchall()]
print("Tables in public schema:", tables)

conn.close()
