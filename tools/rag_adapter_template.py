"""Template to plug Amany's RAG into S12. Copy it to the bench root as rag_adapter.py,
fill in the two methods and set in config_rag.yaml:   retriever: "rag_adapter:AmanyRAG"

S12 only needs these two methods. Everything else (metrics, timing, prompts) is the bench's.
Keep the SAME chunking, embedding model and k that Estigia will use in flight: S12 measures
that configuration, not an idealised one.
"""


class AmanyRAG:
    def __init__(self, **options):
        # options come from config_rag.yaml -> s12.retriever_options (e.g. model, chunk size)
        self.options = options
        self.index_obj = None

    def index(self, paths: list[str]) -> None:
        """Build (or load) the index of these documents. Called once per run.
        If Estigia ships a pre-built index, load it here instead of rebuilding."""
        raise NotImplementedError("call Amany's indexing code here")

    def search(self, query: str, k: int) -> list[dict]:
        """Return the top-k chunks, best first:
        [{"text": "...chunk text...", "score": 0.83, "source": "Design_Book.pdf#p22"}, ...]"""
        raise NotImplementedError("call Amany's search code here")
