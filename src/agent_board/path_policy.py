def forbidden_path_part(part: str) -> bool:
    """Return whether a repository document path component is unsafe or private."""
    lowered = part.lower()
    return lowered in {"", ".", "..", ".git", ".env"} or lowered.startswith(".env.")
