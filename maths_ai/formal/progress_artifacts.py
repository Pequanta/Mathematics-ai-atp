"""Keep the full occurrence graph within the existing IPC and per-artifact size limits."""
from .canonical import canonical_json, object_ref, sha256_ref

PAGES = "maths-ai-mcts-progress-pages-v1"


def progress_snapshot(graph, namespace, store, inline_limit):
    from maths_ai.hybrid_reasoner.obligation_progress import capture_progress

    progress = capture_progress(graph, namespace)
    return {"nodes": len(graph.nodes), "edges": len(graph.edges),
            "obligation_progress": pack_graph(progress, store, inline_limit)}


def pack_graph(graph, store, inline_limit):
    if graph is None or graph.get("encoding") == PAGES:
        return graph
    raw = canonical_json(graph)
    if len(raw) <= inline_limit:
        return graph
    size = store.max_bytes
    return {"encoding": PAGES, "sha256": sha256_ref(raw), "bytes": len(raw),
            "replay_hash": object_ref(graph["replay"]) if graph["replay"] is not None else None,
            "parts": [store.put(raw[i:i + size]) for i in range(0, len(raw), size)]}
