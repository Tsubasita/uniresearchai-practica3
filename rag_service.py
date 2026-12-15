"""Ingesta de documentos propios y recuperación vectorial en PostgreSQL."""
import argparse
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path

from langchain.tools import tool
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

from database import DIMENSIONS, ROOT, session

CHUNK_SIZE = 550
CHUNK_OVERLAP = 80
INDEX_VERSION = "hash-v1"
STOP = set("a al con como cual cuando de del donde el en es esta la las lo los me o para por que se si su sus un una y".split())
SPLITTER = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)


def normalized(text):
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(letter for letter in decomposed if not unicodedata.combining(letter))


def embedding(text):
    words = re.findall(r"[a-z0-9]{2,}", normalized(text))
    counts = Counter(word for word in words if word not in STOP)
    vector = [0.0] * DIMENSIONS
    for word, count in counts.items():
        weight = 1 + math.log(count)
        decorated = f"^{word}$"
        grams = {decorated[i:i + 3] for i in range(len(decorated) - 2)}
        features = [(f"w:{word}", 1.50)]
        features.extend((f"g:{gram}", 0.70 / math.sqrt(len(grams))) for gram in sorted(grams))
        for feature, factor in features:
            digest = hashlib.blake2s(feature.encode(), digest_size=4).digest()
            index = int.from_bytes(digest[:3], "big") % DIMENSIONS
            vector[index] += (1 if digest[-1] & 1 else -1) * weight * factor
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return None
    return [value / norm for value in vector]


def split_document(path):
    if path.suffix.lower() == ".pdf":
        pages = [page.extract_text() or "" for page in PdfReader(path).pages]
    elif path.suffix.lower() in {".txt", ".md"}:
        pages = [path.read_text(encoding="utf-8-sig")]
    else:
        raise ValueError("Usa PDF con texto, TXT o Markdown UTF-8.")
    chunks = [
        (page, part, text)
        for page, content in enumerate(pages, 1)
        for part, text in enumerate(SPLITTER.split_text(content), 1)
    ]
    if not chunks:
        raise ValueError(f"{path.name}: documento sin texto indexable.")
    return chunks


def ingest(path):
    fingerprint = hashlib.sha256(f"{INDEX_VERSION}|{CHUNK_SIZE}|{CHUNK_OVERLAP}|".encode()
                                 + path.read_bytes()).hexdigest()
    with session() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (path.name,))
        current = db.execute("SELECT fingerprint FROM documents WHERE source=%s", (path.name,)).fetchone()
        if current and current["fingerprint"] == fingerprint:
            return 0
        rows = []
        for page, part, body in split_document(path):
            vector = embedding(body)
            if vector is not None:
                rows.append((path.name, page, part, body, vector))
        if not rows:
            raise ValueError(f"{path.name}: el documento no contiene términos indexables.")
        db.execute("""
            INSERT INTO documents (source, fingerprint) VALUES (%s, %s)
            ON CONFLICT (source) DO UPDATE SET fingerprint=excluded.fingerprint
        """, (path.name, fingerprint))
        db.execute("DELETE FROM passages WHERE source=%s", (path.name,))
        with db.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO passages (source,page,part,body,embedding)
                VALUES (%s,%s,%s,%s,cube(%s::double precision[]))
            """, rows)
    return len(rows)


def seed():
    for path in sorted((ROOT / "knowledge").iterdir()):
        if path.suffix.lower() in {".md", ".txt", ".pdf"}:
            ingest(path)


@tool
def buscar_biblioteca(consulta: str) -> str:
    """Busca en los documentos del aula y devuelve pasajes citables con su archivo, página y fragmento."""
    vector = embedding(consulta[:900])
    if vector is None:
        return "[]"
    with session() as db:
        rows = db.execute("""
            SELECT source, page, part, body, embedding <-> cube(%s::double precision[]) AS distance
            FROM passages ORDER BY distance LIMIT 4
        """, (vector,)).fetchall()
    passages = [
        {key: row[key] for key in ("source", "page", "part", "body")}
        for row in rows if row["distance"] <= 1.28
    ]
    for passage in passages:
        passage["id"] = f"{passage['source']}#p{passage['page']}-f{passage['part']}"
    return json.dumps(passages, ensure_ascii=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("documentos", nargs="*", type=Path)
    args = parser.parse_args()
    if not args.documentos:
        seed()
    for document in args.documentos:
        count = ingest(document)
        print(f"{document.name}: {count} fragmentos nuevos o actualizados")
