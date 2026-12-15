"""Account credentials and server-side browser sessions."""
import hashlib
import hmac
import os
import re
import secrets
import time
from uuid import UUID, uuid4

import httpx

from fastapi import HTTPException

from database import session

COOKIE = "uni_p3_session"
USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,31}", re.ASCII)
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")


def auth_provider():
    provider = os.getenv("AUTH_PROVIDER", "local")
    if provider not in {"local", "supabase"}:
        raise RuntimeError("AUTH_PROVIDER debe ser local o supabase.")
    if provider == "supabase" and (
        not re.fullmatch(r"https://[a-z0-9-]+\.supabase\.co/?", os.getenv("SUPABASE_URL", ""))
        or not os.getenv("SUPABASE_PUBLISHABLE_KEY")
    ):
        raise RuntimeError("Configura SUPABASE_URL y SUPABASE_PUBLISHABLE_KEY.")
    return provider


def supabase_identity(email, password, register):
    if not EMAIL.fullmatch(email):
        raise HTTPException(422, "Escribe un correo electrónico válido.")
    path = "/signup" if register else "/token?grant_type=password"
    try:
        response = httpx.post(os.environ["SUPABASE_URL"].rstrip("/") + "/auth/v1" + path,
                              headers={"apikey": os.environ["SUPABASE_PUBLISHABLE_KEY"]},
                              json={"email": email, "password": password}, timeout=10)
        if response.status_code == 429:
            raise HTTPException(429, "Demasiados intentos. Intenta más tarde.")
        if response.status_code >= 500:
            raise HTTPException(502, "El servicio de autenticación no está disponible.")
        if response.is_error:
            raise HTTPException(400 if register else 401,
                                "Revisa el correo y la contraseña. Al registrarte, confirma tu correo.")
        payload = response.json()
        if register and not payload.get("access_token"):
            return None
        if not payload.get("access_token"):
            raise ValueError("Respuesta sin sesión")
        return UUID(payload["user"]["id"]), min(43200, max(1, int(payload.get("expires_in", 3600))))
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(502, "No se pudo verificar la sesión con Supabase Auth.") from exc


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
    provider = auth_provider()
    if provider == "local" and not USERNAME.fullmatch(username):
        raise HTTPException(422, "Usa de 3 a 32 caracteres: letras, números, punto, guion o guion bajo.")
    if not 12 <= len(password) <= 128:
        raise HTTPException(422, "La contraseña debe tener entre 12 y 128 caracteres.")

    with session() as db:
        login_throttle(db, f"ip:{peer}", 45)
        login_throttle(db, f"user:{username}", 12)
        if provider == "supabase":
            account = supabase_identity(username, password, register)
            if account is None:
                return None
            user_id, duration = account
            row = db.execute("""
                INSERT INTO users (id, username, salt, password_hash, auth_provider)
                VALUES (%s, %s, %s, %s, 'supabase')
                ON CONFLICT (id) DO UPDATE SET username=excluded.username
                WHERE users.auth_provider='supabase' RETURNING id
            """, (user_id, username, secrets.token_bytes(16), secrets.token_bytes(64))).fetchone()
            if row is None:
                raise HTTPException(409, "La identidad ya está asociada a otro proveedor.")
        elif register:
            salt = secrets.token_bytes(16)
            row = db.execute("""
                INSERT INTO users (id, username, salt, password_hash) VALUES (%s, %s, %s, %s)
                ON CONFLICT (username) DO NOTHING RETURNING id
            """, (uuid4(), username, salt, password_hash(password, salt))).fetchone()
            if row is None:
                raise HTTPException(409, "Elige otro nombre de usuario.")
        else:
            row = db.execute(
                "SELECT id, salt, password_hash FROM users WHERE username=%s AND auth_provider='local'", (username,)
            ).fetchone()
            supplied = password_hash(password, row["salt"] if row else bytes(16))
            expected = row["password_hash"] if row else bytes(64)
            if not hmac.compare_digest(supplied, expected) or row is None:
                raise HTTPException(401, "Revisa el usuario y la contraseña.")

        token = secrets.token_urlsafe(32)
        db.execute("INSERT INTO login_sessions (token_hash,user_id,expires) VALUES (%s,%s,now()+make_interval(secs => %s))",
                   (token_hash(token), row["id"], duration if provider == "supabase" else 43200))
    return token


def identity(token):
    if token and re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        with session() as db:
            row = db.execute("""
                SELECT users.id, users.username FROM login_sessions
                JOIN users ON users.id = login_sessions.user_id
                WHERE token_hash=%s AND expires > now() AND users.auth_provider=%s
            """, (token_hash(token), auth_provider())).fetchone()
            if row:
                return row
    raise HTTPException(401, "Inicia sesión para continuar.")


def sign_out(token):
    if token and re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        with session() as db:
            db.execute("DELETE FROM login_sessions WHERE token_hash=%s", (token_hash(token),))
