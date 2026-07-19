import sqlalchemy as sa
from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    Column, String, Text, Integer, Float, Boolean,
    DateTime, ForeignKey, UniqueConstraint, JSON, Index
)
from sqlalchemy.dialects.postgresql import UUID, ARRAY, JSONB
from sqlalchemy.orm import relationship

from app.core.database import Base
import enum
from sqlalchemy import Enum as SQLEnum


class RetailChain(Base):
    __tablename__ = "retail_chains"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), unique=True, nullable=False)
    base_url = Column(Text)
    parser_type = Column(String(100), nullable=False)
    is_active = Column(Boolean, default=True)

    stores = relationship("Store", back_populates="chain")
    parsing_attempts = relationship("ParsingAttempt", back_populates="retailer")


class Store(Base):
    __tablename__ = "stores"

    id = Column(UUID, primary_key=True, default=uuid4)
    chain_id = Column(Integer, ForeignKey("retail_chains.id"), nullable=False)
    address = Column(Text, nullable=False)
    city = Column(String(255), nullable=False)
    district = Column(String(255))
    latitude = Column(Float)
    longitude = Column(Float)
    is_active = Column(Boolean, default=True)

    chain = relationship("RetailChain", back_populates="stores")
    prices = relationship("ProductPrice", back_populates="store")

    __table_args__ = (
        UniqueConstraint("chain_id", "address", name="uq_store_chain_address"),
    )


class CanonicalProduct(Base):
    __tablename__ = "canonical_products"

    id = Column(UUID, primary_key=True, default=uuid4)
    name = Column(Text, nullable=False)
    brand = Column(String(255))
    category_path = Column(ARRAY(Text))
    attributes = Column(JSON)
    ean_barcode = Column(String(20), unique=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    retailer_products = relationship("RetailerProduct", back_populates="canonical_product")


class RetailerProduct(Base):
    __tablename__ = "retailer_products"

    id = Column(UUID, primary_key=True, default=uuid4)
    canonical_product_id = Column(UUID, ForeignKey("canonical_products.id"), nullable=True)
    chain_id = Column(Integer, ForeignKey("retail_chains.id"), nullable=False)
    external_sku = Column(String(255), nullable=False)
    raw_name = Column(Text, nullable=False)
    raw_attributes = Column(JSON)
    search_query = Column(String(255), nullable=True, default=None)
    matched_confidence = Column(Float)
    matched_stage = Column(String(50))
    created_at = Column(DateTime, default=datetime.utcnow)
    image_url = Column(Text, nullable=True)
    city = Column(String(255), nullable=True, default=None)

    normalized_name = Column(Text, nullable=True)
    normalized_brand = Column(Text, nullable=True)
    normalized_quantity_value = Column(Float, nullable=True)
    normalized_quantity_unit = Column(String(10), nullable=True)
    product_key = Column(Text, nullable=True, index=True)

    canonical_product = relationship("CanonicalProduct", back_populates="retailer_products")
    prices = relationship("ProductPrice", back_populates="retailer_product")

    __table_args__ = (
        UniqueConstraint("chain_id", "external_sku", name="uq_retailer_product_chain_sku"),
    )


class ProductPrice(Base):
    __tablename__ = "product_prices"

    id = Column(UUID, primary_key=True, default=uuid4)
    retailer_product_id = Column(UUID, ForeignKey("retailer_products.id"), nullable=False)
    store_id = Column(UUID, ForeignKey("stores.id"), nullable=True)
    price = Column(Float, nullable=False)
    currency = Column(String(3), default="RUB")
    is_promo = Column(Boolean, default=False)
    promo_start = Column(DateTime, nullable=True)
    promo_end = Column(DateTime, nullable=True)
    in_stock = Column(Boolean, default=True)
    source_url = Column(Text)
    scanned_at = Column(DateTime, default=datetime.utcnow)

    retailer_product = relationship("RetailerProduct", back_populates="prices")
    store = relationship("Store", back_populates="prices")


class ParsingStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    CAPTCHA = "captcha"
    PAUSED = "paused"


class SearchSession(Base):
    __tablename__ = "search_sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    city = Column(String(255), nullable=False)
    address = Column(String(500), nullable=False)
    search_query = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    attempts = relationship("ParsingAttempt", back_populates="session", cascade="all, delete-orphan")


class ParsingAttempt(Base):
    __tablename__ = "parsing_attempts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("search_sessions.id"), nullable=False)
    retailer_id = Column(Integer, ForeignKey("retail_chains.id"), nullable=False)
    status = Column(SQLEnum(ParsingStatus), default=ParsingStatus.PENDING)
    error_message = Column(String(1000), nullable=True)
    captcha_data = Column(JSON, nullable=True)
    retry_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    error_type = Column(String(50), nullable=True)

    session = relationship("SearchSession", back_populates="attempts")
    retailer = relationship("RetailChain", back_populates="parsing_attempts")


class NormalizationRule(Base):
    __tablename__ = "normalization_rules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    rule_type = Column(String(50), nullable=False)
    key = Column(Text, nullable=False)
    value = Column(JSON, nullable=True)
    updated_at = Column(DateTime, server_default=sa.func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("rule_type", "key", name="uq_normalization_rule_type_key"),
    )


class ApiSyncStatus(Base):
    __tablename__ = "api_sync_status"

    id = Column(Integer, primary_key=True, autoincrement=True)
    retailer_id = Column(Integer, ForeignKey("retail_chains.id"), nullable=False, unique=True)
    api_healthy = Column(Boolean, default=True, nullable=False)
    last_health_check_at = Column(DateTime, nullable=True)
    last_success_at = Column(DateTime, nullable=True)
    next_run_at = Column(DateTime, nullable=True)
    consecutive_failures = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    retailer = relationship("RetailChain")


class AuchanRegion(Base):
    __tablename__ = "auchan_regions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    merchant_id = Column(String(50), nullable=False, unique=True)
    name = Column(String(255), nullable=False)
    fias_ids = Column(JSONB, nullable=False, default=list)
    fias_names = Column(JSONB, nullable=False, default=list)
    priority = Column(Integer, default=4, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index("ix_auchan_region_fias_ids_gin", "fias_ids", postgresql_using="gin"),
    )


# ---------- НОВАЯ ТАБЛИЦА ГОРОДОВ ----------
class City(Base):
    __tablename__ = "cities"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), unique=True, nullable=False)
    fias_id = Column(String(50), nullable=True)
    auchan_merchant_id = Column(String(50), nullable=True)
    priority = Column(Integer, default=0, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)