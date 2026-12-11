"""Adapter: Amany's RAG (github.com/aymrl/Estigia-rag) -> S12 retriever interface.

It calls Amany's own code (loader, chunker, embedder, Chroma store) with Amany's own
config.yaml, so S12 measures exactly her pipeline: multilingual-e5-small embeddings,
800/100-character chunks, top_k from her config unless S12 overrides it.

Options for the "light RAG" experiments (D30), all optional; without them it is Amany's RAG as is:
    chunk_size, chunk_overlap   override her chunking (characters)
    trim_chars                  keep only the sentences of the retrieved chunks most similar to the
                                question, up to this many characters in total (in document order)

config_rag.yaml:
    retriever: "rag_adapter_amany:AmanyRAG"
    retriever_options: {repo_path: "~/Desktop/estigia-rag", chunk_size: 400, trim_chars: 600}
"""
import os
import re
import sys
import tempfile
from pathlib import Path


def _user_path(p):
    """~ of the real user even under sudo (sudo sets HOME=/root)."""
    p = str(p)
    if p.startswith("~") and os.environ.get("SUDO_USER"):
        p = p.replace("~", str(Path("/home") / os.environ["SUDO_USER"]), 1)
    return Path(p).expanduser().resolve()


_SENT = re.compile(r"(?<=[.!?;:])\s+|\n+")


class AmanyRAG:
    def __init__(self, repo_path="../estigia-rag", config="config.yaml", db_path=None,
                 chunk_size=None, chunk_overlap=None, trim_chars=None):
        self.repo = _user_path(repo_path)
        if not (self.repo / "rag").is_dir():
            raise RuntimeError(f"Amany's RAG not found in {self.repo} (git clone https://github.com/aymrl/Estigia-rag)")
        sys.path.insert(0, str(self.repo))
        from rag.config import cargar_config              # noqa: E402  (Amany's modules)
        from rag.embedder import Embedder
        from rag.store import Indice
        self.c = cargar_config(str(self.repo / config))
        if chunk_size:
            self.c["troceado"]["chunk_size"] = int(chunk_size)
        if chunk_overlap is not None:
            self.c["troceado"]["chunk_overlap"] = int(chunk_overlap)
        elif chunk_size:   # keep her overlap/size ratio (100/800) when only the size changes
            self.c["troceado"]["chunk_overlap"] = int(chunk_size) // 8
        self.trim_chars = int(trim_chars) if trim_chars else None
        e = self.c["embeddings"]
        self.embedder = Embedder(e["modelo"], e.get("prefijo_pregunta", ""), e.get("prefijo_trozo", ""))
        # own Chroma folder, so the bench never touches Amany's index
        self.db = db_path or tempfile.mkdtemp(prefix="s12_chroma_")
        self.indice = Indice(self.db, "s12_bench")
        self.template = self.c["generacion"]["prompt"]
        self.n_chunks = 0

    def index(self, paths):
        from rag.chunker import trocear
        from rag.loader import cargar_documento
        t = self.c["troceado"]
        trozos = []
        for p in paths:
            for tr in trocear(cargar_documento(p), t["chunk_size"], t["chunk_overlap"]):
                tr["trozo"] = len(trozos) + 1           # unique ids when several documents
                trozos.append(tr)
        vectores = self.embedder.vectores_trozos([tr["texto"] for tr in trozos])
        self.n_chunks = self.indice.reconstruir(trozos, vectores, self.embedder.nombre_modelo)

    def search(self, query, k):
        vec = self.embedder.vector_pregunta(query)
        chunks = [{"text": r["texto"], "score": r["puntuacion"], "source": f"{r['archivo']}#p{r['pagina']}",
                   "archivo": r["archivo"], "pagina": r["pagina"]}
                  for r in self.indice.buscar(vec, k)]
        if self.trim_chars and chunks:
            chunks = self._trim(vec, chunks)
        return chunks

    def _trim(self, qvec, chunks):
        """Keep the sentences most similar to the question until trim_chars, in their original order."""
        sents = []                                       # (chunk index, position, text)
        for ci, c in enumerate(chunks):
            for si, s in enumerate(x.strip() for x in _SENT.split(c["text"])):
                if len(s) > 15:
                    sents.append((ci, si, s))
        if not sents:
            return chunks
        vecs = self.embedder.modelo.encode([self.embedder.prefijo_trozo + s for _, _, s in sents],
                                           normalize_embeddings=True)
        sims = vecs @ __import__("numpy").asarray(qvec)
        keep, total = set(), 0
        for i in sims.argsort()[::-1]:
            if total + len(sents[i][2]) > self.trim_chars and keep:
                continue
            keep.add(int(i))
            total += len(sents[i][2])
        out = []
        for ci, c in enumerate(chunks):
            kept = [s for j, (cj, _, s) in enumerate(sents) if cj == ci and j in keep]
            if kept:
                out.append({**c, "text": " ".join(kept)})
        return out or chunks[:1]

    def build_prompt(self, question, chunks):
        """Amany's own prompt (her generator.py format), so the extra tokens are the real ones."""
        contexto = "\n\n".join(f"[{c['archivo']}, página {c['pagina']}]\n{c['text']}" for c in chunks)
        return self.template.format(contexto=contexto, pregunta=question)
