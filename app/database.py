import os
from collections.abc import Generator

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

load_dotenv()


class Base(DeclarativeBase):
    pass


def _database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        if os.getenv("VERCEL"):
            raise RuntimeError("DATABASE_URL must be configured for Vercel deployments.")
        return "sqlite:///./orders.db"
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


DATABASE_URL = _database_url()
IS_SQLITE = DATABASE_URL.startswith("sqlite")
engine_options: dict[str, object] = {"pool_pre_ping": True}
if IS_SQLITE:
    engine_options["connect_args"] = {"check_same_thread": False}
else:
    engine_options["connect_args"] = {"prepare_threshold": None}
    if os.getenv("VERCEL"):
        from sqlalchemy.pool import NullPool

        engine_options["poolclass"] = NullPool

engine = create_engine(DATABASE_URL, **engine_options)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def initialize_database() -> None:
    Base.metadata.create_all(bind=engine)
    with engine.begin() as connection:
        inspector = inspect(connection)
        order_columns = {column["name"] for column in inspector.get_columns("orders")}
        order_log_columns = {
            column["name"] for column in inspector.get_columns("order_logs")
        }
        order_migrations = {
            "customer_email": "VARCHAR(320) NOT NULL DEFAULT ''",
            "customer_phone": "VARCHAR(30) NOT NULL DEFAULT ''",
            "shipping_address": "TEXT NOT NULL DEFAULT ''",
            "total_vnd": "INTEGER NOT NULL DEFAULT 0",
            "payment_status": "VARCHAR(10) NOT NULL DEFAULT 'Unpaid'",
        }
        log_migrations = {
            "recipient_email": "VARCHAR(320) NOT NULL DEFAULT ''",
            "email_body": "TEXT",
            "sent_at": "TIMESTAMP WITH TIME ZONE",
        }
        for column, definition in order_migrations.items():
            if column not in order_columns:
                connection.execute(text(f"ALTER TABLE orders ADD COLUMN {column} {definition}"))
        for column, definition in log_migrations.items():
            if column not in order_log_columns:
                connection.execute(
                    text(f"ALTER TABLE order_logs ADD COLUMN {column} {definition}")
                )

        product_columns = {column["name"] for column in inspect(connection).get_columns("products")}
        if "image_url" not in product_columns:
            connection.execute(text("ALTER TABLE products ADD COLUMN image_url VARCHAR(1000)"))

        product_count = connection.scalar(text("SELECT COUNT(*) FROM products"))
        if product_count == 0:
            from app.models import Product

            products = [
                {
                    "name": "Áo thun cotton Essential",
                    "category": "Áo thun",
                    "description": "Áo thun cotton mềm, phom regular dễ mặc hằng ngày.",
                    "price_vnd": 199000,
                    "stock": 25,
                    "color": "#dcae91",
                    "active": True,
                },
                {
                    "name": "Áo thun Oversize Studio",
                    "category": "Áo thun",
                    "description": "Phom oversize thoải mái, chất vải dày vừa.",
                    "price_vnd": 259000,
                    "stock": 18,
                    "color": "#8798b0",
                    "active": True,
                },
                {
                    "name": "Sơ mi linen Everyday",
                    "category": "Áo sơ mi",
                    "description": "Sơ mi linen nhẹ, phù hợp mặc đi làm hoặc dạo phố.",
                    "price_vnd": 399000,
                    "stock": 14,
                    "color": "#c6a978",
                    "active": True,
                },
                {
                    "name": "Quần jeans Straight Fit",
                    "category": "Quần dài",
                    "description": "Quần jeans phom đứng, thiết kế tối giản.",
                    "price_vnd": 549000,
                    "stock": 12,
                    "color": "#607a9d",
                    "active": True,
                },
                {
                    "name": "Hoodie nỉ Classic",
                    "category": "Áo khoác",
                    "description": "Hoodie nỉ ấm, túi trước tiện dụng.",
                    "price_vnd": 499000,
                    "stock": 16,
                    "color": "#798575",
                    "active": True,
                },
                {
                    "name": "Áo khoác gió City",
                    "category": "Áo khoác",
                    "description": "Áo khoác gió nhẹ, tiện cho những ngày thời tiết đổi.",
                    "price_vnd": 699000,
                    "stock": 10,
                    "color": "#8f7774",
                    "active": True,
                },
            ]
            connection.execute(Product.__table__.insert(), products)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
