from datetime import datetime, timezone
from typing import Optional

from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from extensions import db


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    auth_version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    disabled_at = db.Column(db.DateTime, nullable=True)
    full_name = db.Column(db.String(120), nullable=True)
    phone = db.Column(db.String(50), nullable=True)
    location = db.Column(db.String(120), nullable=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    user_type = db.Column(db.String(20), nullable=False, default="user")  # admin/user
    is_blacklisted = db.Column(db.Boolean, nullable=False, default=False)
    blacklist_reason = db.Column(db.String(300), nullable=True)
    reputation_score = db.Column(db.Float, nullable=False, default=0.0)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    # Profile
    bio = db.Column(db.Text, nullable=True)
    skills = db.Column(db.String(300), nullable=True)
    avatar_url = db.Column(db.String(300), nullable=True)

    # Relationships
    help_requests = db.relationship("HelpRequest", back_populates="user", lazy=True)
    help_offers = db.relationship(
        "HelpOffer", back_populates="helper", foreign_keys="HelpOffer.helper_id", lazy=True
    )

    reviews_written = db.relationship(
        "Review", back_populates="reviewer", foreign_keys="Review.reviewer_id", lazy=True
    )
    reviews_received = db.relationship(
        "Review", back_populates="reviewee", foreign_keys="Review.reviewee_id", lazy=True
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<User {self.username}>"

    # Password helpers
    @property
    def is_active(self):
        return self.disabled_at is None

    def get_id(self):
        return f"{self.id}:{self.auth_version}"

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


class WalletLink(db.Model):
    __tablename__ = "wallet_links"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, unique=True, index=True)
    address = db.Column(db.String(42), nullable=False, unique=True, index=True)
    challenge_nonce = db.Column(db.String(64), nullable=True)
    challenge_issued_at = db.Column(db.DateTime, nullable=True)
    verified_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    user = db.relationship("User", backref=db.backref("wallet_link", uselist=False))

    def __repr__(self) -> str:  # pragma: no cover
        return f"<WalletLink user={self.user_id} address={self.address}>"


class HelpRequest(db.Model):
    __tablename__ = "help_requests"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    category = db.Column(db.String(100), nullable=True)
    location = db.Column(db.String(120), nullable=True)
    time_needed = db.Column(db.String(120), nullable=True)
    price = db.Column(db.Float, nullable=True)
    is_volunteer = db.Column(db.Boolean, nullable=False, default=False)
    status = db.Column(
        db.String(20), nullable=False, default="open"
    )  # open/in_progress/completed/cancelled/disputed
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    # Relationships
    user = db.relationship("User", back_populates="help_requests")
    offers = db.relationship("HelpOffer", back_populates="request", lazy=True)
    reviews = db.relationship("Review", back_populates="request", lazy=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<HelpRequest {self.title} by {self.user_id}>"


class WalletChallenge(db.Model):
    """Pending proof, separate from the durable verified WalletLink."""
    __tablename__ = "wallet_challenges"
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    address = db.Column(db.String(42), nullable=False)
    nonce = db.Column(db.String(64), nullable=False)
    message = db.Column(db.Text, nullable=False)
    issued_at = db.Column(db.DateTime, nullable=False)


class EscrowBinding(db.Model):
    __tablename__ = "escrow_bindings"
    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("help_requests.id"), nullable=False, unique=True)
    offer_id = db.Column(db.Integer, db.ForeignKey("help_offers.id"), nullable=False)
    requester_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    helper_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    chain_id = db.Column(db.BigInteger, nullable=False)
    contract_address = db.Column(db.String(42), nullable=False)
    escrow_key = db.Column(db.String(78), nullable=False)
    requester_address = db.Column(db.String(42), nullable=False)
    helper_address = db.Column(db.String(42), nullable=False)
    amount_wei = db.Column(db.String(78), nullable=False)
    chain_status = db.Column(db.Integer, nullable=False, default=1)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id"), nullable=True, unique=True)
    # A binding is reserved before a wallet broadcasts a lock transaction.  The
    # row freezes the task/party/amount snapshot and remains blocking until the
    # exact transaction has been verified or manually reconciled.
    lock_state = db.Column(db.String(20), nullable=False, default="confirmed", server_default="confirmed")
    lock_tx_hash = db.Column(db.String(66), nullable=True)
    __table_args__ = (db.UniqueConstraint("chain_id", "contract_address", "escrow_key"),)


class EscrowSyncEvent(db.Model):
    __tablename__ = "escrow_sync_events"
    id = db.Column(db.Integer, primary_key=True)
    binding_id = db.Column(db.Integer, db.ForeignKey("escrow_bindings.id"), nullable=False)
    chain_id = db.Column(db.BigInteger, nullable=False)
    contract_address = db.Column(db.String(42), nullable=False)
    tx_hash = db.Column(db.String(66), nullable=False)
    log_index = db.Column(db.Integer, nullable=False)
    block_number = db.Column(db.BigInteger, nullable=False)
    block_hash = db.Column(db.String(66), nullable=False)
    action = db.Column(db.String(16), nullable=False)
    outcome = db.Column(db.String(16), nullable=True)
    payout_wei = db.Column(db.String(78), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (db.UniqueConstraint("chain_id", "contract_address", "tx_hash", "log_index"),)


class HelpOffer(db.Model):
    __tablename__ = "help_offers"

    id = db.Column(db.Integer, primary_key=True)
    request_id = db.Column(db.Integer, db.ForeignKey("help_requests.id"), nullable=False)
    helper_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    message = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), nullable=False, default="pending")  # pending/accepted/rejected
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    # Relationships
    request = db.relationship("HelpRequest", back_populates="offers")
    helper = db.relationship("User", back_populates="help_offers")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<HelpOffer {self.id} on request {self.request_id} by {self.helper_id}>"


class Review(db.Model):
    __tablename__ = "reviews"

    id = db.Column(db.Integer, primary_key=True)
    request_id = db.Column(db.Integer, db.ForeignKey("help_requests.id"), nullable=False)
    reviewer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    reviewee_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    rating = db.Column(db.Integer, nullable=False)
    comment = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (db.UniqueConstraint("request_id", "reviewer_id", name="uq_reviews_request_reviewer"),)

    # Relationships
    request = db.relationship("HelpRequest", back_populates="reviews")
    reviewer = db.relationship("User", foreign_keys=[reviewer_id], back_populates="reviews_written")
    reviewee = db.relationship("User", foreign_keys=[reviewee_id], back_populates="reviews_received")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Review {self.id} on request {self.request_id} {self.reviewer_id}->{self.reviewee_id}>"


class Flag(db.Model):
    __tablename__ = "flags"

    id = db.Column(db.Integer, primary_key=True)
    content_type = db.Column(db.String(50), nullable=False)  # request/review
    content_id = db.Column(db.Integer, nullable=False)
    reporter_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    reason = db.Column(db.String(300), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="pending")  # pending/approved/rejected
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    reporter = db.relationship("User", foreign_keys=[reporter_id])

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Flag {self.content_type}:{self.content_id} {self.status}>"


# -----------------------------
# Internal blockchain structures
# -----------------------------

class Block(db.Model):
    __tablename__ = "blocks"

    id = db.Column(db.Integer, primary_key=True)
    index = db.Column(db.Integer, nullable=False, unique=True)
    prev_hash = db.Column(db.String(128), nullable=True)
    hash = db.Column(db.String(128), nullable=False)
    hash_version = db.Column(db.Integer, nullable=False, default=2, server_default="2")
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    # Relationships
    statements = db.relationship("Statement", back_populates="block", lazy=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Block idx={self.index} hash={self.hash[:10]}...>"


class Statement(db.Model):
    __tablename__ = "statements"

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(50), nullable=False)  # e.g., signup, login, logout, request_create
    payload = db.Column(db.JSON, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    # Block linkage (null until included in a block)
    block_id = db.Column(db.Integer, db.ForeignKey("blocks.id"), nullable=True, index=True)
    block = db.relationship("Block", back_populates="statements")

    # User relationship
    user = db.relationship("User", backref="statements")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Statement {self.kind} id={self.id} block={self.block_id}>"


class PasswordResetToken(db.Model):
    __tablename__ = "password_reset_tokens"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    # SHA-256 digest only; legacy plaintext rows are invalidated by the upgrade.
    token = db.Column(db.String(64), unique=True, nullable=False)
    token_format = db.Column(db.String(24), nullable=False, default="sha256-v1")
    used = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    user = db.relationship("User", backref="reset_tokens")


class AdminResolutionNote(db.Model):
    """An opinion only: never a payment receipt or a task state transition."""
    __tablename__ = "admin_resolution_notes"
    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("help_requests.id"), nullable=False)
    admin_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    request_key = db.Column(db.String(64), nullable=False, unique=True)
    outcome = db.Column(db.String(24), nullable=False)
    reason = db.Column(db.String(1000), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))


class Notification(db.Model):
    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    kind = db.Column(db.String(50), nullable=False)  # offer_received/offer_accepted/offer_rejected/task_completed/review_received
    message = db.Column(db.String(300), nullable=False)
    link = db.Column(db.String(200), nullable=True)
    is_read = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    user = db.relationship("User", backref="notifications")


class ChatbotMessage(db.Model):
    __tablename__ = "chatbot_messages"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc), index=True)

    user = db.relationship("User", backref="chatbot_messages")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ChatbotMessage {self.id} user={self.user_id} role={self.role}>"



class Payment(db.Model):
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    request_id = db.Column(db.Integer, db.ForeignKey("help_requests.id"), nullable=False, index=True)
    helper_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    requester_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    recipient_address = db.Column(db.String(42), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    tx_hash = db.Column(db.String(66), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="address_submitted")  # address_submitted / paid / refunded
    address_submitted_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    paid_at = db.Column(db.DateTime, nullable=True)

    help_request = db.relationship("HelpRequest", backref=db.backref("payment", uselist=False))
    helper = db.relationship("User", foreign_keys=[helper_id])
    requester = db.relationship("User", foreign_keys=[requester_id])

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Payment req={self.request_id} status={self.status}>"


class Appeal(db.Model):
    __tablename__ = "appeals"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    reason = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="pending")  # pending/approved/rejected
    admin_reply = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    resolved_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship("User", backref="appeals")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Appeal {self.id} user={self.user_id} status={self.status}>"


class Message(db.Model):
    __tablename__ = "messages"

    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    receiver_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    content = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    sender = db.relationship("User", foreign_keys=[sender_id], backref="sent_messages")
    receiver = db.relationship("User", foreign_keys=[receiver_id], backref="received_messages")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Message {self.id} {self.sender_id}->{self.receiver_id}>"


class DisputeEvidence(db.Model):
    """Off-chain evidence for disputed tasks — text + optional file attachment."""
    __tablename__ = "dispute_evidences"

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("help_requests.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    content = db.Column(db.Text, nullable=False)
    file_path = db.Column(db.String(500), nullable=True)
    storage_key = db.Column(db.String(64), nullable=True, unique=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))

    user = db.relationship("User", backref="dispute_evidences")
    request = db.relationship("HelpRequest", backref="dispute_evidences")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<DisputeEvidence {self.id} task={self.task_id} user={self.user_id}>"


class MerkleSnapshot(db.Model):
    __tablename__ = "merkle_snapshots"
    id = db.Column(db.Integer, primary_key=True)
    root = db.Column(db.String(66), nullable=False)
    members = db.Column(db.JSON, nullable=False)
    chain_id = db.Column(db.BigInteger, nullable=False)
    contract_address = db.Column(db.String(42), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="draft")
    tx_hash = db.Column(db.String(66), nullable=True)
    block_number = db.Column(db.BigInteger, nullable=True)
    block_hash = db.Column(db.String(66), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (db.UniqueConstraint("chain_id", "contract_address", "tx_hash"),)


class WalletClaimQuarantine(db.Model):
    __tablename__ = "wallet_claim_quarantine"
    id = db.Column(db.Integer, primary_key=True)
    original_id = db.Column(db.Integer, nullable=False)
    user_id = db.Column(db.Integer, nullable=False)
    address = db.Column(db.String(42), nullable=False)
    reason = db.Column(db.String(100), nullable=False)
    original_record = db.Column(db.JSON, nullable=False)


class SchemaState(db.Model):
    __tablename__ = "schema_state"
    id = db.Column(db.Integer, primary_key=True)
    version = db.Column(db.Integer, nullable=False)
