from datetime import datetime

from app.core.security import hash_password
from app.db.session import SessionLocal
from app.models.address import Address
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

DEMO_ADDRESSES = [
    {
        "id": "00000000-0000-4000-8000-000000000001",
        "user_id": "user-001",
        "kind": "hotel",
        "name": "陈晨",
        "phone": "138 0013 8000",
        "address": "上海市黄浦区南京东路 100 号 8 楼 806 室",
        "note": "前台代收，从东门进入",
        "created_at": datetime(2026, 12, 19, 8, 0, 0),
        "updated_at": datetime(2026, 12, 19, 8, 0, 0),
    },
    {
        "id": "00000000-0000-4000-8000-000000000002",
        "user_id": "user-001",
        "kind": "company",
        "name": "示例科技有限公司",
        "phone": "+86 (21) 5555-1234",
        "address": "上海市浦东新区世纪大道 100 号",
        "note": "工作日 9:00-18:00",
        "created_at": datetime(2026, 12, 19, 7, 0, 0),
        "updated_at": datetime(2026, 12, 19, 7, 0, 0),
    },
    {
        "id": "00000000-0000-4000-8000-000000000003",
        "user_id": "user-001",
        "kind": "other",
        "name": "家",
        "phone": "13800138000",
        "address": "上海市徐汇区示例路 88 号",
        "note": "",
        "created_at": datetime(2026, 12, 19, 6, 0, 0),
        "updated_at": datetime(2026, 12, 19, 6, 0, 0),
    },
    {
        "id": "00000000-0000-4000-8000-000000000011",
        "user_id": "user-002",
        "kind": "hotel",
        "name": "林晓",
        "phone": "139 0013 9000",
        "address": "北京市朝阳区建国路 88 号",
        "note": "到店前电话联系",
        "created_at": datetime(2026, 12, 19, 8, 30, 0),
        "updated_at": datetime(2026, 12, 19, 8, 30, 0),
    },
    {
        "id": "00000000-0000-4000-8000-000000000012",
        "user_id": "user-002",
        "kind": "company",
        "name": "示例设计工作室",
        "phone": "010-5555-8888",
        "address": "北京市东城区示例大街 66 号",
        "note": "二楼前台接待",
        "created_at": datetime(2026, 12, 19, 7, 30, 0),
        "updated_at": datetime(2026, 12, 19, 7, 30, 0),
    },
]


def seed_demo_data() -> None:
    with SessionLocal() as db:
        for data in DEMO_USERS:
            if db.get(User, data["id"]) is None:
                db.add(User(**data, password_hash=hash_password(DEMO_PASSWORD)))

        for data in DEMO_ADDRESSES:
            if db.get(Address, data["id"]) is None:
                db.add(Address(**data))

        db.commit()
