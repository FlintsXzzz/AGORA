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
    poolclass=StaticPool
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
    user = User(id=user_id, tenant_id=tenant_id, whatsapp_number="628123456789", role="OWNER")
    
    db_session.add(tenant)
    db_session.add(user)
    db_session.commit()
    return {"tenant_id": str(tenant_id), "user_id": str(user_id), "whatsapp": "628123456789"}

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
        "items": [
            {"item": "Kopi", "quantity": 2, "price": 15000}
        ],
        "total_amount": 30000,
        "notes": "Test transaction",
        "category": "Food"
    }
    
    response = client.post("/transactions", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    
    # Verify in DB
    tx = db_session.query(Transaction).filter_by(tenant_id=uuid.UUID(setup_test_data["tenant_id"])).first()
    assert tx is not None
    assert tx.amount == 30000
    assert tx.category == "Food"
    assert "Kopi" in tx.description

def test_create_transaction_invalid_tenant(setup_test_data):
    payload = {
        "tenant_id": str(uuid.uuid4()), # Non-existent tenant
        "user_id": setup_test_data["user_id"],
        "items": [{"item": "Kopi", "quantity": 1, "price": 10000}]
    }
    response = client.post("/transactions", json=payload)
    assert response.status_code == 404
    assert "Tenant tidak ditemukan" in response.json()["detail"]


def test_create_transaction_rejects_user_from_other_tenant(setup_test_data, db_session):
    # A second tenant exists, but the user belongs to the first one.
    # Recording a transaction for tenant B as a user of tenant A must
    # be rejected (previously only existence of both ids was checked).
    other_tenant_id = uuid.uuid4()
    db_session.add(Tenant(id=other_tenant_id, business_name="Other UMKM", subscription_tier="FREE"))
    db_session.commit()

    payload = {
        "tenant_id": str(other_tenant_id),
        "user_id": setup_test_data["user_id"],
        "items": [{"item": "Kopi", "quantity": 1, "price": 10000}]
    }
    response = client.post("/transactions", json=payload)
    assert response.status_code == 400
    assert "tidak termasuk" in response.json()["detail"]
    assert db_session.query(Transaction).filter_by(tenant_id=other_tenant_id).first() is None


def test_get_user_by_whatsapp_bare_national_number_fallback(db_session):
    # Stored without country/trunk prefix; lookups via 62-, 0-, and
    # bare-national forms must all resolve to the same user.
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    db_session.add(Tenant(id=tenant_id, business_name="Bare UMKM", subscription_tier="FREE"))
    db_session.add(User(id=user_id, tenant_id=tenant_id, whatsapp_number="81234567890", role="OWNER"))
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
    db_session.add_all([
        Tenant(id=tenant_a, business_name="A", subscription_tier="FREE"),
        Tenant(id=tenant_b, business_name="B", subscription_tier="FREE"),
        User(id=user_a, tenant_id=tenant_a, whatsapp_number="628111", role="OWNER"),
        User(id=user_b, tenant_id=tenant_b, whatsapp_number="628222", role="OWNER"),
    ])
    db_session.commit()

    cross = client.post("/transactions", json={
        "tenant_id": str(tenant_b),
        "user_id": str(user_a),
        "items": [{"item": "Kopi", "quantity": 1, "price": 10000}],
    })
    assert cross.status_code == 400
    assert db_session.query(Transaction).filter_by(tenant_id=tenant_b).first() is None

    same = client.post("/transactions", json={
        "tenant_id": str(tenant_b),
        "user_id": str(user_b),
        "items": [{"item": "Teh", "quantity": 1, "price": 5000}],
    })
    assert same.status_code == 200
    assert same.json()["transaction"]["tenant_id"] == str(tenant_b)
    assert db_session.query(Transaction).filter_by(tenant_id=tenant_b).count() == 1
