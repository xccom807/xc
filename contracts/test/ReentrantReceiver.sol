// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
interface ISBT {
    function mintOrUpgradeSBT(uint64 score, bytes32[] calldata proof) external;
    function sbtOf(address who) external view returns (uint256);
}
contract ReentrantReceiver {
    ISBT public target;
    bool public reenter;
    bool public attempted;
    bool public blocked;
    uint256 public observedId;
    uint256 public callbacks;
    uint64 public score;
    function configure(address token, bool malicious) external { target=ISBT(token); reenter=malicious; }
    function attack(uint64 value) external { score=value; target.mintOrUpgradeSBT(value,new bytes32[](0)); }
    function onERC721Received(address,address,uint256,bytes calldata) external returns(bytes4) {
        observedId=target.sbtOf(address(this)); callbacks++;
        if(reenter && !attempted) {
            attempted=true;
            try target.mintOrUpgradeSBT(score,new bytes32[](0)) {} catch { blocked=true; }
        }
        return this.onERC721Received.selector;
    }
}
