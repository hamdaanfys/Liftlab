import os
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines; real environment variables take precedence."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip("'\"")
        if value:
            os.environ.setdefault(key.strip().removeprefix("export ").strip(), value)


_load_dotenv(Path(__file__).resolve().parent.parent / ".env")

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://liftlab:liftlab@localhost:5433/liftlab")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
LLM_PROVIDER = os.environ.get("LIFTLAB_LLM_PROVIDER", "ollama")
LLM_MODEL = os.environ.get("LIFTLAB_LLM_MODEL", "qwen2.5:7b")
CONTACT_EMAIL = os.environ.get("LIFTLAB_CONTACT_EMAIL") or None
OPENALEX_API_KEY = os.environ.get("LIFTLAB_OPENALEX_API_KEY") or None
