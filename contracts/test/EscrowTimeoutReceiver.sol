// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
interface ITimeoutEscrow {
    function createEscrow(uint256 id,address helper) external payable;
    function escrowKey(address requester,uint256 id) external view returns(uint256);
    function claimTimeout(uint256 key) external;
}
/// @dev Offline adversarial fixture only, never deployed by this workflow.
contract EscrowTimeoutReceiver {
    ITimeoutEscrow public escrow;
    uint256 public key;
    bool public rejectRefund;
    bool public reenter;
    bool public blocked;
    uint256 public received;
    uint256 public callbacks;
    function configure(address target,bool reject,bool attack) external {
        escrow=ITimeoutEscrow(target);rejectRefund=reject;reenter=attack;blocked=false;
    }
    function create(uint256 id,address helper) external payable {
        key=escrow.escrowKey(address(this),id);escrow.createEscrow{value:msg.value}(id,helper);
    }
    receive() external payable {
        require(!rejectRefund,"fixture: refund rejected");received+=msg.value;callbacks++;
        if(reenter){try escrow.claimTimeout(key) {} catch {blocked=true;}}
    }
}
