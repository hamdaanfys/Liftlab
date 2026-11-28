import os

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://liftlab:liftlab@localhost:5433/liftlab")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
LLM_PROVIDER = os.environ.get("LIFTLAB_LLM_PROVIDER", "ollama")
LLM_MODEL = os.environ.get("LIFTLAB_LLM_MODEL", "qwen2.5:7b")
CONTACT_EMAIL = os.environ.get("LIFTLAB_CONTACT_EMAIL") or None
OPENALEX_API_KEY = os.environ.get("LIFTLAB_OPENALEX_API_KEY") or None
