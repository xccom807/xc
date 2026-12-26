"""
merkle_service.py — Merkle Tree 生成与 Proof 查询服务

功能：
  1. 从数据库拉取所有信誉分 >= 20 且已绑定钱包的用户
  2. 构建 (address, score) 的 Merkle Tree
  3. 生成 root hash（管理员上链用）
  4. 为单个用户生成 Merkle Proof（前端 Mint SBT 用）

Leaf 编码规则（与 Solidity 合约完全一致）：
  leaf = keccak256(abi.encodePacked(address, uint64(score)))

依赖：web3 (用 solidityKeccak)
"""

from __future__ import annotations

import json
import math
import os
from typing import Optional

from web3 import Web3


# ─── Leaf 编码 ────────────────────────────────────────────

def _encode_leaf(address: str, score: int) -> bytes:
    """
    编码与 Solidity 的 keccak256(abi.encodePacked(address, uint64(score))) 完全一致。
    """
    return Web3.solidity_keccak(
        ["address", "uint64"],
        [Web3.to_checksum_address(address), score],
    )


def _hash_pair(a: bytes, b: bytes) -> bytes:
    """
    对两个节点排序后哈希（与 OpenZeppelin MerkleProof 库一致）。
    排序保证了 proof 验证的顺序无关性。
    """
    if a <= b:
        return Web3.solidity_keccak(["bytes32", "bytes32"], [a, b])
    else:
        return Web3.solidity_keccak(["bytes32", "bytes32"], [b, a])


# ─── Merkle Tree 类 ──────────────────────────────────────

class MerkleTree:
    """
    完整的二叉 Merkle Tree 实现。
    支持任意数量的叶子节点（不足 2^n 时自动补齐）。
    """

    def __init__(self, leaves: list[bytes]):
        """
        :param leaves: 已编码的叶子哈希列表
        """
        if not leaves:
            raise ValueError("MerkleTree: leaves cannot be empty")

        self._leaves = sorted(leaves)  # 排序保证确定性
        self._layers: list[list[bytes]] = [self._leaves]
        self._build()

    def _build(self):
        """自底向上构建所有层。"""
        current = self._layers[0]
        while len(current) > 1:
            next_layer = []
            for i in range(0, len(current), 2):
                if i + 1 < len(current):
                    next_layer.append(_hash_pair(current[i], current[i + 1]))
                else:
                    # 奇数个节点：最后一个提升到上层
                    next_layer.append(current[i])
            self._layers.append(next_layer)
            current = next_layer

    @property
    def root(self) -> bytes:
        """返回 Merkle Root（bytes32）。"""
        return self._layers[-1][0]

    @property
    def root_hex(self) -> str:
        """返回 0x 前缀的十六进制 root。"""
        return "0x" + self.root.hex()

    def get_proof(self, leaf: bytes) -> list[bytes]:
        """
        获取指定叶子的 Merkle Proof。
        :return: bytes32[] proof 数组
        :raises ValueError: 叶子不在树中
        """
        if leaf not in self._leaves:
            raise ValueError("MerkleTree: leaf not found in tree")

        idx = self._leaves.index(leaf)
        proof = []

        for layer in self._layers[:-1]:  # 遍历除 root 层之外的所有层
            pair_idx = idx ^ 1  # 兄弟节点索引
            if pair_idx < len(layer):
                proof.append(layer[pair_idx])
            idx //= 2

        return proof

    def get_proof_hex(self, leaf: bytes) -> list[str]:
        """返回 0x 前缀十六进制格式的 proof 数组。"""
        return ["0x" + p.hex() for p in self.get_proof(leaf)]

    @property
    def leaf_count(self) -> int:
        return len(self._leaves)


# ─── 高级接口：从数据库生成 Tree ────────────────────────

def build_merkle_tree_from_db(app) -> tuple[Optional[MerkleTree], list[dict]]:
    """
    从 Flask app 上下文中读取数据库，构建 Merkle Tree。

    :param app: Flask application instance
    :return: (MerkleTree 实例或 None, 合格用户列表)

    合格用户条件：
      - reputation_score >= 20 (bronzeThreshold)
      - 已绑定钱包 (wallet_link 存在且有 address)
      - 非管理员
      - 未被拉黑
    """
    from models import User, WalletLink

    with app.app_context():
        eligible = (
            User.query
            .join(WalletLink, User.id == WalletLink.user_id)
            .filter(
                User.reputation_score >= 20,
                User.user_type != "admin",
                User.is_blacklisted == False,  # noqa: E712
                User.disabled_at.is_(None),
                WalletLink.verified_at.isnot(None),
            )
            .all()
        )

        if not eligible:
            return None, []

        entries = []
        leaves = []
        seen = set()
        for user in eligible:
            wallet = user.wallet_link
            if not wallet or not wallet.address:
                continue
            addr = Web3.to_checksum_address(wallet.address)
            if addr.lower() in seen:
                raise ValueError("Ambiguous verified wallet ownership")
            seen.add(addr.lower())
            score = int(user.reputation_score)
            leaf = _encode_leaf(addr, score)
            entries.append({
                "user_id": user.id,
                "username": user.username,
                "address": addr,
                "score": score,
                "leaf_hex": "0x" + leaf.hex(),
            })
            leaves.append(leaf)

        if not leaves:
            return None, []

        tree = MerkleTree(leaves)
        return tree, entries


def get_user_proof(app, user_id: int) -> Optional[dict]:
    """
    为指定用户生成 Merkle Proof。

    :return: {
        "address": "0x...",
        "score": 42,
        "proof": ["0x...", "0x...", ...],
        "leaf": "0x...",
        "root": "0x..."
    } 或 None（用户不合格）
    """
    from snapshot_service import confirmed_user_proof
    with app.app_context():
        return confirmed_user_proof(user_id)


def update_merkle_root_onchain(app) -> dict:
    """Platform-key broadcasting is closed, including the former bypass path."""
    from web3_service import SERVER_SIGNING_DISABLED
    return {"success": False, "error": SERVER_SIGNING_DISABLED, "eligible_count": 0}
