/**
 * web3-integration.js — DailyHelper 智能合约前端交互
 *
 * 依赖：ethers.js v6 (通过 CDN 引入)
 *
 * 功能：
 *   1. SBT Mint / 升级（个人主页）
 *   2. Escrow 资金锁定（接受提议时）
 *   3. Escrow 释放资金（确认完成时）
 *   4. Escrow 发起仲裁
 */

// ─── 全局配置（由后端 /api/contracts/config 注入）─────────
let CONTRACT_CONFIG = null;

async function loadContractConfig() {
  if (CONTRACT_CONFIG) return CONTRACT_CONFIG;
  try {
    const resp = await fetch("/api/contracts/config");
    CONTRACT_CONFIG = await resp.json();
    return CONTRACT_CONFIG;
  } catch (e) {
    console.error("Failed to load contract config:", e);
    return null;
  }
}

// ─── ABI 精简版 ──────────────────────────────────────────

const SBT_ABI = [
  "function protocolVersion() external pure returns (uint256)",
  "function mintOrUpgradeSBT(uint64 score, bytes32[] calldata proof) external",
  "function getSBT(address account) external view returns (uint256,uint8,uint64,uint64,uint64)",
  "function tierOf(address account) external view returns (uint8)",
  "function merkleRoot() external view returns (bytes32)",
  "function rootVersion() external view returns (uint64)",
  "function revokedAtRootVersion(address account) external view returns (uint64)",
  "function owner() external view returns (address)",
  "function revokeSBT(address holder, bytes32 reasonHash) external",
  "function renounceSBT(bytes32 reasonHash) external",
  "event SBTRevoked(address indexed holder,uint256 indexed tokenId,bytes32 reasonHash,address indexed revokedBy,uint64 rootVersion)"
];

const ESCROW_ABI = [
  "function protocolVersion() external pure returns (uint256)",
  "function sbtContract() external view returns (address)",
  "function feeBasisPoints() external view returns (uint256)",
  "function getEscrowTerms(uint256 key) external view returns (uint256,uint64,uint64)",
  "function claimTimeout(uint256 key) external",
  "function escrowKey(address requester, uint256 taskId) external view returns (uint256)",
  "function settlementOutcomes(uint256 key) external view returns (uint8)",
  "function voteOnDispute(uint256 key, uint8 choice) external",
  "function getVote(uint256 key, address voter) external view returns (uint8)",
  "function createEscrow(uint256 taskId, address helper) external payable",
  "function releaseToHelper(uint256 taskId) external",
  "function raiseDispute(uint256 taskId) external",
  "function getEscrow(uint256 taskId) external view returns (address,address,uint256,uint8,uint64,uint64,uint32,uint32)",
  "event EscrowCreated(uint256 indexed escrowId, address indexed requester, address indexed helper, uint256 amount, uint256 taskId)",
  "event EscrowReleased(uint256 indexed taskId, address indexed helper, uint256 amount)",
  "event DisputeRaised(uint256 indexed taskId, address indexed raisedBy)",
  "event EscrowTimedOut(uint256 indexed taskId,address indexed requester,uint256 payoutAmount,bool disputed,uint64 deadline)"
];

const TIER_NAMES = ["无", "🥉 铜牌", "🥈 银牌", "🥇 金牌"];

// ─── 工具函数 ────────────────────────────────────────────

async function ensureCorrectNetwork(provider) {
  const cfg = await loadContractConfig();
  if (!cfg) throw new Error("无法加载合约配置");
  const network = await provider.getNetwork();
  if (Number(network.chainId) !== cfg.chain_id) {
    try {
      await window.ethereum.request({
        method: "wallet_switchEthereumChain",
        params: [{ chainId: "0x" + cfg.chain_id.toString(16) }],
      });
    } catch (e) {
      throw new Error(`请切换 MetaMask 到 Sepolia 测试网 (Chain ID: ${cfg.chain_id})`);
    }
  }
}

async function getSignerAndContracts() {
  if (!window.ethereum) throw new Error("请安装 MetaMask");
  const provider = new ethers.BrowserProvider(window.ethereum);
  await ensureCorrectNetwork(provider);
  const signer = await provider.getSigner();
  const cfg = await loadContractConfig();

  const contracts = {};
  if (cfg.sbt_contract) {
    contracts.sbt = new ethers.Contract(cfg.sbt_contract, SBT_ABI, signer);
  }
  if (cfg.escrow_contract) {
    contracts.escrow = new ethers.Contract(cfg.escrow_contract, ESCROW_ABI, signer);
    if (Number(await contracts.escrow.protocolVersion()) !== 3) throw new Error("仅支持 V3 托管合约");
  }
  return { signer, contracts, config: cfg };
}

// 通知后端同步状态
async function syncEscrowStatus(taskId, action, txHash, offerId) {
  localStorage.setItem(`dh_pending_escrow_${taskId}`, JSON.stringify({taskId, action, txHash, offerId}));
  const resp = await fetch("/api/escrow/sync", {
    method: "POST",
    headers: window.dailyHelperCSRFHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ task_id: taskId, action: action, tx_hash: txHash, offer_id: offerId }),
  });
  if (!resp.ok) {
    let message = "后端同步 Escrow 状态失败";
    try {
      const data = await resp.json();
      message = data.error || message;
    } catch (e) {
      message = await resp.text();
    }
    localStorage.setItem(`dh_pending_escrow_${taskId}`, JSON.stringify({taskId, action, txHash, offerId}));
    renderPendingEscrowSync(taskId);
    throw new Error(message);
  }
  localStorage.removeItem(`dh_pending_escrow_${taskId}`);
  return await resp.json();
}

async function recordLockBroadcast(taskId, txHash) {
  const resp = await fetch(`/api/escrow/lock-intent/${taskId}/broadcast`, {
    method: "POST",
    headers: window.dailyHelperCSRFHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ tx_hash: txHash }),
  });
  const data = await resp.json();
  if (!resp.ok) throw new Error(data.error || "无法保存已广播的交易哈希");
  return data;
}

async function ensureVerifiedWalletMatchesSigner(signer) {
  const resp = await fetch("/wallet/me");
  if (!resp.ok) {
    throw new Error("无法读取后端钱包绑定状态");
  }
  const wallet = await resp.json();
  if (!wallet.verified || !wallet.address) {
    throw new Error("请先在平台绑定并验证当前钱包，再进行 Escrow 操作");
  }
  if (wallet.address.toLowerCase() !== signer.address.toLowerCase()) {
    throw new Error(`MetaMask 当前地址与平台已验证钱包不一致。\n当前地址: ${signer.address}\n已绑定地址: ${wallet.address}`);
  }
}

// ═════════════════════════════════════════════════════════
//  1. SBT Mint / 升级
// ═════════════════════════════════════════════════════════

async function mintSBT() {
  try {
    // 先从后端获取 Merkle Proof
    const proofResp = await fetch("/api/sbt/proof");
    if (!proofResp.ok) {
      const err = await proofResp.json();
      alert(err.error || "无法获取 SBT 证明");
      return;
    }
    const proofData = await proofResp.json();

    const { signer, contracts } = await getSignerAndContracts();
    if (!contracts.sbt) {
      alert("SBT 合约未配置");
      return;
    }

    if (Number(await contracts.sbt.protocolVersion()) !== 3) throw new Error("仅支持 SBT V3");
    if (!proofData.root || String(await contracts.sbt.merkleRoot()).toLowerCase() !== proofData.root.toLowerCase()) throw new Error("证明根已变化，请等待重新核验");
    if (!proofData.root_version || BigInt(await contracts.sbt.rootVersion()) !== BigInt(proofData.root_version)) throw new Error("证明根版本已变化，请重新获取证明");
    if (BigInt(proofData.root_version) <= BigInt(await contracts.sbt.revokedAtRootVersion(signer.address))) throw new Error("资格已撤销，须等待后续版本重新授予");
    if (proofData.address.toLowerCase() !== signer.address.toLowerCase()) throw new Error("当前钱包与证明地址不一致");
    if (Number(proofData.chain_id) !== (await loadContractConfig()).chain_id || proofData.contract_address.toLowerCase() !== (await loadContractConfig()).sbt_contract.toLowerCase()) throw new Error("证明所属链或合约不匹配");
    // 检查当前链上状态
    const currentSBT = await contracts.sbt.getSBT(signer.address);
    const currentTier = Number(currentSBT[1]);

    let actionLabel;
    if (currentTier === 0) {
      actionLabel = "铸造 SBT";
    } else {
      actionLabel = `升级 SBT (当前: ${TIER_NAMES[currentTier]})`;
    }

    if (!confirm(`确认${actionLabel}？\n信誉分: ${proofData.score}\nProof 节点数: ${proofData.proof.length}`)) {
      return;
    }

    const tx = await contracts.sbt.mintOrUpgradeSBT(
      proofData.score,
      proofData.proof
    );

    alert(`交易已提交！\nTx: ${tx.hash}\n等待确认...`);
    const receipt = await tx.wait(2);

    alert(`${actionLabel}成功！🎉\n区块: ${receipt.blockNumber}`);
    location.reload();
  } catch (err) {
    console.error("SBT mint error:", err);
    alert("SBT 操作失败: " + (err.reason || err.message));
  }
}

// These actions require an explicit browser-wallet confirmation. No backend signing.
async function revokeSBTWithWallet(holder, reason, renounce = false) {
  try {
    if (typeof reason !== "string" || !reason.trim()) throw new Error("请填写撤销或放弃的原因");
    const { signer, contracts } = await getSignerAndContracts();
    const sbt = contracts.sbt;
    if (!sbt || Number(await sbt.protocolVersion()) !== 3) throw new Error("需要配置 SBT V3");
    if (renounce) {
      await ensureVerifiedWalletMatchesSigner(signer);
      holder = signer.address;
    } else {
      if (!ethers.isAddress(holder)) throw new Error("请输入有效的资格持有人地址");
      if (String(await sbt.owner()).toLowerCase() !== signer.address.toLowerCase()) throw new Error("只有合约 Owner 可以撤销资格");
    }
    const reasonHash = ethers.id(reason.trim());
    if (!confirm(`确认${renounce ? "放弃本人" : "撤销该地址"}的 SBT 资格？\n地址：${holder}\n撤销阻止后续投票，已计入的票保留；恢复需要后续版本的资格根。\n链上只记录原因哈希。`)) return;
    const tx = renounce ? await sbt.renounceSBT(reasonHash) : await sbt.revokeSBT(holder, reasonHash);
    const receipt = await tx.wait(2);
    if (Number(receipt.status) !== 1) throw new Error("撤销交易未成功");
    const matches = (receipt.logs || []).filter(log => String(log.address).toLowerCase() === sbt.target.toLowerCase()).map(log => {
      try { return sbt.interface.parseLog(log); } catch (_) { return null; }
    }).filter(log => log && log.name === "SBTRevoked" && log.args.holder.toLowerCase() === holder.toLowerCase()
      && log.args.reasonHash.toLowerCase() === reasonHash.toLowerCase());
    if (matches.length !== 1) throw new Error("未找到唯一匹配的撤销事件，请核对回执");
    alert(`资格撤销已确认。交易：${tx.hash}`);
    location.reload();
  } catch (err) {
    alert("资格撤销失败：" + (err.reason || err.message));
  }
}

function renounceMySBT() {
  const reason = prompt("填写放弃资格的原因；链上只记录其哈希：");
  if (reason !== null) return revokeSBTWithWallet(null, reason, true);
}

/**
 * 查询并显示 SBT 状态（嵌入个人主页）
 * @param {string} address - 用户钱包地址
 * @param {string} containerId - 显示容器的 DOM ID
 */
async function loadSBTStatus(address, containerId) {
  const container = document.getElementById(containerId);
  if (!container) return;

  try {
    const cfg = await loadContractConfig();
    if (!cfg || !cfg.sbt_contract) {
      container.innerHTML = '<span class="muted">SBT 合约未配置</span>';
      return;
    }

    const provider = await getReadProvider();
    const sbt = new ethers.Contract(cfg.sbt_contract, SBT_ABI, provider);
    if (Number(await sbt.protocolVersion()) !== 3) throw new Error("仅支持 SBT V3");
    const data = await sbt.getSBT(address);
    const tokenId = Number(data[0]);
    const tier = Number(data[1]);
    const score = Number(data[2]);

    if (tokenId === 0) {
      container.innerHTML = '<span class="badge pending">未持有 SBT</span>';
    } else {
      container.innerHTML = `<span class="badge completed">${TIER_NAMES[tier]} (链上分: ${score})</span>`;
    }
  } catch (e) {
    console.error("Load SBT status error:", e);
    renderReadableChainError(container, "暂时无法读取链上 SBT。", e);
  }
}

// ═════════════════════════════════════════════════════════
//  2. Escrow 资金锁定（求助者接受提议时）
// ═════════════════════════════════════════════════════════

/**
 * @param {number} taskId - HelpRequest.id
 * @param {string} helperAddress - 帮助者钱包地址
 * @param {string} amountEth - ETH 金额字符串（如 "0.01"）
 */
async function createEscrow(taskId, helperAddress, amountEth, offerId) {
  let lockIntentPrepared = false;
  try {
    const { signer, contracts, config } = await getSignerAndContracts();
    if (!contracts.escrow) {
      alert("Escrow 合约未配置");
      return false;
    }

    if (!Number.isInteger(offerId)) throw new Error("必须选择明确的帮助申请");
    const ctx = await escrowContext(taskId);
    assertEscrowContextDomain(ctx, config);
    if (ctx.bound || ctx.lock_pending) throw new Error("任务已经绑定或正在核验锁款意图，请核对原凭证后再操作");
    const amountWei = ethers.parseEther(amountEth);
    const feeBps = Number(await contracts.escrow.feeBasisPoints());
    if (!confirm(`确认锁定 ${amountEth} ETH？当前手续费 ${feeBps / 100}%，以锁款交易执行时费率冻结。\n锁款7天后未结算将全额退回求助者；发起争议后14天未裁决也将全额退回，超时免手续费。`)) return false;
    await ensureVerifiedWalletMatchesSigner(signer);
    if (ctx.requester_address.toLowerCase() !== signer.address.toLowerCase()) throw new Error("求助者钱包不匹配");
    const intentResp = await fetch("/api/escrow/lock-intent", {
      method: "POST",
      headers: window.dailyHelperCSRFHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ task_id: taskId, offer_id: offerId, expected_amount_wei: amountWei.toString() }),
    });
    const intent = await intentResp.json();
    if (!intentResp.ok) throw new Error(intent.error || "无法冻结当前任务和帮助申请");
    lockIntentPrepared = true;
    if (intent.idempotent) throw new Error("已有锁款意图，页面不会再次广播交易；请先核对原意图和钱包记录");
    if (String(intent.amount_wei) !== amountWei.toString()
        || intent.helper_address.toLowerCase() !== helperAddress.toLowerCase()
        || intent.requester_address.toLowerCase() !== signer.address.toLowerCase()) {
      throw new Error("任务金额或钱包快照已变化；锁款意图已保留，需先核对后再操作");
    }
    const tx = await contracts.escrow.createEscrow(taskId, intent.helper_address, { value: BigInt(intent.amount_wei) });
    localStorage.setItem(`dh_pending_escrow_${taskId}`, JSON.stringify({taskId, action:"lock", txHash:tx.hash, offerId}));
    try {
      await recordLockBroadcast(taskId, tx.hash);
    } catch (recordErr) {
      console.error("Lock broadcast hash could not be saved:", recordErr);
      alert(`交易已广播（Tx: ${tx.hash}），但服务端未确认登记。该任务已冻结，请保留此哈希并在任务页登记核验，切勿再次锁款。`);
      return false;
    }

    alert(`交易已提交！\nTx: ${tx.hash}\n等待确认...`);
    try {
      const receipt = await tx.wait(2);
      try {
        await syncEscrowStatus(taskId, "lock", tx.hash, offerId);
      } catch (syncErr) {
        console.error("Escrow backend sync failed:", syncErr);
        alert(`链上锁仓已确认，但后端同步失败：${syncErr.message}\n请刷新页面或联系管理员处理。`);
        return false;
      }
      alert(`赏金已锁定到合约！🔒\n金额: ${amountEth} ETH\n区块: ${receipt.blockNumber}`);
    } catch (waitErr) {
      console.warn("tx.wait failed (tx may still succeed on-chain):", waitErr);
      alert(`交易已提交（Tx: ${tx.hash}），但等待确认超时。\n请刷新页面查看最新状态。`);
      return false;
    }
    return true;
  } catch (err) {
    console.error("Create escrow error:", err);
    if (lockIntentPrepared) {
      alert("锁款意图已经冻结。当前没有可确认的交易哈希，请勿重试或取消任务；先检查钱包记录并在任务页完成人工核对。\n" + (err.reason || err.message));
    } else {
      alert("资金锁定失败: " + (err.reason || err.message));
    }
    return false;
  }
}

// ═════════════════════════════════════════════════════════
//  3. Escrow 释放资金（求助者确认完成时）
// ═════════════════════════════════════════════════════════

async function releaseEscrow(taskId) {
  try {
    const lifecycle=await readEscrowLifecycle(taskId);
    if (lifecycle.status!==1 || lifecycle.expired) throw new Error("托管已到期或不再允许普通释放");
    if (!confirm("确认释放赏金给帮助者？此操作不可撤销。")) return false;

    const { signer, contracts } = await getSignerAndContracts();
    if (!contracts.escrow) {
      alert("Escrow 合约未配置");
      return false;
    }

    await ensureVerifiedWalletMatchesSigner(signer);
    const tx = await contracts.escrow.releaseToHelper(lifecycle.ctx.escrow_id);

    alert(`交易已提交！\nTx: ${tx.hash}\n等待确认...`);
    try {
      await tx.wait(2);
      try {
        await syncEscrowStatus(taskId, "release", tx.hash);
      } catch (syncErr) {
        console.error("Escrow backend sync failed:", syncErr);
        alert(`链上释放已确认，但后端同步失败：${syncErr.message}\n请刷新页面或联系管理员处理。`);
        return false;
      }
      alert("赏金已释放！✅");
    } catch (waitErr) {
      console.warn("tx.wait failed:", waitErr);
      alert(`交易已提交（Tx: ${tx.hash}），请刷新页面查看状态。`);
      return false;
    }
    location.reload();
    return true;
  } catch (err) {
    console.error("Release escrow error:", err);
    alert("释放失败: " + (err.reason || err.message));
    return false;
  }
}

// ═════════════════════════════════════════════════════════
//  4. Escrow 发起仲裁
// ═════════════════════════════════════════════════════════

async function raiseDispute(taskId) {
  try {
    const lifecycle=await readEscrowLifecycle(taskId);
    if (lifecycle.status!==1 || lifecycle.expired) throw new Error("托管已到期或不再允许发起争议");
    const reason = prompt("请输入仲裁理由（必填）：\n说明为什么发起仲裁，这将作为证据在仲裁大厅展示。");
    if (!reason || !reason.trim()) {
      alert("请填写仲裁理由后再发起仲裁。");
      return false;
    }

    // 先提交证据到后端
    try {
      const formData = new FormData();
      formData.append("reason", reason.trim());
      const evidenceResp = await fetch(`/requests/${taskId}/raise-dispute`, {
        method: "POST",
        headers: {
          "X-Requested-With": "XMLHttpRequest",
          "X-CSRFToken": document.querySelector('input[name="csrf_token"]')?.value || "",
        },
        body: formData,
      });
      if (!evidenceResp.ok) {
        let errMsg = `证据提交失败 (HTTP ${evidenceResp.status})`;
        try {
          const errData = await evidenceResp.json();
          errMsg = errData.error || errMsg;
        } catch (_) {
          // response is not JSON — use status text or fallback
          try {
            const text = await evidenceResp.text();
            if (text) errMsg = text.substring(0, 200);
          } catch (__) { /* keep fallback */ }
        }
        alert(errMsg);
        return false;
      }
    } catch (evidenceErr) {
      console.error("Evidence submission failed:", evidenceErr);
      alert(`证据提交失败：${evidenceErr.message}\n请重试或联系管理员。`);
      return false;
    }

    if (!confirm("证据已记录。\n\n现在将在链上发起仲裁交易。确认继续？")) return false;

    const { signer, contracts } = await getSignerAndContracts();
    if (!contracts.escrow) {
      alert("Escrow 合约未配置");
      return false;
    }

    await ensureVerifiedWalletMatchesSigner(signer);
    const tx = await contracts.escrow.raiseDispute(lifecycle.ctx.escrow_id);

    alert(`交易已提交！\nTx: ${tx.hash}\n等待确认...`);
    try {
      await tx.wait(2);
      try {
        await syncEscrowStatus(taskId, "dispute", tx.hash);
      } catch (syncErr) {
        console.error("Escrow backend sync failed:", syncErr);
        alert(`链上仲裁已发起，但后端同步失败：${syncErr.message}\n请刷新页面或联系管理员处理。`);
        return false;
      }
      alert("仲裁已发起！⚖️ 等待专家用户投票。");
    } catch (waitErr) {
      console.warn("tx.wait failed:", waitErr);
      alert(`交易已提交（Tx: ${tx.hash}），请刷新页面查看状态。`);
      return false;
    }
    location.reload();
    return true;
  } catch (err) {
    console.error("Raise dispute error:", err);
    alert("发起仲裁失败: " + (err.reason || err.message));
    return false;
  }
}

// ═════════════════════════════════════════════════════════
//  5. 查询 Escrow 状态（页面加载时）
// ═════════════════════════════════════════════════════════

const ESCROW_STATUS_NAMES = ["不存在", "已锁定", "已完成", "争议中", "已裁决", "超时退款"];

async function getReadProvider() {
  if (window.ethereum) {
    return new ethers.BrowserProvider(window.ethereum);
  }
  throw new Error("请连接浏览器钱包后读取链上状态");
}

async function loadEscrowStatus(taskId, containerId) {
  const container = document.getElementById(containerId);
  if (!container) return;

  try {
    const cfg = await loadContractConfig();
    if (!cfg || !cfg.escrow_contract) {
      container.innerHTML = "";
      return;
    }

    const provider = await getReadProvider();
    const escrow = new ethers.Contract(cfg.escrow_contract, ESCROW_ABI, provider);
    if (Number(await escrow.protocolVersion()) !== 3) throw new Error("仅支持 V3 托管合约");
    const data = await escrow.getEscrow((await escrowContext(taskId)).escrow_id);
    const status = Number(data[3]);
    const amount = data[2];

    if (status === 0) {
      container.innerHTML = '<span class="muted">链上无托管记录</span>';
    } else {
      const badgeClass = { 1: "pending", 2: "completed", 3: "rejected", 4: "completed" };
      container.innerHTML = `
        <span class="badge ${badgeClass[status] || ''}">
          ⛓️ ${ESCROW_STATUS_NAMES[status]} | ${ethers.formatEther(amount)} ETH
        </span>
      `;
    }
  } catch (e) {
    renderReadableChainError(container, "暂时无法读取链上托管状态。", e);
  }
}

// The backend supplies the immutable V3 key; never use a numeric business ID as a chain key.
async function escrowContext(taskId, mustBeBound = false) {
  const response = await fetch(`/api/escrow/context/${taskId}`);
  const context = await response.json();
  if (!response.ok) throw new Error(context.error || "无法读取托管绑定");
  if (context.protocol !== 3 || (mustBeBound && !context.bound)) throw new Error("缺少已核验的 V3 锁款绑定");
  return context;
}

// Keep provider diagnostics verbatim and render untrusted messages as text.
function renderReadableChainError(container, summaryZh, rawError) {
  const message = document.createElement("p");
  message.className = "chain-notice";
  message.textContent = summaryZh;
  const details = document.createElement("details");
  details.className = "tech-error-details";
  const summary = document.createElement("summary");
  summary.textContent = "查看原始链上返回详情";
  const raw = document.createElement("pre");
  raw.textContent = String(rawError?.message ?? rawError);
  details.append(summary, raw);
  container.replaceChildren(message, details);
}

// A server-issued receipt must remain readable when the ethers CDN is offline.
function displayEther(wei) {
  if (window.ethers?.formatEther) return ethers.formatEther(wei);
  const digits = BigInt(wei).toString().padStart(19, "0");
  return digits.slice(0, -18) + "." + (digits.slice(-18).replace(/0+$/, "") || "0");
}

async function renderVerifiedPayment(taskId, containerId) {
  const node = document.getElementById(containerId);
  if (!node) return;
  try {
    const response = await fetch(`/api/escrow/receipt/${taskId}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "凭证待核对");
    node.replaceChildren();
    if (!data.settled) { node.textContent = "尚无经过核验的结算凭证。"; return; }
    for (const text of [data.action === "timeout" ? "核验结果：超时全额退回求助者（免手续费）" : data.status === "paid" ? "核验结果：打款给帮助者" : "核验结果：退款给求助者",
      `收款地址：${data.recipient}`, `实际划转：${displayEther(data.payout_wei)} ETH`,
      `交易：${data.tx_hash}`, `入账核验区块：${data.block_number}（入账时已核验）`]) {
      const row = document.createElement("p");
      const [label, value] = text.split("：");
      const detail = document.createElement("strong");
      detail.className = value.startsWith("0x") ? "hash-block" : label === "实际划转" ? "net-payment" : "";
      detail.textContent = value;
      row.append(label + "：", detail);
      node.append(row);
    }
  } catch (error) {
    renderReadableChainError(node, /Only task parties/.test(error.message)
      ? "结算凭证仅限任务双方或管理员查看。" : "无法读取结算凭证，请核对权限和账目。", error);
  }
}

async function readEscrowLifecycle(taskId) {
  const ctx = await escrowContext(taskId, true);
  const config = await loadContractConfig();
  assertEscrowContextDomain(ctx, config);
  const provider = await getReadProvider();
  if (Number((await provider.getNetwork()).chainId)!==Number(config.chain_id)) throw new Error("读取节点的链与托管绑定不一致");
  const block = await provider.getBlock("latest");
  if (!block) throw new Error("无法核对链上时间");
  const contract = new ethers.Contract(ctx.contract_address, ESCROW_ABI, provider);
  if (Number(await contract.protocolVersion()) !== 3) throw new Error("仅支持 V3 托管合约");
  const state = await contract.getEscrow(ctx.escrow_id, {blockTag:block.number});
  const terms = await contract.getEscrowTerms(ctx.escrow_id, {blockTag:block.number});
  const status = Number(state[3]);
  const deadline = BigInt(status === 3 ? terms[2] : terms[1]);
  if (BigInt(terms[0])<0n || BigInt(terms[0])>1000n || BigInt(terms[1])!==BigInt(state[4])+604800n
      || (status===3 && deadline<=BigInt(state[4]))) throw new Error("托管费率或期限不合法");
  return {ctx, contract, state, terms, status, deadline, expired: BigInt(block.timestamp) >= deadline};
}

function assertEscrowContextDomain(ctx,config) {
  if (!config || !ctx.contract_address || !config.escrow_contract
      || ctx.contract_address.toLowerCase()!==config.escrow_contract.toLowerCase()
      || Number(ctx.chain_id)!==Number(config.chain_id)) throw new Error("托管链或合约配置已变化，请刷新页面后操作");
}

async function claimEscrowTimeout(taskId) {
  try {
    const data = await readEscrowLifecycle(taskId);
    if (![1, 3].includes(data.status) || !data.expired) throw new Error("托管尚未到期或已经结算");
    if (!confirm("确认触发超时退出？全部托管款退回原求助者，不扣手续费。")) return false;
    const {contracts} = await getSignerAndContracts();
    const tx = await contracts.escrow.claimTimeout(data.ctx.escrow_id);
    const receipt = await tx.wait(2);
    if (Number(receipt.status) !== 1) throw new Error("超时退款交易未成功");
    const matching = (receipt.logs || []).filter(l => String(l.address).toLowerCase() === data.ctx.contract_address.toLowerCase())
      .map(l => { try {return contracts.escrow.interface.parseLog(l);} catch (_) {return null;} })
      .filter(l => l && l.name === "EscrowTimedOut" && String(l.args.taskId) === String(data.ctx.escrow_id)
        && l.args.requester.toLowerCase() === data.state[0].toLowerCase()
        && BigInt(l.args.payoutAmount) === BigInt(data.state[2]) && BigInt(l.args.deadline) === data.deadline
        && Boolean(l.args.disputed) === (data.status === 3));
    if (matching.length !== 1) throw new Error("缺少唯一匹配的超时退款事件");
    try { await syncEscrowStatus(taskId, "timeout", tx.hash); }
    catch (error) { alert(`链上退款已确认，请任务双方或管理员核验并同步该交易：${tx.hash}\n${error.message}`); return false; }
    location.reload();return true;
  } catch (error) { alert("超时退出失败：" + (error.reason || error.message));return false; }
}

async function renderEscrowLifecycle(taskId, containerId, role = "viewer") {
  const node = document.getElementById(containerId);if (!node) return;
  let ctx;
  try {
    ctx = await escrowContext(taskId);
    if (ctx.lock_pending) {
      node.replaceChildren();
      const note = document.createElement("p");
      note.textContent = ctx.lock_tx_hash
        ? `锁款交易已登记，正在等待链上凭证核验：${ctx.lock_tx_hash}。核验完成前不要重复锁款或关闭任务。`
        : "锁款意图已冻结，但平台没有收到交易哈希。请检查发起钱包的交易记录并由求助者补录哈希，核对完成前不要重复锁款、编辑或取消任务。";
      if (ctx.lock_tx_hash) {
        const [start, end] = note.textContent.split(ctx.lock_tx_hash);
        const hash = document.createElement("code");
        hash.className = "hash-block";
        hash.textContent = ctx.lock_tx_hash;
        note.replaceChildren(start, hash, end.replace(/^。/, ""));
      }
      node.append(note);
      if (role === "requester") {
        const input = document.createElement("input");
        input.placeholder = "输入该锁款交易的哈希";
        input.setAttribute("aria-label", input.placeholder);
        if (ctx.lock_tx_hash) input.value = ctx.lock_tx_hash;
        const button = document.createElement("button");
        button.type = "button"; button.className = "btn"; button.textContent = "登记并核验锁款交易";
        button.onclick = async () => {
          const txHash = input.value.trim();
          if (!txHash) { alert("请填写实际锁款交易哈希"); return; }
          button.disabled = true;
          try {
            await recordLockBroadcast(taskId, txHash);
            await syncEscrowStatus(taskId, "lock", txHash, Number(ctx.offer_id || 0));
            location.reload();
          } catch (error) { alert(error.message); button.disabled = false; }
        };
        node.append(input, button);
      }
      return;
    }
    if (!ctx.bound) {
      node.textContent = "尚无已核验的链上托管记录。";
      return;
    }
    const data = await readEscrowLifecycle(taskId);node.replaceChildren();
    const line = document.createElement("p");
    line.textContent = `链上托管：${ESCROW_STATUS_NAMES[data.status]}；正常结算冻结手续费 ${Number(data.terms[0]) / 100}%。`;
    node.append(line);
    if ([1,3].includes(data.status)) {
      const timing = document.createElement("p");
      timing.textContent = `超时截止：${new Date(Number(data.deadline) * 1000).toLocaleString()}；到期后全额退回求助者，免手续费。${data.expired ? "按最新链上时间已到期。" : "按最新链上时间尚未到期。"}`;
      node.append(timing);
      const addButton = (text, action) => {const button=document.createElement("button");button.type="button";button.className="btn";button.textContent=text;button.onclick=action;node.append(button);};
      if (data.expired) addButton("触发超时全额退款",()=>claimEscrowTimeout(taskId));
      else if (data.status===1 && ["requester","helper"].includes(role)) {
        if (role==="requester") addButton("确认完成并释放赏金",()=>releaseEscrow(taskId));
        addButton("发起链上仲裁",()=>raiseDispute(taskId));
      }
    } else if ([2,4,5].includes(data.status)) {
      const input=document.createElement("input");input.placeholder="输入实际结算交易哈希核验入账";
      const button=document.createElement("button");button.textContent="核验结算凭证";
      button.onclick=async()=>{try{await syncEscrowStatus(taskId,data.status===5?"timeout":data.status===2?"release":"resolve",input.value.trim());location.reload();}catch(error){alert(error.message);}};
      node.append(input,button);
    }
  } catch (error) {
    const denied = error.message === "当前账号不能查看该任务的托管信息。";
    renderReadableChainError(node, denied ? error.message :
      "暂时无法读取链上托管状态，请连接钱包并核对合约网络。", error);
    // Show only the fields returned for the current party or eligible viewer.
    if (ctx?.bound && !document.getElementById("payment-section-" + taskId)) {
      const info = document.createElement("section");
      info.className = "stored-lock";
      const label = document.createElement("strong");
      label.textContent = "平台托管记录 · 网络 " + ctx.chain_id;
      info.append(label);
      for (const [key, value] of [["合约地址", ctx.contract_address], ["锁款交易", ctx.lock_tx_hash]]) {
        if (!value) continue;
        const code = document.createElement("code");
        code.textContent = value;
        code.className = "hash-block";
        const line = document.createElement("p");
        line.append(key, code);
        info.append(line);
      }
      node.prepend(info);
    }
  }
}

// Retry the confirmed receipt, including the exact selected offer, without a new transaction.
function renderPendingEscrowSync(taskId) {
  const target = document.getElementById(`escrow-lifecycle-${taskId}`);
  if (!target) return;
  let pending;
  try { pending = JSON.parse(localStorage.getItem(`dh_pending_escrow_${taskId}`)); } catch (_) { return; }
  if (!pending || pending.taskId !== taskId) return;
  let node = document.getElementById(`escrow-sync-recovery-${taskId}`);
  if (!node) { node = document.createElement("div"); node.id = `escrow-sync-recovery-${taskId}`; target.before(node); }
  node.replaceChildren();
  const text = document.createElement("p");
  text.textContent = `已有交易等待平台核验：${pending.txHash}。请先重试同步，避免重复提交资金交易。`;
  const button = document.createElement("button"); button.type = "button"; button.className = "btn";
  button.textContent = "重试同步已确认交易";
  button.onclick = async () => {
    button.disabled = true;
    try {
      if (pending.action === "lock") await recordLockBroadcast(pending.taskId, pending.txHash);
      await syncEscrowStatus(pending.taskId, pending.action, pending.txHash, pending.offerId);
      location.reload();
    }
    catch (error) { alert(error.message); button.disabled = false; }
  };
  node.append(text, button);
}
