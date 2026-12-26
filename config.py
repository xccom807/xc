import os

class Config:
    """Base configuration for the Flask application."""

    # Security
    SECRET_KEY = os.environ.get("SECRET_KEY", "change-this-in-production")

    # Database
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL", "sqlite:///app.db"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    AUTO_CREATE_SCHEMA = False
    EVIDENCE_STORAGE_DIR = ""

    # Flask-WTF
    WTF_CSRF_ENABLED = True
    # Recovery requires an explicitly injected, trusted delivery callable and a
    # fixed HTTPS origin. There is deliberately no console/demo token channel.
    PASSWORD_RESET_ENABLED = False
    PASSWORD_RESET_DELIVERY = None
    PASSWORD_RESET_ORIGIN = ""
    PASSWORD_RESET_MIN_INTERVAL_SECONDS = 60

    # Logging
    LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")

    # Web3 / Blockchain
    ETH_RPC_URL = os.environ.get("ETH_RPC_URL", "")
    ETH_CHAIN_NAME = os.environ.get("ETH_CHAIN_NAME", "sepolia")
    ETH_CHAIN_ID = os.environ.get("ETH_CHAIN_ID", "11155111")
    ETH_SIGNER_PRIVATE_KEY = os.environ.get("ETH_SIGNER_PRIVATE_KEY", "")
    ETH_ANCHOR_TARGET_ADDRESS = os.environ.get("ETH_ANCHOR_TARGET_ADDRESS", "")
    ETH_ANCHOR_GAS_LIMIT = int(os.environ.get("ETH_ANCHOR_GAS_LIMIT", "120000"))
    ETH_GAS_PRICE_MULTIPLIER = float(os.environ.get("ETH_GAS_PRICE_MULTIPLIER", "1.0"))
    ETH_WAIT_FOR_RECEIPT = os.environ.get("ETH_WAIT_FOR_RECEIPT", "true").strip().lower() in {"1", "true", "yes", "on"}
    ETH_TX_TIMEOUT_SECONDS = int(os.environ.get("ETH_TX_TIMEOUT_SECONDS", "180"))
    ETH_EXPLORER_TX_BASE_URL = os.environ.get("ETH_EXPLORER_TX_BASE_URL", "https://sepolia.etherscan.io/tx")
    BLOCKCHAIN_ANCHOR_AUTO = False
    # Internal blockchain batching (number of statements per block)
    BLOCK_SIZE = int(os.environ.get("BLOCK_SIZE", "10"))

    # Separate V3 configuration, blank by default; this copy is not deployed.
    SBT_CONTRACT_ADDRESS = os.environ.get("SBT_V3_CONTRACT_ADDRESS", "")
    # V3 requires a separately verified deployment; never reuse a V1/V2 address.
    ESCROW_CONTRACT_ADDRESS = os.environ.get("ESCROW_V3_CONTRACT_ADDRESS", "")
    ESCROW_MIN_CONFIRMATIONS = 2
    DAO_VOTE_THRESHOLD = int(os.environ.get("DAO_VOTE_THRESHOLD", "1"))  # 测试环境默认 1 票

    # Kimi (Moonshot) AI chatbot
    KIMI_API_KEY = os.environ.get("KIMI_API_KEY", "")
    KIMI_MODEL = os.environ.get("KIMI_MODEL", "moonshot-v1-8k")
