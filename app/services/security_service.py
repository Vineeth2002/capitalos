from app.models.entity import Entity
from app.models.listing import Listing
from app.models.security import Security


class IdentityError(Exception):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _entity_type_value(entity):
    entity_type = entity.entity_type
    return getattr(entity_type, "value", entity_type)


def create_security(db, security_in):
    issuer = db.get(Entity, security_in.issuer_entity_id)
    if not issuer:
        raise IdentityError(404, "Issuer entity not found")
    if _entity_type_value(issuer) != "company":
        raise IdentityError(422, "Issuer entity must have entity_type 'company'")

    if security_in.identifier is not None:
        existing = (
            db.query(Security)
            .filter(
                Security.identifier_type == security_in.identifier_type,
                Security.identifier == security_in.identifier,
            )
            .first()
        )
        if existing:
            raise IdentityError(409, "A security with this identifier already exists")

    security = Security(
        issuer_entity_id=security_in.issuer_entity_id,
        identifier_type=security_in.identifier_type,
        identifier=security_in.identifier,
    )
    db.add(security)
    db.commit()
    db.refresh(security)
    return security


def get_security(db, security_id):
    return db.get(Security, security_id)


def list_securities(db):
    return db.query(Security).order_by(Security.id.asc()).all()


def create_listing(db, listing_in):
    security = db.get(Security, listing_in.security_id)
    if not security:
        raise IdentityError(404, "Security not found")

    exchange = listing_in.exchange.strip().upper()
    symbol = listing_in.symbol.strip()
    if not exchange or not symbol:
        raise IdentityError(422, "exchange and symbol must not be empty")

    existing = (
        db.query(Listing)
        .filter(
            Listing.security_id == listing_in.security_id,
            Listing.exchange == exchange,
            Listing.symbol == symbol,
        )
        .first()
    )
    if existing:
        raise IdentityError(409, "This listing already exists for the security")

    listing = Listing(security_id=listing_in.security_id, exchange=exchange, symbol=symbol)
    db.add(listing)
    db.commit()
    db.refresh(listing)
    return listing


def get_listing(db, listing_id):
    return db.get(Listing, listing_id)


def list_listings(db):
    return db.query(Listing).order_by(Listing.id.asc()).all()

def resolve_or_create_listing(
    db,
    *,
    isin: str,
    exchange: str,
    symbol: str,
    company_name: str | None = None,
    exchange_instrument_id: str | None = None,
    commit: bool = True,
) -> Listing:
    """
    Idempotently resolve (ISIN, exchange, symbol) to a CapitalOS Listing.

    If a Security with this ISIN already exists, it is reused (supporting
    dual listings such as NSE + BSE under the same Security).
    """
    clean_isin = (isin or "").strip().upper()
    clean_exchange = (exchange or "").strip().upper()
    clean_symbol = (symbol or "").strip().upper()
    clean_inst_id = (exchange_instrument_id or "").strip() or None
    if not clean_isin or not clean_exchange or not clean_symbol:
        raise IdentityError(422, "isin, exchange, and symbol must not be empty")

    security = (
        db.query(Security)
        .filter(
            Security.identifier_type == "ISIN",
            Security.identifier == clean_isin,
        )
        .first()
    )
    if security is None:
        entity = Entity(
            entity_type="company",
            canonical_name=(company_name or clean_symbol).strip(),
            ticker=clean_symbol,
            exchange=clean_exchange,
            status="active",
        )
        db.add(entity)
        db.flush()

        security = Security(
            issuer_entity_id=entity.id,
            identifier_type="ISIN",
            identifier=clean_isin,
        )
        db.add(security)
        db.flush()

    listing = (
        db.query(Listing)
        .filter(
            Listing.security_id == security.id,
            Listing.exchange == clean_exchange,
            Listing.symbol == clean_symbol,
        )
        .first()
    )
    if listing is None:
        listing = Listing(
            security_id=security.id,
            exchange=clean_exchange,
            symbol=clean_symbol,
            exchange_instrument_id=clean_inst_id,
        )
        db.add(listing)
        db.flush()
    elif clean_inst_id and not listing.exchange_instrument_id:
        listing.exchange_instrument_id = clean_inst_id
        db.flush()

    if commit:
        db.commit()
        db.refresh(listing)
    return listing
