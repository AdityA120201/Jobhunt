"""Turn job text and search queries into vectors.

Two providers:
  local  BAAI/bge-small-en-v1.5 through fastembed, 384 dimensions. Runs on your
         CPU, free, no account. Downloads about 130 MB the first time.
  jina   jina-embeddings-v3, 1024 dimensions, the model the freeCodeCamp article
         uses. Needs a free JINA_API_KEY from jina.ai.

EMBEDDING_PROVIDER picks one; by default jina is used when JINA_API_KEY is set.
Switching provider re-embeds every job on the next refresh.
"""
import os
import threading

import httpx

# Cosine distance ceilings: anything further from the query is treated as unrelated.
# The article calibrated 0.42 for Jina v3. bge-small packs results closer together,
# so it needs a tighter ceiling: on real job data relevant queries scored 0.20-0.30
# and unrelated ones 0.40-0.44, and 0.35 is the middle of that gap. Override with MAX_DISTANCE after checking
# /api/debug/distances on your own data.
DEFAULT_MAX_DISTANCE = {"local": 0.35, "jina": 0.42}


def provider() -> str:
    p = os.getenv("EMBEDDING_PROVIDER", "").strip().lower()
    if p in ("local", "jina"):
        return p
    return "jina" if os.getenv("JINA_API_KEY") else "local"


def model_name() -> str:
    return "jina:jina-embeddings-v3" if provider() == "jina" else "local:BAAI/bge-small-en-v1.5"


def dim() -> int:
    return 1024 if provider() == "jina" else 384


def max_distance() -> float:
    v = os.getenv("MAX_DISTANCE")
    return float(v) if v else DEFAULT_MAX_DISTANCE[provider()]


# ---------- local ----------
_local = None
_local_lock = threading.Lock()


def _local_model():
    global _local
    with _local_lock:
        if _local is None:
            from fastembed import TextEmbedding
            _local = TextEmbedding("BAAI/bge-small-en-v1.5", cache_dir=os.getenv("MODEL_DIR", "data/models"))
        return _local


# ---------- jina ----------
def _jina(texts: list[str], task: str) -> list[list[float]]:
    r = httpx.post("https://api.jina.ai/v1/embeddings",
                   headers={"Authorization": f"Bearer {os.environ['JINA_API_KEY']}"},
                   json={"model": "jina-embeddings-v3", "task": task, "dimensions": 1024, "input": texts},
                   timeout=120)
    if r.status_code == 401:
        raise RuntimeError("Jina rejected the API key. Check JINA_API_KEY in .env.")
    r.raise_for_status()
    data = sorted(r.json()["data"], key=lambda d: d["index"])
    return [d["embedding"] for d in data]


# ---------- public ----------
def embed_passages(texts: list[str]) -> list[list[float]]:
    """Vectors for documents (job postings)."""
    if provider() == "jina":
        out = []
        for i in range(0, len(texts), 64):
            out += _jina(texts[i:i + 64], "retrieval.passage")
        return out
    return [v.tolist() for v in _local_model().embed(texts, batch_size=32)]


def embed_query(text: str) -> list[float]:
    """Vector for a search query. Both models embed queries slightly differently from documents."""
    if provider() == "jina":
        return _jina([text], "retrieval.query")[0]
    model = _local_model()
    return next(iter(model.query_embed(text))).tolist()


def to_pg(vec: list[float]) -> str:
    """pgvector's text format: [0.1,0.2,...]"""
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def job_text(j: dict) -> str:
    """What gets embedded for a job: the parts that say what the role is."""
    parts = [j.get("title") or "", f"Company: {j.get('company') or ''}"]
    if j.get("location"):
        parts.append(f"Location: {j['location']}")
    if j.get("skills"):
        parts.append("Skills: " + ", ".join(j["skills"]))
    parts.append((j.get("description") or "")[:4000])
    return "\n".join(parts)
