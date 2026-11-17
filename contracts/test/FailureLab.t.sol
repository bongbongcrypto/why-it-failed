// SPDX-License-Identifier: MIT
pragma solidity 0.8.37;

import {FailureLab} from "../src/FailureLab.sol";
import {LabToken} from "../src/LabToken.sol";

/// Minimal cheatcode interface, written here instead of pulling in a test library.
interface Vm {
    function prank(address) external;
    function startPrank(address) external;
    function stopPrank() external;
    function warp(uint256) external;
    function expectRevert(bytes calldata) external;
}

/// Every refusal test starts from the swap that succeeds in test_swap_succeeds and changes one thing.
contract FailureLabTest {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    LabToken private token;
    FailureLab private lab;
    address private alice = address(uint160(uint256(keccak256("alice"))));
    address private stranger = address(uint160(uint256(keccak256("stranger"))));

    uint256 private constant AMOUNT = 10 ether;
    uint256 private constant START = 1_800_000_000;

    function setUp() public {
        vm.warp(START);
        token = new LabToken();
        lab = new FailureLab(token);
        vm.prank(alice);
        token.faucet();
    }

    // ---- the success case all refusals start from -------------------------------------------

    function _approve(uint256 value) private {
        vm.prank(alice);
        token.approve(address(lab), value);
    }

    function test_swap_succeeds() public {
        _approve(AMOUNT);
        uint256 expected = lab.quote(AMOUNT);
        vm.prank(alice);
        uint256 out = lab.swap(0, AMOUNT, expected, START + 600);
        require(out == expected, "amount out");
        require(out == 19.94 ether, "quote is 2:1 less 0.3%");
        require(lab.points(alice) == expected, "points credited");
        require(token.balanceOf(alice) == 90 ether, "tokens taken");
        require(token.balanceOf(address(lab)) == AMOUNT, "tokens held");
    }

    // ---- 1. allowance ------------------------------------------------------------------------

    function test_refuses_without_allowance() public {
        _approve(AMOUNT - 1);
        uint256 expected = lab.quote(AMOUNT);
        vm.expectRevert(abi.encodeWithSelector(FailureLab.InsufficientAllowance.selector, address(lab), AMOUNT - 1, AMOUNT));
        vm.prank(alice);
        lab.swap(0, AMOUNT, expected, START + 600);
    }

    // ---- 2. deadline -------------------------------------------------------------------------

    function test_refuses_after_deadline() public {
        _approve(AMOUNT);
        uint256 expected = lab.quote(AMOUNT);
        vm.warp(START + 601);
        vm.expectRevert(abi.encodeWithSelector(FailureLab.DeadlinePassed.selector, START + 600, START + 601));
        vm.prank(alice);
        lab.swap(0, AMOUNT, expected, START + 600);
    }

    function test_deadline_equal_to_now_still_succeeds() public {
        _approve(AMOUNT);
        uint256 expected = lab.quote(AMOUNT);
        vm.warp(START + 600);
        vm.prank(alice);
        lab.swap(0, AMOUNT, expected, START + 600);
    }

    // ---- 3. custom error (quota) ---------------------------------------------------------------

    function test_refuses_over_quota() public {
        uint256 amount = lab.MAX_PER_SWAP() + 1;
        _approve(amount);
        vm.expectRevert(abi.encodeWithSelector(FailureLab.QuotaExceeded.selector, amount, lab.MAX_PER_SWAP()));
        vm.prank(alice);
        lab.swap(0, amount, 0, START + 600);
    }

    function test_quota_edge_succeeds() public {
        uint256 amount = lab.MAX_PER_SWAP();
        _approve(amount);
        vm.prank(alice);
        lab.swap(0, amount, 0, START + 600);
    }

    // ---- 4. paused -----------------------------------------------------------------------------

    function test_refuses_on_paused_desk() public {
        _approve(AMOUNT);
        uint256 expected = lab.quote(AMOUNT);
        vm.expectRevert(abi.encodeWithSelector(FailureLab.EnforcedPause.selector, uint8(1)));
        vm.prank(alice);
        lab.swap(1, AMOUNT, expected, START + 600);
    }

    function test_admin_can_unpause_and_others_cannot() public {
        vm.expectRevert(abi.encodeWithSelector(FailureLab.NotAdmin.selector, stranger));
        vm.prank(stranger);
        lab.setDeskPaused(1, false);

        lab.setDeskPaused(1, false); // this test contract deployed the lab, so it is the admin
        _approve(AMOUNT);
        uint256 expected = lab.quote(AMOUNT);
        vm.prank(alice);
        lab.swap(1, AMOUNT, expected, START + 600);
    }

    function test_refuses_unknown_desk() public {
        _approve(AMOUNT);
        uint256 expected = lab.quote(AMOUNT);
        vm.expectRevert(abi.encodeWithSelector(FailureLab.UnknownDesk.selector, uint8(2)));
        vm.prank(alice);
        lab.swap(2, AMOUNT, expected, START + 600);
    }

    // ---- 5. slippage ---------------------------------------------------------------------------

    function test_refuses_on_slippage() public {
        _approve(AMOUNT);
        uint256 expected = lab.quote(AMOUNT);
        vm.expectRevert(abi.encodeWithSelector(FailureLab.SlippageExceeded.selector, expected, expected + 1));
        vm.prank(alice);
        lab.swap(0, AMOUNT, expected + 1, START + 600);
    }

    // ---- 6. out of gas -------------------------------------------------------------------------

    uint256 private constant STAMP_GAS = 200_000;

    function test_stamp_succeeds_within_gas() public {
        vm.prank(alice);
        (bool ok, bytes memory ret) = address(lab).call{gas: STAMP_GAS}(abi.encodeCall(FailureLab.stamp, (1)));
        require(ok, "one round fits");
        require(ret.length == 0, "no return data");
        require(lab.stamps(alice) == 1, "stamped");
    }

    function test_stamp_runs_out_of_gas_with_no_revert_data() public {
        vm.prank(alice);
        (bool ok, bytes memory ret) = address(lab).call{gas: STAMP_GAS}(abi.encodeCall(FailureLab.stamp, (50)));
        require(!ok, "fifty rounds do not fit");
        require(ret.length == 0, "out of gas leaves no revert data");
        require(lab.stamps(alice) == 0, "nothing stamped");
    }

    // ---- token -------------------------------------------------------------------------------

    function test_token_refuses_overdraw() public {
        vm.expectRevert(abi.encodeWithSelector(LabToken.InsufficientBalance.selector, alice, 100 ether, 100 ether + 1));
        vm.prank(alice);
        token.transfer(stranger, 100 ether + 1);
    }
}
