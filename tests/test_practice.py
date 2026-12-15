"""Pruebas HTTP con PostgreSQL real y respuestas de proveedores simuladas."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agent import clima
from app import create_app
from database import session
from rag_service import buscar_biblioteca, embedding, ingest, ROOT


class ModelFixture(BaseChatModel):
    @property
    def _llm_type(self):
        return "fixture-practica3"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        latest = messages[-1]
        if latest.type == "tool":
            import json
            data = json.loads(latest.content)
            if latest.name == "buscar_biblioteca":
                reference = data[0]["id"]
                answer = AIMessage(content=f"Abre los martes de 14:00 a 16:00. [{reference}]")
            else:
                answer = AIMessage(content=f"Manta registra {data['temperatura_c']} �C seg�n Open-Meteo.")
        elif "provocar fallo" in latest.content:
            raise ValueError("fixture: provider unavailable")
        elif "temperatura" in latest.content:
            answer = AIMessage(content="", tool_calls=[
                {"name": "clima", "args": {"ciudad": "Manta"}, "id": str(uuid4())}
            ])
        elif "Jacarand�" in latest.content:
            answer = AIMessage(content="", tool_calls=[
                {"name": "buscar_biblioteca", "args": {"consulta": latest.content}, "id": str(uuid4())}
            ])
        else:
            human = [item.content for item in messages if item.type == "human"]
            answer = AIMessage(content=f"Recuerdo el primer turno: {human[0]}")
        return ChatResult(generations=[ChatGeneration(message=answer)])


class PracticeTests(unittest.TestCase):
    def test_01_vector_storage_and_reindex(self):
        with TestClient(create_app(ModelFixture)) as client:
            self.assertEqual(client.get("/health").status_code, 200)
            with session() as db:
                row = db.execute("""
                    SELECT count(*) AS n, min(cube_dim(embedding)) AS dimensions FROM passages
                """).fetchone()
            self.assertGreaterEqual(row["n"], 7)
            self.assertEqual(row["dimensions"], 96)
            self.assertEqual(ingest(ROOT / "knowledge" / "Guia_Jacaranda.txt"), 0)
            result = buscar_biblioteca.invoke({"consulta": "horario apertura laboratorio Jacarand� martes"})
            self.assertIn("Guia_Jacaranda.txt", result)
            self.assertIn("14:00 a 16:00", result)
            self.assertEqual(embedding("Jacarand�"), embedding("jacaranda"))

    def test_02_http_sessions_and_isolation(self):
        app = create_app(ModelFixture)
        origin = {"Origin": "http://testserver"}
        user_a = {"username": "estudiante_" + uuid4().hex[:12], "password": "solo-prueba-2026"}
        user_b = {"username": "docente_" + uuid4().hex[:12], "password": "solo-prueba-2026"}
        with TestClient(app, headers=origin) as a, TestClient(app, headers=origin) as b:
            self.assertEqual(a.get("/api/chats").status_code, 401)
            self.assertEqual(a.post("/api/register", json=user_a).status_code, 201)
            self.assertEqual(b.post("/api/register", json=user_b).status_code, 201)
            self.assertEqual(a.get("/api/me").json()["username"], user_a["username"])
            self.assertEqual(b.get("/api/me").json()["username"], user_b["username"])
            chat_a = a.post("/api/chats", json={}).json()["id"]
            chat_b = b.post("/api/chats", json={}).json()["id"]
            self.assertEqual({row["id"] for row in a.get("/api/chats").json()}, {chat_a})
            self.assertEqual({row["id"] for row in b.get("/api/chats").json()}, {chat_b})
            self.assertEqual(b.get("/api/chats/" + chat_a).status_code, 404)
            self.assertEqual(b.post(f"/api/chats/{chat_a}/messages",
                                    json={"content": "inaccesible", "request_id": str(uuid4())}).status_code, 404)
            self.assertEqual(a.post("/api/chats", json={}, headers={"Origin": "https://example.org"}).status_code, 403)
            url = f"/api/chats/{chat_a}/messages"
            request = {"content": "�Cu�ndo abre el laboratorio Jacarand�?", "request_id": str(uuid4())}
            response = a.post(url, json=request)
            self.assertEqual(response.status_code, 200, response.text)
            first = response.json()["messages"][-1]
            self.assertIn("14:00 a 16:00", first["text"])
            self.assertIn("[1]", first["text"])
            self.assertIn("Guia_Jacaranda.txt", first["sources"][0]["label"])
            self.assertEqual(a.post(url, json=request).json(), response.json())
            failed = a.post(url, json={"content": "provocar fallo", "request_id": str(uuid4())})
            self.assertEqual(failed.status_code, 502)
            self.assertEqual(len(a.get("/api/chats/" + chat_a).json()["messages"]), 2)
            self.assertEqual(a.post("/api/logout", json={}).status_code, 204)
            self.assertEqual(a.get("/api/chats").status_code, 401)
        # Nuevo proceso l�gico de la aplicaci�n y nuevo inicio de sesi�n.
        with TestClient(create_app(ModelFixture), headers=origin) as reopened:
            self.assertEqual(reopened.post("/api/login", json=user_a).status_code, 200)
            self.assertEqual(reopened.get("/api/chats/" + chat_a).json()["messages"][-1], first)
            followup = reopened.post(url, json={"content": "�Qu� pregunt� primero?",
                                              "request_id": str(uuid4())}).json()["messages"][-1]
            self.assertIn("laboratorio Jacarand�", followup["text"])
            response = httpx.Response(200, request=httpx.Request("GET", "https://api.open-meteo.com"),
                                      json={"current": {"time": "2026-12-14T20:00", "temperature_2m": 25.4}})
            with patch("agent.httpx.get", return_value=response) as external:
                weather = reopened.post(url, json={"content": "temperatura actual en Manta",
                                                   "request_id": str(uuid4())}).json()["messages"][-1]
                self.assertEqual(weather["weather"]["temperatura_c"], 25.4)
                self.assertEqual(external.call_args.args[0], "https://api.open-meteo.com/v1/forecast")
                self.assertEqual(external.call_args.kwargs["params"]["latitude"], -0.95)
                external.reset_mock()
                self.assertIn("Ciudad no admitida", clima.invoke({"ciudad": "ubicaci�n privada"}))
                external.assert_not_called()


if __name__ == "__main__":
    os.environ["COOKIE_SECURE"] = "false"
    unittest.main(verbosity=2)
