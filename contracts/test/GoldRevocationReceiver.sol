// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;
import "@openzeppelin/contracts/token/ERC721/IERC721Receiver.sol";

interface IRevocableSBT {
    function mintOrUpgradeSBT(uint64 score, bytes32[] calldata proof) external;
    function renounceSBT(bytes32 reasonHash) external;
    function sbtOf(address account) external view returns (uint256);
}

/// @dev Synthetic native-EVM fixture only. Never a production contract or deployment.
contract GoldRevocationReceiver is IERC721Receiver {
    IRevocableSBT public sbt;
    uint8 public attackKind;
    uint64 public score;
    uint256 public callbacks;
    uint256 public observedToken;
    bool public blocked;

    function configure(address target, uint8 kind) external {
        sbt = IRevocableSBT(target);
        attackKind = kind;
        callbacks = 0;
        blocked = false;
    }

    function claim(uint64 newScore) external {
        score = newScore;
        sbt.mintOrUpgradeSBT(newScore, new bytes32[](0));
    }

    function renounce(bytes32 reasonHash) external {
        sbt.renounceSBT(reasonHash);
    }

    function onERC721Received(address, address, uint256, bytes calldata) external returns (bytes4) {
        require(msg.sender == address(sbt), "fixture: unexpected sender");
        callbacks++;
        observedToken = sbt.sbtOf(address(this));
        if (attackKind == 1) {
            try sbt.mintOrUpgradeSBT(score, new bytes32[](0)) { } catch { blocked = true; }
        } else {
            try sbt.renounceSBT(keccak256("synthetic callback renunciation")) { } catch { blocked = true; }
        }
        return IERC721Receiver.onERC721Received.selector;
    }
}
