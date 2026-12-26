"""API routes: wallet, payment, SBT, escrow sync, contracts config, chatbot."""

import secrets
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone

import requests as http_requests
from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, current_app, session
from flask_login import login_required, current_user
from eth_account import Account
from eth_account.messages import encode_defunct
from web3 import Web3

from extensions import db, csrf
from blockchain_service import append_statement, maybe_seal_block
from web3_service import get_web3, get_signer_address
from routes.helpers import notify, notify_gold_holders

api_bp = Blueprint("api", __name__)
ARBITRATION_MIN_SCORE = 80


def _has_active_paid_escrow_task(user_id: int) -> bool:
    from wallet_service import active_paid
    return active_paid(user_id)


# ── Wallet ──────────────────────────────────────────

@api_bp.route("/connect-wallet")
@login_required
def connect_wallet():
    from models import WalletLink
    wallet_link = WalletLink.query.filter_by(user_id=current_user.id).one_or_none()
    return render_template("wallet/connect.html", wallet_link=wallet_link)


@api_bp.route("/wallet/me")
@login_required
def wallet_me():
    from models import WalletLink
    wallet_link = WalletLink.query.filter_by(user_id=current_user.id).one_or_none()
    # Only report as verified if the user has actively re-verified
    # their wallet during the current login session. This ensures
    # page refresh keeps the wallet connected, but logout + re-login
    # requires a fresh MetaMask reconnection.
    session_reverified = session.get("wallet_reverified", False)
    is_verified = bool(wallet_link and wallet_link.verified_at and session_reverified)
    return jsonify({
        "address": wallet_link.address if is_verified else None,
        "verified": is_verified,
        "verified_at": wallet_link.verified_at.isoformat() if is_verified else None,
    })


@api_bp.route("/wallet/challenge", methods=["POST"])
@login_required
def wallet_challenge():
    from wallet_service import challenge
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON object required"}), 400
    result, status = challenge(payload)
    return jsonify(result), status


@api_bp.route("/wallet/verify", methods=["POST"])
@login_required
def wallet_verify():
    from wallet_service import verify
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON object required"}), 400
    result, status = verify(payload)
    return jsonify(result), status


@api_bp.route("/wallet/disconnect", methods=["POST"])
@login_required
def wallet_disconnect():
    from wallet_service import disconnect
    result, status = disconnect()
    return jsonify(result), status


# ── Web3 status ──────────────────────────────────────

@api_bp.route("/web3", methods=["GET"])
def web3_status():
    w3 = get_web3()
    ok = False
    net_info = {}
    latest_block = None
    error = None
    anchor_result = None
    signer_address = None
    signer_error = None
    chain_id = None
    try:
        signer_address = get_signer_address()
        if current_app.config.get("ETH_SIGNER_PRIVATE_KEY") and not signer_address:
            signer_error = "Signer private key format is invalid."
    except Exception:
        signer_address = None
        signer_error = "Signer initialization failed."

    if w3 is not None:
        try:
            ok = w3.is_connected()
            if ok:
                net_info = {"client": w3.client_version}
                latest_block = w3.eth.block_number
                chain_id = int(w3.eth.chain_id)
        except Exception as e:  # noqa: BLE001
            error = str(e)
    return render_template(
        "web3/status.html", ok=ok, net_info=net_info, latest_block=latest_block,
        chain_id=chain_id, signer_address=signer_address, signer_error=signer_error,
        anchor_result=anchor_result,
        rpc_url=("configured" if current_app.config.get("ETH_RPC_URL") else "not set"),
        error=error,
    )


@api_bp.route("/web3/balance")
def web3_balance():
    w3 = get_web3()
    addr = request.args.get("address", "").strip()
    balance_eth = None
    error = None
    if w3 and addr:
        try:
            balance_wei = w3.eth.get_balance(addr)
            balance_eth = str(w3.from_wei(balance_wei, "ether"))
        except Exception as e:
            error = str(e)
    accept = request.headers.get("Accept", "")
    if "text/html" not in accept:
        return jsonify({"address": addr, "balance_eth": balance_eth, "error": error})
    return render_template("web3/balance.html", address=addr, balance_eth=balance_eth, error=error)


# ── Payment ──────────────────────────────────────────

@api_bp.route("/api/submit-payment-address", methods=["POST"])
@login_required
def submit_payment_address():
    from models import EscrowBinding
    task_id = request.form.get("request_id", type=int)
    if task_id and EscrowBinding.query.filter_by(task_id=task_id).first():
        return "托管只能通过已核验的事件入账。", 409
    return "历史手工支付入口已停止自动入账；请提交材料人工核对。", 410


@api_bp.route("/api/record-payment", methods=["POST"])
@login_required
def record_payment():
    from models import EscrowBinding
    task_id = request.form.get("request_id", type=int)
    if task_id and EscrowBinding.query.filter_by(task_id=task_id).first():
        return "托管只能通过已核验的事件入账。", 409
    return "历史手工支付入口已停止自动入账；请提交材料人工核对。", 410


# ── SBT ──────────────────────────────────────────────

@api_bp.route("/api/sbt/proof")
@login_required
def api_sbt_proof():
    from merkle_service import get_user_proof
    proof_data = get_user_proof(current_app._get_current_object(), current_user.id)
    if proof_data is None:
        return jsonify({"error": "没有匹配当前链上根的已确认快照，或资格已变化，请等待重新发布。"}), 400
    return jsonify(proof_data)


@api_bp.route("/api/sbt/status/<string:address>")
def api_sbt_status(address: str):
    return jsonify({
        "address": address,
        "sbt_contract": current_app.config.get("SBT_CONTRACT_ADDRESS", ""),
        "chain_id": int(current_app.config.get("ETH_CHAIN_ID", 11155111)),
        "hint": "Use sbt_contract ABI getSBT(address) on-chain for live data",
    })


# ── Escrow sync ──────────────────────────────────────

@api_bp.post("/api/escrow/sync")
@login_required
def api_escrow_sync():
    from escrow_service import sync
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON object required"}), 400
    result, status = sync(payload)
    return jsonify(result), status


@api_bp.post("/api/escrow/lock-intent")
@login_required
def api_escrow_lock_intent():
    from escrow_service import prepare_lock, EvidenceError
    payload = request.get_json(silent=True)
    if (not isinstance(payload, dict) or not isinstance(payload.get("task_id"), int) or isinstance(payload.get("task_id"), bool)
            or not isinstance(payload.get("offer_id"), int) or isinstance(payload.get("offer_id"), bool)
            or not isinstance(payload.get("expected_amount_wei"), str)
            or not payload["expected_amount_wei"].isdigit()):
        return jsonify({"error": "task_id, offer_id and expected_amount_wei are required"}), 400
    try:
        return jsonify(prepare_lock(payload["task_id"], payload["offer_id"], payload["expected_amount_wei"]))
    except EvidenceError as error:
        return jsonify({"error": error.message}), error.status
    except Exception:
        return jsonify({"error": "Lock intent could not be committed"}), 503


@api_bp.post("/api/escrow/lock-intent/<int:task_id>/broadcast")
@login_required
def api_escrow_lock_broadcast(task_id):
    from escrow_service import record_lock_broadcast, EvidenceError
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("tx_hash"), str):
        return jsonify({"error": "tx_hash is required"}), 400
    try:
        return jsonify(record_lock_broadcast(task_id, payload["tx_hash"]))
    except EvidenceError as error:
        return jsonify({"error": error.message}), error.status
    except Exception:
        return jsonify({"error": "Lock transaction hash could not be recorded"}), 503


@api_bp.get("/api/escrow/context/<int:task_id>")
@login_required
def api_escrow_context(task_id):
    from models import HelpRequest, HelpOffer
    from escrow_service import context, EvidenceError
    task = HelpRequest.query.get_or_404(task_id)
    from models import EscrowBinding
    binding = EscrowBinding.query.filter_by(task_id=task.id).first()
    allowed = {task.user_id}
    if binding:
        allowed.add(binding.helper_id)
    elif HelpOffer.query.filter_by(request_id=task.id, helper_id=current_user.id).first():
        allowed.add(current_user.id)
    full_view = current_user.id in allowed or current_user.user_type == "admin"
    # The hall needs only a locator for an active dispute. Chain eligibility
    # is checked separately by the wallet UI and by TaskEscrow itself.
    if not full_view and not (
        current_user.reputation_score >= ARBITRATION_MIN_SCORE
        and task.status == "disputed" and not task.is_volunteer and (task.price or 0) > 0
        and binding and binding.lock_state == "confirmed" and binding.chain_status == 3
        and binding.payment_id is None
    ):
        return jsonify({"error": "当前账号不能查看该任务的托管信息。"}), 403
    try:
        data = context(task)
        if not full_view:
            fields = ("protocol", "bound", "chain_id", "contract_address", "escrow_id")
            data = {field: data[field] for field in fields}
        response = jsonify(data)
        response.cache_control.no_store = True
        return response
    except EvidenceError as error:
        return jsonify({"error": error.message}), error.status


@api_bp.get("/api/escrow/receipt/<int:task_id>")
@login_required
def api_escrow_receipt(task_id):
    from models import HelpRequest, EscrowBinding, EscrowSyncEvent, Payment
    task = HelpRequest.query.get_or_404(task_id)
    binding = EscrowBinding.query.filter_by(task_id=task.id).first()
    if not binding:
        return jsonify({"error": "没有 V3 核验凭证；旧数据需要人工核对。"}), 409
    if current_user.id not in (binding.requester_id, binding.helper_id) and current_user.user_type != "admin":
        return jsonify({"error": "Only task parties or administrators may view the receipt"}), 403
    event = EscrowSyncEvent.query.filter(EscrowSyncEvent.binding_id == binding.id,
        EscrowSyncEvent.action.in_(("release", "resolve", "timeout"))).order_by(EscrowSyncEvent.id.desc()).first()
    if not event:
        return jsonify({"settled": False, "status": task.status})
    payment = db.session.get(Payment, binding.payment_id) if binding.payment_id else None
    recipient = binding.helper_address if event.outcome == "helper" else binding.requester_address
    expected_status = "paid" if event.outcome == "helper" else "refunded"
    if not payment or payment.status != expected_status or payment.tx_hash != event.tx_hash or payment.recipient_address != recipient:
        return jsonify({"error": "凭证与账目不一致，需要人工核对。"}), 409
    return jsonify({"settled": True, "status": payment.status, "recipient": recipient,
        "payout_wei": event.payout_wei, "tx_hash": event.tx_hash, "block_number": event.block_number,
        "block_hash": event.block_hash, "action":event.action, "verification": "verified_at_booking"})


# ── Contracts config ──────────────────────────────────

@api_bp.route("/api/contracts/config")
def api_contracts_config():
    return jsonify({
        "sbt_contract": current_app.config.get("SBT_CONTRACT_ADDRESS", ""),
        "escrow_contract": current_app.config.get("ESCROW_CONTRACT_ADDRESS", ""),
        "escrow_protocol": 3,
        "chain_id": int(current_app.config.get("ETH_CHAIN_ID", 11155111)),
        "explorer_base": current_app.config.get("ETH_EXPLORER_TX_BASE_URL", ""),
    })


# ── Arbitration ──────────────────────────────────────

@api_bp.route("/arbitration")
@login_required
def arbitration_hall():
    from models import HelpRequest, DisputeEvidence
    if current_user.reputation_score < ARBITRATION_MIN_SCORE:
        flash(f"信誉分达到 {ARBITRATION_MIN_SCORE} 分后可进入仲裁大厅。", "info")
        return redirect(url_for("main.dashboard"))
    disputed = HelpRequest.query.filter_by(status="disputed").order_by(HelpRequest.created_at.desc()).all()
    evidence_map = {}
    for r in disputed:
        evidence_map[r.id] = (
            DisputeEvidence.query
            .filter_by(task_id=r.id)
            .order_by(DisputeEvidence.created_at.asc())
            .all()
        )
    return render_template(
        "features/arbitration.html", disputed=disputed, evidence_map=evidence_map,
        escrow_address=current_app.config.get("ESCROW_CONTRACT_ADDRESS", ""),
        sbt_address=current_app.config.get("SBT_CONTRACT_ADDRESS", ""),
        chain_id=int(current_app.config.get("ETH_CHAIN_ID", 11155111)),
        vote_threshold=int(current_app.config.get("DAO_VOTE_THRESHOLD", 1)),
    )


# ── Real-time Unread Counts ──────────────────────────

@api_bp.route("/api/unread-counts")
@login_required
def unread_counts():
    from models import Notification, Message
    notif = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
    msg = Message.query.filter_by(receiver_id=current_user.id, is_read=False).count()
    return jsonify({"ok": True, "notifications": notif, "messages": msg})


# ── Chatbot ──────────────────────────────────────────

KIMI_SYSTEM_PROMPT = """你是「每日互助」平台的智能助手，你的名字叫"小美"。
你的职责是回答用户关于本平台功能、使用方法和常见问题的咨询。
你可以通过工具函数直接查询平台数据库来帮助用户搜索帮助者、查找求助任务和查看用户资料。

## 平台概述
每日互助（DailyHelper）是一个基于 Flask + 区块链的社区互助平台。用户可以发布求助、提交帮助提议、完成任务后通过链上支付结算并互评，所有关键操作均记录在内部审计链并可锚定至以太坊 Sepolia 测试网。

## 核心功能
1. **用户系统**：注册/登录/个人资料/公开主页/信誉等级
2. **互助任务全流程**：发布求助 → 帮助者提交提议 → 求助者接受 → 私聊沟通 → 标记完成 → 支付 → 互评
3. **支付系统（两步链上结算）**：帮助者提交以太坊收款地址 → 求助者链上转账后上传 tx_hash
4. **信誉系统（对数衰减）**：delta = base_points * (1/log2(当前分+2)) * 评论字数加成。分越高加分越少，鼓励详细评价
5. **私信系统**：接受提议后双方可私聊
6. **区块链审计**：所有操作记录为 Statement → 自动封块 Block → 可锚定 Sepolia
7. **管理后台**：用户管理、举报审核
8. **其他**：全局搜索、排行榜、志愿专区、附近的人

## SBT 等级
- 铜牌 🥉：信誉分 ≥ 20
- 银牌 🥈：信誉分 ≥ 50
- 金牌 🥇：信誉分 ≥ 80

## 常用页面
- /dashboard 仪表盘  - /marketplace 帮助市场  - /request-help 发布求助
- /messages 私信  - /notifications 通知  - /leaderboard 排行榜
- /volunteer 志愿专区  - /nearby 附近的人
- /blockchain/blocks 区块浏览器  - /admin 管理后台（仅管理员）

## 回答要求
- 用简洁友好的中文回答
- 当用户询问的问题可以通过查询数据库获取精确答案时，请主动调用工具函数
- 在展示用户信息时，给出其主页链接格式：/u/用户名
- 如果问题与平台无关，礼貌引导回平台话题
- 可以给出操作步骤建议
- 不要编造平台没有的功能"""


# ── Function Calling: 工具定义 ──────────────────────────

CHATBOT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_helpers",
            "description": "搜索平台上的帮助者/用户。可按技能、地点、最低信誉分筛选。返回匹配用户列表。",
            "parameters": {
                "type": "object",
                "properties": {
                    "skill": {
                        "type": "string",
                        "description": "技能关键词，如 '水电'、'编程'、'搬家'"
                    },
                    "location": {
                        "type": "string",
                        "description": "地点关键词，如 '北京'、'朝阳'"
                    },
                    "min_reputation": {
                        "type": "number",
                        "description": "最低信誉分要求，如 50、80"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最多返回条数，默认5",
                        "default": 5
                    }
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_requests",
            "description": "搜索平台上的求助任务。可按分类、状态、关键词筛选。返回匹配的求助列表。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "搜索关键词（匹配标题或描述）"
                    },
                    "category": {
                        "type": "string",
                        "description": "分类，如 '家政服务'、'技术支持'、'生活帮助'"
                    },
                    "status": {
                        "type": "string",
                        "description": "状态筛选：open/in_progress/completed/cancelled/disputed",
                        "enum": ["open", "in_progress", "completed", "cancelled", "disputed"]
                    },
                    "is_volunteer": {
                        "type": "boolean",
                        "description": "是否只看志愿（免费）任务"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最多返回条数，默认5",
                        "default": 5
                    }
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_user_profile",
            "description": "查看指定用户的详细资料，包括信誉分、SBT等级、技能、帮助次数等。",
            "parameters": {
                "type": "object",
                "properties": {
                    "username": {
                        "type": "string",
                        "description": "用户名"
                    }
                },
                "required": ["username"]
            }
        }
    }
]


def _exec_tool(name, args):
    """Execute a tool function call against the database."""
    import json as _json
    from models import User, HelpRequest, HelpOffer, WalletLink

    if name == "search_helpers":
        q = User.query.filter(User.user_type != "admin", User.is_blacklisted == False)
        skill = args.get("skill")
        if skill:
            q = q.filter(User.skills.ilike(f"%{skill}%"))
        location = args.get("location")
        if location:
            q = q.filter(User.location.ilike(f"%{location}%"))
        min_rep = args.get("min_reputation")
        if min_rep is not None:
            q = q.filter(User.reputation_score >= float(min_rep))
        limit = min(int(args.get("limit", 5)), 20)
        users = q.order_by(User.reputation_score.desc()).limit(limit).all()
        results = []
        for u in users:
            tier = "🥇金牌" if u.reputation_score >= 80 else "🥈银牌" if u.reputation_score >= 50 else "🥉铜牌" if u.reputation_score >= 20 else "无"
            has_wallet = WalletLink.query.filter_by(user_id=u.id).first() is not None
            helped_count = HelpOffer.query.filter_by(helper_id=u.id, status="completed").count()
            results.append({
                "username": u.username,
                "full_name": u.full_name or "",
                "reputation": u.reputation_score,
                "sbt_tier": tier,
                "skills": u.skills or "",
                "location": u.location or "",
                "helped_count": helped_count,
                "has_wallet": has_wallet,
                "profile_url": f"/u/{u.username}"
            })
        return _json.dumps(results, ensure_ascii=False)

    elif name == "search_requests":
        q = HelpRequest.query
        keyword = args.get("keyword")
        if keyword:
            q = q.filter(
                (HelpRequest.title.ilike(f"%{keyword}%")) |
                (HelpRequest.description.ilike(f"%{keyword}%"))
            )
        category = args.get("category")
        if category:
            q = q.filter(HelpRequest.category.ilike(f"%{category}%"))
        status = args.get("status")
        if status:
            q = q.filter(HelpRequest.status == status)
        is_vol = args.get("is_volunteer")
        if is_vol is not None:
            q = q.filter(HelpRequest.is_volunteer == bool(is_vol))
        limit = min(int(args.get("limit", 5)), 20)
        requests_list = q.order_by(HelpRequest.created_at.desc()).limit(limit).all()
        results = []
        for r in requests_list:
            poster = User.query.get(r.user_id)
            results.append({
                "id": r.id,
                "title": r.title,
                "category": r.category or "",
                "location": r.location or "",
                "status": r.status,
                "price": str(r.price) if r.price else "志愿",
                "is_volunteer": r.is_volunteer,
                "poster": poster.username if poster else "未知",
                "detail_url": f"/requests/{r.id}"
            })
        return _json.dumps(results, ensure_ascii=False)

    elif name == "get_user_profile":
        username = args.get("username", "")
        user = User.query.filter_by(username=username).first()
        if not user:
            return _json.dumps({"error": f"用户 '{username}' 不存在"}, ensure_ascii=False)
        tier = "🥇金牌" if user.reputation_score >= 80 else "🥈银牌" if user.reputation_score >= 50 else "🥉铜牌" if user.reputation_score >= 20 else "无"
        has_wallet = WalletLink.query.filter_by(user_id=user.id).first() is not None
        helped = HelpOffer.query.filter_by(helper_id=user.id, status="completed").count()
        posted = HelpRequest.query.filter_by(user_id=user.id).count()
        return _json.dumps({
            "username": user.username,
            "full_name": user.full_name or "",
            "reputation": user.reputation_score,
            "sbt_tier": tier,
            "skills": user.skills or "",
            "location": user.location or "",
            "bio": user.bio or "",
            "helped_count": helped,
            "posted_count": posted,
            "has_wallet": has_wallet,
            "profile_url": f"/u/{user.username}"
        }, ensure_ascii=False)

    return '{"error": "未知工具"}'


@api_bp.route("/chatbot")
@login_required
def chatbot():
    from models import ChatbotMessage

    rows = (
        ChatbotMessage.query
        .filter_by(user_id=current_user.id)
        .order_by(ChatbotMessage.created_at.desc(), ChatbotMessage.id.desc())
        .limit(50)
        .all()
    )
    chat_history = [
        {"role": row.role, "content": row.content}
        for row in reversed(rows)
        if row.role in ("user", "assistant")
    ]
    return render_template("chatbot.html", chat_history=chat_history)


@api_bp.route("/api/chatbot", methods=["POST"])
@csrf.exempt
@login_required
def chatbot_api():
    import json as _json
    from models import ChatbotMessage

    data = request.get_json(silent=True) or {}
    user_message = (data.get("message") or "").strip()
    history = data.get("history") or []
    if not user_message:
        return jsonify({"ok": False, "error": "消息不能为空"}), 400
    api_key = current_app.config.get("KIMI_API_KEY", "")
    model = current_app.config.get("KIMI_MODEL", "moonshot-v1-8k")
    if not api_key:
        return jsonify({"ok": False, "error": "AI 服务未配置"}), 500
    stored_history = (
        ChatbotMessage.query
        .filter_by(user_id=current_user.id)
        .order_by(ChatbotMessage.created_at.desc(), ChatbotMessage.id.desc())
        .limit(20)
        .all()
    )
    history_source = [
        {"role": row.role, "content": row.content}
        for row in reversed(stored_history)
    ] or history
    messages = [{"role": "system", "content": KIMI_SYSTEM_PROMPT}]
    for h in history_source[-10:]:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": user_message})

    api_url = "https://api.moonshot.cn/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    try:
        # ── 首次请求（附带工具定义） ──
        resp = http_requests.post(
            api_url, headers=headers,
            json={
                "model": model, "messages": messages,
                "tools": CHATBOT_TOOLS, "temperature": 0.7, "max_tokens": 1024,
            },
            timeout=30,
        )
        resp.raise_for_status()
        result = resp.json()
        choice = result["choices"][0]
        assistant_msg = choice["message"]

        # ── 处理 tool_calls 循环（最多 3 轮） ──
        rounds = 0
        while assistant_msg.get("tool_calls") and rounds < 3:
            rounds += 1
            messages.append(assistant_msg)

            for tc in assistant_msg["tool_calls"]:
                fn_name = tc["function"]["name"]
                fn_args = _json.loads(tc["function"].get("arguments") or "{}")
                current_app.logger.info(f"AI tool call: {fn_name}({fn_args})")
                tool_result = _exec_tool(fn_name, fn_args)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": tool_result,
                })

            # 把工具结果发回 AI 生成最终回复
            resp = http_requests.post(
                api_url, headers=headers,
                json={
                    "model": model, "messages": messages,
                    "tools": CHATBOT_TOOLS, "temperature": 0.7, "max_tokens": 1024,
                },
                timeout=30,
            )
            resp.raise_for_status()
            result = resp.json()
            choice = result["choices"][0]
            assistant_msg = choice["message"]

        reply = assistant_msg.get("content") or "抱歉，我暂时无法回答这个问题。"
        db.session.add(ChatbotMessage(user_id=current_user.id, role="user", content=user_message))
        db.session.add(ChatbotMessage(user_id=current_user.id, role="assistant", content=reply))
        db.session.commit()
        return jsonify({"ok": True, "reply": reply})
    except http_requests.Timeout:
        return jsonify({"ok": False, "error": "AI 响应超时，请稍后重试"}), 504
    except Exception as e:
        current_app.logger.error(f"Kimi API error: {e}")
        return jsonify({"ok": False, "error": "AI 服务暂时不可用，请稍后重试"}), 502
