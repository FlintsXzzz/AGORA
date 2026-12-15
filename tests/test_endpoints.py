import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database import Base, get_db
from models import Tenant, User, Transaction, TransactionTypeEnum
from main import app
import uuid

from sqlalchemy.pool import StaticPool

# Setup SQLite in-memory database for testing
SQLALCHEMY_DATABASE_URL = "sqlite:///:memory:"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base.metadata.create_all(bind=engine)


def override_get_db():
    try:
        db = TestingSessionLocal()
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db

client = TestClient(app)


@pytest.fixture
def db_session():
    """Provides a fresh database session for a test and rolls back after."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def setup_test_data(db_session):
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()

    tenant = Tenant(id=tenant_id, business_name="Test UMKM", subscription_tier="FREE")
    user = User(
        id=user_id, tenant_id=tenant_id, whatsapp_number="628123456789", role="OWNER"
    )

    db_session.add(tenant)
    db_session.add(user)
    db_session.commit()
    return {
        "tenant_id": str(tenant_id),
        "user_id": str(user_id),
        "whatsapp": "628123456789",
    }


def test_get_user_by_whatsapp_success(setup_test_data):
    # Try exact match
    response = client.get(f"/users/by-whatsapp/{setup_test_data['whatsapp']}")
    assert response.status_code == 200
    data = response.json()
    assert data["tenant_id"] == setup_test_data["tenant_id"]
    assert data["user_id"] == setup_test_data["user_id"]


def test_get_user_by_whatsapp_not_found(db_session):
    response = client.get("/users/by-whatsapp/08999999999")
    assert response.status_code == 404
    assert "tidak terdaftar" in response.json()["detail"]


def test_create_transaction_success(setup_test_data, db_session):
    payload = {
        "tenant_id": setup_test_data["tenant_id"],
        "user_id": setup_test_data["user_id"],
        "source": "whatsapp",
        "items": [{"item": "Kopi", "quantity": 2, "price": 15000}],
        "total_amount": 30000,
        "notes": "Test transaction",
        "category": "Food",
    }

    response = client.post("/transactions", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"

    # Verify in DB
    tx = (
        db_session.query(Transaction)
        .filter_by(tenant_id=uuid.UUID(setup_test_data["tenant_id"]))
        .first()
    )
    assert tx is not None
    assert tx.amount == 30000
    assert tx.category == "Food"
    assert "Kopi" in tx.description


def test_create_transaction_invalid_tenant(setup_test_data):
    payload = {
        "tenant_id": str(uuid.uuid4()),  # Non-existent tenant
        "user_id": setup_test_data["user_id"],
        "items": [{"item": "Kopi", "quantity": 1, "price": 10000}],
    }
    response = client.post("/transactions", json=payload)
    assert response.status_code == 404
    assert "Tenant tidak ditemukan" in response.json()["detail"]


def test_create_transaction_rejects_user_from_other_tenant(setup_test_data, db_session):
    # A second tenant exists, but the user belongs to the first one.
    # Recording a transaction for tenant B as a user of tenant A must
    # be rejected (previously only existence of both ids was checked).
    other_tenant_id = uuid.uuid4()
    db_session.add(
        Tenant(id=other_tenant_id, business_name="Other UMKM", subscription_tier="FREE")
    )
    db_session.commit()

    payload = {
        "tenant_id": str(other_tenant_id),
        "user_id": setup_test_data["user_id"],
        "items": [{"item": "Kopi", "quantity": 1, "price": 10000}],
    }
    response = client.post("/transactions", json=payload)
    assert response.status_code == 400
    assert "tidak termasuk" in response.json()["detail"]
    assert (
        db_session.query(Transaction).filter_by(tenant_id=other_tenant_id).first()
        is None
    )


def test_get_user_by_whatsapp_bare_national_number_fallback(db_session):
    # Stored without country/trunk prefix; lookups via 62-, 0-, and
    # bare-national forms must all resolve to the same user.
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    db_session.add(
        Tenant(id=tenant_id, business_name="Bare UMKM", subscription_tier="FREE")
    )
    db_session.add(
        User(
            id=user_id, tenant_id=tenant_id, whatsapp_number="81234567890", role="OWNER"
        )
    )
    db_session.commit()

    for lookup in ("6281234567890", "081234567890", "81234567890"):
        response = client.get(f"/users/by-whatsapp/{lookup}")
        assert response.status_code == 200, lookup
        assert response.json()["user_id"] == str(user_id)


def test_transaction_tenant_isolation_matrix(db_session):
    # Two tenants, each with one user. A user may only record against
    # their own tenant: cross-tenant is rejected and writes nothing,
    # same-tenant succeeds.
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    user_a, user_b = uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Tenant(id=tenant_a, business_name="A", subscription_tier="FREE"),
            Tenant(id=tenant_b, business_name="B", subscription_tier="FREE"),
            User(id=user_a, tenant_id=tenant_a, whatsapp_number="628111", role="OWNER"),
            User(id=user_b, tenant_id=tenant_b, whatsapp_number="628222", role="OWNER"),
        ]
    )
    db_session.commit()

    cross = client.post(
        "/transactions",
        json={
            "tenant_id": str(tenant_b),
            "user_id": str(user_a),
            "items": [{"item": "Kopi", "quantity": 1, "price": 10000}],
        },
    )
    assert cross.status_code == 400
    assert db_session.query(Transaction).filter_by(tenant_id=tenant_b).first() is None

    same = client.post(
        "/transactions",
        json={
            "tenant_id": str(tenant_b),
            "user_id": str(user_b),
            "items": [{"item": "Teh", "quantity": 1, "price": 5000}],
        },
    )
    assert same.status_code == 200
    assert same.json()["transaction"]["tenant_id"] == str(tenant_b)
    assert db_session.query(Transaction).filter_by(tenant_id=tenant_b).count() == 1


# ---------------------------------------------------------------------------
# Engine auth, idempotency, and error-leak regression tests
# ---------------------------------------------------------------------------

AUTH_HEADER = {"X-AI-Engine-Token": "test-engine-token"}


def _transaction_payload(setup_test_data, **overrides):
    payload = {
        "tenant_id": setup_test_data["tenant_id"],
        "user_id": setup_test_data["user_id"],
        "items": [{"item": "Kopi", "quantity": 1, "price": 10000}],
    }
    payload.update(overrides)
    return payload


def test_engine_auth_enforced_when_token_configured(setup_test_data, monkeypatch):
    # Existing tests run in dev mode (token unset); this one flips the
    # module global to configured-token mode.
    monkeypatch.setattr("main.AI_ENGINE_TOKEN", "test-engine-token")
    payload = _transaction_payload(setup_test_data)

    # GET / stays public.
    assert client.get("/").status_code == 200

    # Everything else is rejected without a (valid) header.
    assert client.post("/transactions", json=payload).status_code == 401
    assert (
        client.post(
            "/transactions", json=payload, headers={"X-AI-Engine-Token": "wrong"}
        ).status_code
        == 401
    )
    assert (
        client.get(f"/users/by-whatsapp/{setup_test_data['whatsapp']}").status_code
        == 401
    )

    # Correct header is accepted.
    assert (
        client.post("/transactions", json=payload, headers=AUTH_HEADER).status_code
        == 200
    )
    user_resp = client.get(
        f"/users/by-whatsapp/{setup_test_data['whatsapp']}", headers=AUTH_HEADER
    )
    assert user_resp.status_code == 200
    assert user_resp.json()["user_id"] == setup_test_data["user_id"]


def test_transaction_idempotency_replay_returns_original(setup_test_data, db_session):
    payload = _transaction_payload(setup_test_data)
    headers = {"Idempotency-Key": "receipt-abc-123"}

    first = client.post("/transactions", json=payload, headers=headers)
    second = client.post("/transactions", json=payload, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert (
        first.json()["transaction"]["transaction_id"]
        == second.json()["transaction"]["transaction_id"]
    )
    assert db_session.query(Transaction).count() == 1


def test_transaction_idempotency_different_keys_create_separate_rows(
    setup_test_data, db_session
):
    payload = _transaction_payload(setup_test_data)

    first = client.post(
        "/transactions", json=payload, headers={"Idempotency-Key": "key-one"}
    )
    second = client.post(
        "/transactions", json=payload, headers={"Idempotency-Key": "key-two"}
    )

    assert first.status_code == second.status_code == 200
    assert (
        first.json()["transaction"]["transaction_id"]
        != second.json()["transaction"]["transaction_id"]
    )
    assert db_session.query(Transaction).count() == 2


def test_transaction_idempotency_is_scoped_per_tenant(setup_test_data, db_session):
    other_tenant_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    db_session.add(
        Tenant(id=other_tenant_id, business_name="Other UMKM", subscription_tier="FREE")
    )
    db_session.add(
        User(
            id=other_user_id,
            tenant_id=other_tenant_id,
            whatsapp_number="628777",
            role="OWNER",
        )
    )
    db_session.commit()

    headers = {"Idempotency-Key": "shared-key"}
    first = client.post(
        "/transactions", json=_transaction_payload(setup_test_data), headers=headers
    )
    second = client.post(
        "/transactions",
        json={
            "tenant_id": str(other_tenant_id),
            "user_id": str(other_user_id),
            "items": [{"item": "Teh", "quantity": 1, "price": 5000}],
        },
        headers=headers,
    )

    assert first.status_code == second.status_code == 200
    assert (
        first.json()["transaction"]["transaction_id"]
        != second.json()["transaction"]["transaction_id"]
    )
    assert db_session.query(Transaction).count() == 2


def test_transaction_without_idempotency_key_keeps_old_behavior(
    setup_test_data, db_session
):
    payload = _transaction_payload(setup_test_data)

    first = client.post("/transactions", json=payload)
    second = client.post("/transactions", json=payload)

    assert first.status_code == second.status_code == 200
    assert (
        first.json()["transaction"]["transaction_id"]
        != second.json()["transaction"]["transaction_id"]
    )
    assert db_session.query(Transaction).count() == 2


def test_transaction_idempotency_same_key_different_payload_conflicts(
    setup_test_data, db_session
):
    headers = {"Idempotency-Key": "receipt-conflict"}
    first = client.post(
        "/transactions", json=_transaction_payload(setup_test_data), headers=headers
    )
    assert first.status_code == 200

    # Same key, different payload: must be rejected, not silently replayed.
    second = client.post(
        "/transactions",
        json=_transaction_payload(setup_test_data, total_amount=99999),
        headers=headers,
    )
    assert second.status_code == 409
    assert db_session.query(Transaction).count() == 1


def test_transaction_idempotency_replay_returns_original_id_and_stores_hash(
    setup_test_data, db_session
):
    headers = {"Idempotency-Key": "receipt-replay-hash"}
    first = client.post(
        "/transactions", json=_transaction_payload(setup_test_data), headers=headers
    )
    second = client.post(
        "/transactions", json=_transaction_payload(setup_test_data), headers=headers
    )

    assert first.status_code == second.status_code == 200
    assert (
        first.json()["transaction"]["transaction_id"]
        == second.json()["transaction"]["transaction_id"]
    )
    stored = db_session.query(Transaction).one()
    assert stored.idempotency_hash is not None
    assert db_session.query(Transaction).count() == 1


def test_transaction_db_failure_returns_generic_500(setup_test_data, mocker):
    marker = "SECRET-DB-FAILURE-MARKER"
    mocker.patch("sqlalchemy.orm.Session.commit", side_effect=RuntimeError(marker))

    response = client.post("/transactions", json=_transaction_payload(setup_test_data))

    assert response.status_code == 500
    assert marker not in response.text


# ---------------------------------------------------------------------------
# Fail-closed auth, lookup rate limit, phone ambiguity, bounds, idempotency
# ---------------------------------------------------------------------------


def test_protected_endpoints_fail_closed_without_token(setup_test_data, monkeypatch):
    # Token unset and insecure mode NOT allowed: 503, never open.
    monkeypatch.setattr("main.AI_ENGINE_TOKEN", "")
    monkeypatch.setattr("main.AI_ENGINE_ALLOW_INSECURE", False)

    response = client.post("/transactions", json=_transaction_payload(setup_test_data))
    assert response.status_code == 503
    assert response.json()["detail"] == "engine token not configured"

    lookup = client.get(f"/users/by-whatsapp/{setup_test_data['whatsapp']}")
    assert lookup.status_code == 503
    assert lookup.json()["detail"] == "engine token not configured"


def test_protected_endpoints_open_when_insecure_allowed(setup_test_data, monkeypatch):
    monkeypatch.setattr("main.AI_ENGINE_TOKEN", "")
    monkeypatch.setattr("main.AI_ENGINE_ALLOW_INSECURE", True)

    response = client.post("/transactions", json=_transaction_payload(setup_test_data))
    assert response.status_code == 200


def test_lookup_rate_limit_trips(setup_test_data, monkeypatch):
    import main

    monkeypatch.setattr(main, "LOOKUP_RATE_LIMIT_PER_MINUTE", 1)
    main.reset_ocr_rate_limiter()
    try:
        url = f"/users/by-whatsapp/{setup_test_data['whatsapp']}"
        assert client.get(url).status_code == 200
        second = client.get(url)
        assert second.status_code == 429
        assert "terlalu banyak" in second.json()["detail"].lower()
    finally:
        main.reset_ocr_rate_limiter()


def test_get_user_by_whatsapp_ambiguous_number_returns_409(db_session):
    tenant_id = uuid.uuid4()
    db_session.add(
        Tenant(id=tenant_id, business_name="Ambigu", subscription_tier="FREE")
    )
    db_session.add_all(
        [
            User(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                whatsapp_number="081234567890",
                role="OWNER",
            ),
            User(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                whatsapp_number="6281234567890",
                role="OWNER",
            ),
        ]
    )
    db_session.commit()

    response = client.get("/users/by-whatsapp/6281234567890")
    assert response.status_code == 409
    assert response.json()["detail"] == "ambiguous phone number"


@pytest.mark.parametrize(
    "payload_overrides",
    [
        {"items": [{"item": "x" * 201, "quantity": 1, "price": 1}]},
        {"notes": "n" * 1001},
        {"receipt_data": {"blob": "y" * 70000}},
    ],
)
def test_transaction_payload_bounds_are_enforced(payload_overrides):
    payload = {
        "tenant_id": str(uuid.uuid4()),
        "user_id": str(uuid.uuid4()),
        "items": [{"item": "Kopi", "quantity": 1, "price": 10000}],
    }
    payload.update(payload_overrides)

    response = client.post("/transactions", json=payload)
    assert response.status_code == 422


def test_integrity_error_without_idempotency_key_is_not_replayed(
    setup_test_data, db_session, mocker
):
    from sqlalchemy.exc import IntegrityError

    # A pre-existing NULL-key row for the same tenant is exactly what
    # the old recovery query (`idempotency_key == None` -> IS NULL)
    # would have mistaken for the concurrent winner.
    old = Transaction(
        tenant_id=uuid.UUID(setup_test_data["tenant_id"]),
        recorded_by=uuid.UUID(setup_test_data["user_id"]),
        type=TransactionTypeEnum.EXPENSE,
        amount=1,
        category="Old",
        description="old row",
    )
    db_session.add(old)
    db_session.commit()
    old_id = str(old.id)

    mocker.patch(
        "sqlalchemy.orm.Session.commit",
        side_effect=IntegrityError("INSERT", {}, Exception("duplicate")),
    )

    response = client.post("/transactions", json=_transaction_payload(setup_test_data))

    assert response.status_code == 500
    assert old_id not in response.text
