"""Public synthetic repository used for reproducible indexing and QA."""


class AccountStore:
    def __init__(self):
        self._accounts = {}

    def create(self, username, password_hash):
        """Create an account; duplicate usernames are rejected."""
        if not username.strip():
            raise ValueError("username cannot be blank")
        if username in self._accounts:
            raise ValueError("username already exists")
        self._accounts[username] = password_hash

    def authenticate(self, username, candidate_hash):
        """Demo-only hash comparison, not a production password verifier."""
        saved = self._accounts.get(username)
        return saved is not None and saved == candidate_hash


def normalize_username(value):
    """Strip surrounding whitespace and lowercase the username."""
    return value.strip().lower()
