import json
import subprocess
import pytest
import boa
from eth_account import Account

from constants import EIGHTEEN_DECIMALS, MAX_UINT256, ZERO_ADDRESS
from config.BluePrint import PARAMS, TOKENS
from contracts.core.userWallet import UserWalletConfig
from conf_utils import filter_logs


FORBIDDEN_FUNCTIONS = {
    "createAndPayCheque",
    "createCheque",
    "payCheque",
    "depositForYield",
    "rebalanceYieldPosition",
    "swapTokens",
    "mintOrRedeemAsset",
    "confirmMintOrRedeemAsset",
    "addCollateral",
    "borrow",
    "addLiquidity",
    "removeLiquidity",
    "addLiquidityConcentrated",
    "removeLiquidityConcentrated",
    "claimIncentives",
    "cancelPendingWhitelistAddr",
    "removeWhitelistAddr",
    "removeSelfAsManager",
}

FORBIDDEN_BATCH_ACTIONS = [4, 5, 6, 10, 12, 20, 21, 22, 30, 31, 32, 33, 40, 42, 50, 61, 62, 70, 99, 255]


@pytest.fixture(scope="module")
def test_signer():
    return Account.from_key("0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80")


@pytest.fixture(scope="module")
def user_wallet_signature_helper():
    return boa.load(
        "contracts/core/agent/UserWalletSignatureHelper.vy",
        name="withdraw_only_sig_helper",
    )


@pytest.fixture(scope="module")
def withdraw_only_sender(undy_hq_deploy, test_signer, fork, starter_agent, switchboard_alpha):
    sender = boa.load(
        "contracts/core/agent/AgentSenderWithdrawOnly.vy",
        undy_hq_deploy,
        test_signer.address,
        PARAMS[fork]["GEN_MIN_CONFIG_TIMELOCK"],
        PARAMS[fork]["GEN_MAX_CONFIG_TIMELOCK"],
        name="agent_sender_withdraw_only",
    )
    starter_agent.addSender(sender, sender=switchboard_alpha.address)
    return sender


@pytest.fixture(scope="module")
def setupAgentTestAsset(user_wallet, alpha_token, alpha_token_whale, mock_ripe, switchboard_alpha):
    def _setup(
        _asset=alpha_token,
        _amount=100 * EIGHTEEN_DECIMALS,
        _whale=alpha_token_whale,
        _user_wallet=user_wallet,
        _price=2 * EIGHTEEN_DECIMALS,
        _lego_id=0,
        _shouldCheckYield=False,
    ):
        mock_ripe.setPrice(_asset, _price)
        _asset.transfer(_user_wallet, _amount, sender=_whale)
        wallet_config = UserWalletConfig.at(_user_wallet.walletConfig())
        wallet_config.updateAssetData(
            _lego_id,
            _asset,
            _shouldCheckYield,
            sender=switchboard_alpha.address,
        )
        return _amount

    yield _setup


@pytest.fixture(scope="module")
def createActionInstruction():
    def _create(
        action,
        usePrevAmountOut=False,
        legoId=0,
        asset=ZERO_ADDRESS,
        target=ZERO_ADDRESS,
        amount=0,
        asset2=ZERO_ADDRESS,
        amount2=0,
        minOut1=0,
        minOut2=0,
        tickLower=0,
        tickUpper=0,
        extraData=b"",
        auxData=b"",
        swapInstructions=None,
        proofs=None,
    ):
        return (
            usePrevAmountOut,
            action,
            legoId,
            asset,
            target,
            amount,
            asset2,
            amount2,
            minOut1,
            minOut2,
            tickLower,
            tickUpper,
            extraData,
            auxData,
            swapInstructions or [],
            proofs or [],
        )

    yield _create


@pytest.fixture
def whitelisted_recipient(user_wallet_config, migrator, sally):
    if user_wallet_config.indexOfWhitelist(sally) == 0:
        user_wallet_config.addWhitelistAddrViaMigrator(sally, sender=migrator.address)
    return sally


def _sign(test_signer, digest, nonce, expiration):
    return (test_signer.unsafe_sign_hash(digest).signature, nonce, expiration)


####################################
# Surface & Forbidden Action Tests #
####################################


def test_abi_excludes_all_forbidden_functions():
    abi = json.loads(
        subprocess.check_output(["vyper", "-f", "abi", "contracts/core/agent/AgentSenderWithdrawOnly.vy"])
    )
    exported = {item["name"] for item in abi if item["type"] == "function"}
    overlap = exported & FORBIDDEN_FUNCTIONS
    assert overlap == set(), f"Forbidden functions found in ABI: {overlap}"

    required = {
        "transferFunds",
        "withdrawFromYield",
        "removeCollateral",
        "repayDebt",
        "deleverage",
        "confirmWhitelistAddr",
        "claimAllLoot",
        "claimRevShareAndBonusLoot",
        "claimDepositRewards",
        "canClaimLootFor",
        "convertWethToEth",
        "convertEthToWeth",
        "performBatchActions",
        "currentNonce",
        "getNonce",
        "incrementNonce",
    }
    assert required.issubset(exported)


@pytest.mark.parametrize("bad_action", FORBIDDEN_BATCH_ACTIONS)
def test_batch_rejects_every_forbidden_action(
    bad_action,
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    test_signer,
    alice,
    createActionInstruction,
):
    instr = createActionInstruction(action=bad_action, target=alice, amount=1)
    # Direct owner call
    with boa.reverts("Invalid action"):
        withdraw_only_sender.performBatchActions(
            starter_agent.address,
            user_wallet.address,
            [instr],
            (b"", 0, 0),
            sender=test_signer.address,
        )

    # Signed broadcaster call — also confirm nonce is unchanged after revert
    nonce_before = withdraw_only_sender.currentNonce(user_wallet.address)
    digest, nonce, exp = user_wallet_signature_helper.getBatchActionsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        [instr],
    )
    sig = _sign(test_signer, digest, nonce, exp)
    with boa.reverts("Invalid action"):
        withdraw_only_sender.performBatchActions(
            starter_agent.address,
            user_wallet.address,
            [instr],
            sig,
            sender=alice,
        )
    assert withdraw_only_sender.currentNonce(user_wallet.address) == nonce_before


########################################
# Whitelist-Only Transfer Enforcement  #
########################################


def test_transfer_succeeds_for_whitelisted_recipient_direct_and_signed(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    alpha_token,
    setupAgentTestAsset,
    whitelisted_recipient,
    test_signer,
    alice,
):
    setupAgentTestAsset(_asset=alpha_token, _amount=50 * EIGHTEEN_DECIMALS)
    send_amt = 10 * EIGHTEEN_DECIMALS

    bal_before = alpha_token.balanceOf(whitelisted_recipient)
    amt_out, _ = withdraw_only_sender.transferFunds(
        starter_agent.address,
        user_wallet.address,
        whitelisted_recipient,
        alpha_token.address,
        send_amt,
        (b"", 0, 0),
        sender=test_signer.address,
    )
    assert amt_out == send_amt
    assert alpha_token.balanceOf(whitelisted_recipient) == bal_before + send_amt

    # Signed via UserWalletSignatureHelper
    digest, nonce, exp = user_wallet_signature_helper.getTransferFundsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        whitelisted_recipient,
        alpha_token.address,
        send_amt,
    )
    sig = _sign(test_signer, digest, nonce, exp)
    amt_out2, _ = withdraw_only_sender.transferFunds(
        starter_agent.address,
        user_wallet.address,
        whitelisted_recipient,
        alpha_token.address,
        send_amt,
        sig,
        sender=alice,
    )
    assert amt_out2 == send_amt
    assert withdraw_only_sender.currentNonce(user_wallet.address) == nonce + 1
    assert alpha_token.balanceOf(whitelisted_recipient) == bal_before + 2 * send_amt


def test_transfer_blocks_non_whitelisted_and_active_payee(
    withdraw_only_sender,
    starter_agent,
    user_wallet,
    user_wallet_config,
    paymaster,
    alpha_token,
    setupAgentTestAsset,
    test_signer,
    bob,
    env,
    createActionInstruction,
):
    setupAgentTestAsset(_asset=alpha_token, _amount=50 * EIGHTEEN_DECIMALS)
    random_addr = env.generate_address("not_whitelisted")
    payee_addr = env.generate_address("active_payee")

    # Non-whitelisted recipient reverts on standalone and batch
    with boa.reverts("recipient not whitelisted"):
        withdraw_only_sender.transferFunds(
            starter_agent.address,
            user_wallet.address,
            random_addr,
            alpha_token.address,
            5 * EIGHTEEN_DECIMALS,
            (b"", 0, 0),
            sender=test_signer.address,
        )

    with boa.reverts("invalid recipient"):
        withdraw_only_sender.transferFunds(
            starter_agent.address,
            user_wallet.address,
            ZERO_ADDRESS,
            alpha_token.address,
            5 * EIGHTEEN_DECIMALS,
            (b"", 0, 0),
            sender=test_signer.address,
        )

    # Register an active payee on the wallet (which UserWallet itself would normally accept)
    global_payee = user_wallet_config.globalPayeeSettings()
    paymaster.addPayee(
        user_wallet.address,
        payee_addr,
        False,  # canPull
        global_payee.defaultPeriodLength,
        0,  # maxNumTxsPerPeriod
        0,  # txCooldownBlocks
        False,  # failOnZeroPrice
        ZERO_ADDRESS,  # primaryAsset
        False,  # onlyPrimaryAsset
        (0, 0, 0),  # unitLimits
        (0, 0, 0),  # usdLimits
        0,  # customStartDelay
        0,  # customActivationLength
        sender=bob,
    )
    boa.env.time_travel(blocks=user_wallet_config.timeLock() + global_payee.startDelay + 1)
    assert user_wallet_config.indexOfPayee(payee_addr) != 0
    assert user_wallet_config.indexOfWhitelist(payee_addr) == 0

    # AgentSenderWithdrawOnly MUST still block transferring to the active payee (standalone & batch)
    with boa.reverts("recipient not whitelisted"):
        withdraw_only_sender.transferFunds(
            starter_agent.address,
            user_wallet.address,
            payee_addr,
            alpha_token.address,
            5 * EIGHTEEN_DECIMALS,
            (b"", 0, 0),
            sender=test_signer.address,
        )

    batch_instr = [
        createActionInstruction(
            action=1,
            asset=alpha_token.address,
            target=payee_addr,
            amount=5 * EIGHTEEN_DECIMALS,
        )
    ]
    with boa.reverts("recipient not whitelisted"):
        withdraw_only_sender.performBatchActions(
            starter_agent.address,
            user_wallet.address,
            batch_instr,
            (b"", 0, 0),
            sender=test_signer.address,
        )


#####################################################
# Allowed Withdraw-Only Actions & Signature Parity  #
#####################################################


def test_withdraw_from_yield_and_chained_batch_transfer_signed(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    starter_agent_sender,
    user_wallet,
    yield_underlying_token,
    yield_vault_token,
    yield_underlying_token_whale,
    setupAgentTestAsset,
    whitelisted_recipient,
    test_signer,
    charlie,
    alice,
    createActionInstruction,
):
    # Seed a yield position first via existing test sender (simulating existing user vault shares)
    deposit_amt = setupAgentTestAsset(
        _asset=yield_underlying_token,
        _amount=60 * EIGHTEEN_DECIMALS,
        _whale=yield_underlying_token_whale,
        _price=5 * EIGHTEEN_DECIMALS,
        _lego_id=2,
    )
    starter_agent_sender.depositForYield(
        starter_agent.address,
        user_wallet.address,
        2,
        yield_underlying_token.address,
        yield_vault_token.address,
        deposit_amt,
        b"",
        (b"", 0, 0),
        sender=charlie,
    )
    vault_bal = yield_vault_token.balanceOf(user_wallet.address)
    assert vault_bal > 0

    # 1) Standalone signed withdrawFromYield (half)
    half_shares = vault_bal // 2
    digest, nonce, exp = user_wallet_signature_helper.getWithdrawFromYieldHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        2,
        yield_vault_token.address,
        half_shares,
        b"",
    )
    sig = _sign(test_signer, digest, nonce, exp)
    _, underlying, received, _ = withdraw_only_sender.withdrawFromYield(
        starter_agent.address,
        user_wallet.address,
        2,
        yield_vault_token.address,
        half_shares,
        b"",
        sig,
        sender=alice,
    )
    assert underlying == yield_underlying_token.address
    assert received > 0

    # 2) Signed chained batch: withdrawFromYield (remaining) -> transferFunds(usePrevAmountOut=True) to whitelisted dest
    rem_shares = yield_vault_token.balanceOf(user_wallet.address)
    instructions = [
        createActionInstruction(
            action=11,
            legoId=2,
            asset=yield_vault_token.address,
            amount=rem_shares,
        ),
        createActionInstruction(
            action=1,
            usePrevAmountOut=True,
            asset=yield_underlying_token.address,
            target=whitelisted_recipient,
            amount=MAX_UINT256,
        ),
    ]
    digest_b, nonce_b, exp_b = user_wallet_signature_helper.getBatchActionsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        instructions,
    )
    sig_b = _sign(test_signer, digest_b, nonce_b, exp_b)
    recip_before = yield_underlying_token.balanceOf(whitelisted_recipient)
    assert withdraw_only_sender.performBatchActions(
        starter_agent.address,
        user_wallet.address,
        instructions,
        sig_b,
        sender=alice,
    )
    assert yield_vault_token.balanceOf(user_wallet.address) == 0
    assert yield_underlying_token.balanceOf(whitelisted_recipient) > recip_before


def test_confirm_whitelist_standalone_and_batch_signed(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    user_wallet_config,
    kernel,
    bob,
    alice,
    test_signer,
    env,
    createActionInstruction,
):
    addr1 = env.generate_address("wl_addr_1")
    addr2 = env.generate_address("wl_addr_2")

    kernel.addPendingWhitelistAddr(user_wallet.address, addr1, sender=bob)
    kernel.addPendingWhitelistAddr(user_wallet.address, addr2, sender=bob)
    boa.env.time_travel(blocks=user_wallet_config.timeLock())

    # Standalone signed confirmWhitelistAddr (action 60)
    digest, nonce, exp = user_wallet_signature_helper.getConfirmWhitelistAddrHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        addr1,
    )
    sig = _sign(test_signer, digest, nonce, exp)
    assert withdraw_only_sender.confirmWhitelistAddr(
        starter_agent.address,
        user_wallet.address,
        addr1,
        sig,
        sender=alice,
    )
    assert user_wallet_config.indexOfWhitelist(addr1) != 0

    # Batch signed confirmWhitelistAddr (action 60)
    instr = [createActionInstruction(action=60, target=addr2)]
    digest2, nonce2, exp2 = user_wallet_signature_helper.getBatchActionsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        instr,
    )
    sig2 = _sign(test_signer, digest2, nonce2, exp2)
    assert withdraw_only_sender.performBatchActions(
        starter_agent.address,
        user_wallet.address,
        instr,
        sig2,
        sender=alice,
    )
    assert user_wallet_config.indexOfWhitelist(addr2) != 0


def test_weth_eth_conversions_standalone_and_batch_signed(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    weth,
    fork,
    mock_ripe,
    test_signer,
    alice,
    createActionInstruction,
):
    eth_addr = TOKENS[fork]["ETH"]
    mock_ripe.setPrice(eth_addr, 3000 * EIGHTEEN_DECIMALS)
    mock_ripe.setPrice(weth, 3000 * EIGHTEEN_DECIMALS)
    amount = 1 * EIGHTEEN_DECIMALS
    # Keep > amount ETH so UserWallet._deregisterAsset(ETH) is not triggered by 0 ETH balance
    boa.env.set_balance(user_wallet.address, 3 * EIGHTEEN_DECIMALS)

    # Signed convertEthToWeth (action 3)
    digest, nonce, exp = user_wallet_signature_helper.getConvertEthToWethHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        amount,
    )
    sig = _sign(test_signer, digest, nonce, exp)
    weth_out, _ = withdraw_only_sender.convertEthToWeth(
        starter_agent.address,
        user_wallet.address,
        amount,
        sig,
        sender=alice,
    )
    assert weth_out == amount
    assert weth.balanceOf(user_wallet.address) >= amount

    # Signed convertWethToEth (action 2)
    digest2, nonce2, exp2 = user_wallet_signature_helper.getConvertWethToEthHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        amount,
    )
    sig2 = _sign(test_signer, digest2, nonce2, exp2)
    eth_out, _ = withdraw_only_sender.convertWethToEth(
        starter_agent.address,
        user_wallet.address,
        amount,
        sig2,
        sender=alice,
    )
    assert eth_out == amount

    # Batch ETH -> WETH -> ETH roundtrip
    instrs = [
        createActionInstruction(action=3, amount=amount // 2),
        createActionInstruction(action=2, usePrevAmountOut=True, amount=MAX_UINT256),
    ]
    digest3, nonce3, exp3 = user_wallet_signature_helper.getBatchActionsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        instrs,
    )
    sig3 = _sign(test_signer, digest3, nonce3, exp3)
    assert withdraw_only_sender.performBatchActions(
        starter_agent.address,
        user_wallet.address,
        instrs,
        sig3,
        sender=alice,
    )


def test_debt_exit_actions_deleverage_repay_and_remove_collateral(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    lego_ripe,
    lego_book,
    mock_ripe,
    mock_green_token,
    mock_usdc,
    test_signer,
    alice,
):
    lego_id = lego_book.getRegId(lego_ripe)
    debt = 400 * EIGHTEEN_DECIMALS
    repay_amt = 100 * EIGHTEEN_DECIMALS
    mock_ripe.setPrice(mock_green_token, EIGHTEEN_DECIMALS)
    mock_ripe.setPrice(mock_usdc, EIGHTEEN_DECIMALS)
    mock_ripe.setUserDebt(user_wallet.address, debt)

    # Signed deleverage (specific mode, action 44)
    assets = [(1, mock_usdc.address, repay_amt)]
    digest, nonce, exp = user_wallet_signature_helper.getDeleverageHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        lego_id,
        assets,
        0,
        b"",
    )
    sig = _sign(test_signer, digest, nonce, exp)
    repaid, _ = withdraw_only_sender.deleverage(
        starter_agent.address,
        user_wallet.address,
        lego_id,
        assets,
        0,
        b"",
        sig,
        sender=alice,
    )
    assert repaid == repay_amt
    assert mock_ripe.userDebt(user_wallet.address) == debt - repay_amt

    # Signed deleverage (auto mode, action 45)
    digest2, nonce2, exp2 = user_wallet_signature_helper.getDeleverageHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        lego_id,
        [],
        repay_amt,
        b"",
    )
    sig2 = _sign(test_signer, digest2, nonce2, exp2)
    repaid2, _ = withdraw_only_sender.deleverage(
        starter_agent.address,
        user_wallet.address,
        lego_id,
        [],
        repay_amt,
        b"",
        sig2,
        sender=alice,
    )
    assert repaid2 == repay_amt
    assert mock_ripe.userDebt(user_wallet.address) == debt - 2 * repay_amt

    # Invalid deleverage modes (neither or both) revert before signature check
    with boa.reverts("invalid mode"):
        withdraw_only_sender.deleverage(
            starter_agent.address,
            user_wallet.address,
            lego_id,
            [],
            0,
            b"",
            (b"", 0, 0),
            sender=test_signer.address,
        )
    with boa.reverts("invalid mode"):
        withdraw_only_sender.deleverage(
            starter_agent.address,
            user_wallet.address,
            lego_id,
            assets,
            repay_amt,
            b"",
            (b"", 0, 0),
            sender=test_signer.address,
        )


def test_repay_debt_and_remove_collateral_standalone_and_batch_signed(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    starter_agent_sender,
    user_wallet,
    mock_dex_asset,
    mock_dex_debt_token,
    mock_dex_lego,
    mock_ripe,
    setupAgentTestAsset,
    whale,
    charlie,
    test_signer,
    alice,
    createActionInstruction,
):
    setupAgentTestAsset(
        _asset=mock_dex_asset,
        _amount=1000 * EIGHTEEN_DECIMALS,
        _whale=whale,
        _price=2 * EIGHTEEN_DECIMALS,
        _lego_id=3,
        _shouldCheckYield=False,
    )
    mock_ripe.setPrice(mock_dex_debt_token, EIGHTEEN_DECIMALS)
    mock_dex_lego.setLegoAccess(mock_dex_lego.address, sender=user_wallet.address)

    # Seed pre-existing collateral & debt via old sender (simulating existing position)
    starter_agent_sender.addCollateral(
        starter_agent.address, user_wallet.address, 3, mock_dex_asset.address, 300 * EIGHTEEN_DECIMALS, b"", (b"", 0, 0), sender=charlie
    )
    starter_agent_sender.borrow(
        starter_agent.address, user_wallet.address, 3, mock_dex_debt_token.address, 500 * EIGHTEEN_DECIMALS, b"", (b"", 0, 0), sender=charlie
    )

    # Signed standalone repayDebt (action 43)
    d1, n1, e1 = user_wallet_signature_helper.getRepayDebtHash(
        withdraw_only_sender.address, starter_agent.address, user_wallet.address, 3, mock_dex_debt_token.address, 100 * EIGHTEEN_DECIMALS, b""
    )
    repaid, _ = withdraw_only_sender.repayDebt(
        starter_agent.address, user_wallet.address, 3, mock_dex_debt_token.address, 100 * EIGHTEEN_DECIMALS, b"", _sign(test_signer, d1, n1, e1), sender=alice
    )
    assert repaid == 100 * EIGHTEEN_DECIMALS

    # Signed standalone removeCollateral (action 41)
    d2, n2, e2 = user_wallet_signature_helper.getRemoveCollateralHash(
        withdraw_only_sender.address, starter_agent.address, user_wallet.address, 3, mock_dex_asset.address, 50 * EIGHTEEN_DECIMALS, b""
    )
    removed, _ = withdraw_only_sender.removeCollateral(
        starter_agent.address, user_wallet.address, 3, mock_dex_asset.address, 50 * EIGHTEEN_DECIMALS, b"", _sign(test_signer, d2, n2, e2), sender=alice
    )
    assert removed == 50 * EIGHTEEN_DECIMALS

    # Signed batch: repayDebt (43) + removeCollateral (41)
    instrs = [
        createActionInstruction(action=43, legoId=3, asset=mock_dex_debt_token.address, amount=100 * EIGHTEEN_DECIMALS),
        createActionInstruction(action=41, legoId=3, asset=mock_dex_asset.address, amount=50 * EIGHTEEN_DECIMALS),
    ]
    d3, n3, e3 = user_wallet_signature_helper.getBatchActionsHash(
        withdraw_only_sender.address, starter_agent.address, user_wallet.address, instrs
    )
    assert withdraw_only_sender.performBatchActions(
        starter_agent.address, user_wallet.address, instrs, _sign(test_signer, d3, n3, e3), sender=alice
    )
    assert mock_dex_debt_token.balanceOf(user_wallet.address) == 300 * EIGHTEEN_DECIMALS


def test_auth_and_validation_edge_cases(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    alpha_token,
    setupAgentTestAsset,
    whitelisted_recipient,
    test_signer,
    alice,
    createActionInstruction,
):
    setupAgentTestAsset(_asset=alpha_token, _amount=20 * EIGHTEEN_DECIMALS)
    amt = 1 * EIGHTEEN_DECIMALS

    # Zero address recipient rejected
    with boa.reverts("invalid recipient"):
        withdraw_only_sender.transferFunds(
            starter_agent.address, user_wallet.address, ZERO_ADDRESS, alpha_token.address, amt, (b"", 0, 0), sender=test_signer.address
        )

    # Empty batch rejected
    with boa.reverts("no instructions"):
        withdraw_only_sender.performBatchActions(
            starter_agent.address, user_wallet.address, [], (b"", 0, 0), sender=test_signer.address
        )

    # Owner direct call with non-empty sig / nonce / expiration rejected
    with boa.reverts("must be 0"):
        withdraw_only_sender.transferFunds(
            starter_agent.address, user_wallet.address, whitelisted_recipient, alpha_token.address, amt, (b"", 1, 0), sender=test_signer.address
        )

    # Expired signature rejected
    d_exp, n_exp, _ = user_wallet_signature_helper.getTransferFundsHash(
        withdraw_only_sender.address, starter_agent.address, user_wallet.address, whitelisted_recipient, alpha_token.address, amt, 0, 1
    )
    with boa.reverts("signature expired"):
        withdraw_only_sender.transferFunds(
            starter_agent.address, user_wallet.address, whitelisted_recipient, alpha_token.address, amt, _sign(test_signer, d_exp, n_exp, 1), sender=alice
        )

    # Wrong signer rejected
    wrong_signer = Account.from_key("0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d")
    d_bad, n_bad, e_bad = user_wallet_signature_helper.getTransferFundsHash(
        withdraw_only_sender.address, starter_agent.address, user_wallet.address, whitelisted_recipient, alpha_token.address, amt
    )
    with boa.reverts("invalid signer"):
        withdraw_only_sender.transferFunds(
            starter_agent.address, user_wallet.address, whitelisted_recipient, alpha_token.address, amt, _sign(wrong_signer, d_bad, n_bad, e_bad), sender=alice
        )

    # Non-owner cannot incrementNonce
    with boa.reverts("no perms"):
        withdraw_only_sender.incrementNonce(user_wallet.address, sender=alice)

    # usePrevAmountOut=True rejected for actions 60, 80, 81, 82
    for action_code in (60, 80, 81, 82):
        instr = [createActionInstruction(action=action_code, usePrevAmountOut=True, target=whitelisted_recipient)]
        with boa.reverts("cannot use prev amount"):
            withdraw_only_sender.performBatchActions(
                starter_agent.address, user_wallet.address, instr, (b"", 0, 0), sender=test_signer.address
            )


def test_loot_claim_actions_signed(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    test_signer,
    alice,
    createActionInstruction,
):
    assert withdraw_only_sender.canClaimLootFor(starter_agent.address, user_wallet.address) is True

    digest, nonce, exp = user_wallet_signature_helper.getClaimAllLootHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
    )
    sig = _sign(test_signer, digest, nonce, exp)
    res = withdraw_only_sender.claimAllLoot(
        starter_agent.address,
        user_wallet.address,
        sig,
        sender=alice,
    )
    assert res is False
    assert filter_logs(withdraw_only_sender, "AgentAction")[0].action == 80

    # Signed claimRevShareAndBonusLoot (action 81) — auth succeeds, LootDistributor reverts when empty
    d81, n81, e81 = user_wallet_signature_helper.getClaimRevShareAndBonusLootHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
    )
    with boa.reverts("no assets claimed"):
        withdraw_only_sender.claimRevShareAndBonusLoot(
            starter_agent.address,
            user_wallet.address,
            _sign(test_signer, d81, n81, e81),
            sender=alice,
        )

    # Signed claimDepositRewards (action 82) — auth succeeds, LootDistributor reverts when empty
    d82, n82, e82 = user_wallet_signature_helper.getClaimDepositRewardsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
    )
    with boa.reverts("nothing to claim"):
        withdraw_only_sender.claimDepositRewards(
            starter_agent.address,
            user_wallet.address,
            _sign(test_signer, d82, n82, e82),
            sender=alice,
        )

    # Batch action 80 succeeds; batch 81/82 forward cleanly to LootDistributor
    instr = [createActionInstruction(action=80)]
    digest2, nonce2, exp2 = user_wallet_signature_helper.getBatchActionsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        instr,
    )
    sig2 = _sign(test_signer, digest2, nonce2, exp2)
    assert withdraw_only_sender.performBatchActions(
        starter_agent.address,
        user_wallet.address,
        instr,
        sig2,
        sender=alice,
    )
    with boa.reverts("no assets claimed"):
        withdraw_only_sender.performBatchActions(
            starter_agent.address,
            user_wallet.address,
            [createActionInstruction(action=81)],
            (b"", 0, 0),
            sender=test_signer.address,
        )
    with boa.reverts("nothing to claim"):
        withdraw_only_sender.performBatchActions(
            starter_agent.address,
            user_wallet.address,
            [createActionInstruction(action=82)],
            (b"", 0, 0),
            sender=test_signer.address,
        )


def test_signature_replay_and_nonce_invalidation(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    alpha_token,
    setupAgentTestAsset,
    whitelisted_recipient,
    test_signer,
    alice,
):
    setupAgentTestAsset(_asset=alpha_token, _amount=20 * EIGHTEEN_DECIMALS)
    amt = 1 * EIGHTEEN_DECIMALS

    digest, nonce, exp = user_wallet_signature_helper.getTransferFundsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        whitelisted_recipient,
        alpha_token.address,
        amt,
    )
    sig = _sign(test_signer, digest, nonce, exp)

    # First execution succeeds
    withdraw_only_sender.transferFunds(
        starter_agent.address,
        user_wallet.address,
        whitelisted_recipient,
        alpha_token.address,
        amt,
        sig,
        sender=alice,
    )

    # Replay fails
    with boa.reverts("invalid nonce"):
        withdraw_only_sender.transferFunds(
            starter_agent.address,
            user_wallet.address,
            whitelisted_recipient,
            alpha_token.address,
            amt,
            sig,
            sender=alice,
        )

    # Sign next nonce, then owner increments nonce to invalidate
    digest2, nonce2, exp2 = user_wallet_signature_helper.getTransferFundsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        whitelisted_recipient,
        alpha_token.address,
        amt,
    )
    sig2 = _sign(test_signer, digest2, nonce2, exp2)
    withdraw_only_sender.incrementNonce(user_wallet.address, sender=test_signer.address)

    with boa.reverts("invalid nonce"):
        withdraw_only_sender.transferFunds(
            starter_agent.address,
            user_wallet.address,
            whitelisted_recipient,
            alpha_token.address,
            amt,
            sig2,
            sender=alice,
        )


def test_native_eth_transfer_and_zero_recipient_batch(
    fork,
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    mock_ripe,
    whitelisted_recipient,
    bob,
    test_signer,
    alice,
    createActionInstruction,
):
    from config.BluePrint import TOKENS

    mock_ripe.setPrice(TOKENS[fork]["ETH"], 3000 * EIGHTEEN_DECIMALS)
    # Keep remainder ETH > 0 to avoid deployed UserWallet._deregisterAsset(ETH) quirk
    boa.env.set_balance(user_wallet.address, 5 * EIGHTEEN_DECIMALS)
    amt = 1 * EIGHTEEN_DECIMALS

    # Non-whitelisted native ETH transfer reverts (both standalone and batch)
    with boa.reverts("recipient not whitelisted"):
        withdraw_only_sender.transferFunds(
            starter_agent.address,
            user_wallet.address,
            bob,
            ZERO_ADDRESS,
            amt,
            (b"", 0, 0),
            sender=test_signer.address,
        )

    # Batch opcode 1 to ZERO_ADDRESS reverts "invalid recipient"
    with boa.reverts("invalid recipient"):
        withdraw_only_sender.performBatchActions(
            starter_agent.address,
            user_wallet.address,
            [createActionInstruction(action=1, asset=ZERO_ADDRESS, target=ZERO_ADDRESS, amount=amt)],
            (b"", 0, 0),
            sender=test_signer.address,
        )

    # Whitelisted native ETH transfer succeeds via EIP-712 signature
    before_bal = boa.env.get_balance(whitelisted_recipient)
    digest, nonce, exp = user_wallet_signature_helper.getTransferFundsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        whitelisted_recipient,
        ZERO_ADDRESS,
        amt,
    )
    sent_amt, _ = withdraw_only_sender.transferFunds(
        starter_agent.address,
        user_wallet.address,
        whitelisted_recipient,
        ZERO_ADDRESS,
        amt,
        _sign(test_signer, digest, nonce, exp),
        sender=alice,
    )
    assert sent_amt == amt
    assert boa.env.get_balance(whitelisted_recipient) == before_bal + amt

    # Whitelisted native ETH transfer via batch opcode 1 succeeds
    instr = [createActionInstruction(action=1, asset=ZERO_ADDRESS, target=whitelisted_recipient, amount=amt)]
    d_b, n_b, e_b = user_wallet_signature_helper.getBatchActionsHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        instr,
    )
    assert withdraw_only_sender.performBatchActions(
        starter_agent.address,
        user_wallet.address,
        instr,
        _sign(test_signer, d_b, n_b, e_b),
        sender=alice,
    )
    assert boa.env.get_balance(whitelisted_recipient) == before_bal + 2 * amt


def test_deleverage_auth_replay_and_use_prev_amount_zero(
    withdraw_only_sender,
    user_wallet_signature_helper,
    starter_agent,
    user_wallet,
    alpha_token,
    setupAgentTestAsset,
    whitelisted_recipient,
    test_signer,
    alice,
    createActionInstruction,
):
    setupAgentTestAsset(_asset=alpha_token, _amount=10 * EIGHTEEN_DECIMALS)

    # Expired deleverage signature rejected
    d_exp, n_exp, _ = user_wallet_signature_helper.getDeleverageHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        1,
        [],
        100 * EIGHTEEN_DECIMALS,
        b"",
        0,
        1,
    )
    with boa.reverts("signature expired"):
        withdraw_only_sender.deleverage(
            starter_agent.address,
            user_wallet.address,
            1,
            [],
            100 * EIGHTEEN_DECIMALS,
            b"",
            _sign(test_signer, d_exp, n_exp, 1),
            sender=alice,
        )

    # Wrong signer rejected on deleverage
    wrong_signer = Account.from_key("0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d")
    d_w, n_w, e_w = user_wallet_signature_helper.getDeleverageHash(
        withdraw_only_sender.address,
        starter_agent.address,
        user_wallet.address,
        1,
        [],
        100 * EIGHTEEN_DECIMALS,
        b"",
    )
    with boa.reverts("invalid signer"):
        withdraw_only_sender.deleverage(
            starter_agent.address,
            user_wallet.address,
            1,
            [],
            100 * EIGHTEEN_DECIMALS,
            b"",
            _sign(wrong_signer, d_w, n_w, e_w),
            sender=alice,
        )

    # usePrevAmountOut=True when previous action outputs 0 (claimAllLoot returns 0) reverts cleanly on transferFunds
    zero_chain = [
        createActionInstruction(action=80),
        createActionInstruction(
            action=1,
            usePrevAmountOut=True,
            asset=alpha_token.address,
            target=whitelisted_recipient,
            amount=0,
        ),
    ]
    with boa.reverts("no amt"):
        withdraw_only_sender.performBatchActions(
            starter_agent.address,
            user_wallet.address,
            zero_chain,
            (b"", 0, 0),
            sender=test_signer.address,
        )


