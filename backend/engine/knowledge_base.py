"""Help articles (data/kb) -> embeddings -> Chroma vector store -> retriever."""
import os

from langchain_community.document_loaders import DirectoryLoader, TextLoader
from langchain_community.vectorstores import Chroma
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter


EMBEDDINGS = HuggingFaceEmbeddings(model_name="all-MiniLM-L6-v2")
CHROMA_DIR = "./chroma_db"


def get_vector_db():
    if os.path.exists(CHROMA_DIR) and os.listdir(CHROMA_DIR):
        db = Chroma(persist_directory=CHROMA_DIR, embedding_function=EMBEDDINGS)
        if db._collection.count() > 0:
            return db

    kb_path = "./data/kb" if os.path.exists("./data/kb") and any(f.endswith(".md") for f in os.listdir("./data/kb")) else "./data"
    loader = DirectoryLoader(kb_path, glob="**/*.[mM][dD]", loader_cls=TextLoader, loader_kwargs={"encoding": "utf-8"})
    docs = loader.load()
    if not docs:
        raise ValueError(f"Koi bhi .md file '{kb_path}' folder mein nahi mili!")

    splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)
    chunks = splitter.split_documents(docs)
    return Chroma.from_documents(chunks, EMBEDDINGS, persist_directory=CHROMA_DIR)


vector_db = get_vector_db()
retriever = vector_db.as_retriever(search_kwargs={"k": 4})


# ------------------------------------------------------------------ eval: other embedding models / k / chunk size
class _PrefixedEmbeddings:
    """Some models (e5) want 'query: ' / 'passage: ' prefixes. Wraps any LangChain Embeddings."""

    def __init__(self, base, query_prefix: str = "", doc_prefix: str = ""):
        self.base, self.qp, self.dp = base, query_prefix, doc_prefix

    def embed_documents(self, texts):
        return self.base.embed_documents([self.dp + t for t in texts])

    def embed_query(self, text):
        return self.base.embed_query(self.qp + text)


def load_kb_chunks(chunk_size: int = 1000, chunk_overlap: int = 200):
    loader = DirectoryLoader("./data/kb", glob="**/*.[mM][dD]", loader_cls=TextLoader, loader_kwargs={"encoding": "utf-8"})
    return RecursiveCharacterTextSplitter(chunk_size=chunk_size, chunk_overlap=chunk_overlap).split_documents(loader.load())


def build_retriever(embedding_model: str = "all-MiniLM-L6-v2", k: int = 4, chunk_size: int = 1000,
                    query_prefix: str = "", doc_prefix: str = ""):
    """In-memory retriever for another embedding config (the real ./chroma_db is never touched)."""
    import re as _re
    if embedding_model == "all-MiniLM-L6-v2":
        emb = EMBEDDINGS
    else:
        emb = HuggingFaceEmbeddings(model_name=embedding_model)
    if query_prefix or doc_prefix:
        emb = _PrefixedEmbeddings(emb, query_prefix, doc_prefix)
    name = "eval_" + _re.sub(r"[^a-zA-Z0-9]", "_", f"{embedding_model}_{chunk_size}")[:50]
    db = Chroma.from_documents(load_kb_chunks(chunk_size, min(200, chunk_size // 5)), emb, collection_name=name)
    return db.as_retriever(search_kwargs={"k": k})
