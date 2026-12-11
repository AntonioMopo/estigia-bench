"""Adapter: Amany's RAG (github.com/aymrl/Estigia-rag) -> S12 retriever interface.

It calls Amany's own code (loader, chunker, embedder, Chroma store) with Amany's own
config.yaml, so S12 measures exactly her pipeline: multilingual-e5-small embeddings,
800/100-character chunks, top_k from her config unless S12 overrides it.

config_rag.yaml:
    retriever: "rag_adapter_amany:AmanyRAG"
    retriever_options: {repo_path: "../estigia-rag"}
"""
import os
import sys
import tempfile
from pathlib import Path


def _user_path(p):
    """~ of the real user even under sudo (sudo sets HOME=/root)."""
    p = str(p)
    if p.startswith("~") and os.environ.get("SUDO_USER"):
        p = p.replace("~", str(Path("/home") / os.environ["SUDO_USER"]), 1)
    return Path(p).expanduser().resolve()


class AmanyRAG:
    def __init__(self, repo_path="../estigia-rag", config="config.yaml", db_path=None):
        self.repo = _user_path(repo_path)
        if not (self.repo / "rag").is_dir():
            raise RuntimeError(f"Amany's RAG not found in {self.repo} (git clone https://github.com/aymrl/Estigia-rag)")
        sys.path.insert(0, str(self.repo))
        from rag.config import cargar_config              # noqa: E402  (Amany's modules)
        from rag.embedder import Embedder
        from rag.store import Indice
        self.c = cargar_config(str(self.repo / config))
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
        return [{"text": r["texto"], "score": r["puntuacion"], "source": f"{r['archivo']}#p{r['pagina']}",
                 "archivo": r["archivo"], "pagina": r["pagina"]}
                for r in self.indice.buscar(vec, k)]

    def build_prompt(self, question, chunks):
        """Amany's own prompt (her generator.py format), so the extra tokens are the real ones."""
        contexto = "\n\n".join(f"[{c['archivo']}, página {c['pagina']}]\n{c['text']}" for c in chunks)
        return self.template.format(contexto=contexto, pregunta=question)
