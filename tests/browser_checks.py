"""Prueba navegador real. El modelo y Open-Meteo son fixtures; PostgreSQL es real."""
import html
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright
from uvicorn import Config, Server
from unittest.mock import patch

from app import create_app
from tests.test_practice import ModelFixture

BASE = "http://127.0.0.1:8765"
OUTPUT = Path("evidencia")


def serve():
    result = httpx.Response(200, request=httpx.Request("GET", "https://api.open-meteo.com"),
                            json={"current": {"time": "2026-12-14T20:00", "temperature_2m": 25.4}})
    with patch("agent.httpx.get", return_value=result):
        Server(Config(create_app(ModelFixture), host="127.0.0.1", port=8765)).run()


def register(page, user):
    page.goto(BASE)
    page.get_by_role("button", name="Crear una cuenta").click()
    page.get_by_label("Usuario").fill(user)
    page.get_by_label("Contraseña").fill("Solo-pruebas-2026")
    page.get_by_role("button", name="Registrarme").click()
    expect(page.get_by_text(user, exact=True)).to_be_visible()


def ask(page, question):
    page.get_by_label("Escribe una pregunta").fill(question)
    page.get_by_role("button", name="Enviar", exact=True).click()


def capture(page, filename):
    page.screenshot(path=str(OUTPUT / filename), full_page=True)


def exercise():
    OUTPUT.mkdir(exist_ok=True)
    env = {**os.environ, "COOKIE_SECURE": "false", "PUBLIC_ORIGIN": BASE}
    process = subprocess.Popen([sys.executable, "-m", "tests.browser_checks", "--serve"], env=env)
    try:
        with sync_playwright() as playwright:
            for attempt in range(40):
                try:
                    if httpx.get(BASE + "/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.5)
            else:
                raise RuntimeError("La aplicación de pruebas no inició.")
            browser = playwright.chromium.launch()
            context = browser.new_context(viewport={"width": 1200, "height": 900})
            page = context.new_page()
            register(page, "estudiante_p3")
            question = "¿Cuándo abre el laboratorio Jacarandá?"
            ask(page, question)
            expect(page.get_by_text("Abre los martes de 14:00 a 16:00. [1]", exact=True)).to_be_visible()
            page.get_by_text("Fuentes citadas", exact=False).click()
            expect(page.get_by_text("Guia_Jacaranda.txt, p. 1, fragmento", exact=False)).to_be_visible()
            capture(page, "01_rag_fuente.png")
            ask(page, "¿Cuál es la temperatura actual en Manta?")
            expect(page.get_by_text("Open-Meteo · Manta · 25.4 °C", exact=True)).to_be_visible()
            capture(page, "02_herramienta_clima.png")
            conversation_id = page.get_by_role("navigation", name="Conversaciones").get_by_role("button")
            expect(conversation_id).to_have_count(1)
            chat_id = page.evaluate("sessionStorage.getItem('uni-p3-thread')")
            page.get_by_role("button", name="Cerrar sesión").click()
            page.get_by_role("heading", name="Iniciar sesión").wait_for()
            page.get_by_label("Usuario").fill("estudiante_p3")
            page.get_by_label("Contraseña").fill("Solo-pruebas-2026")
            page.get_by_role("button", name="Entrar", exact=True).click()
            expect(page.get_by_text("Open-Meteo · Manta · 25.4 °C", exact=True)).to_be_visible()
            ask(page, "¿Qué pregunté primero?")
            expect(page.get_by_text("Recuerdo el primer turno: " + question, exact=True)).to_be_visible()
            capture(page, "03_historial_reabierto.png")

            other = browser.new_context(viewport={"width": 1200, "height": 900})
            second = other.new_page()
            register(second, "docente_p3")
            expect(second.get_by_role("heading", name="¿Qué quieres investigar?")).to_be_visible()
            expect(second.get_by_role("navigation", name="Conversaciones").get_by_role("button")).to_have_count(0)
            denied = other.request.get(BASE + "/api/chats/" + chat_id)
            assert denied.status == 404, denied.status
            capture(second, "04_cuenta_docente_aislada.png")
            images = ("01_rag_fuente.png", "02_herramienta_clima.png",
                      "03_historial_reabierto.png", "04_cuenta_docente_aislada.png")
            gallery = "".join(f'<figure><img width="100%" src="{html.escape(name)}"></figure>' for name in images)
            (OUTPUT / "index.html").write_text(
                '<!doctype html><meta charset="utf-8"><title>Prueba de navegador</title>'
                '<h1>Pruebas de UniResearchAI</h1><p>PostgreSQL real. Modelo y clima simulados.</p>'
                + gallery, encoding="utf-8")
    finally:
        process.terminate()
        process.wait(timeout=10)


if __name__ == "__main__":
    serve() if "--serve" in sys.argv else exercise()
