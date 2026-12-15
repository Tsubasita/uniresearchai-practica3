"""Comprobaciones que no requieren un servidor PostgreSQL escuchando por TCP."""
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from agent import PROMPT, clima
from app import create_app, transcript
from rag_service import CHUNK_SIZE, ROOT, buscar_biblioteca, embedding, split_document
from tests.test_practice import ModelFixture


class LocalTests(unittest.TestCase):
    def test_transcript_normalizes_real_model_citation_brackets(self):
        passage = {"id": "Guia.txt#p1-f1", "source": "Guia.txt", "page": 1, "part": 1, "body": "Pasaje."}
        messages = [HumanMessage(content="¿Cuál es el horario?"),
                    ToolMessage(content=json.dumps([passage]), name="buscar_biblioteca", tool_call_id="1")]
        for marker in ("[Guia.txt#p1-f1]", "【Guia.txt#p1-f1】"):
            result = transcript([*messages, AIMessage(content=f"Horario documentado {marker}.")])[-1]
            self.assertEqual(result["text"], "Horario documentado [1].")
            self.assertEqual(result["evidence"], "Fuentes citadas")
            self.assertEqual(result["sources"][0]["excerpt"], "Pasaje.")
        result = transcript([*messages, AIMessage(content="Referencia no verificada [1].")])[-1]
        self.assertEqual(result["evidence"], "Pasajes consultados")

    def test_fragments_and_embeddings(self):
        files = sorted((ROOT / "knowledge").glob("*.txt"))
        fragments = [chunk for file in files for chunk in split_document(file)]
        self.assertGreaterEqual(len(fragments), 7)
        self.assertTrue(all(len(chunk[2]) <= CHUNK_SIZE for chunk in fragments))
        vector = embedding("laboratorio Jacarandá")
        self.assertEqual(len(vector), 96)
        self.assertAlmostEqual(sum(x * x for x in vector), 1)
        self.assertEqual(vector, embedding("laboratorio Jacaranda"))
        self.assertIsNone(embedding("de la y"))

    def test_graph_tools_citations_and_followup(self):
        with patch("rag_service.session") as session:
            session.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = [
                {"source": "Guia_Jacaranda.txt", "page": 1, "part": 1,
                 "body": "El laboratorio Jacarandá abre los martes de 14:00 a 16:00.", "distance": 0.7},
            ]
            graph = create_agent(model=ModelFixture(), tools=[buscar_biblioteca, clima],
                                 system_prompt=PROMPT, checkpointer=InMemorySaver())
            cfg = {"configurable": {"thread_id": "local-1"}}
            first = graph.invoke({"messages": [{"role": "user", "content": "¿Cuándo abre Jacarandá?"}]}, cfg)
            self.assertIn("[1]", transcript(first["messages"])[-1]["text"])
            self.assertEqual(transcript(first["messages"])[-1]["evidence"], "Fuentes citadas")
            second = graph.invoke({"messages": [{"role": "user", "content": "¿Qué pregunté primero?"}]}, cfg)
            self.assertIn("¿Cuándo abre Jacarandá?", transcript(second["messages"])[-1]["text"])
            weather_result = httpx.Response(
                200, json={"current": {"time": "2026-12-14T20:00", "temperature_2m": 25.4}},
                request=httpx.Request("GET", "https://api.open-meteo.com"))
            with patch("agent.httpx.get", return_value=weather_result) as fetch:
                weather = graph.invoke(
                    {"messages": [{"role": "user", "content": "temperatura actual en Manta"}]}, cfg
                )
                self.assertEqual(transcript(weather["messages"])[-1]["weather"]["temperatura_c"], 25.4)
                self.assertEqual(fetch.call_args.kwargs["params"]["longitude"], -80.73)
                fetch.reset_mock()
                self.assertIn("Ciudad no admitida", clima.invoke({"ciudad": "ciudad fuera del catálogo"}))
                fetch.assert_not_called()

    def test_a_session_is_required_and_origin_is_checked(self):
        client = TestClient(create_app(ModelFixture))
        self.assertIn("Biblioteca", client.get("/").text)
        self.assertEqual(client.get("/api/chats").status_code, 401)
        self.assertEqual(client.post("/api/chats", json={}, headers={"Origin": "https://example.org"}).status_code, 403)
        self.assertEqual(client.post("/api/chats", json={}, headers={"Origin": "http://testserver"}).status_code, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
