from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from app.db.base import Base


class Listing(Base):
    # One venue-level listing of a Security (exchange + symbol).
    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("security_id", "exchange", "symbol", name="uq_listing_venue_symbol"),
        Index("ix_listings_exchange_instrument_id", "exchange", "exchange_instrument_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    security_id = Column(Integer, ForeignKey("securities.id"), nullable=False, index=True)
    exchange = Column(String, nullable=False)
    symbol = Column(String, nullable=False)
    exchange_instrument_id = Column(String, nullable=True)
    created_at = Column(DateTime, server_default=func.now())