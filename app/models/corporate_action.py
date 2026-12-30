from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class CorporateAction(Base):
    """
    Append-only corporate action anchored to a Security (applies across venues).

    A correction/revision is inserted as a new row whose supersedes_id points
    to the prior row. ratio_numerator / ratio_denominator represent post-event
    to pre-event share counts (share_factor = num / den, price_factor = den / num).
    """

    __tablename__ = "corporate_actions"
    __table_args__ = (
        CheckConstraint(
            "action_type IN ('split', 'bonus', 'dividend', 'rights', 'other')",
            name="ck_corp_action_type",
        ),
        CheckConstraint(
            "observation_kind IN ('observed', 'derived', 'inferred')",
            name="ck_corp_action_observation_kind",
        ),
        CheckConstraint(
            "supersedes_id IS NULL OR supersedes_id <> id",
            name="ck_corp_action_no_self_supersession",
        ),
        CheckConstraint(
            "(ratio_numerator IS NULL AND ratio_denominator IS NULL) "
            "OR (ratio_numerator > 0 AND ratio_denominator > 0)",
            name="ck_corp_action_positive_ratio",
        ),
        CheckConstraint(
            "cash_amount IS NULL OR cash_amount >= 0",
            name="ck_corp_action_non_negative_cash",
        ),
        Index("ix_corporate_actions_security_ex_date", "security_id", "ex_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    security_id = Column(Integer, ForeignKey("securities.id"), nullable=False, index=True)
    exchange = Column(String, nullable=True, index=True)
    source_symbol = Column(String, nullable=True)

    action_type = Column(String, nullable=False, index=True)
    ex_date = Column(Date, nullable=False, index=True)
    record_date = Column(Date, nullable=True)
    bc_start_date = Column(Date, nullable=True)
    bc_end_date = Column(Date, nullable=True)

    ratio_numerator = Column(Numeric(precision=20, scale=6), nullable=True)
    ratio_denominator = Column(Numeric(precision=20, scale=6), nullable=True)
    cash_amount = Column(Numeric(precision=20, scale=6), nullable=True)
    currency = Column(String, nullable=True)

    purpose_raw = Column(String, nullable=False)
    observation_kind = Column(String, nullable=False, server_default="observed")
    published_at = Column(DateTime, nullable=True)

    source_id = Column(Integer, ForeignKey("research_sources.id"), nullable=True, index=True)
    source_record_id = Column(Integer, ForeignKey("source_records.id"), nullable=True, index=True)

    supersedes_id = Column(Integer, ForeignKey("corporate_actions.id"), nullable=True, unique=True)
    supersession_reason = Column(String, nullable=True)

    recorded_at = Column(DateTime, server_default=func.now())

    security = relationship("Security")
    source = relationship("ResearchSource")