"""Graba la aplicación real con cuentas efímeras generadas en la ejecución."""
from datetime import datetime
import json
from pathlib import Path
import re
import secrets
import subprocess
import time
from urllib.error import URLError
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from playwright.sync_api import expect, sync_playwright

URL = "https://uniresearchai-practica3.onrender.com"
OUTPUT = Path("demostracion")
RAG = "¿Qué dice la guía sobre el horario del laboratorio Jacarandá?"
WEATHER = "¿Cuál es la temperatura actual en Manta, Ecuador? Usa la herramienta meteorológica."
HISTORY = "¿Qué pregunta te hice primero en esta conversación?"


def wait_service():
    for _ in range(24):
        try:
            with urlopen(URL + "/health", timeout=7) as response:
                if response.status == 200 and response.headers.get_content_type() == "application/json":
                    return
        except (URLError, TimeoutError):
            pass
        time.sleep(3)
    raise RuntimeError("Render no respondió en /health.")


def account(page, username, password, register):
    if register:
        page.get_by_role("button", name="Crear una cuenta", exact=True).click()
    page.get_by_label("Usuario", exact=True).fill(username)
    page.get_by_label("Contraseña", exact=True).fill(password)
    page.get_by_role("button", name="Registrarme" if register else "Entrar", exact=True).click()
    expect(page.get_by_text(username, exact=True)).to_be_visible(timeout=25000)


def ask(page, question):
    page.get_by_label("Escribe una pregunta").fill(question)
    start = time.monotonic()
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.url.endswith("/messages"),
        timeout=65000,
    ) as pending:
        page.get_by_role("button", name="Enviar", exact=True).click()
    response = pending.value
    if response.status != 200:
        raise RuntimeError(f"El chat respondió {response.status}: {response.text()[:180]}")
    data = response.json()
    message = data["messages"][-1]
    expect(page.get_by_text(message["text"], exact=True).last).to_be_visible(timeout=10000)
    return message, round(time.monotonic() - start, 2)


def record():
    OUTPUT.mkdir(exist_ok=True)
    wait_service()
    notes = {}
    clips = []
    tag = secrets.token_hex(4)
    password = secrets.token_urlsafe(24)
    primary = "prueba_" + tag
    secondary = "prueba_aislada_" + tag
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for username in (primary, secondary):
            context = browser.new_context(
                viewport={"width": 1280, "height": 800},
                record_video_dir="grabacion-temporal",
                record_video_size={"width": 1280, "height": 800},
            )
            page = context.new_page()
            page.set_default_timeout(12000)
            video = page.video
            try:
                page.goto(URL, wait_until="domcontentloaded", timeout=30000)
                page.get_by_role("heading", name="Iniciar sesión", exact=True).wait_for()
                time.sleep(1.2)
                account(page, username, password, register=True)
                if username == primary:
                    first, notes["rag_segundos"] = ask(page, RAG)
                    if not first["sources"] or not re.search(r"Jacarand", first["text"], re.IGNORECASE):
                        raise RuntimeError("La respuesta no incluyó referencias al laboratorio.")
                    if first.get("evidence") != "Fuentes citadas":
                        raise RuntimeError("La búsqueda devolvió pasajes, pero la respuesta no citó sus identificadores.")
                    page.locator(".turn:not(.user) details summary").last.click()
                    page.screenshot(path=OUTPUT / "01_rag_fuente.png", full_page=True)
                    time.sleep(3)
                    weather, notes["clima_segundos"] = ask(page, WEATHER)
                    if not isinstance(weather.get("weather"), dict) or weather["weather"].get("fuente") != "Open-Meteo":
                        raise RuntimeError("El agente no devolvió datos de Open-Meteo.")
                    page.screenshot(path=OUTPUT / "02_herramienta_clima.png", full_page=True)
                    time.sleep(3)
                    chat_id = page.evaluate("sessionStorage.getItem('uni-p3-thread')")
                    page.get_by_role("button", name="Cerrar sesión", exact=True).click()
                    page.get_by_role("heading", name="Iniciar sesión", exact=True).wait_for()
                    account(page, username, password, register=False)
                    expect(page.get_by_text("Open-Meteo", exact=False).last).to_be_visible()
                    recall, notes["historial_segundos"] = ask(page, HISTORY)
                    if "jacarand" not in recall["text"].lower():
                        raise RuntimeError("La respuesta no recuperó la pregunta anterior.")
                    page.screenshot(path=OUTPUT / "03_historial_reabierto.png", full_page=True)
                else:
                    expect(page.get_by_role("navigation", name="Conversaciones").get_by_role("button")).to_have_count(0)
                    denied = context.request.get(URL + "/api/chats/" + chat_id)
                    if denied.status != 404:
                        raise RuntimeError(f"Se esperaba un 404 para el otro usuario, se recibió {denied.status}.")
                    notes["acceso_a_hilo_ajeno"] = denied.status
                    page.screenshot(path=OUTPUT / "04_cuenta_docente_aislada.png", full_page=True)
                time.sleep(4)
            finally:
                context.close()
                clips.append(Path(video.path()))
        browser.close()
    notes["verificado_ecuador"] = datetime.now(ZoneInfo("America/Guayaquil")).isoformat(timespec="seconds")
    (OUTPUT / "resultados.json").write_text(json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")
    playlist = Path("grabacion-temporal/unir.txt")
    playlist.write_text("".join(f"file '{path.resolve().as_posix()}'\n" for path in clips), encoding="utf-8")
    subprocess.run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
        "-safe", "0", "-i", str(playlist), "-t", "175", "-vf",
        "drawbox=x=0:y=0:w=iw:h=36:color=0x122a35:t=fill,"
        "drawtext=text='UniResearchAI | Practica 3 | uniresearchai-practica3.onrender.com':"
        "x=18:y=9:fontcolor=white:fontsize=17",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(OUTPUT / "Demostracion_UniResearchAI_Practica3.mp4"),
    ], check=True)
    print(json.dumps(notes, ensure_ascii=False))


if __name__ == "__main__":
    record()
