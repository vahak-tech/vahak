from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()
# Verified when the account is unknown, so timing does not reveal which emails exist.
_DUMMY_HASH = _hasher.hash("no such account")

RULE = (
    "A password needs at least 12 characters, with upper and lower case letters "
    "and at least one special symbol."
)


def meets_rule(password: str) -> bool:
    return (
        len(password) >= 12
        and any(c.isupper() for c in password)
        and any(c.islower() for c in password)
        and any(not c.isalnum() and not c.isspace() for c in password)
    )


def hash_password(password: str) -> str:
    if not meets_rule(password):
        raise ValueError(RULE)
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        return False
    return password_hash is not None
