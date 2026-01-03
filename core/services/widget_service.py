import secrets


def generate_session_key() -> str:
    """Generate a random session key for public widget sessions."""

    return secrets.token_urlsafe(32)
