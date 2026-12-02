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
