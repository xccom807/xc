"""Versioned members and receipt-only publication verification. No signing/sending."""
import json
from pathlib import Path
from flask import current_app
from web3 import Web3
from web3.logs import DISCARD
from extensions import db
from models import MerkleSnapshot, User
from blockchain_service import stage_statement
from escrow_service import checksum, hex32, EvidenceError, require


def sbt_connection():
    from web3_service import get_web3
    address = current_app.config.get("SBT_CONTRACT_ADDRESS", "")
    require(Web3.is_address(address), "SBT V3 is not configured", 503)
    w3 = get_web3()
    require(w3 is not None and w3.is_connected(), "SBT verification unavailable", 503)
    require(int(w3.eth.chain_id) == int(current_app.config["ETH_CHAIN_ID"]), "Wrong SBT chain")
    abi = json.loads((Path(__file__).parent / "contracts/abi/ReputationSBTV3.json").read_text(encoding="utf-8"))
    contract = w3.eth.contract(address=checksum(address), abi=abi)
    require(int(contract.functions.protocolVersion().call()) == 3, "SBT V3 required")
    return w3, contract


def prepare_snapshot(admin_id):
    from merkle_service import build_merkle_tree_from_db
    address = current_app.config.get("SBT_CONTRACT_ADDRESS", "")
    require(Web3.is_address(address), "SBT V3 is not configured", 503)
    tree, entries = build_merkle_tree_from_db(current_app._get_current_object())
    require(tree is not None, "No eligible verified members", 400)
    snapshot = MerkleSnapshot(root=tree.root_hex, members=entries, chain_id=int(current_app.config["ETH_CHAIN_ID"]),
        contract_address=checksum(address), status="draft")
    db.session.add(snapshot);db.session.flush()
    stage_statement("merkle_snapshot_prepared", {"snapshot_id":snapshot.id,"root":snapshot.root,"member_count":len(entries)}, admin_id)
    db.session.commit()
    return snapshot


def snapshot_tree(snapshot):
    from merkle_service import MerkleTree, _encode_leaf
    leaves = [_encode_leaf(entry["address"], entry["score"]) for entry in snapshot.members]
    require(len(set(leaves)) == len(leaves), "Duplicate snapshot members")
    tree = MerkleTree(leaves)
    require(tree.root_hex.lower() == snapshot.root.lower(), "Snapshot members/root mismatch")
    return tree


def verify_publication(snapshot_id, tx_hash, admin_id, wait=True):
    snapshot = db.session.get(MerkleSnapshot, snapshot_id)
    if snapshot is None:
        return {"success":False,"status":"not_found","error":"Snapshot not found"}
    if snapshot.status == "confirmed":
        if str(tx_hash).lower() == snapshot.tx_hash:
            return {"success":True,"status":"confirmed","snapshot_id":snapshot.id,"historical":True}
        return {"success":False,"status":"conflict","error":"Confirmed snapshot is immutable"}
    status, error = "unknown", None
    try:
        tx_hash = hex32(tx_hash)
        snapshot_tree(snapshot)
        require(snapshot.chain_id == int(current_app.config["ETH_CHAIN_ID"])
            and snapshot.contract_address.lower() == current_app.config.get("SBT_CONTRACT_ADDRESS", "").lower(), "Snapshot domain mismatch")
        snapshot.tx_hash = tx_hash
        if not wait:
            status = "pending"
        else:
            w3, contract = sbt_connection()
            receipt = w3.eth.get_transaction_receipt(tx_hash)
            tx = w3.eth.get_transaction(tx_hash)
            require(hex32(receipt["transactionHash"]) == tx_hash and hex32(tx["hash"]) == tx_hash, "Transaction identity mismatch")
            require(checksum(receipt["to"]) == snapshot.contract_address and checksum(tx["to"]) == snapshot.contract_address, "Wrong publishing contract")
            height = int(receipt["blockNumber"])
            block_hash = hex32(receipt["blockHash"])
            require(hex32(w3.eth.get_block(height)["hash"]) == block_hash, "Noncanonical publication")
            snapshot.block_number, snapshot.block_hash = height, block_hash
            if int(receipt["status"]) != 1:
                status = "reverted"
            elif int(w3.eth.block_number) - height + 1 < 2:
                status = "pending"
            else:
                logs = contract.events.MerkleRootUpdated().process_receipt(receipt, errors=DISCARD)
                matches = [log for log in logs if checksum(log["address"]) == snapshot.contract_address
                    and hex32(log["args"]["newRoot"]) == snapshot.root.lower()
                    and hex32(log["transactionHash"]) == tx_hash
                    and hex32(log["blockHash"]) == block_hash and not log.get("removed",False)]
                require(len(matches) == 1, "Matching root event required")
                require(hex32(contract.functions.merkleRoot().call(block_identifier=height)) == snapshot.root.lower(), "Published block root mismatch")
                version = int(contract.functions.rootVersion().call(block_identifier=height))
                versions = contract.events.RootVersionPublished().process_receipt(receipt, errors=DISCARD)
                versions = [log for log in versions if checksum(log['address']) == snapshot.contract_address
                    and hex32(log['args']['root']) == snapshot.root.lower() and int(log['args']['version']) == version
                    and hex32(log['transactionHash']) == tx_hash and hex32(log['blockHash']) == block_hash
                    and int(log['blockNumber']) == height and not log.get('removed', False)]
                require(version > 0 and len(versions) == 1, "Matching root version event required")
                status = "confirmed" if (hex32(contract.functions.merkleRoot().call()) == snapshot.root.lower()
                    and int(contract.functions.rootVersion().call()) == version) else "superseded"
    except EvidenceError as exception:
        error = exception.message
    except Exception:
        error = "Publication receipt unavailable or invalid; no confirmation recorded"
    try:
        snapshot.status = status
        stage_statement("merkle_publication_" + status, {"snapshot_id":snapshot.id,"root":snapshot.root,"tx_hash":snapshot.tx_hash}, admin_id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        return {"success":False,"status":"conflict","error":"Publication could not be committed"}
    return {"success":status == "confirmed","status":status,"snapshot_id":snapshot.id,"error":error}


def confirmed_user_proof(user_id):
    from merkle_service import _encode_leaf
    try:
        user = db.session.get(User, user_id)
        wallet = user.wallet_link if user else None
        if not user or not user.is_active or user.is_blacklisted or user.user_type == "admin" or user.reputation_score < 20 or not wallet or not wallet.verified_at:
            return None
        w3, contract = sbt_connection()
        actual_root = hex32(contract.functions.merkleRoot().call())
        actual_version = int(contract.functions.rootVersion().call())
        if actual_version <= int(contract.functions.revokedAtRootVersion(wallet.address).call()):
            return None
        snapshot = MerkleSnapshot.query.filter_by(status="confirmed", root=actual_root,
            chain_id=int(current_app.config["ETH_CHAIN_ID"]),contract_address=checksum(current_app.config["SBT_CONTRACT_ADDRESS"])).order_by(MerkleSnapshot.block_number.desc(),MerkleSnapshot.id.desc()).first()
        if snapshot is None:
            return None
        # Equal root hashes at different publications do not authorize an old snapshot.
        if (hex32(w3.eth.get_block(snapshot.block_number)['hash']) != snapshot.block_hash
                or int(contract.functions.rootVersion().call(block_identifier=snapshot.block_number)) != actual_version):
            return None
        member = next((m for m in snapshot.members if m["user_id"] == user_id and m["address"].lower() == wallet.address.lower()),None)
        # A changed score/address needs a new published snapshot, never a live-tree proof.
        if not member or member["score"] != int(user.reputation_score):
            return None
        tree = snapshot_tree(snapshot)
        leaf = _encode_leaf(member["address"],member["score"])
        return {"snapshot_id":snapshot.id,"address":member["address"],"score":member["score"],"proof":tree.get_proof_hex(leaf),
            "leaf":"0x"+leaf.hex(),"root":snapshot.root,"root_version":str(actual_version),"status":"confirmed","chain_id":snapshot.chain_id,"contract_address":snapshot.contract_address}
    except Exception:
        return None
