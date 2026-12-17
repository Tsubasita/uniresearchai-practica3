"""Herramientas académicas con cálculo local y metadatos bibliográficos públicos."""
import ast
import json
import math
import operator
import re
from html import unescape
from statistics import mean, median
from urllib.parse import quote

import httpx
from langchain.tools import tool

OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: operator.pow,
}


def bounded(value):
    if type(value) not in (float, int) or not math.isfinite(value) or abs(value) > 1e100:
        raise ValueError("Número fuera de rango.")
    return value


def evaluate(node):
    if isinstance(node, ast.Constant):
        return bounded(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub):
        value = evaluate(node.operand)
        return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
        left, right = evaluate(node.left), evaluate(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 12:
            raise ValueError("El exponente debe estar entre -12 y 12.")
        return bounded(OPERATORS[type(node.op)](left, right))
    raise ValueError("Usa números y los operadores +, -, *, / y **.")


@tool
def calcular(expresion: str) -> str:
    """Calcula aritmética con números, paréntesis, +, -, *, / y **. Usa punto decimal."""
    try:
        if len(expresion) > 180:
            raise ValueError("Expresión demasiado larga.")
        tree = ast.parse(expresion.strip(), mode="eval")
        return json.dumps({"resultado": evaluate(tree.body)})
    except (SyntaxError, ArithmeticError, ValueError):
        return json.dumps({"error": "Expresión inválida o fuera de rango."}, ensure_ascii=False)


@tool
def resumir_datos(valores: list[float], etiquetas: list[str] | None = None) -> str:
    """Calcula resumen de 1 a 80 valores visibles. Envía etiquetas solo si se pidió gráfico, con máximo 16 valores."""
    try:
        if not 1 <= len(valores) <= 80:
            raise ValueError
        for value in valores:
            bounded(value)
        result = {"cantidad": len(valores), "suma": math.fsum(valores), "promedio": mean(valores),
                  "mediana": median(valores), "minimo": min(valores), "maximo": max(valores)}
        if etiquetas is not None and len(etiquetas) == len(valores) <= 16:
            result["grafico"] = [{"etiqueta": label[:60], "valor": value}
                                for label, value in zip(etiquetas, valores)]
        return json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (ValueError, ArithmeticError):
        return json.dumps({"error": "Usa entre 1 y 80 números finitos."})


@tool
def buscar_publicaciones(consulta: str) -> str:
    """Busca referencias académicas en Crossref. Devuelve datos editoriales y DOI de los resultados."""
    query = " ".join(consulta.split())[:180]
    if not query:
        return "[]"
    try:
        response = httpx.get(
            "https://api.crossref.org/works",
            params={"query.bibliographic": query, "rows": 3,
                    "select": "DOI,title,container-title,published,abstract"},
            headers={"User-Agent": "UniResearchAI/1.0 (https://github.com/Tsubasita/uniresearchai-practica3)"},
            timeout=8.0,
        )
        response.raise_for_status()
        passages = []
        for work in response.json()["message"]["items"]:
            doi = work["DOI"]
            if not re.fullmatch(r"10\.\d+/\S+", doi):
                continue
            title = (work.get("title") or [doi])[0]
            journal = (work.get("container-title") or [""])[0]
            parts = work.get("published", {}).get("date-parts", [[]])
            year = (parts[0] or ["sin fecha"])[0]
            abstract = unescape(re.sub(r"<[^>]+>", " ", work.get("abstract") or ""))
            abstract = " ".join(abstract.split())[:1200]
            passages.append({
                "id": f"doi-{doi.lower()}",
                "source": f"{title} · {journal} ({year})",
                "url": f"https://doi.org/{quote(doi, safe='/')}",
                "body": abstract or "Registro bibliográfico. Crossref no proporcionó un resumen.",
            })
        return json.dumps(passages, ensure_ascii=False)
    except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError):
        return json.dumps({"error": "Crossref no está disponible ahora."}, ensure_ascii=False)
