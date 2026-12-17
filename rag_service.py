"""Ingesta de documentos propios y recuperación vectorial en PostgreSQL."""
import argparse
import hashlib
import json
import math
import re
import unicodedata
from io import BytesIO
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from uuid import UUID, uuid4
from collections import Counter
from pathlib import Path

from langchain.tools import tool
from langchain_core.runnables import RunnableConfig
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from database import DIMENSIONS, ROOT, session

CHUNK_SIZE = 550
CHUNK_OVERLAP = 80
INDEX_VERSION = "hash-v1"
STOP = set("a al con como cual cuando de del donde el en es esta la las lo los me o para por que se si su sus un una y".split())
SPLITTER = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)
FILE_LIMIT = 8 * 1024 * 1024
TEXT_TYPES = {".txt", ".md", ".csv", ".tsv", ".json", ".log"}
FILE_TYPES = TEXT_TYPES | {".pdf", ".docx", ".xlsx", ".pptx"}


def document_sections(name, data):
    extension = Path(name).suffix.lower()
    if extension in TEXT_TYPES:
        try:
            return [data.decode("utf-8-sig")]
        except UnicodeDecodeError as exc:
            raise ValueError("Guarda el archivo de texto en UTF-8.") from exc
    if extension != ".pdf":
        patterns = {".docx": r"word/document\.xml", ".pptx": r"ppt/slides/slide\d+\.xml",
                    ".xlsx": r"xl/(?:sharedStrings\.xml|worksheets/sheet\d+\.xml)"}
        try:
            with ZipFile(BytesIO(data)) as archive:
                entries = [entry for entry in archive.infolist()
                           if re.fullmatch(patterns[extension], entry.filename)]
                if not entries or len(entries) > 50 or sum(e.file_size for e in entries) > 4_000_000:
                    raise ValueError("El documento de Office está vacío o es demasiado extenso.")
                entries.sort(key=lambda e: int(re.search(r"(\d+)\.xml$", e.filename).group(1))
                             if re.search(r"(\d+)\.xml$", e.filename) else 0)
                trees = [ElementTree.fromstring(archive.read(entry)) for entry in entries]
        except (BadZipFile, ElementTree.ParseError, RuntimeError, NotImplementedError) as exc:
            raise ValueError("No se pudo leer este documento de Office.") from exc
        if extension == ".xlsx":
            shared = (["".join(node.itertext()) for node in trees.pop(0)]
                      if entries[0].filename.endswith("sharedStrings.xml") else [])
            sheets = []
            for tree in trees:
                rows = []
                for row in tree.findall(".//{*}row"):
                    values = []
                    for cell in row.findall("{*}c"):
                        value = cell.findtext("{*}v", "") or "".join(n.text or "" for n in cell.iterfind(".//{*}t"))
                        if cell.get("t") == "s" and value.isdigit() and int(value) < len(shared):
                            value = shared[int(value)]
                        values.append(value)
                    rows.append(" | ".join(values))
                sheets.append("\n".join(rows))
            return sheets
        return ["\n".join(node.text or "" for node in tree.iterfind(".//{*}t")) for tree in trees]
    if not data.startswith(b"%PDF-"):
        raise ValueError("Selecciona un PDF válido.")
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted or len(reader.pages) > 50:
            raise ValueError("Usa un PDF sin contraseña y de hasta 50 páginas.")
        return [page.extract_text() or "" for page in reader.pages]
    except (PyPdfError, RecursionError) as exc:
        raise ValueError("No se pudo leer el PDF.") from exc


def attach_document(chat_id, owner, name, data):
    chunks = []
    for page, content in enumerate(document_sections(name, data), 1):
        if len(content) > 40000:
            raise ValueError("Divide el documento en secciones más cortas.")
        for part, body in enumerate(SPLITTER.split_text(content), 1):
            vector = embedding(body)
            if vector is not None:
                chunks.append((page, part, body, vector))
            if len(chunks) > 1000:
                raise ValueError("Divide el documento en secciones más cortas.")
    if not chunks:
        raise ValueError("El archivo no tiene texto consultable. Para escaneos, aplica OCR.")
    digest = hashlib.sha256(data).hexdigest()
    with session() as db, db.transaction():
        if not db.execute("SELECT id FROM chats WHERE id=%s AND owner=%s FOR UPDATE",
                          (chat_id, owner)).fetchone():
            return None
        existing = db.execute("SELECT source FROM chat_pdf WHERE chat_id=%s AND digest=%s LIMIT 1",
                              (chat_id, digest)).fetchone()
        if existing:
            return existing["source"]
        count = db.execute("SELECT count(DISTINCT document_id) AS n FROM chat_pdf WHERE chat_id=%s",
                           (chat_id,)).fetchone()["n"]
        if count >= 5:
            raise ValueError("Esta conversación admite hasta cinco archivos.")
        document = uuid4()
        with db.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO chat_pdf VALUES (%s,%s,%s,%s,%s,%s,%s,cube(%s::double precision[]))
            """, [(chat_id, document, name, digest, *chunk) for chunk in chunks])
    return name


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
def buscar_biblioteca(consulta: str, config: RunnableConfig, archivo: str | None = None) -> str:
    """Busca en los documentos del aula y devuelve pasajes citables con su archivo, página y fragmento. Usa archivo con el nombre exacto de un adjunto para buscar solo allí."""
    vector = embedding(consulta[:900])
    if vector is None:
        return "[]"
    with session() as db:
        thread = config.get("configurable", {}).get("thread_id")
        rows = [] if archivo else db.execute("""
            SELECT source, page, part, body, embedding <-> cube(%s::double precision[]) AS distance
            FROM passages ORDER BY distance LIMIT 4
        """, (vector,)).fetchall()
        try:
            thread = UUID(str(thread))
        except ValueError:
            thread = None
        if thread is not None:
            private = db.execute("""
                SELECT source, page, part, body, document_id,
                    embedding <-> cube(%s::double precision[]) AS distance
                FROM chat_pdf WHERE chat_id=%s AND (%s::text IS NULL OR lower(source)=lower(%s))
                ORDER BY distance LIMIT 4
            """, (vector, thread, archivo, archivo)).fetchall()
            rows = [*private, *rows]
    passages = [
        {key: row[key] for key in ("source", "page", "part", "body")}
        | ({"document_id": str(row["document_id"])} if "document_id" in row else {})
        for row in rows if archivo or row["distance"] <= 1.28
    ]
    for passage in passages:
        key = passage.get("document_id", passage["source"])
        passage["id"] = f"{key}#p{passage['page']}-f{passage['part']}"
    return json.dumps(passages[:4], ensure_ascii=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("documentos", nargs="*", type=Path)
    args = parser.parse_args()
    if not args.documentos:
        seed()
    for document in args.documentos:
        count = ingest(document)
        print(f"{document.name}: {count} fragmentos nuevos o actualizados")
