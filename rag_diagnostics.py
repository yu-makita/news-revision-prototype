"""Failure-only server logs: never serialize exception messages or request data."""
from contextlib import contextmanager
import json
import logging
import re


@contextmanager
def diagnostic_step(stage):
    try:
        yield
    except Exception as exc:
        # Stage is a code constant; exception text/traceback may contain credentials.
        from runtime_settings import setting
        try:
            backend = setting("RAG_BACKEND", "pinecone")
            backend = backend if backend in ("pinecone", "pgvector") else "invalid"
            key_present = bool(setting("GEMINI_API_KEY") or setting("GOOGLE_API_KEY"))
        except Exception:
            backend, key_present = "unavailable", None
        sqlstate = getattr(exc, "sqlstate", None)
        sqlstate = sqlstate if isinstance(sqlstate, str) and re.fullmatch(r"[A-Z0-9]{5}", sqlstate) else None
        error_type = type(exc).__name__
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", error_type):
            error_type = "Exception"
        logging.getLogger("rag.diagnostics").error(json.dumps({
            "event": "rag_failure", "stage": stage, "error_type": error_type,
            "sqlstate": sqlstate, "backend": backend, "embedding_key_present": key_present,
        }))
        raise
