/* V3: frozen fee/deadline, real outcome, no empty-hash booking. */
async function voteRestriction(lifecycle, address) {
  if (!address) return "请先完成上方的钱包与 Gold 资格检查。";
  if (lifecycle.state.slice(0, 2).some(party => party.toLowerCase() === address.toLowerCase())) {
    return "任务当事人不能参与本案投票。";
  }
  const prior = await lifecycle.contract.getVote(lifecycle.ctx.escrow_id, address);
  return Number(prior) === 0 ? "" : "当前钱包已对本案投票。";
}

async function renderV3Dispute(taskId, voter) {
  const node = document.getElementById(`dispute-${taskId}`);
  try {
    const lifecycle = await readEscrowLifecycle(taskId);
    const {ctx,contract,state:data} = lifecycle;
    node.replaceChildren();
    const status = Number(data[3]);
    const label = document.createElement("p");
    label.textContent = `链上状态：${ESCROW_STATUS_NAMES[status]}；打款票 ${data[6]}，退款票 ${data[7]}。`;
    node.append(label);
    if (status === 3 && !lifecycle.expired) {
      const reason = await voteRestriction(lifecycle, voter);
      if (reason) {
        node.append(document.createTextNode(reason));
      } else {
        const actions = document.createElement("div");
        actions.style.cssText = "display:flex;flex-wrap:wrap;gap:.75rem;margin:.75rem 0";
        for (const [choice, title] of [[1, "支持打款给帮助者"], [2, "支持退款给求助者"]]) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "btn";
          button.textContent = title;
          button.onclick = () => castV3Vote(taskId, choice, voter);
          actions.append(button);
        }
        node.append(actions);
      }
    } else if (status === 4 || status === 2 || status === 5) {
      const outcome = status === 2 ? 1 : Number(await contract.settlementOutcomes(ctx.escrow_id));
      const text = document.createElement("p");
      text.textContent = status === 5 ? "合约执行结果：超时全额退款，免手续费。" : outcome === 1 ? "合约执行结果：打款给帮助者。" : outcome === 2 ? "合约执行结果：退款给求助者。" : "结果待核对。";
      node.append(text);
      const input = document.createElement("input");
      input.placeholder = "输入实际结算交易哈希以核验并同步";
      const button = document.createElement("button");
      button.textContent = "核验交易凭证";
      button.onclick = async () => {
        try {
          await syncEscrowStatus(taskId, status === 5 ? "timeout" : status === 2 ? "release" : "resolve", input.value.trim());
          location.reload();
        } catch (error) { alert(error.message); }
      };
      node.append(input, button);
    }
    if (status===3) {
      const deadline = document.createElement("p");
      const when = new Date(Number(lifecycle.deadline) * 1000).toLocaleString();
      deadline.className = "muted";
      deadline.textContent = `投票截止时间为 ${when}。到期后可触发全额退款，免收手续费。`;
      node.append(deadline);
      if (lifecycle.expired) {const button=document.createElement("button");button.textContent="触发超时退款";button.onclick=()=>claimEscrowTimeout(taskId);node.append(button);}
    }
  } catch (error) {
    renderReadableChainError(node, "暂时无法读取链上争议状态。请连接钱包并核对合约网络。", error);
  }
}

async function castV3Vote(taskId, choice, voter) {
  const node = document.getElementById(`dispute-${taskId}`);
  if (!confirm(choice === 1 ? "确认支持打款给帮助者？" : "确认支持退款给求助者？")) return;
  const buttons = node.querySelectorAll("button");
  buttons.forEach(button => { button.disabled = true; });
  try {
    const lifecycle = await readEscrowLifecycle(taskId);
    if (lifecycle.status !== 3 || lifecycle.expired) throw new Error("争议已到期或不再接受投票");
    const {ctx} = lifecycle;
    const {contracts, signer, config} = await getSignerAndContracts();
    if (!contracts.escrow) throw new Error("V3 托管合约未配置");
    if (signer.address.toLowerCase() !== voter.toLowerCase()) throw new Error("钱包已切换，请刷新资格与案件。");
    await ensureVerifiedWalletMatchesSigner(signer);
    const reason = await voteRestriction(lifecycle, signer.address);
    if (reason) throw new Error(reason);
    const dependency = await contracts.escrow.sbtContract();
    if (dependency.toLowerCase() !== config.sbt_contract.toLowerCase()) throw new Error("SBT 合约配置已变化，请重新核对。");
    const sbt = new ethers.Contract(dependency, SBT_ABI, signer);
    if (Number(await sbt.protocolVersion()) !== 3) throw new Error("仲裁依赖的 SBT 需要使用 V3");
    if (Number(await sbt.tierOf(signer.address)) !== 3) throw new Error("当前钱包未持有有效 Gold 资格，无法投票");
    const tx = await contracts.escrow.voteOnDispute(ctx.escrow_id, choice);
    const receipt = await tx.wait(2);
    if (Number(receipt.status) !== 1) throw new Error("投票交易未成功。");
    node.textContent = `投票已确认，交易哈希为 ${tx.hash}。`;
    const data = await contracts.escrow.getEscrow(ctx.escrow_id);
    if (Number(data[3]) === 4) {
      // Once the case closes the reviewer loses read access to its context.
      try {
        const result = await syncEscrowStatus(taskId, "resolve", tx.hash);
        node.textContent = result.new_status === "completed" ? "已裁决并同步，打款给帮助者。" :
          result.new_status === "cancelled" ? "已裁决并同步，退款给求助者。" : "裁决结果已同步。";
      } catch (error) {
        await renderV3Dispute(taskId, voter);
        const input = node.querySelector("input");
        if (input) input.value = tx.hash;
        alert(`投票已确认，裁决结果尚未同步。请核对实际结算交易哈希。\n${tx.hash}\n${error.message}`);
      }
      return;
    }
    await renderV3Dispute(taskId, voter);
  } catch (error) {
    alert(error.reason || error.message);
  } finally {
    buttons.forEach(button => { button.disabled = false; });
  }
}

async function renderArbitrationWalletStatus() {
  const node = document.getElementById("wallet-status");
  if (!node) return;
  const show = (message) => { node.replaceChildren(document.createTextNode(message)); };
  try {
    if (!window.ethereum) {
      show("未检测到浏览器钱包。安装并连接钱包后，可在投票时核对链上资格。");
      return;
    }
    const accounts = await window.ethereum.request({ method: "eth_accounts" });
    if (!accounts || !accounts.length) {
      show("请先在“我的钱包”中连接钱包，再点击“刷新资格与案件”。");
      return;
    }
    const linkedResp = await fetch("/wallet/me");
    const linked = await linkedResp.json();
    if (!linkedResp.ok || !linked.verified || linked.address?.toLowerCase() !== accounts[0].toLowerCase()) {
      show("请在“我的钱包”中重新验证当前钱包，再点击“刷新资格与案件”。");
      return;
    }
    const config = await loadContractConfig();
    if (!config?.escrow_contract || !config?.sbt_contract) {
      show("V3 托管或 SBT 合约地址未配置，当前不能完成链上资格检查。");
      return;
    }
    const provider = new ethers.BrowserProvider(window.ethereum);
    const network = await provider.getNetwork();
    if (Number(network.chainId) !== Number(config.chain_id)) {
      show(`当前钱包网络与配置不一致（链 ${network.chainId}，要求 ${config.chain_id}）。请切换后刷新。`);
      return;
    }
    const escrow = new ethers.Contract(config.escrow_contract,
      ["function protocolVersion() view returns (uint256)", "function sbtContract() view returns (address)"], provider);
    if (Number(await escrow.protocolVersion()) !== 3
        || (await escrow.sbtContract()).toLowerCase() !== config.sbt_contract.toLowerCase()) {
      show("链上托管合约或其 SBT 依赖与 V3 配置不一致，暂不能投票。");
      return;
    }
    const sbt = new ethers.Contract(config.sbt_contract,
      ["function protocolVersion() view returns (uint256)", "function tierOf(address) view returns (uint8)"], provider);
    if (Number(await sbt.protocolVersion()) !== 3) {
      show("当前配置的 SBT 合约不是 V3，暂不能投票。");
      return;
    }
    const tier = Number(await sbt.tierOf(accounts[0]));
    show(tier === 3
      ? `钱包 ${accounts[0]} 已验证，当前链上 Gold 资格有效。`
      : `钱包 ${accounts[0]} 已验证，但当前链上等级为 ${TIER_NAMES[tier] || "未知"}；投票时仍会再次核验 Gold 资格。`);
    return tier === 3 ? accounts[0] : null;
  } catch (error) {
    renderReadableChainError(node, "资格检查未完成，请核对钱包和合约网络。", error);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  document.getElementById("refresh-arbitration").onclick = () => location.reload();
  const voter = await renderArbitrationWalletStatus();
  for (const taskId of ARBITRATION_TASK_IDS) renderV3Dispute(taskId, voter);
});
