import os
from hashlib import sha256
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


def settings():
    load_dotenv(ROOT / ".env")
    sibling_model = ROOT.parent / "cyber-window" / "models" / "bge-small-zh-v1.5"
    local_model = ROOT / "models" / "bge-small-zh-v1.5"
    default_model = local_model if local_model.is_dir() else sibling_model
    db_path = Path(os.getenv("CYBERSHELF_DB_PATH", str(ROOT / "data" / "app.db"))).resolve()
    # Same isolation rule as the Redis key in backend/hot.py: one collection per database file,
    # so a repair run against a backup copy cannot delete vectors of another database.
    default_collection = "cybershelf_items_" + sha256(str(db_path).encode()).hexdigest()[:8]
    return {
        "DB_PATH": db_path,
        "MODEL_PATH": Path(os.getenv("CYBERSHELF_MODEL_PATH", str(default_model))).resolve(),
        "EXPERIMENT_PATH": ROOT / "data" / "experiments",
        "CHROMA_HOST": os.getenv("CYBERSHELF_CHROMA_HOST", "127.0.0.1"),
        "CHROMA_PORT": int(os.getenv("CYBERSHELF_CHROMA_PORT", "8000")),
        "CHROMA_COLLECTION": os.getenv("CYBERSHELF_CHROMA_COLLECTION") or default_collection,
        "REDIS_URL": os.getenv("CYBERSHELF_REDIS_URL", "redis://127.0.0.1:6379/0"),
        "PORT": int(os.getenv("CYBERSHELF_PORT", "5001")),
        "SECRET_KEY": os.getenv("CYBERSHELF_SECRET_KEY"),
        "SESSION_COOKIE_SECURE": os.getenv("CYBERSHELF_COOKIE_SECURE", "").lower() in {"1", "true", "yes"},
        "OLLAMA_URL": os.getenv("CYBERSHELF_OLLAMA_URL", "http://127.0.0.1:11436"),
        "OLLAMA_MODEL": os.getenv("CYBERSHELF_OLLAMA_MODEL", ""),
        "GEMINI_API_KEY": os.getenv("CYBERSHELF_GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY"),
    }


if __name__ == "__main__":
    import json

    config = settings()
    print(json.dumps({
        "web": config["PORT"],
        "ollama_url": config["OLLAMA_URL"],
        "ollama_model": config["OLLAMA_MODEL"],
        "chroma": config["CHROMA_PORT"],
        "chroma_host": config["CHROMA_HOST"],
        "redis_url": config["REDIS_URL"],
    }))
