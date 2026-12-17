import json
from collections import Counter
import logging
import os
import time
from contextlib import asynccontextmanager
from uuid import UUID, uuid4
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.postgres import PostgresSaver
from openai import RateLimitError
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from agent import build, make_model
from auth import COOKIE, auth_provider, authenticate, identity, sign_out
from database import ROOT, initialize, session
from pathlib import Path
from rag_service import FILE_LIMIT, FILE_TYPES, attach_document, seed

logger = logging.getLogger("uvicorn.error")
STATIC = ROOT / "static"


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class Question(BaseModel):
    content: str = Field(min_length=1, max_length=2500)
    request_id: UUID


def response_text(message):
    if isinstance(message.content, str):
        return message.content
    return "\n".join(block["text"] for block in message.content
                     if isinstance(block, dict) and block.get("type") == "text")


def source_card(passage):
    if "url" in passage:
        return {"label": passage["source"], "excerpt": passage["body"], "url": passage["url"]}
    label = f"{passage['source']}, p. {passage['page']}, fragmento {passage['part']}"
    return {"label": label, "excerpt": passage["body"]}


def transcript(messages):
    turns = []
    retrieved = {}
    chart = None
    weather = None
    web_used = False
    for message in messages:
        if message.type == "human":
            retrieved.clear()
            chart = None
            weather = None
            web_used = False
            turns.append({"role": "user", "text": response_text(message)})
        elif message.type == "tool":
            try:
                data = json.loads(message.content)
                if message.name == "buscar_biblioteca":
                    for passage in data:
                        retrieved[passage["id"]] = passage
                elif message.name in {"buscar_web", "buscar_publicaciones"}:
                    web_used = True
                    if isinstance(data, list):
                        for passage in data:
                            retrieved[passage["id"]] = passage
                elif message.name == "resumir_datos":
                    chart = data.get("grafico", chart)
                elif message.name == "clima" and "fuente" in data:
                    weather = data
            except (TypeError, KeyError, ValueError, AttributeError):
                logger.warning("El resultado de una herramienta no tenía el formato esperado.")
        elif message.type == "ai" and not message.tool_calls:
            answer = response_text(message).strip()
            if answer:
                sources = []
                aliases = {
                    key: key if "url" in p else f"{p['source']}#p{p['page']}-f{p['part']}"
                    for key, p in retrieved.items()
                }
                counts = Counter(aliases.values())
                for key, passage in retrieved.items():
                    alias = aliases[key]
                    ids = (key, alias) if alias != key and counts[alias] == 1 else (key,)
                    markers = tuple(marker for identifier in ids
                                    for marker in (f"[{identifier}]", f"【{identifier}】"))
                    if any(marker in answer for marker in markers):
                        for marker in markers:
                            answer = answer.replace(marker, f"[{len(sources) + 1}]")
                        sources.append(source_card(passage))
                evidence = "Fuentes citadas" if sources else "Pasajes consultados"
                if web_used and not sources:
                    answer = "No encontré evidencia suficiente para responder con una fuente citada."
                if not sources and retrieved:
                    sources = [source_card(p) for p in retrieved.values()]
                turns.append({"role": "assistant", "text": answer, "sources": sources,
                              "evidence": evidence, "weather": weather, "chart": chart})
    return turns


def create_app(model_factory=make_model):
    @asynccontextmanager
    async def lifespan(application):
        auth_provider()
        initialize()
        seed()
        application.state.model = model_factory()
        yield

    application = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    application.mount("/static", StaticFiles(directory=STATIC), name="static")

    @application.middleware("http")
    async def browser_policy(request, call_next):
        origin = request.headers.get("origin")
        host = os.getenv("PUBLIC_ORIGIN") or (
            f"https://{os.environ['RENDER_EXTERNAL_HOSTNAME']}" if os.getenv("RENDER_EXTERNAL_HOSTNAME")
            else f"{request.url.scheme}://{request.headers.get('host', '')}"
        )
        if request.method in {"POST", "DELETE"} and origin != host:
            return JSONResponse({"detail": "Origen de solicitud inválido."}, status_code=403)
        if request.method == "POST":
            expected = ({"application/pdf", "application/octet-stream"} if request.url.path.endswith("/documents")
                        else {"application/json"})
            if request.headers.get("content-type", "").split(";")[0] not in expected:
                return JSONResponse({"detail": "Tipo de contenido no admitido."}, status_code=415)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.get("/")
    def home():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @application.get("/health")
    def health():
        with session() as db:
            db.execute("SELECT 1 FROM passages LIMIT 1").fetchone()
        return {"status": "ok"}

    def current_user(request):
        return identity(request.cookies.get(COOKIE))

    def set_cookie(request, response, data, register):
        peer = request.client.host if request.client else "unknown"
        token = authenticate(data.username, data.password, register, peer)
        if token is None:
            return {"confirmation_required": True}
        sign_out(request.cookies.get(COOKIE))
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=43200,
                            secure=os.getenv("COOKIE_SECURE", "true").lower() == "true")
        return {"username": data.username.strip().lower()}

    @application.post("/api/register", status_code=201)
    def register(request: Request, response: Response, data: Credentials):
        return set_cookie(request, response, data, True)

    @application.post("/api/login")
    def login(request: Request, response: Response, data: Credentials):
        return set_cookie(request, response, data, False)

    @application.post("/api/logout", status_code=204)
    def logout(request: Request):
        sign_out(request.cookies.get(COOKIE))
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, httponly=True, samesite="strict",
                               secure=os.getenv("COOKIE_SECURE", "true").lower() == "true")
        return response

    @application.get("/api/me")
    def me(request: Request):
        return {"username": current_user(request)["username"]}

    @application.get("/api/auth-config")
    def authentication_config():
        return {"provider": auth_provider()}

    @application.get("/api/chats")
    def chats(request: Request):
        owner = current_user(request)["id"]
        with session() as db:
            return db.execute("""
                SELECT id,title FROM chats WHERE owner=%s ORDER BY updated DESC, id
            """, (owner,)).fetchall()

    @application.post("/api/chats", status_code=201)
    def new_chat(request: Request):
        owner = current_user(request)["id"]
        with session() as db:
            return db.execute("""
                INSERT INTO chats(id, owner) VALUES (%s, %s) RETURNING id, title
            """, (uuid4(), owner)).fetchone()

    def lock_chat(db, owner, chat_id):
        row = db.execute("SELECT title FROM chats WHERE id=%s AND owner=%s FOR UPDATE",
                         (chat_id, owner)).fetchone()
        if row is None:
            raise HTTPException(404, "Conversación no encontrada.")
        config = {"configurable": {"thread_id": str(chat_id)}, "recursion_limit": 10}
        return row["title"], config

    @application.delete("/api/chats/{chat_id}", status_code=204)
    def delete_chat(request: Request, chat_id: UUID):
        owner = current_user(request)["id"]
        with session() as db, db.transaction():
            lock_chat(db, owner, chat_id)
            PostgresSaver(db).delete_thread(str(chat_id))
            db.execute("DELETE FROM chats WHERE id=%s AND owner=%s", (chat_id, owner))
        return Response(status_code=204)

    @application.get("/api/chats/{chat_id}")
    def read_chat(request: Request, chat_id: UUID):
        owner = current_user(request)["id"]
        with session() as db, db.transaction():
            title, config = lock_chat(db, owner, chat_id)
            graph = build(db, request.app.state.model)
            messages = graph.get_state(config).values.get("messages", [])
            documents = db.execute("SELECT DISTINCT source FROM chat_pdf WHERE chat_id=%s ORDER BY source",
                                   (chat_id,)).fetchall()
            return {"title": title, "messages": transcript(messages),
                    "documents": [row["source"] for row in documents]}

    @application.post("/api/chats/{chat_id}/documents", status_code=201)
    async def upload_document(request: Request, chat_id: UUID):
        def authorize():
            owner = current_user(request)["id"]
            with session() as db, db.transaction():
                lock_chat(db, owner, chat_id)
            return owner

        owner = await run_in_threadpool(authorize)
        name = unquote(request.headers.get("x-document-name", "documento.pdf"))
        if Path(name).suffix.lower() not in FILE_TYPES or len(name) > 150 or any(
            char in name for char in "/\\[]#【】"
        ) or not name.isprintable():
            raise HTTPException(422, "Usa un nombre válido y un formato admitido.")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > FILE_LIMIT:
                raise HTTPException(413, "El archivo supera el límite de 8 MB.")
            data.extend(chunk)
        try:
            source = await run_in_threadpool(attach_document, chat_id, owner, name, bytes(data))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if source is None:
            raise HTTPException(404, "Conversación no encontrada.")
        return {"source": source}

    @application.post("/api/chats/{chat_id}/messages")
    def send(request: Request, chat_id: UUID, question: Question):
        owner = current_user(request)["id"]
        text = " ".join(question.content.split()).strip()
        if not text:
            raise HTTPException(422, "Escribe una pregunta.")
        started = time.monotonic()
        try:
            with session() as db, db.transaction():
                title, config = lock_chat(db, owner, chat_id)
                graph = build(db, request.app.state.model)
                messages = graph.get_state(config).values.get("messages", [])
                request_id = str(question.request_id)
                existing = next((msg for msg in messages if msg.id == request_id), None)
                if existing:
                    if existing.type != "human" or existing.content != text:
                        raise HTTPException(409, "La solicitud ya se usó para otro mensaje.")
                    return {"title": title, "messages": transcript(messages)}
                if sum(msg.type == "human" for msg in messages) >= 24:
                    raise HTTPException(409, "Esta conversación llegó al límite de 24 turnos. Abre otra.")
                result = graph.invoke({"messages": [HumanMessage(content=text, id=request_id)]}, config)
                final = result["messages"][-1]
                if final.type != "ai" or final.tool_calls or not response_text(final).strip():
                    raise RuntimeError("El agente no devolvió una respuesta final.")
                new_title = text[:65] if title == "Nueva conversación" else title
                db.execute("UPDATE chats SET title=%s,updated=now() WHERE id=%s", (new_title, chat_id))
                logger.info("Turno completado en %.2f segundos.", time.monotonic() - started)
                return {"title": new_title, "messages": transcript(result["messages"])}
        except HTTPException:
            raise
        except RateLimitError as error:
            logger.warning("Cerebras devolvió HTTP 429 al generar un turno.")
            raise HTTPException(
                429,
                "Cerebras limitó las solicitudes de la IA. Tu mensaje sigue en el cuadro. "
                "Espera unos minutos antes de enviarlo otra vez.",
            ) from error
        except Exception as error:
            logger.warning("Falló la generación: %s", type(error).__name__)
            raise HTTPException(502, "El asistente no pudo responder. Puedes reintentar el mensaje.") from error

    return application


app = create_app()
