import os
from contextlib import contextmanager
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
SCHEMA = "uniresearch_practica3"
DIMENSIONS = 96


def connect():
    return psycopg.connect(
        os.environ["DATABASE_URL"], autocommit=True, row_factory=dict_row,
        prepare_threshold=None, connect_timeout=8,
    )


@contextmanager
def session():
    with connect() as db:
        db.execute(f"SET search_path TO {SCHEMA}, public, extensions")
        yield db


def initialize():
    # Serialize startup migrations when a new release overlaps an old instance.
    with connect() as db:
        db.execute("SELECT pg_advisory_lock(624903175)")
        db.execute("CREATE EXTENSION IF NOT EXISTS cube")
        db.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
        db.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC")
        db.execute(f"SET search_path TO {SCHEMA}, public, extensions")
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id uuid PRIMARY KEY,
                username text UNIQUE NOT NULL,
                salt bytea NOT NULL,
                password_hash bytea NOT NULL
            );
            CREATE TABLE IF NOT EXISTS login_sessions (
                token_hash bytea PRIMARY KEY,
                user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires timestamptz NOT NULL DEFAULT now() + interval '12 hours'
            );
            CREATE TABLE IF NOT EXISTS auth_attempts (
                bucket text NOT NULL,
                window_no bigint NOT NULL,
                attempts integer NOT NULL,
                PRIMARY KEY (bucket, window_no)
            );
            CREATE TABLE IF NOT EXISTS chats (
                id uuid PRIMARY KEY,
                owner uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                title text NOT NULL DEFAULT 'Nueva conversación',
                updated timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS chats_owner_updated ON chats(owner, updated DESC);
            CREATE TABLE IF NOT EXISTS documents (
                source text PRIMARY KEY,
                fingerprint text NOT NULL
            );
        """)
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS passages (
                source text NOT NULL REFERENCES documents(source) ON DELETE CASCADE,
                page integer NOT NULL,
                part integer NOT NULL,
                body text NOT NULL,
                embedding cube NOT NULL CHECK (cube_dim(embedding) = {DIMENSIONS}),
                PRIMARY KEY (source, page, part)
            );
            CREATE INDEX IF NOT EXISTS passages_vector ON passages USING gist (embedding);
        """)
        db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_provider text NOT NULL DEFAULT 'local'")
        PostgresSaver(db).setup()
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS chat_pdf (
                chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                document_id uuid NOT NULL,
                source text NOT NULL,
                digest text NOT NULL,
                page integer NOT NULL,
                part integer NOT NULL,
                body text NOT NULL,
                embedding cube NOT NULL CHECK (cube_dim(embedding) = {DIMENSIONS}),
                PRIMARY KEY (chat_id, document_id, page, part)
            )
        """)


if __name__ == "__main__":
    initialize()
