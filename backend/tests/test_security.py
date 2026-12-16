import base64
import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from src.core import security
from src.core.config import Settings
from src.core.security import (
    DUMMY_PASSWORD_HASH,
    PAT_PREFIX,
    InvalidAccessTokenError,
    InvalidEmailError,
    InvalidPersonalAccessTokenError,
    PasswordPolicyError,
    decode_access_token,
    find_matching_hash,
    generate_pat,
    hash_password,
    hash_pat,
    issue_access_token,
    normalize_email,
    pat_lookup_prefix,
    validate_new_password,
    verify_password,
)

# 64 characters, so HS384/HS512 test tokens get no key-length warning.
FAKE_KEY = "test-secret-not-real-jwt-signing-key-".ljust(64, "x")
OTHER_KEY = "test-secret-not-real-other-signing-key-987654321"
FAKE_PASSWORD = "test-password-not-real"


def _settings(key: str = FAKE_KEY, ttl: int = 60) -> Settings:
    return Settings(
        db_host="db",
        db_port=5432,
        db_name="heron",
        app_writer_password="test-secret-not-real-writer",
        mcp_reader_password="test-secret-not-real-reader",
        ingest_writer_password="test-secret-not-real-ingest",
        dbt_transformer_password="test-secret-not-real-dbt",
        seed_superadmin_email="admin@example.com",
        seed_superadmin_password="test-secret-not-real-seed",
        jwt_secret_key=key,
        jwt_ttl_minutes=ttl,
    )


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


# --- Emails ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Admin@Example.TEST ", "admin@example.test"),
        ("user.name+tag@sub.example.test", "user.name+tag@sub.example.test"),
        ("a@b", "a@b"),
    ],
)
def test_normalize_email(raw: str, expected: str) -> None:
    assert normalize_email(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "no-at-sign",
        "@example.test",
        "user@",
        "a@b@c",
        "a b@example.test",
        "user@exa mple.test",
        "üser@example.test",
        "x" * 250 + "@a.test",
    ],
)
def test_normalize_email_rejects_empty_or_malformed(raw: str) -> None:
    with pytest.raises(InvalidEmailError) as info:
        normalize_email(raw)
    assert str(info.value) == "invalid email address"


# --- Passwords ---------------------------------------------------------------


def test_password_hash_round_trip() -> None:
    hashed = hash_password(FAKE_PASSWORD)
    assert hashed.startswith("$argon2id$")
    assert FAKE_PASSWORD not in hashed
    assert verify_password(FAKE_PASSWORD, hashed)
    assert not verify_password(FAKE_PASSWORD + "x", hashed)


def test_password_hashes_are_salted() -> None:
    assert hash_password(FAKE_PASSWORD) != hash_password(FAKE_PASSWORD)


def test_missing_hash_verifies_dummy_and_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real_verify = security._password_hash.verify

    def spy(password: str, stored: str) -> bool:
        seen.append(stored)
        return real_verify(password, stored)

    monkeypatch.setattr(security._password_hash, "verify", spy)
    assert verify_password(FAKE_PASSWORD, None) is False
    assert seen == [DUMMY_PASSWORD_HASH]
    assert DUMMY_PASSWORD_HASH.startswith("$argon2id$")


@pytest.mark.parametrize("stored", ["not-a-hash", "$argon2id$v=19$m=1,t=1,p=1$bad$bad"])
def test_malformed_stored_hash_fails_without_raising(stored: str, caplog) -> None:
    assert verify_password(FAKE_PASSWORD, stored) is False
    assert stored not in caplog.text
    assert FAKE_PASSWORD not in caplog.text


@pytest.mark.parametrize("password", ["", "a" * 11, "test-pw-not", "a" * 129])
def test_new_password_outside_12_to_128_is_rejected(password: str) -> None:
    with pytest.raises(PasswordPolicyError) as info:
        validate_new_password(password)
    assert str(info.value) == "password must be 12 to 128 characters"


@pytest.mark.parametrize("password", ["a" * 12, "            ", FAKE_PASSWORD, "a" * 128])
def test_new_password_of_12_to_128_is_accepted(password: str) -> None:
    assert validate_new_password(password) == password


# --- Login JWT ---------------------------------------------------------------


def test_jwt_issue_and_verify() -> None:
    settings = _settings(ttl=15)
    user_id = uuid4()
    now = datetime.now(UTC)
    token = issue_access_token(user_id, "data_analyst", settings, now=now)

    header = jwt.get_unverified_header(token)
    claims = jwt.decode(token, FAKE_KEY, algorithms=["HS256"])
    assert header["alg"] == "HS256"
    assert claims == {
        "sub": str(user_id),
        "role": "data_analyst",
        "iat": int(now.timestamp()),
        "exp": int(now.timestamp()) + 15 * 60,
    }
    verified = decode_access_token(token, settings)
    assert verified.user_id == user_id
    assert verified.issued_at == int(now.timestamp())


def test_jwt_expired_is_rejected() -> None:
    settings = _settings(ttl=1)
    token = issue_access_token(
        uuid4(), "super_admin", settings, now=datetime.now(UTC) - timedelta(minutes=2)
    )
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)


def test_jwt_wrong_key_is_rejected() -> None:
    token = issue_access_token(uuid4(), "super_admin", _settings(OTHER_KEY), now=datetime.now(UTC))
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, _settings())


def test_jwt_tampered_payload_is_rejected() -> None:
    settings = _settings()
    token = issue_access_token(uuid4(), "data_analyst", settings, now=datetime.now(UTC))
    header, payload, signature = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["role"] = "super_admin"
    claims["sub"] = str(uuid4())
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(f"{header}.{_b64(claims)}.{signature}", settings)


def test_jwt_tampered_signature_is_rejected() -> None:
    settings = _settings()
    token = issue_access_token(uuid4(), "data_analyst", settings, now=datetime.now(UTC))
    flipped = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(flipped, settings)


def _claims(**overrides) -> dict:
    now = int(datetime.now(UTC).timestamp())
    return {"sub": str(uuid4()), "role": "super_admin", "iat": now, "exp": now + 600} | overrides


def test_jwt_alg_none_is_rejected() -> None:
    unsigned = f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(_claims())}."
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(unsigned, _settings())


@pytest.mark.parametrize("algorithm", ["HS384", "HS512"])
def test_jwt_other_algorithm_with_right_key_is_rejected(algorithm: str) -> None:
    token = jwt.encode(_claims(), FAKE_KEY, algorithm=algorithm)
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, _settings())


@pytest.mark.parametrize("missing", ["sub", "iat", "exp"])
def test_jwt_missing_required_claim_is_rejected(missing: str) -> None:
    claims = _claims()
    del claims[missing]
    token = jwt.encode(claims, FAKE_KEY, algorithm="HS256")
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, _settings())


@pytest.mark.parametrize("sub", ["not-a-uuid", "", 42])
def test_jwt_bad_subject_is_rejected(sub) -> None:
    token = jwt.encode(_claims(sub=sub), FAKE_KEY, algorithm="HS256")
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, _settings())


@pytest.mark.parametrize("garbage", ["", "abc", "a.b.c", "heron"])
def test_jwt_garbage_is_rejected_with_generic_message(garbage: str) -> None:
    with pytest.raises(InvalidAccessTokenError) as info:
        decode_access_token(garbage, _settings())
    assert str(info.value) == "invalid access token"
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


# --- Personal Access Tokens --------------------------------------------------


def test_pat_format_prefix_and_hash() -> None:
    pat = generate_pat()
    assert re.fullmatch(r"heron_pat_[A-Za-z0-9_-]{43}", pat.token)
    body = pat.token.removeprefix(PAT_PREFIX)
    assert len(base64.urlsafe_b64decode(body + "=")) == 32
    assert pat.token_prefix == body[:8]
    assert pat.token_hash == hashlib.sha256(pat.token.encode()).hexdigest()
    assert hash_pat(pat.token) == pat.token_hash
    assert pat_lookup_prefix(pat.token) == pat.token_prefix


def test_pats_are_unique() -> None:
    tokens = {generate_pat().token for _ in range(200)}
    assert len(tokens) == 200


def test_pat_repr_hides_token_and_hash() -> None:
    pat = generate_pat()
    for rendered in (repr(pat), str(pat)):
        assert pat.token not in rendered
        assert pat.token_hash not in rendered


@pytest.mark.parametrize(
    "token",
    [
        "heron_pat_",
        "heron_pat_short",
        "heron_pat_" + "A" * 42,
        "heron_pat_" + "A" * 44,
        "heron_pat_" + "A" * 42 + "=",
        "heron_pat_" + "A" * 42 + "+",
        "Heron_pat_" + "A" * 43,
    ],
)
def test_malformed_pat_is_rejected(token: str) -> None:
    with pytest.raises(InvalidPersonalAccessTokenError) as info:
        pat_lookup_prefix(token)
    assert str(info.value) == "invalid personal access token"


def test_prefix_collision_selects_the_matching_hash() -> None:
    a, b = generate_pat(), generate_pat()
    shared = "heron_pat_" + a.token_prefix
    colliding = shared + b.token.removeprefix("heron_pat_")[8:]
    assert pat_lookup_prefix(colliding) == a.token_prefix
    rows = [(a.token_hash, "row-a"), (hash_pat(colliding), "row-colliding")]
    assert find_matching_hash(a.token, rows) == "row-a"
    assert find_matching_hash(colliding, rows) == "row-colliding"
    assert find_matching_hash(generate_pat().token, rows) is None
    assert find_matching_hash(a.token, []) is None


def test_hash_compare_is_constant_time_over_all_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real_compare = hmac.compare_digest

    def spy(left: bytes, right: bytes) -> bool:
        calls.append((left, right))
        return real_compare(left, right)

    monkeypatch.setattr(security.hmac, "compare_digest", spy)
    target = generate_pat()
    rows = [(target.token_hash, 0), *((generate_pat().token_hash, i) for i in range(1, 4))]
    assert find_matching_hash(target.token, rows) == 0
    # Every row is compared, also after the first (matching) one.
    assert len(calls) == 4
    assert all(left == target.token_hash.encode() for left, _ in calls)
