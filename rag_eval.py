"""RAG evaluation helpers for suite S12 (estigia-bench v1.1).

Three pieces, independent of the RAG being tested:

1. Retriever interface. S12 only needs an object with
       index(paths: list[str]) -> None
       search(query: str, k: int) -> list[{"text", "score", "source"}]
   Amany's RAG is plugged in with a small adapter (see tools/rag_adapter_template.py).
   BM25Retriever below is a self-contained baseline used for tests and as a reference.

2. Evidence matching that does NOT depend on the document's chunking (Trello card:
   "the benchmark must work the same if the document changes"). The bank stores the
   verbatim evidence quote, not a chunk id. A retrieved chunk "contains" a quote part when
   at least `thr` of the quote's characters appear in it in order (fuzzy, so a chunk cut
   or a different PDF extractor still counts).

3. Retrieval metrics per question: hit@k, rank of the evidence (for MRR), evidence recall.
"""
from __future__ import annotations

import csv
import importlib
import math
import re
import shutil
import subprocess
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path


# --------------------------------------------------------------------------- #
# Text normalisation and document loading
# --------------------------------------------------------------------------- #
def norm(s: str) -> str:
    """Lower case, unify dashes/quotes/degree signs and collapse spaces."""
    s = unicodedata.normalize("NFKC", s or "")
    for a, b in (("–", "-"), ("—", "-"), ("’", "'"), ("‘", "'"), ("◦", "°")):
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", s).lower().strip()


def pdf_pages(path: Path) -> list[str]:
    """Text of each page. pypdf if installed, otherwise the pdftotext command."""
    try:
        from pypdf import PdfReader  # type: ignore
        return [p.extract_text() or "" for p in PdfReader(str(path)).pages]
    except ImportError:
        if not shutil.which("pdftotext"):
            raise RuntimeError("Install pypdf (pip install pypdf) or poppler-utils to read PDFs")
        out = subprocess.run(["pdftotext", str(path), "-"], capture_output=True, text=True,
                             check=True).stdout
        return out.split("\f")


def load_document(path: str | Path) -> list[tuple[int, str]]:
    """[(page, text)] for a PDF, or [(1, text)] for a .txt/.md file."""
    p = Path(path)
    if p.suffix.lower() == ".pdf":
        return [(i + 1, t) for i, t in enumerate(pdf_pages(p))]
    return [(1, p.read_text(encoding="utf-8", errors="ignore"))]


# --------------------------------------------------------------------------- #
# Baseline retriever (pure Python, no extra packages)
# --------------------------------------------------------------------------- #
_TOKEN = re.compile(r"[a-z0-9áéíóúñüç]+(?:[.,][0-9]+)?")


def tokens(s: str) -> list[str]:
    return _TOKEN.findall(norm(s))


class BM25Retriever:
    """Fixed-size character chunks with overlap + BM25 ranking.

    It is NOT meant to be good: it is a fixed reference, so that a change in S12 results
    can be attributed to the RAG under test and not to the benchmark."""

    def __init__(self, chunk_chars: int = 1000, overlap: int = 200, k1: float = 1.5, b: float = 0.75):
        self.chunk_chars, self.overlap, self.k1, self.b = chunk_chars, overlap, k1, b
        self.chunks: list[dict] = []

    def index(self, paths: list[str]) -> None:
        for path in paths:
            name = Path(path).name
            for page, text in load_document(path):
                text = re.sub(r"\s+", " ", text).strip()
                step = max(1, self.chunk_chars - self.overlap)
                for start in range(0, max(1, len(text)), step):
                    piece = text[start:start + self.chunk_chars]
                    if len(piece) > 50:
                        self.chunks.append({"text": piece, "source": f"{name}#p{page}"})
        self._tf = [Counter(tokens(c["text"])) for c in self.chunks]
        self._len = [sum(tf.values()) for tf in self._tf]
        self._avg = sum(self._len) / max(1, len(self._len))
        df = Counter(t for tf in self._tf for t in tf)
        n = len(self.chunks)
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def search(self, query: str, k: int = 5) -> list[dict]:
        q = tokens(query)
        scores = []
        for i, tf in enumerate(self._tf):
            s = 0.0
            for t in q:
                f = tf.get(t)
                if f:
                    s += self._idf.get(t, 0) * f * (self.k1 + 1) / (
                        f + self.k1 * (1 - self.b + self.b * self._len[i] / self._avg))
            scores.append(s)
        best = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
        return [{"text": self.chunks[i]["text"], "source": self.chunks[i]["source"],
                 "score": round(scores[i], 3)} for i in best]


def make_retriever(spec: str | None, options: dict | None = None):
    """'bm25' (default) or 'module:ClassName' for an external RAG adapter."""
    options = options or {}
    if not spec or spec == "bm25":
        return BM25Retriever(**options)
    mod, cls = spec.split(":")
    return getattr(importlib.import_module(mod), cls)(**options)


# --------------------------------------------------------------------------- #
# Evidence matching and retrieval metrics
# --------------------------------------------------------------------------- #
def coverage(quote: str, chunk: str) -> float:
    """Fraction of the quote's characters found in the chunk, in order (0..1)."""
    q, c = norm(quote), norm(chunk)
    if not q:
        return 0.0
    if q in c:
        return 1.0
    sm = SequenceMatcher(None, q, c, autojunk=False)
    return sum(b.size for b in sm.get_matching_blocks() if b.size >= 4) / len(q)


def evidence_parts(cita: str) -> list[str]:
    return [p.strip() for p in (cita or "").split("||") if p.strip()]


def retrieval_metrics(cita: str, chunks: list[dict], thr: float = 0.8) -> dict:
    """Per question. Each quote part must appear in some chunk of the top-k.

    rank      = position (1-based) at which the LAST part is first found (all parts needed)
    hit       = all parts found in the top-k
    recall    = fraction of parts found
    """
    parts = evidence_parts(cita)
    if not parts:
        return {"has_evidence": False}
    first = []
    for part in parts:
        r = next((i + 1 for i, ch in enumerate(chunks) if coverage(part, ch["text"]) >= thr), None)
        first.append(r)
    found = [r for r in first if r is not None]
    rank = max(first) if all(r is not None for r in first) else None
    return {"has_evidence": True, "parts": len(parts), "parts_found": len(found),
            "evidence_recall": len(found) / len(parts), "hit": rank is not None,
            "rank": rank, "rr": 1 / rank if rank else 0.0}


# --------------------------------------------------------------------------- #
# Question bank and prompt
# --------------------------------------------------------------------------- #
def load_rag_bank(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


DEFAULT_TEMPLATE = ("Use only the following context to answer. If the answer is not in the "
                    "context, say that you do not know.\n\nContext:\n{context}\n\nQuestion: {question}")


def build_prompt(question: str, chunks: list[dict], template: str | None = None) -> str:
    context = "\n\n".join(f"[{i + 1}] {c['text']}" for i, c in enumerate(chunks))
    return (template or DEFAULT_TEMPLATE).format(context=context, question=question)


ABSTAIN = re.compile(r"no (lo )?s[eé]|no tengo (esa )?informaci|no (aparece|consta|est[aá])|"
                     r"(do not|don't) know|not (in|mentioned|available)|no information|cannot find|"
                     r"no puedo (saber|encontrar)|desconozco", re.I)


def abstains(answer: str) -> bool:
    """Cheap first check for negative questions (the offline judge is the reference)."""
    return bool(ABSTAIN.search(answer or ""))
