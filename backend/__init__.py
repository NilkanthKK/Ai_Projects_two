"""Backend package: database, AI engine (LangChain), LangGraph workflow, channels and background workers."""
from dotenv import load_dotenv

load_dotenv()  # before any module reads os.getenv (Groq keys, PostgreSQL settings)
