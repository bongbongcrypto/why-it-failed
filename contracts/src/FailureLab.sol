// SPDX-License-Identifier: MIT
pragma solidity 0.8.37;

import {LabToken} from "./LabToken.sol";

/// @title FailureLab
/// @notice A small exchange desk on Arbitrum Sepolia that fails in six designed ways, so a visitor
///         can break a transaction on purpose and read the agent's report:
///         1. allowance  - swap without approving the desk first          -> DeskAllowanceTooLow
///            (and its twin: approved, but holding too little LAB          -> DeskBalanceTooLow)
///         2. deadline   - swap with a deadline already in the past        -> DeadlinePassed
///         3. custom     - swap more than the per-swap quota               -> QuotaExceeded
///         4. paused     - swap on desk 1, which is paused for good        -> EnforcedPause
///         5. slippage   - ask for more out than the desk pays             -> SlippageExceeded
///         6. out of gas - stamp() with a gas limit set by hand too low    -> no revert data, all gas used
///         Every revert a visitor can cause through swap() is raised by this contract before it calls
///         the token, so this contract's verified ABI decodes all of them. The desk's errors use names
///         the token does not use. There is no admin and no switch: the deploy key has no power here.
contract FailureLab {
    LabToken public immutable token;

    /// @notice Points paid per LAB, 1e18 = 1:1, before the fee.
    uint256 public constant RATE = 2e18;
    /// @notice Fee in basis points.
    uint256 public constant FEE_BPS = 30;
    uint256 public constant MAX_PER_SWAP = 50 ether;
    uint8 public constant DESK_COUNT = 2;
    /// @notice Desk 1 is paused for good, so the "paused" failure is always there to try.
    uint8 public constant PAUSED_DESK = 1;

    mapping(address => uint256) public points;
    mapping(address => uint256) public stamps;
    mapping(uint256 => uint256) private _ledger;
    uint256 private _ledgerTop;

    error DeskAllowanceTooLow(address spender, uint256 allowance, uint256 needed);
    error DeskBalanceTooLow(address account, uint256 balance, uint256 needed);
    error DeadlinePassed(uint256 deadline, uint256 nowTime);
    error QuotaExceeded(uint256 requested, uint256 maxPerSwap);
    error EnforcedPause(uint8 desk);
    error SlippageExceeded(uint256 amountOut, uint256 minOut);
    error UnknownDesk(uint8 desk);

    event Swapped(address indexed trader, uint8 indexed desk, uint256 amountIn, uint256 amountOut);
    event Stamped(address indexed account, uint256 rounds);

    constructor(LabToken token_) {
        token = token_;
    }

    function deskPaused(uint8 desk) public pure returns (bool) {
        return desk == PAUSED_DESK;
    }

    /// @notice What swap() would pay for ``amountIn``, after the fee.
    function quote(uint256 amountIn) public pure returns (uint256) {
        uint256 gross = (amountIn * RATE) / 1e18;
        return gross - (gross * FEE_BPS) / 10_000;
    }

    function swap(uint8 desk, uint256 amountIn, uint256 minOut, uint256 deadline) external returns (uint256 amountOut) {
        if (desk >= DESK_COUNT) revert UnknownDesk(desk);
        if (deskPaused(desk)) revert EnforcedPause(desk);
        if (block.timestamp > deadline) revert DeadlinePassed(deadline, block.timestamp);
        if (amountIn > MAX_PER_SWAP) revert QuotaExceeded(amountIn, MAX_PER_SWAP);
        uint256 allowed = token.allowance(msg.sender, address(this));
        if (allowed < amountIn) revert DeskAllowanceTooLow(address(this), allowed, amountIn);
        uint256 balance = token.balanceOf(msg.sender);
        if (balance < amountIn) revert DeskBalanceTooLow(msg.sender, balance, amountIn);
        amountOut = quote(amountIn);
        if (amountOut < minOut) revert SlippageExceeded(amountOut, minOut);
        token.transferFrom(msg.sender, address(this), amountIn);
        points[msg.sender] += amountOut;
        emit Swapped(msg.sender, desk, amountIn, amountOut);
    }

    /// @notice Writes ``rounds`` fresh storage slots. About 22,500 gas per round, so a gas limit set by
    ///         hand below what the rounds need runs out of gas with no revert data.
    function stamp(uint256 rounds) external {
        uint256 top = _ledgerTop;
        for (uint256 i = 0; i < rounds; ++i) {
            _ledger[top + i] = uint256(uint160(msg.sender)) ^ i ^ block.number;
        }
        _ledgerTop = top + rounds;
        stamps[msg.sender] += rounds;
        emit Stamped(msg.sender, rounds);
    }
}
