"""V3 escrow provenance. RPC reads only; never signs, deploys or broadcasts."""
import json
import re
from pathlib import Path
from decimal import Decimal
from datetime import datetime, timezone
from eth_abi import encode
from flask import current_app, url_for
from flask_login import current_user
from sqlalchemy import update, func
from sqlalchemy.exc import IntegrityError
from web3 import Web3
from web3.logs import DISCARD
from extensions import db
from models import (User, HelpRequest, HelpOffer, WalletLink, EscrowBinding,
                    EscrowSyncEvent, Payment)
from blockchain_service import stage_statement
from routes.helpers import notify, notify_gold_holders


class EvidenceError(Exception):
    def __init__(self, message, status=409):
        self.message, self.status = message, status


def require(condition, message, status=409):
    if not condition:
        raise EvidenceError(message, status)


def checksum(value):
    require(isinstance(value, str) and Web3.is_address(value), "Invalid chain address")
    return Web3.to_checksum_address(value)


def hex32(value):
    if hasattr(value, "hex") and not isinstance(value, str):
        value = value.hex()
    value = str(value).lower()
    value = value if value.startswith("0x") else "0x" + value
    require(re.fullmatch(r"0x[0-9a-f]{64}", value) is not None, "Invalid transaction/block hash", 400)
    return value


def escrow_key(chain, contract, requester, task):
    return int.from_bytes(Web3.keccak(encode(["uint256", "address", "address", "uint256"],
        [int(chain), checksum(contract), checksum(requester), int(task)])), "big")


def contract_abi():
    return json.loads((Path(__file__).parent / "contracts/abi/TaskEscrowV3.json").read_text(encoding="utf-8"))


def connection():
    from web3_service import get_web3
    address = current_app.config.get("ESCROW_CONTRACT_ADDRESS", "")
    require(Web3.is_address(address), "V3 escrow is not configured; legacy deployment cannot be used", 503)
    w3 = get_web3()
    require(w3 is not None and w3.is_connected(), "Escrow verification RPC unavailable", 503)
    chain = int(current_app.config["ETH_CHAIN_ID"])
    require(int(w3.eth.chain_id) == chain, "RPC chain mismatch")
    contract = w3.eth.contract(address=checksum(address), abi=contract_abi())
    require(int(contract.functions.protocolVersion().call()) == 3, "Escrow protocol V3 required")
    return w3, contract, chain, checksum(address)


def context(task):
    binding = EscrowBinding.query.filter_by(task_id=task.id).first()
    chain = int(current_app.config["ETH_CHAIN_ID"])
    address = current_app.config.get("ESCROW_CONTRACT_ADDRESS", "")
    require(Web3.is_address(address), "V3 escrow is not configured", 503)
    if binding:
        require(binding.chain_id == chain and binding.contract_address.lower() == address.lower(), "Binding domain differs from configuration")
        return {"escrow_id": binding.escrow_key, "requester_address": binding.requester_address,
            "helper_address": binding.helper_address, "protocol": 3,
            "bound": binding.lock_state == "confirmed", "lock_pending": binding.lock_state != "confirmed",
            "lock_state": binding.lock_state, "lock_tx_hash": binding.lock_tx_hash, "offer_id": binding.offer_id,
            "contract_address": binding.contract_address, "chain_id": binding.chain_id}
    wallet = WalletLink.query.filter_by(user_id=task.user_id).first()
    require(wallet is not None and wallet.verified_at is not None, "Requester needs a verified wallet")
    return {"escrow_id": str(escrow_key(chain, address, wallet.address, task.id)),
        "requester_address": wallet.address, "protocol": 3, "bound": False,
        "lock_pending": False, "lock_state": None, "lock_tx_hash": None,
        "contract_address": checksum(address), "chain_id": chain}


def prepare_lock(task_id, offer_id, expected_amount_wei):
    """Freeze the exact paid-task snapshot before a wallet may broadcast."""
    try:
        task = db.session.get(HelpRequest, task_id)
        require(task is not None, "Task not found", 404)
        require(current_user.id == task.user_id, "Only requester may prepare escrow", 403)
        require(not current_user.is_blacklisted, "Blacklisted account", 403)
        require(not task.is_volunteer and task.price and task.price > 0 and task.status == "open",
                "Only open paid tasks can be locked")

        old_price = task.price
        amount = int(Web3.to_wei(Decimal(str(old_price)), "ether"))
        require(str(amount) == str(expected_amount_wei), "Task amount changed; refresh and confirm the current amount")
        guard = db.session.execute(update(HelpRequest).where(
            HelpRequest.id == task.id, HelpRequest.status == "open", HelpRequest.price == old_price,
            HelpRequest.is_volunteer.is_(False)
        ).values(status=HelpRequest.status))
        require(guard.rowcount == 1, "Task changed while preparing escrow")
        db.session.expire_all()
        task = db.session.get(HelpRequest, task_id)
        existing = EscrowBinding.query.filter_by(task_id=task.id).first()
        if existing:
            if (existing.lock_state in ("prepared", "broadcast")
                    and existing.requester_id == current_user.id and existing.offer_id == offer_id):
                return _lock_intent_payload(existing, idempotent=True)
            require(False, "Task already has a lock binding or requires manual reconciliation")

        offer = db.session.get(HelpOffer, offer_id)
        require(offer is not None and offer.request_id == task.id and offer.status == "pending",
                "Exact pending offer required")
        party_ids = sorted({task.user_id, offer.helper_id})
        for user_id in party_ids:
            guard_user = db.session.execute(update(User).where(User.id == user_id)
                .values(auth_version=User.auth_version))
            require(guard_user.rowcount == 1, "Task party unavailable")
        db.session.expire_all()
        task, offer = db.session.get(HelpRequest, task_id), db.session.get(HelpOffer, offer_id)
        require(task.status == "open" and task.price == old_price and not task.is_volunteer
                and offer.request_id == task.id and offer.status == "pending", "Task or offer changed")
        amount = int(Web3.to_wei(Decimal(str(task.price)), "ether"))
        require(str(amount) == str(expected_amount_wei), "Task amount changed; refresh and confirm the current amount")
        users = [db.session.get(User, uid) for uid in [task.user_id, offer.helper_id]]
        require(all(user and user.is_active and not user.is_blacklisted for user in users), "Task party unavailable")
        wallets = [WalletLink.query.filter_by(user_id=user.id).first() for user in users]
        require(all(wallet and wallet.verified_at for wallet in wallets), "Both task parties need verified wallets")
        requester, helper = [checksum(wallet.address) for wallet in wallets]
        require(requester.lower() != helper.lower(), "Distinct task wallets required")
        require(Payment.query.filter_by(request_id=task.id).count() == 0,
                "Legacy payment exists; manual reconciliation required")

        chain = int(current_app.config["ETH_CHAIN_ID"])
        address = checksum(current_app.config.get("ESCROW_CONTRACT_ADDRESS", ""))
        require(amount > 0, "Escrow amount must be positive")
        binding = EscrowBinding(task_id=task.id, offer_id=offer.id, requester_id=task.user_id,
            helper_id=offer.helper_id, chain_id=chain, contract_address=address,
            escrow_key=str(escrow_key(chain, address, requester, task.id)),
            requester_address=requester, helper_address=helper, amount_wei=str(amount),
            chain_status=0, lock_state="prepared")
        db.session.add(binding)
        db.session.commit()
        return _lock_intent_payload(binding, idempotent=False)
    except EvidenceError:
        db.session.rollback()
        raise
    except IntegrityError as error:
        db.session.rollback()
        raise EvidenceError("Concurrent lock preparation; refresh and reconcile before retry") from error
    except Exception:
        db.session.rollback()
        raise


def _lock_intent_payload(binding, idempotent):
    return {"task_id": binding.task_id, "offer_id": binding.offer_id,
        "escrow_id": binding.escrow_key, "requester_address": binding.requester_address,
        "helper_address": binding.helper_address, "amount_wei": binding.amount_wei,
        "contract_address": binding.contract_address, "chain_id": binding.chain_id,
        "lock_state": binding.lock_state, "tx_hash": binding.lock_tx_hash,
        "idempotent": idempotent}


def record_lock_broadcast(task_id, tx_hash):
    """Persist the wallet-returned hash before waiting for confirmations."""
    tx_hash = hex32(tx_hash)
    try:
        task = db.session.get(HelpRequest, task_id)
        require(task is not None, "Task not found", 404)
        binding = EscrowBinding.query.filter_by(task_id=task_id).first()
        require(binding is not None and binding.requester_id == current_user.id,
                "Only the requester may record this lock transaction", 403)
        require(binding.lock_state in ("prepared", "broadcast"), "Lock intent is not active")
        if binding.lock_tx_hash:
            require(binding.lock_tx_hash == tx_hash, "A different lock transaction hash is already recorded; manual reconciliation required")
            return _lock_intent_payload(binding, idempotent=True)
        result = db.session.execute(update(EscrowBinding).where(
            EscrowBinding.id == binding.id, EscrowBinding.lock_state == "prepared",
            EscrowBinding.lock_tx_hash.is_(None)
        ).values(lock_tx_hash=tx_hash, lock_state="broadcast"))
        if result.rowcount != 1:
            db.session.expire_all()
            binding = EscrowBinding.query.filter_by(task_id=task_id).first()
            require(binding is not None and binding.lock_state == "broadcast"
                    and binding.lock_tx_hash == tx_hash,
                    "Lock intent changed concurrently; manual reconciliation required")
            db.session.rollback()
            return _lock_intent_payload(binding, idempotent=True)
        db.session.expire(binding)
        binding = db.session.get(EscrowBinding, binding.id)
        db.session.commit()
        return _lock_intent_payload(binding, idempotent=False)
    except EvidenceError:
        db.session.rollback()
        raise
    except Exception:
        db.session.rollback()
        raise


def proof(w3, contract, chain, address, key, action, tx_hash):
    receipt = w3.eth.get_transaction_receipt(tx_hash)
    tx = w3.eth.get_transaction(tx_hash)
    require(int(receipt["status"]) == 1, "Transaction did not succeed")
    require(hex32(receipt["transactionHash"]) == tx_hash and hex32(tx["hash"]) == tx_hash, "Transaction identity mismatch")
    require(checksum(tx["to"]) == address and checksum(receipt["to"]) == address, "Receipt targets another contract")
    require(int(tx.get("chainId", chain)) == chain, "Transaction chain mismatch")
    height = int(receipt["blockNumber"])
    block_hash = hex32(receipt["blockHash"])
    block = w3.eth.get_block(height)
    require(hex32(block["hash"]) == block_hash, "Receipt is not canonical; reconciliation required")
    confirmations = max(2, int(current_app.config.get("ESCROW_MIN_CONFIRMATIONS", 2)))
    require(int(w3.eth.block_number) - height + 1 >= confirmations, "Receipt needs more confirmations")
    event_name = {"lock": "EscrowCreated", "release": "EscrowReleased", "dispute": "DisputeRaised", "resolve": "DisputeResolved", "timeout":"EscrowTimedOut"}[action]
    decoded = getattr(contract.events, event_name)().process_receipt(receipt, errors=DISCARD)
    matches = [log for log in decoded if checksum(log["address"]) == address
        and int(log["args"].get("escrowId", log["args"].get("taskId", -1))) == key]
    require(len(matches) == 1, "Exactly one matching contract event required")
    log = matches[0]
    require(hex32(log["transactionHash"]) == tx_hash and hex32(log["blockHash"]) == block_hash
        and int(log["blockNumber"]) == height and not log.get("removed", False), "Event provenance mismatch")
    state = contract.functions.getEscrow(key).call(block_identifier=height)
    expected = {"lock": 1, "release": 2, "dispute": 3, "resolve": 4, "timeout":5}[action]
    require(int(state[3]) == expected, "Event/block state mismatch; reconcile missing transitions first")
    terms = contract.functions.getEscrowTerms(key).call(block_identifier=height)
    require(len(terms)==3 and 0 <= int(terms[0]) <= 1000, "Invalid frozen escrow fee")
    require(int(terms[1]) == int(state[4]) + 7*86400, "Invalid frozen lock deadline")
    if action in ("dispute", "resolve"):
        require(int(terms[2]) > int(state[4]), "Missing frozen dispute deadline")
    return {"receipt": receipt, "tx": tx, "args": log["args"], "log_index": int(log["logIndex"]),
        "block": height, "block_hash": block_hash, "state": state, "terms":terms, "block_timestamp":block.get("timestamp")}


def sync(data):
    action, task_id = data.get("action"), data.get("task_id")
    if not task_id or not action:
        return {"error": "task_id and action required"}, 400
    task = db.session.get(HelpRequest, task_id) if isinstance(task_id, int) and not isinstance(task_id, bool) else None
    if task is None:
        return {"error": "task not found"}, 404
    try:
        require(action in ("lock", "release", "dispute", "resolve", "timeout"), "Unknown action", 400)
        require(not task.is_volunteer and task.price and task.price > 0, "Paid tasks only", 400)
        require(not (current_user.is_blacklisted and action in ("lock", "dispute")), "Blacklisted account", 403)
        binding = EscrowBinding.query.filter_by(task_id=task.id).first()
        if action in ("lock", "release"):
            require(current_user.id == task.user_id, "Only requester can sync this action", 403)
        else:
            require(binding is not None, "No verified lock binding; manual reconciliation required")
            require(current_user.id in (binding.requester_id, binding.helper_id)
                or (action in ("resolve","timeout") and (current_user.user_type == "admin" or current_user.reputation_score >= 80)), "Not authorized to sync this task", 403)
        tx_hash = hex32(data.get("tx_hash", ""))
        require(binding is not None, "No frozen lock intent; prepare the task before broadcasting a lock")
        if action == "lock" and binding.lock_state == "confirmed":
            event = EscrowSyncEvent.query.filter_by(chain_id=binding.chain_id,
                contract_address=binding.contract_address, tx_hash=tx_hash, action="lock").first()
            require(event is not None and event.binding_id == binding.id,
                    "A confirmed binding accepts only its previously verified lock transaction")
            return {"success": True, "new_status": task.status, "idempotent": True}, 200
        if action == "lock":
            require(binding.lock_state == "broadcast" and binding.lock_tx_hash == tx_hash,
                    "Lock hash must be durably recorded before chain verification")
            require(data.get("offer_id") == binding.offer_id,
                    "Lock transaction must use the frozen selected offer")
        else:
            require(binding.lock_state == "confirmed", "Lock is not yet verified; manual reconciliation required")
        requester, helper, amount = binding.requester_address, binding.helper_address, int(binding.amount_wei)
        offer = db.session.get(HelpOffer, binding.offer_id)
        require(offer and offer.request_id == task.id and offer.helper_id == binding.helper_id
            and task.user_id == binding.requester_id, "Stored task/offer identity changed")
        w3, contract, chain, address = connection()
        key = escrow_key(chain, address, requester, task.id)
        if binding:
            require(binding.chain_id == chain and binding.contract_address == address
                and binding.escrow_key == str(key), "Stored escrow domain/key mismatch")
        checked = proof(w3, contract, chain, address, key, action, tx_hash)
        state, args, tx = checked["state"], checked["args"], checked["tx"]
        require(checksum(state[0]) == requester and checksum(state[1]) == helper and int(state[2]) == amount,
            "Escrow parties or amount differ from the verified task binding")
        sender = checksum(tx["from"])
        outcome, payout = None, None
        if action == "lock":
            require(checksum(args["requester"]) == requester and checksum(args["helper"]) == helper
                and int(args["amount"]) == amount and int(args["taskId"]) == task.id
                and sender == requester and int(tx["value"]) == amount, "Lock event differs from selected task/offer")
        elif action == "release":
            require(sender == requester and checksum(args["helper"]) == helper, "Release party mismatch")
            outcome, payout = "helper", int(args["amount"])
        elif action == "dispute":
            require(sender in (requester, helper) and checksum(args["raisedBy"]) == sender, "Dispute party mismatch")
        elif action == "resolve":
            choice = int(args["outcome"])
            require(choice in (1, 2), "Invalid settlement event outcome")
            require(int(contract.functions.settlementOutcomes(key).call(block_identifier=checked["block"])) == choice,
                "Settlement event differs from executed outcome")
            outcome, payout = ("helper" if choice == 1 else "requester"), int(args["payoutAmount"])
        else:
            require(checksum(args['requester'])==requester, "Timeout recipient differs from frozen requester")
            disputed_timeout = bool(args['disputed'])
            deadline = int(checked['terms'][2 if disputed_timeout else 1])
            require(deadline > 0 and int(args['deadline'])==deadline, "Timeout deadline mismatch")
            require(checked['block_timestamp'] is not None and int(checked['block_timestamp'])>=deadline, "Timeout not reached in canonical block")
            require(int(contract.functions.settlementOutcomes(key).call(block_identifier=checked['block']))==2, "Timeout outcome must refund requester")
            outcome,payout='requester',int(args['payoutAmount'])
        if payout is not None:
            expected_payout = amount if action=='timeout' else amount-amount*int(checked['terms'][0])//10000
            require(payout == expected_payout and payout > 0, "Payout differs from frozen fee/timeout rules")
        old_status, old_price = task.status, task.price
        identity = dict(chain_id=chain, contract_address=address, tx_hash=tx_hash, log_index=checked["log_index"])

        def already_applied():
            event = EscrowSyncEvent.query.filter_by(**identity).first()
            b = EscrowBinding.query.filter_by(task_id=task.id).first()
            return event is not None and b is not None and event.binding_id == b.id and event.action == action

        if already_applied():
            return {"success": True, "new_status": task.status, "idempotent": True}, 200
        # First write acquires a database row lock before rechecking mutable inputs.
        guard = db.session.execute(update(HelpRequest).where(HelpRequest.id == task.id,
            HelpRequest.status == old_status, HelpRequest.price == old_price).values(status=HelpRequest.status))
        if guard.rowcount != 1:
            db.session.rollback()
            require(already_applied(), "Concurrent task update; retry after refresh")
            return {"success": True, "idempotent": True}, 200
        db.session.expire_all()
        task = db.session.get(HelpRequest, task_id)
        binding = EscrowBinding.query.filter_by(task_id=task.id).first()
        offer = db.session.get(HelpOffer, offer.id)
        if already_applied():
            db.session.rollback()
            return {"success": True, "new_status": task.status, "idempotent": True}, 200
        if action == "lock":
            require(binding is not None and binding.lock_state == "broadcast"
                    and binding.lock_tx_hash == tx_hash and task.status == "open"
                    and offer.status == "pending", "Frozen lock intent or selected offer changed")
            require(Payment.query.filter_by(request_id=task.id).count() == 0 and binding.payment_id is None,
                    "Legacy payment exists; manual reconciliation required")
            binding.lock_state, binding.chain_status = "confirmed", 1
            HelpOffer.query.filter_by(request_id=task.id, status="pending").filter(HelpOffer.id != offer.id).update({"status": "rejected"})
            offer.status, task.status = "accepted", "in_progress"
        else:
            expected_chain = (3 if disputed_timeout else 1) if action=='timeout' else (3 if action=='resolve' else 1)
            require(binding and binding.lock_state == "confirmed" and binding.chain_status == expected_chain,
                    "Illegal or stale escrow transition")
            require(offer.status == "accepted" and task.status == ("disputed" if expected_chain==3 else "in_progress"), "Local task/offer state needs reconciliation")
            if action == "dispute":
                task.status, binding.chain_status = "disputed", 3
            else:
                require(Payment.query.filter_by(request_id=task.id).count() == 0 and binding.payment_id is None, "Unbound/duplicate payment exists; reconcile first")
                recipient = helper if outcome == "helper" else requester
                payment = Payment(request_id=task.id, helper_id=binding.helper_id, requester_id=binding.requester_id,
                    recipient_address=recipient, amount=float(Decimal(payout) / Decimal(10**18)),
                    tx_hash=tx_hash, status="paid" if outcome == "helper" else "refunded", paid_at=datetime.now(timezone.utc))
                db.session.add(payment); db.session.flush()
                binding.payment_id, binding.chain_status = payment.id, {"release":2,"resolve":4,"timeout":5}[action]
                task.status, offer.status = ("completed", "completed") if outcome == "helper" else ("cancelled", "rejected")
        db.session.add(EscrowSyncEvent(binding_id=binding.id, **identity, block_number=checked["block"],
            block_hash=checked["block_hash"], action=action, outcome=outcome,
            payout_wei=str(payout) if payout is not None else None))
        stage_statement("escrow_" + action, {"task_id": task.id, "binding_id": binding.id, "escrow_key": str(key),
            "tx_hash": tx_hash, "block_hash": checked["block_hash"], "log_index": checked["log_index"],
            "outcome": outcome, "payout_wei": str(payout) if payout is not None else None}, current_user.id)
        for uid in {binding.requester_id, binding.helper_id}:
            notify(uid, "escrow_" + action, f"任务 #{task.id} 的托管凭证已核验：{action}。", url_for("features.request_detail", request_id=task.id))
        if action == "dispute":
            notify_gold_holders(task.id, task.title, exclude_user_id=current_user.id)
        db.session.commit()
        return {"success": True, "new_status": task.status, "idempotent": False}, 200
    except EvidenceError as error:
        db.session.rollback()
        return {"error": error.message}, error.status
    except IntegrityError:
        db.session.rollback()
        return {"error": "Concurrent escrow update; refresh and retry"}, 409
    except Exception:
        db.session.rollback()
        return {"error": "Escrow proof could not be verified or committed"}, 503
