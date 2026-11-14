import json
import numpy as np
import requests
from sklearn.feature_extraction.text import HashingVectorizer
from maildata.config import (
    GEMINI_API_KEY, 
    OLLAMA_HOST, 
    LOCAL_EMBEDDING_MODEL, 
    EMBEDDING_PROVIDER
)
from maildata.db import get_db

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
    if GEMINI_API_KEY:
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

    # 2. Try Gemini API
    if GEMINI_API_KEY:
        gemini_embs = generate_gemini_embeddings(texts)
        if gemini_embs and len(gemini_embs) == len(texts):
            return gemini_embs, "gemini-text-embedding-004"

    # 3. Emergency offline hashing
    return generate_local_hashing_embeddings(texts), "local-hashing-768"


def get_single_embedding(text: str) -> list[float]:
    """Generates a single 768-dimension embedding vector for search queries."""
    vecs, _ = get_embeddings_for_texts([text])
    return vecs[0] if vecs else [0.0] * EMBEDDING_DIM


def index_emails_batch(limit: int = 100) -> int:
    """
    Finds emails that don't have embeddings yet and generates embeddings in batches.
    """
    con = get_db(read_only=False)
    try:
        missing = con.execute("""
            SELECT e.id, e.subject, SUBSTRING(e.body, 1, 500)
            FROM emails e
            LEFT JOIN email_embeddings ee ON e.id = ee.email_id
            WHERE ee.email_id IS NULL
            LIMIT ?;
        """, [limit]).fetchall()

        if not missing:
            return 0

        email_ids = [row[0] for row in missing]
        texts = [f"{row[1] or ''}\n{row[2] or ''}".strip() for row in missing]

        embeddings, model_name = get_embeddings_for_texts(texts)

        for eid, emb in zip(email_ids, embeddings):
            con.execute("""
                INSERT OR REPLACE INTO email_embeddings (email_id, embedding, model)
                VALUES (?, ?, ?);
            """, [eid, emb, model_name])

        return len(email_ids)
    finally:
        con.close()


def vector_search(query_text: str, limit: int = 20) -> list[dict]:
    """
    Performs cosine similarity vector search over email embeddings in DuckDB.
    """
    query_vector = get_single_embedding(query_text)
    con = get_db(read_only=True)
    try:
        results = con.execute("""
            SELECT 
                e.id, 
                e.mbox_source,
                e.date,
                e.sender, 
                e.recipient,
                e.subject, 
                SUBSTRING(e.body, 1, 250) as body_snippet,
                e.btc_wallets,
                e.category,
                ee.model,
                array_cosine_similarity(ee.embedding, ?::FLOAT[768]) AS similarity_score
            FROM emails e
            JOIN email_embeddings ee ON e.id = ee.email_id
            ORDER BY similarity_score DESC
            LIMIT ?;
        """, [query_vector, limit]).fetchall()

        cols = [
            "id", "mbox_source", "date", "sender", "recipient", 
            "subject", "body_snippet", "btc_wallets", "category", "model", "similarity_score"
        ]
        return [dict(zip(cols, r)) for r in results]
    finally:
        con.close()
