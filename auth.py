"""Account credentials and server-side browser sessions."""
import hashlib
import hmac
import re
import secrets
import time
from uuid import uuid4

from fastapi import HTTPException

from database import session

COOKIE = "uni_p3_session"
USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,31}", re.ASCII)


def password_hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)


def token_hash(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def login_throttle(db, bucket, limit):
    window = int(time.time() // 900)
    row = db.execute("""
        INSERT INTO auth_attempts (bucket, window_no, attempts) VALUES (%s, %s, 1)
        ON CONFLICT (bucket, window_no) DO UPDATE SET attempts = auth_attempts.attempts + 1
        RETURNING attempts
    """, (bucket, window)).fetchone()
    if row["attempts"] > limit:
        raise HTTPException(429, "Demasiados intentos. Intenta de nuevo en unos minutos.")
    if row["attempts"] == 1:
        db.execute("DELETE FROM auth_attempts WHERE window_no < %s", (window - 1,))
        db.execute("DELETE FROM login_sessions WHERE expires <= now()")


def authenticate(username, password, register, peer):
    username = username.strip().lower()
    if not USERNAME.fullmatch(username):
        raise HTTPException(422, "Usa de 3 a 32 caracteres: letras, números, punto, guion o guion bajo.")
    if not 12 <= len(password) <= 128:
        raise HTTPException(422, "La contraseña debe tener entre 12 y 128 caracteres.")

    with session() as db:
        login_throttle(db, f"ip:{peer}", 45)
        login_throttle(db, f"user:{username}", 12)
        if register:
            salt = secrets.token_bytes(16)
            row = db.execute("""
                INSERT INTO users (id, username, salt, password_hash) VALUES (%s, %s, %s, %s)
                ON CONFLICT (username) DO NOTHING RETURNING id
            """, (uuid4(), username, salt, password_hash(password, salt))).fetchone()
            if row is None:
                raise HTTPException(409, "Elige otro nombre de usuario.")
        else:
            row = db.execute(
                "SELECT id, salt, password_hash FROM users WHERE username=%s", (username,)
            ).fetchone()
            supplied = password_hash(password, row["salt"] if row else bytes(16))
            expected = row["password_hash"] if row else bytes(64)
            if not hmac.compare_digest(supplied, expected) or row is None:
                raise HTTPException(401, "Revisa el usuario y la contraseña.")

        token = secrets.token_urlsafe(32)
        db.execute("INSERT INTO login_sessions (token_hash,user_id) VALUES (%s,%s)",
                   (token_hash(token), row["id"]))
    return token


def identity(token):
    if token and re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        with session() as db:
            row = db.execute("""
                SELECT users.id, users.username FROM login_sessions
                JOIN users ON users.id = login_sessions.user_id
                WHERE token_hash=%s AND expires > now()
            """, (token_hash(token),)).fetchone()
            if row:
                return row
    raise HTTPException(401, "Inicia sesión para continuar.")


def sign_out(token):
    if token and re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        with session() as db:
            db.execute("DELETE FROM login_sessions WHERE token_hash=%s", (token_hash(token),))
