# schemas.py
from __future__ import annotations
from typing import Any, Dict, List, Literal, Optional
from datetime import datetime
from pydantic import BaseModel, Field, field_validator, ConfigDict, HttpUrl

# -------------------------
# Helpers / common types
# -------------------------

HexSha256 = Field(
    default=None,
    description="Hex-encoded SHA-256 (lowercase, 64 chars)",
    min_length=64,
    max_length=64,
)

CurrencyISO = Field(default="USD", min_length=3, max_length=3, description="ISO 4217 currency")

def _norm_trim_lower(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    v = v.strip()
    return v.lower() if v else None

def _norm_name(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    return " ".join(v.strip().split()).upper()

# -------------------------
# Incoming unified event
# -------------------------

AppSource = Literal[
    "team_event_lock_ios",
    "team_event_lock_android",
    "web",
    "meta",
    "ga4",
    "other",
]

# Keep event names flexible; you can tighten later with a Literal/Enum
class UserData(BaseModel):
    external_id: Optional[str] = Field(None, description="Your own stable user key")
    em: Optional[str] = Field(None, description="SHA-256(lowercase(email)) hex")
    ph: Optional[str] = Field(None, description="SHA-256(E.164 phone) hex")
    ip: Optional[str] = None
    ua: Optional[str] = None
    client_id: Optional[str] = Field(None, description="GA4 client_id if available")

    # Stripe / payment matching
    stripe_account_id: Optional[str] = Field(None, description="acct_*")
    stripe_customer_id: Optional[str] = Field(None, description="cus_*")
    cardholder_name: Optional[str] = None
    card_fingerprint: Optional[str] = None

    @field_validator("em", "ph")
    @classmethod
    def _hex64(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip().lower()
        if len(v) != 64 or any(c not in "0123456789abcdef" for c in v):
            raise ValueError("must be hex-encoded SHA-256 (64 chars, lowercase)")
        return v

    @field_validator("stripe_account_id", "stripe_customer_id", "external_id", "client_id")
    @classmethod
    def _trim(cls, v: Optional[str]) -> Optional[str]:
        return v.strip() if isinstance(v, str) else v

    @field_validator("cardholder_name")
    @classmethod
    def _norm_person_name(cls, v: Optional[str]) -> Optional[str]:
        # Keep raw here; DB layer can store both raw + normalized
        return v.strip() if isinstance(v, str) else v


class Item(BaseModel):
    item_id: Optional[str] = None
    item_name: Optional[str] = None
    quantity: Optional[int] = Field(default=1, ge=1)
    price: Optional[float] = Field(default=None, ge=0)

class CustomData(BaseModel):
    value: Optional[float] = Field(None, ge=0)
    currency: Optional[str] = CurrencyISO
    order_id: Optional[str] = None
    ticket_id: Optional[str] = None
    ticket_name: Optional[str] = None
    content_ids: Optional[List[str]] = None
    content_type: Optional[str] = None
    items: Optional[List[Item]] = None
    promo_code: Optional[str] = None
    experiment_id: Optional[str] = None
    event_id_dom: Optional[str] = Field(None, description="Your venue_event id (internal)")

class AppEvent(BaseModel):
    """
    Unified event your app/webhooks send into Gatekeeper.
    """
    model_config = ConfigDict(extra="allow")

    source: AppSource = "team_event_lock_ios"
    event_name: str = Field(..., min_length=1)
    event_time: int = Field(..., description="Unix seconds")
    event_id: Optional[str] = Field(None, description="For cross-system dedupe")
    user_data: UserData = Field(default_factory=UserData)
    custom_data: Optional[CustomData] = None

    @field_validator("event_name")
    @classmethod
    def _event_name_trim(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("event_name cannot be empty")
        return v

    @field_validator("event_time")
    @classmethod
    def _ts_positive(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("event_time must be positive epoch seconds")
        return v

    def ts_datetime(self) -> datetime:
        return datetime.utcfromtimestamp(self.event_time)

# -------------------------
# Outbound: Meta CAPI
# -------------------------

# Use flexible names; map from AppEvent via your transform
MetaEventName = Literal[
    "Purchase",
    "ViewContent",
    "AddPaymentInfo",
    "AddToCart",
    "InitiateCheckout",
    "Lead",
    "CompleteRegistration",
    "Subscribe",
    "Contact",
]

ActionSource = Literal["website", "app", "phone_call", "chat", "email", "other"]

class MetaUserData(BaseModel):
    # Meta expects hashed em/ph; external_id can be unhashed
    em: Optional[str] = None        # hex sha256
    ph: Optional[str] = None        # hex sha256
    external_id: Optional[str] = None
    client_ip_address: Optional[str] = None
    client_user_agent: Optional[str] = None

    @field_validator("em", "ph")
    @classmethod
    def _hex64_meta(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.strip().lower()
        if len(v) != 64 or any(c not in "0123456789abcdef" for c in v):
            raise ValueError("Meta expects SHA-256 hex (64 chars)")
        return v

class MetaCustomData(BaseModel):
    value: Optional[float] = Field(None, ge=0)
    currency: Optional[str] = CurrencyISO
    order_id: Optional[str] = None
    content_ids: Optional[List[str]] = None
    content_type: Optional[str] = None
    contents: Optional[List[Dict[str, Any]]] = None  # [{"id": "...", "quantity": 1, "item_price": 9.99}]

class MetaEvent(BaseModel):
    event_name: MetaEventName
    event_time: int
    event_id: Optional[str] = None
    action_source: ActionSource = "app"
    user_data: MetaUserData
    custom_data: Optional[MetaCustomData] = None

class MetaEventsRequest(BaseModel):
    data: List[MetaEvent]
    test_event_code: Optional[str] = None

# -------------------------
# Outbound: GA4 Measurement Protocol
# -------------------------

class GA4Event(BaseModel):
    name: str
    params: Dict[str, Any] = Field(default_factory=dict)

class GA4Payload(BaseModel):
    """
    GA4 Measurement Protocol (app/webstream depend on your measurement_id/api_secret outside).
    Either client_id or user_id is required.
    """
    client_id: Optional[str] = None
    user_id: Optional[str] = None
    timestamp_micros: Optional[int] = None
    non_personalized_ads: Optional[bool] = None
    events: List[GA4Event]

    @field_validator("client_id", "user_id")
    @classmethod
    def _trim_optional(cls, v: Optional[str]) -> Optional[str]:
        return v.strip() if isinstance(v, str) else v

# -------------------------
# Ingest / persistence models
# -------------------------

class IngestEvent(BaseModel):
    """
    Internal model mirroring events_ingest table write.
    """
    source: str
    event_name: str
    user_key: Optional[str] = None
    ts_utc: datetime
    dedupe_key: str
    payload: Dict[str, Any]

class AcceptedResponse(BaseModel):
    status: Literal["accepted"]
    id: int
    dedupe_key: str

class DuplicateResponse(BaseModel):
    status: Literal["duplicate"]
    dedupe_key: str

class ErrorResponse(BaseModel):
    error: str
    details: Optional[str] = None

# -------------------------
# Optional: Orders / Payments inputs (for attribution pipeline)
# -------------------------

class OrderIn(BaseModel):
    external_order_id: str
    event_id: int
    user_id: Optional[int] = None
    promoter_id_hint: Optional[int] = None
    total_value: float = Field(ge=0)
    currency: str = CurrencyISO

class PaymentIn(BaseModel):
    order_id: int
    stripe_payment_intent_id: Optional[str] = None
    stripe_charge_id: Optional[str] = None
    stripe_customer_id: Optional[str] = None
    stripe_account_id: Optional[str] = None
    card_fingerprint: Optional[str] = None
    card_last4: Optional[str] = None
    cardholder_name_raw: Optional[str] = None
    amount: float = Field(ge=0)
    currency: str = CurrencyISO

    @field_validator("cardholder_name_raw")
    @classmethod
    def _trim_name(cls, v: Optional[str]) -> Optional[str]:
        return v.strip() if isinstance(v, str) else v
