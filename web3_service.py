from typing import Any, Dict, Optional

from eth_account import Account
from flask import current_app
from web3 import Web3

# Simple module-level holder
_w3: Optional[Web3] = None


def init_web3(rpc_url: str) -> Optional[Web3]:
    global _w3
    if not rpc_url:
        _w3 = None
        return _w3
    try:
        _w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 10}))
        # Attempt a lightweight call
        _ = _w3.is_connected()
        return _w3
    except Exception:
        _w3 = None
        return _w3


def get_web3() -> Optional[Web3]:
    """Return the cached Web3 instance, or try to re-initialize if unavailable."""
    global _w3
    if _w3 is not None and _w3.is_connected():
        return _w3
    # Attempt reconnection
    from flask import current_app
    try:
        rpc_url = current_app.config.get("ETH_RPC_URL", "")
        if rpc_url:
            init_web3(rpc_url)
    except RuntimeError:
        # current_app not available outside request/application context
        pass
    except Exception:
        # RPC connection failures are already handled by init_web3 (sets _w3=None)
        pass
    return _w3


def get_signer_address() -> Optional[str]:
    private_key = str(current_app.config.get("ETH_SIGNER_PRIVATE_KEY", "")).strip()
    if not private_key:
        return None
    try:
        account = Account.from_key(private_key)
    except Exception:
        return None
    return account.address


SERVER_SIGNING_DISABLED = "平台代付签名已关闭；链上操作请通过用户钱包完成。"


def submit_anchor_transaction(anchor_text: str) -> Dict[str, Any]:
    """Fail closed before RPC, key access, signing or broadcasting.

    Restoring sponsored transactions requires a separately reviewed typed policy,
    durable quota/idempotency controls and serialized nonce management.
    """
    raise RuntimeError(SERVER_SIGNING_DISABLED)
