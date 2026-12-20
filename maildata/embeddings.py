from datetime import datetime, timezone

import requests
from sklearn.feature_extraction.text import HashingVectorizer
from maildata.config import (
    GEMINI_API_KEY, 
    OLLAMA_HOST, 
    LOCAL_EMBEDDING_MODEL, 
    EMBEDDING_PROVIDER
)
from maildata.db import get_db, upsert
from maildata.mail_text import attachment_text, join_text

EMBEDDING_DIM = 768
GEMINI_EMBED_URL = "https://generativelanguage.googleapis.com/v1beta/models/text-embedding-004:batchEmbedContents"

# Offline emergency fallback vectorizer: 768 dimensions with L2 normalization
_offline_vectorizer = HashingVectorizer(n_features=EMBEDDING_DIM, alternate_sign=False, norm="l2")


def check_ollama_available(target_model: str = LOCAL_EMBEDDING_MODEL) -> tuple[bool, str]:
    """
    Checks if Ollama is running and has the target embedding model or a compatible fallback.
    Returns (is_available, model_to_use).
    """
    try:
        r = requests.get(f"{OLLAMA_HOST.rstrip('/')}/api/tags", timeout=2)
        if r.status_code == 200:
            models_data = r.json().get("models", [])
            model_names = [m.get("name", "").split(":")[0] for m in models_data]
            full_names = [m.get("name", "") for m in models_data]
            
            # Check target model (e.g. embeddinggemma-2)
            if target_model in model_names or f"{target_model}:latest" in full_names:
                return True, target_model
            
            # Check if any other embedding model is installed in Ollama
            for fallback in ["nomic-embed-text", "all-minilm", "bge-m3"]:
                if fallback in model_names or f"{fallback}:latest" in full_names:
                    return True, fallback
                    
            return True, target_model  # Ollama is online, model might be pulled on demand
    except Exception:
        pass
    return False, ""


def get_embedding_provider() -> str:
    """
    Resolves the active embedding provider based on availability:
    Prefers local Ollama (embeddinggemma-2) when available or when network is down.
    Falls back to Gemini API, then to fast local hashing.
    """
    prov_setting = EMBEDDING_PROVIDER.lower()

    if prov_setting in ("ollama", "local", "auto"):
        is_up, model = check_ollama_available()
        if is_up:
            return f"ollama:{model}"
        # If explicitly requested ollama only:
        if prov_setting in ("ollama", "local"):
            return "local-hashing"

    # Check Gemini API
    if GEMINI_API_KEY and prov_setting == "gemini":
        return "gemini:text-embedding-004"

    return "local-hashing"


def generate_ollama_embeddings(texts: list[str], model: str = LOCAL_EMBEDDING_MODEL) -> list[list[float]] | None:
    """
    Generates 768-dimensional vector embeddings via Ollama (e.g. embeddinggemma-2).
    Supports modern /api/embed and legacy /api/embeddings endpoints.
    """
    if not texts:
        return []

    clean_inputs = [t[:4000] if t else " " for t in texts]

    # Try modern /api/embed endpoint
    try:
        url = f"{OLLAMA_HOST.rstrip('/')}/api/embed"
        payload = {"model": model, "input": clean_inputs}
        resp = requests.post(url, json=payload, timeout=60)
        if resp.status_code == 200:
            raw_embeddings = resp.json().get("embeddings", [])
            processed = []
            for emb in raw_embeddings:
                if len(emb) < EMBEDDING_DIM:
                    emb = emb + [0.0] * (EMBEDDING_DIM - len(emb))
                elif len(emb) > EMBEDDING_DIM:
                    emb = emb[:EMBEDDING_DIM]
                processed.append(emb)
            return processed
    except Exception as e:
        print(f"Ollama /api/embed request error: {e}")

    # Fallback: per-item legacy /api/embeddings endpoint
    try:
        url = f"{OLLAMA_HOST.rstrip('/')}/api/embeddings"
        processed = []
        for text in clean_inputs:
            resp = requests.post(url, json={"model": model, "prompt": text}, timeout=30)
            if resp.status_code == 200:
                emb = resp.json().get("embedding", [])
                if len(emb) < EMBEDDING_DIM:
                    emb = emb + [0.0] * (EMBEDDING_DIM - len(emb))
                elif len(emb) > EMBEDDING_DIM:
                    emb = emb[:EMBEDDING_DIM]
                processed.append(emb)
            else:
                return None
        return processed
    except Exception as e:
        print(f"Ollama /api/embeddings legacy error: {e}")
        return None


def generate_local_hashing_embeddings(texts: list[str]) -> list[list[float]]:
    """Generates 768-dimensional L2-normalized vector embeddings using fast hashing."""
    if not texts:
        return []
    clean_texts = [t[:4000] if t else " " for t in texts]
    matrix = _offline_vectorizer.transform(clean_texts).toarray()
    return matrix.tolist()


def generate_gemini_embeddings(texts: list[str]) -> list[list[float]] | None:
    """Generates 768-dimensional semantic vector embeddings via the Gemini text-embedding-004 API."""
    if not texts or not GEMINI_API_KEY:
        return None

    url = f"{GEMINI_EMBED_URL}?key={GEMINI_API_KEY}"
    requests_payload = [
        {
            "model": "models/text-embedding-004",
            "content": {"parts": [{"text": t[:3000] if t else " "}]},
            "outputDimensionality": EMBEDDING_DIM,
        }
        for t in texts
    ]

    try:
        response = requests.post(url, json={"requests": requests_payload}, timeout=30)
        response.raise_for_status()
        data = response.json()
        embeddings = []
        for emb in data.get("embeddings", []):
            vals = emb.get("values", [])
            if len(vals) < EMBEDDING_DIM:
                vals = vals + [0.0] * (EMBEDDING_DIM - len(vals))
            elif len(vals) > EMBEDDING_DIM:
                vals = vals[:EMBEDDING_DIM]
            embeddings.append(vals)
        return embeddings
    except Exception as e:
        print(f"Gemini API embedding error: {e}")
        return None


def get_embeddings_for_texts(texts: list[str]) -> tuple[list[list[float]], str]:
    """
    Generates embeddings by trying providers in order:
    1. Local Ollama (embeddinggemma-2) - preferred local / offline model
    2. Cloud Gemini API (if key available and network up)
    3. Emergency local hashing vectorizer
    """
    provider_str = get_embedding_provider()

    # 1. Try Ollama if indicated
    if provider_str.startswith("ollama:"):
        model_name = provider_str.split(":", 1)[1]
        embeddings = generate_ollama_embeddings(texts, model=model_name)
        if embeddings and len(embeddings) == len(texts):
            return embeddings, f"ollama/{model_name}"

    # 2. The cloud, only if EMBEDDING_PROVIDER=gemini asks for it: this is the text of the user's mail
    if GEMINI_API_KEY and EMBEDDING_PROVIDER.lower() == "gemini":
        gemini_embs = generate_gemini_embeddings(texts)
        if gemini_embs and len(gemini_embs) == len(texts):
            return gemini_embs, "gemini-text-embedding-004"

    # 3. Emergency offline hashing
    return generate_local_hashing_embeddings(texts), "local-hashing-768"


def get_single_embedding(text: str) -> list[float]:
    """Generates a single 768-dimension embedding vector for search queries."""
    vecs, _ = get_embeddings_for_texts([text])
    return vecs[0] if vecs else [0.0] * EMBEDDING_DIM


INDEX_CHARS = 2000


def index_emails(limit: int | None = None, ids: list[str] | None = None, rebuild: bool = False, progress=None) -> int:
    """
    Makes emails findable by meaning: subject, text and attachments. Does those that have no vector yet,
    or only these ids. rebuild also does again those made by another model than the one in use now.
    """
    model = active_model()
    if not model:
        raise RuntimeError("No embedding model is available: start Ollama")
    con = get_db(read_only=False)
    try:
        todo, args = "ee.email_id IS NULL", []
        if rebuild:
            todo, args = "(ee.email_id IS NULL OR ee.model IS DISTINCT FROM ?)", [model]
        if ids is not None:
            todo += " AND e.id IN (SELECT unnest(?::VARCHAR[]))"
            args.append(list(ids))
        source = f"FROM emails e LEFT JOIN email_embeddings ee ON e.id = ee.email_id WHERE {todo}"
        total = con.execute(f"SELECT count(*) {source}", args).fetchone()[0]
        total = min(total, limit) if limit else total
        done = 0
        while done < total:
            page = con.execute(
                f"SELECT e.id, e.subject, substr(coalesce(nullif(e.clean_body, ''), e.body, ''), 1, {INDEX_CHARS}) {source} "
                f"ORDER BY e.id LIMIT {min(500, total - done)}", args).fetchall()
            if not page:
                break
            files = attachment_text(con, [r[0] for r in page])
            texts = [f"{subject or ''}\n{join_text(body, files.get(eid, ''), INDEX_CHARS)}".strip() for eid, subject, body in page]
            vectors = []
            for i in range(0, len(texts), 64):
                part = _embed(texts[i:i + 64], model)
                if not part or len(part) != len(texts[i:i + 64]):
                    raise RuntimeError(f"{model} gave no answer")
                vectors += part
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            upsert(con, "email_embeddings", [{"email_id": r[0], "embedding": v, "model": model, "created_at": now} for r, v in zip(page, vectors)])
            done += len(page)
            if progress:
                progress(done, total, f"Indexed with {model}")
        return done
    finally:
        con.close()


def index_emails_batch(limit: int = 100) -> int:
    """Indexes some of the emails that have no vector yet."""
    return index_emails(limit=limit)


def _plain_name(model: str | None) -> str:
    """Older rows name the same model in two ways: 'ollama/embeddinggemma-2' and 'embeddinggemma-2'."""
    return (model or "").removeprefix("ollama/").removesuffix(":latest")


def active_model() -> str:
    """The model new mail is indexed with, or "" if there is none. The cloud is only used if EMBEDDING_PROVIDER asks for it."""
    provider = EMBEDDING_PROVIDER.lower()
    if provider in ("none", "hashing"):
        return "local-hashing-768"
    if provider == "gemini":
        return "gemini-text-embedding-004" if GEMINI_API_KEY else ""
    up, model = check_ollama_available()
    return model if up else ""


def _embed(texts: list[str], model: str) -> list[list[float]] | None:
    if model == "local-hashing-768":
        return generate_local_hashing_embeddings(texts)
    if model == "gemini-text-embedding-004":
        return generate_gemini_embeddings(texts) if EMBEDDING_PROVIDER.lower() == "gemini" else None
    return generate_ollama_embeddings(texts, model=model)


def vector_search(query_text: str, limit: int = 20) -> list[dict]:
    """
    The emails closest in meaning. Vectors of different models can't be compared, so the question is put to
    each model that indexed mail, and the results are merged by their place in each list.
    """
    cols = ["id", "mbox_source", "date", "sender", "recipient", "subject", "body_snippet", "btc_wallets", "category", "model", "similarity_score"]
    con = get_db(read_only=True)
    try:
        names: dict[str, list] = {}
        for (model,) in con.execute("SELECT DISTINCT model FROM email_embeddings").fetchall():
            names.setdefault(_plain_name(model), []).append(model)
        asked = [(spellings, vector[0]) for model, spellings in names.items() if (vector := _embed([query_text], model))]
        if not asked:
            return []
        # One pass over the vectors, each compared with the question as its own model sees it
        cases, places, args, values = [], [], [], []
        for n, (spellings, vector) in enumerate(asked):
            cases.append(f"WHEN coalesce(model, '') IN ({','.join('?' * len(spellings))}) THEN {n}")
            places.append(f"WHEN {n} THEN array_cosine_similarity(embedding::FLOAT[768], ?::FLOAT[768])")
            args += [s or "" for s in spellings]
            values.append(vector)
        rows = con.execute(f"""
            WITH known AS (SELECT email_id, model, embedding, CASE {' '.join(cases)} END AS kind FROM email_embeddings),
            scored AS (SELECT email_id, model, kind, CASE kind {' '.join(places)} END AS score FROM known WHERE kind IS NOT NULL),
            best AS MATERIALIZED (
                SELECT *, row_number() OVER (PARTITION BY kind ORDER BY score DESC) AS place FROM scored
                QUALIFY place <= ? ORDER BY place, score DESC LIMIT ?)
            SELECT e.id, e.mbox_source, e.date, e.sender, e.recipient, e.subject,
                   substr(coalesce(nullif(e.clean_body, ''), e.body), 1, 250), e.btc_wallets, e.category, best.model, best.score
            FROM best JOIN emails e ON e.id = best.email_id ORDER BY best.place, best.score DESC
        """, [*args, *values, limit, limit]).fetchall()
        return [dict(zip(cols, row)) for row in rows]
    finally:
        con.close()
