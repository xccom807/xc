-- Frozen schema v3. Do not derive migrations from runtime model metadata.

CREATE TABLE blocks (
	id INTEGER NOT NULL, 
	"index" INTEGER NOT NULL, 
	prev_hash VARCHAR(128), 
	hash VARCHAR(128) NOT NULL, 
	hash_version INTEGER DEFAULT '2' NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE ("index")
)

;

CREATE TABLE merkle_snapshots (
	id INTEGER NOT NULL, 
	root VARCHAR(66) NOT NULL, 
	members JSON NOT NULL, 
	chain_id BIGINT NOT NULL, 
	contract_address VARCHAR(42) NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	tx_hash VARCHAR(66), 
	block_number BIGINT, 
	block_hash VARCHAR(66), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (chain_id, contract_address, tx_hash)
)

;

CREATE TABLE schema_state (
	id INTEGER NOT NULL, 
	version INTEGER NOT NULL, 
	PRIMARY KEY (id)
)

;

CREATE TABLE users (
	id INTEGER NOT NULL, 
	username VARCHAR(80) NOT NULL, 
	email VARCHAR(120) NOT NULL, 
	password_hash VARCHAR(255) NOT NULL, 
	auth_version INTEGER DEFAULT '1' NOT NULL, 
	disabled_at DATETIME, 
	full_name VARCHAR(120), 
	phone VARCHAR(50), 
	location VARCHAR(120), 
	latitude FLOAT, 
	longitude FLOAT, 
	user_type VARCHAR(20) NOT NULL, 
	is_blacklisted BOOLEAN NOT NULL, 
	blacklist_reason VARCHAR(300), 
	reputation_score FLOAT NOT NULL, 
	created_at DATETIME NOT NULL, 
	bio TEXT, 
	skills VARCHAR(300), 
	avatar_url VARCHAR(300), 
	PRIMARY KEY (id), 
	UNIQUE (username), 
	UNIQUE (email)
)

;

CREATE TABLE wallet_claim_quarantine (
	id INTEGER NOT NULL, 
	original_id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	address VARCHAR(42) NOT NULL, 
	reason VARCHAR(100) NOT NULL, 
	original_record JSON NOT NULL, 
	PRIMARY KEY (id)
)

;

CREATE TABLE appeals (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	reason TEXT NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	admin_reply TEXT, 
	created_at DATETIME NOT NULL, 
	resolved_at DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
)

;

CREATE TABLE chatbot_messages (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	role VARCHAR(20) NOT NULL, 
	content TEXT NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
)

;
CREATE INDEX ix_chatbot_messages_created_at ON chatbot_messages (created_at);
CREATE INDEX ix_chatbot_messages_user_id ON chatbot_messages (user_id);

CREATE TABLE flags (
	id INTEGER NOT NULL, 
	content_type VARCHAR(50) NOT NULL, 
	content_id INTEGER NOT NULL, 
	reporter_id INTEGER, 
	reason VARCHAR(300), 
	status VARCHAR(20) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(reporter_id) REFERENCES users (id)
)

;

CREATE TABLE help_requests (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	title VARCHAR(200) NOT NULL, 
	description TEXT NOT NULL, 
	category VARCHAR(100), 
	location VARCHAR(120), 
	time_needed VARCHAR(120), 
	price FLOAT, 
	is_volunteer BOOLEAN NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
)

;

CREATE TABLE messages (
	id INTEGER NOT NULL, 
	sender_id INTEGER NOT NULL, 
	receiver_id INTEGER NOT NULL, 
	content TEXT NOT NULL, 
	is_read BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(sender_id) REFERENCES users (id), 
	FOREIGN KEY(receiver_id) REFERENCES users (id)
)

;

CREATE TABLE notifications (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	kind VARCHAR(50) NOT NULL, 
	message VARCHAR(300) NOT NULL, 
	link VARCHAR(200), 
	is_read BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
)

;

CREATE TABLE password_reset_tokens (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	token VARCHAR(64) NOT NULL, 
	token_format VARCHAR(24) NOT NULL, 
	used BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id), 
	UNIQUE (token)
)

;

CREATE TABLE statements (
	id INTEGER NOT NULL, 
	kind VARCHAR(50) NOT NULL, 
	payload JSON NOT NULL, 
	user_id INTEGER, 
	created_at DATETIME NOT NULL, 
	block_id INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id), 
	FOREIGN KEY(block_id) REFERENCES blocks (id)
)

;
CREATE INDEX ix_statements_block_id ON statements (block_id);

CREATE TABLE wallet_challenges (
	user_id INTEGER NOT NULL, 
	address VARCHAR(42) NOT NULL, 
	nonce VARCHAR(64) NOT NULL, 
	message TEXT NOT NULL, 
	issued_at DATETIME NOT NULL, 
	PRIMARY KEY (user_id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
)

;

CREATE TABLE wallet_links (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	address VARCHAR(42) NOT NULL, 
	challenge_nonce VARCHAR(64), 
	challenge_issued_at DATETIME, 
	verified_at DATETIME, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
)

;
CREATE UNIQUE INDEX ix_wallet_links_address ON wallet_links (address);
CREATE UNIQUE INDEX ix_wallet_links_user_id ON wallet_links (user_id);

CREATE TABLE admin_resolution_notes (
	id INTEGER NOT NULL, 
	task_id INTEGER NOT NULL, 
	admin_id INTEGER NOT NULL, 
	request_key VARCHAR(64) NOT NULL, 
	outcome VARCHAR(24) NOT NULL, 
	reason VARCHAR(1000) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(task_id) REFERENCES help_requests (id), 
	FOREIGN KEY(admin_id) REFERENCES users (id), 
	UNIQUE (request_key)
)

;

CREATE TABLE dispute_evidences (
	id INTEGER NOT NULL, 
	task_id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	content TEXT NOT NULL, 
	file_path VARCHAR(500), 
	storage_key VARCHAR(64), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(task_id) REFERENCES help_requests (id), 
	FOREIGN KEY(user_id) REFERENCES users (id)
)

;
CREATE INDEX ix_dispute_evidences_task_id ON dispute_evidences (task_id);
CREATE UNIQUE INDEX uq_evidence_storage_key ON dispute_evidences (storage_key);

CREATE TABLE help_offers (
	id INTEGER NOT NULL, 
	request_id INTEGER NOT NULL, 
	helper_id INTEGER NOT NULL, 
	message TEXT, 
	status VARCHAR(20) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(request_id) REFERENCES help_requests (id), 
	FOREIGN KEY(helper_id) REFERENCES users (id)
)

;

CREATE TABLE payments (
	id INTEGER NOT NULL, 
	request_id INTEGER NOT NULL, 
	helper_id INTEGER NOT NULL, 
	requester_id INTEGER NOT NULL, 
	recipient_address VARCHAR(42) NOT NULL, 
	amount FLOAT NOT NULL, 
	tx_hash VARCHAR(66), 
	status VARCHAR(20) NOT NULL, 
	address_submitted_at DATETIME NOT NULL, 
	paid_at DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(request_id) REFERENCES help_requests (id), 
	FOREIGN KEY(helper_id) REFERENCES users (id), 
	FOREIGN KEY(requester_id) REFERENCES users (id)
)

;
CREATE INDEX ix_payments_request_id ON payments (request_id);

CREATE TABLE reviews (
	id INTEGER NOT NULL, 
	request_id INTEGER NOT NULL, 
	reviewer_id INTEGER NOT NULL, 
	reviewee_id INTEGER NOT NULL, 
	rating INTEGER NOT NULL, 
	comment TEXT, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(request_id) REFERENCES help_requests (id), 
	FOREIGN KEY(reviewer_id) REFERENCES users (id), 
	FOREIGN KEY(reviewee_id) REFERENCES users (id)
)

;

CREATE UNIQUE INDEX uq_reviews_request_reviewer ON reviews (request_id, reviewer_id);

CREATE TABLE escrow_bindings (
	id INTEGER NOT NULL, 
	task_id INTEGER NOT NULL, 
	offer_id INTEGER NOT NULL, 
	requester_id INTEGER NOT NULL, 
	helper_id INTEGER NOT NULL, 
	chain_id BIGINT NOT NULL, 
	contract_address VARCHAR(42) NOT NULL, 
	escrow_key VARCHAR(78) NOT NULL, 
	requester_address VARCHAR(42) NOT NULL, 
	helper_address VARCHAR(42) NOT NULL, 
	amount_wei VARCHAR(78) NOT NULL, 
	chain_status INTEGER NOT NULL, 
	payment_id INTEGER, 
	lock_state VARCHAR(20) DEFAULT 'confirmed' NOT NULL, 
	lock_tx_hash VARCHAR(66), 
	PRIMARY KEY (id), 
	UNIQUE (chain_id, contract_address, escrow_key), 
	UNIQUE (task_id), 
	FOREIGN KEY(task_id) REFERENCES help_requests (id), 
	FOREIGN KEY(offer_id) REFERENCES help_offers (id), 
	FOREIGN KEY(requester_id) REFERENCES users (id), 
	FOREIGN KEY(helper_id) REFERENCES users (id), 
	UNIQUE (payment_id), 
	FOREIGN KEY(payment_id) REFERENCES payments (id)
)

;

CREATE TABLE escrow_sync_events (
	id INTEGER NOT NULL, 
	binding_id INTEGER NOT NULL, 
	chain_id BIGINT NOT NULL, 
	contract_address VARCHAR(42) NOT NULL, 
	tx_hash VARCHAR(66) NOT NULL, 
	log_index INTEGER NOT NULL, 
	block_number BIGINT NOT NULL, 
	block_hash VARCHAR(66) NOT NULL, 
	action VARCHAR(16) NOT NULL, 
	outcome VARCHAR(16), 
	payout_wei VARCHAR(78), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (chain_id, contract_address, tx_hash, log_index), 
	FOREIGN KEY(binding_id) REFERENCES escrow_bindings (id)
)

;
