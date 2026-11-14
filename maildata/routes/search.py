from flask import Blueprint, render_template, request, jsonify
from maildata.embeddings import vector_search, index_emails_batch, get_embedding_provider
from maildata.db import get_emails, get_db

search_bp = Blueprint("search", __name__)


@search_bp.route("/search")
def search_page():
    query = request.args.get("q", "").strip()
    mode = request.args.get("mode", "vector")
    limit = int(request.args.get("limit", 20))
    provider = get_embedding_provider()

    results = []
    if query:
        if mode == "vector":
            results = vector_search(query, limit=limit)
        else:
            # Keyword full-text search
            results, _ = get_emails(limit=limit, search=query)

    # Check how many embeddings exist vs total emails
    con = get_db(read_only=True)
    total_emails = con.execute("SELECT COUNT(*) FROM emails;").fetchone()[0]
    total_embeddings = con.execute("SELECT COUNT(*) FROM email_embeddings;").fetchone()[0]
    con.close()

    return render_template(
        "search.html",
        query=query,
        mode=mode,
        limit=limit,
        provider=provider,
        results=results,
        total_emails=total_emails,
        total_embeddings=total_embeddings,
    )


@search_bp.route("/api/vector-search", methods=["POST"])
def api_vector_search():
    data = request.get_json() or {}
    query = data.get("query", "").strip()
    limit = int(data.get("limit", 20))

    if not query:
        return jsonify({"error": "Empty search query"}), 400

    results = vector_search(query, limit=limit)
    return jsonify({"results": results, "count": len(results)})


@search_bp.route("/api/index-batch", methods=["POST"])
def api_index_batch():
    data = request.get_json() or {}
    batch_size = int(data.get("batch_size", 50))
    # Cap batch size to avoid timeout
    batch_size = min(batch_size, 200)

    indexed = index_emails_batch(limit=batch_size)

    con = get_db(read_only=True)
    total_emails = con.execute("SELECT COUNT(*) FROM emails;").fetchone()[0]
    total_embeddings = con.execute("SELECT COUNT(*) FROM email_embeddings;").fetchone()[0]
    con.close()

    return jsonify({
        "indexed_in_batch": indexed,
        "total_embeddings": total_embeddings,
        "total_emails": total_emails,
        "remaining": max(0, total_emails - total_embeddings),
    })
