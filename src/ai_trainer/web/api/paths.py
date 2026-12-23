"""Where the token routes live (ADR-0036, ADR-0038): the session gate and the CSRF check stand
aside here, and the rate limit counts by token, because these routes authenticate by bearer token
alone."""

KNOWLEDGE_API_PREFIX = "/api/admin/knowledge"
OPS_API_PREFIX = "/api/admin/ops"
FIELD_API_PREFIX = "/api/admin/field"


def is_knowledge_api(path: str) -> bool:
    """The prefix itself or a path under it; `/api/admin/knowledgex` is not."""
    return path == KNOWLEDGE_API_PREFIX or path.startswith(f"{KNOWLEDGE_API_PREFIX}/")


def is_ops_api(path: str) -> bool:
    """The ops prefix itself or a path under it; `/api/admin/opsx` is not."""
    return path == OPS_API_PREFIX or path.startswith(f"{OPS_API_PREFIX}/")


def is_field_api(path: str) -> bool:
    """The field prefix itself or a path under it; `/api/admin/fieldx` is not."""
    return path == FIELD_API_PREFIX or path.startswith(f"{FIELD_API_PREFIX}/")


def is_token_api(path: str) -> bool:
    """Whether `path` belongs to any bearer-token admin API route."""
    return is_knowledge_api(path) or is_ops_api(path) or is_field_api(path)
