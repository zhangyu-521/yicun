"""Development/demo account seeding only.

Business kinds are catalog configuration and are seeded idempotently by
``app.services.kinds.seed_builtin_kinds``. Old goals/actions/reflections/address
rows are deliberately not created or migrated into the new model.
"""

from app.core.security import hash_password
from app.db.session import SessionLocal
from app.models.user import User

DEMO_PASSWORD = "Test123456"

DEMO_USERS = [
    {
        "id": "user-001",
        "username": "user001",
        "display_name": "演示用户一",
    },
    {
        "id": "user-002",
        "username": "user002",
        "display_name": "演示用户二",
    },
]


def seed_demo_data() -> None:
    with SessionLocal() as db:
        for data in DEMO_USERS:
            if db.get(User, data["id"]) is None:
                db.add(User(**data, password_hash=hash_password(DEMO_PASSWORD)))
        db.commit()
