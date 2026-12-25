#            _            _            _             _            _            _
#           / /\         /\ \         /\ \     _    /\ \         /\ \         /\ \
#          / /  \       /  \ \       /  \ \   /\_\ /  \ \____   /  \ \       /  \ \
#         / / /\ \__   / /\ \ \     / /\ \ \_/ / // /\ \_____\ / /\ \ \     / /\ \ \
#        / / /\ \___\ / / /\ \_\   / / /\ \___/ // / /\/___  // / /\ \_\   / / /\ \_\
#        \ \ \ \/___// /_/_ \/_/  / / /  \/____// / /   / / // /_/_ \/_/  / / /_/ / /
#         \ \ \     / /____/\    / / /    / / // / /   / / // /____/\    / / /__\/ /
#     _    \ \ \   / /\____\/   / / /    / / // / /   / / // /\____\/   / / /_____/
#    /_/\__/ / /  / / /______  / / /    / / / \ \ \__/ / // / /______  / / /\ \ \
#    \ \/___/ /  / / /_______\/ / /    / / /   \ \___\/ // / /_______\/ / /  \ \ \
#     \_____\/   \/__________/\/_/     \/_/     \/_____/ \/__________/\/_/    \_\/
#
#     ╔══════════════════════════════════════════════════════════════════════════╗
#     ║  ** Agent Sender - Withdraw Only **                                      ║
#     ║  Scoped drop-in sender for withdrawals and exit-only actions.            ║
#     ╚══════════════════════════════════════════════════════════════════════════╝
#
#     Underscore Protocol License: https://github.com/underscore-finance/underscore-protocol/blob/master/LICENSE.md

# Drop-in ABI & EIP-712 variant of AgentSenderGeneric scoped strictly to withdraw-only / exit actions:
#   • Allowed:
#       - transferFunds (1) — HARD-GATED to wallet-whitelisted recipients only (blocks payees & non-whitelisted)
#       - convertWethToEth (2), convertEthToWeth (3)
#       - withdrawFromYield (11)
#       - removeCollateral (41), repayDebt (43), deleverage (44/45)
#       - confirmWhitelistAddr (60) — finishes owner-initiated pending whitelists after timelock
#       - claimAllLoot (80), claimRevShareAndBonusLoot (81), claimDepositRewards (82), canClaimLootFor
#       - performBatchActions (0) — restricted strictly to the allowed action codes above
#   • Removed from bytecode (impossible to call):
#       - All cheques: createAndPayCheque (4), createCheque (5), payCheque (6)
#       - All swaps / mint-redeem: swapTokens (20), mintOrRedeemAsset (21), confirmMintOrRedeemAsset (22)
#       - All yield deposits / rebalances: depositForYield (10), rebalanceYieldPosition (12)
#       - All debt creation: addCollateral (40), borrow (42)
#       - All liquidity operations (30-33), claimIncentives (50)
#       - Whitelist cancel/remove (61-62), removeSelfAsManager (70)
#       - All x402 / MPP payment paths

# @version 0.4.3
# pragma optimize codesize

initializes: ownership
exports: ownership.__interface__
import contracts.modules.Ownership as ownership

from interfaces import Wallet
from interfaces import AgentWrapperInt
from interfaces import WalletStructs as ws

interface UserWalletConfig:
    def indexOfWhitelist(_addr: address) -> uint256: view

interface UserWallet:
    def walletConfig() -> address: view

struct Signature:
    signature: Bytes[65]
    nonce: uint256
    expiration: uint256

# Exact same 16-field ActionInstruction layout as AgentSenderGeneric / UserWalletSignatureHelper
# so existing EIP-712 hashes (UserWalletSignatureHelper.getBatchActionsHash) and SDK batch encoding work drop-in.
struct ActionInstruction:
    usePrevAmountOut: bool     # Use output from previous instruction as amount
    action: uint8              # Allowed: 1=transfer (whitelist-only), 2=weth2eth, 3=eth2weth, 11=withdrawYield, 41=removeCollat, 43=repayDebt, 60=confirmWhitelist, 80-82=loot
    legoId: uint16             # Protocol/Lego ID
    asset: address             # Primary asset/token (or vaultToken for withdrawals)
    target: address            # Recipient / whitelist address
    amount: uint256            # Primary amount (or max_value for "all")
    asset2: address            # Unused in withdraw-only mode (kept for ABI / EIP-712 parity)
    amount2: uint256           # Unused in withdraw-only mode (kept for ABI / EIP-712 parity)
    minOut1: uint256           # Unused in withdraw-only mode (kept for ABI / EIP-712 parity)
    minOut2: uint256           # Unused in withdraw-only mode (kept for ABI / EIP-712 parity)
    tickLower: int24           # Unused in withdraw-only mode (kept for ABI / EIP-712 parity)
    tickUpper: int24           # Unused in withdraw-only mode (kept for ABI / EIP-712 parity)
    extraData: bytes32         # Protocol-specific extra data
    auxData: bytes32           # Unused in withdraw-only mode (kept for ABI / EIP-712 parity)
    swapInstructions: DynArray[Wallet.SwapInstruction, MAX_SWAP_INSTRUCTIONS]  # Unused (kept for ABI / EIP-712 parity)
    proofs: DynArray[bytes32, MAX_PROOFS]  # Unused (kept for ABI / EIP-712 parity)

event NonceIncremented:
    userWallet: address
    oldNonce: uint256
    newNonce: uint256

currentNonce: public(HashMap[address, uint256])

MAX_INSTRUCTIONS: constant(uint256) = 15
MAX_SWAP_INSTRUCTIONS: constant(uint256) = 5
MAX_PROOFS: constant(uint256) = 25
MAX_DELEVERAGE_WALLET_ASSETS: constant(uint256) = 10

# unified signature validation
ECRECOVER_PRECOMPILE: constant(address) = 0x0000000000000000000000000000000000000001
SIG_PREFIX: constant(bytes32) = 0x1901000000000000000000000000000000000000000000000000000000000000


@deploy
def __init__(
    _undyHq: address,
    _owner: address,
    _minTimeLock: uint256,
    _maxTimeLock: uint256,
):
    ownership.__init__(_undyHq, _owner, _minTimeLock, _maxTimeLock)


##################
# Transfer Funds #
##################


@view
@internal
def _assertWhitelistedRecipient(_userWallet: address, _recipient: address):
    assert _recipient != empty(address) # dev: invalid recipient
    walletConfig: address = staticcall UserWallet(_userWallet).walletConfig()
    assert walletConfig != empty(address) # dev: invalid wallet config
    assert staticcall UserWalletConfig(walletConfig).indexOfWhitelist(_recipient) != 0 # dev: recipient not whitelisted


@external
def transferFunds(
    _agentWrapper: address,
    _userWallet: address,
    _recipient: address,
    _asset: address = empty(address),
    _amount: uint256 = max_value(uint256),
    _sig: Signature = empty(Signature),
) -> (uint256, uint256):
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(1, uint8), _agentWrapper, _userWallet, _recipient, _asset, _amount, _sig.nonce, _sig.expiration)), _sig)
    self._assertWhitelistedRecipient(_userWallet, _recipient)
    return extcall AgentWrapperInt(_agentWrapper).transferFunds(_userWallet, _recipient, _asset, _amount)


#########
# Yield #
#########


@external
def withdrawFromYield(
    _agentWrapper: address,
    _userWallet: address,
    _legoId: uint256,
    _vaultToken: address,
    _amount: uint256 = max_value(uint256),
    _extraData: bytes32 = empty(bytes32),
    _sig: Signature = empty(Signature),
) -> (uint256, address, uint256, uint256):
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(11, uint8), _agentWrapper, _userWallet, _legoId, _vaultToken, _amount, _extraData, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).withdrawFromYield(_userWallet, _legoId, _vaultToken, _amount, _extraData)


#########################
# Debt Exit             #
#########################


@external
def removeCollateral(
    _agentWrapper: address,
    _userWallet: address,
    _legoId: uint256,
    _asset: address,
    _amount: uint256 = max_value(uint256),
    _extraData: bytes32 = empty(bytes32),
    _sig: Signature = empty(Signature),
) -> (uint256, uint256):
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(41, uint8), _agentWrapper, _userWallet, _legoId, _asset, _amount, _extraData, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).removeCollateral(_userWallet, _legoId, _asset, _amount, _extraData)


@external
def repayDebt(
    _agentWrapper: address,
    _userWallet: address,
    _legoId: uint256,
    _paymentAsset: address,
    _paymentAmount: uint256 = max_value(uint256),
    _extraData: bytes32 = empty(bytes32),
    _sig: Signature = empty(Signature),
) -> (uint256, uint256):
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(43, uint8), _agentWrapper, _userWallet, _legoId, _paymentAsset, _paymentAmount, _extraData, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).repayDebt(_userWallet, _legoId, _paymentAsset, _paymentAmount, _extraData)


@external
def deleverage(
    _agentWrapper: address,
    _userWallet: address,
    _legoId: uint256,
    _deleverageAssets: DynArray[ws.DeleverageAsset, MAX_DELEVERAGE_WALLET_ASSETS],
    _autoDeleverageAmount: uint256,
    _extraData: bytes32,
    _sig: Signature = empty(Signature),
) -> (uint256, uint256):
    isSpecific: bool = len(_deleverageAssets) != 0
    isAuto: bool = _autoDeleverageAmount != 0
    assert isSpecific != isAuto # dev: invalid mode

    action: uint8 = convert(44, uint8)
    if isAuto:
        action = convert(45, uint8)
    self._authenticateAccess(_userWallet, keccak256(abi_encode(action, _agentWrapper, _userWallet, _legoId, _deleverageAssets, _autoDeleverageAmount, _extraData, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).deleverage(_userWallet, _legoId, _deleverageAssets, _autoDeleverageAmount, _extraData)


#############
# Whitelist #
#############


@external
def confirmWhitelistAddr(
    _agentWrapper: address,
    _userWallet: address,
    _whitelistAddr: address,
    _sig: Signature = empty(Signature),
) -> bool:
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(60, uint8), _agentWrapper, _userWallet, _whitelistAddr, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).confirmWhitelistAddr(_userWallet, _whitelistAddr)


###################
# Protocol Claims #
###################


@external
def claimAllLoot(
    _agentWrapper: address,
    _userWallet: address,
    _sig: Signature = empty(Signature),
) -> bool:
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(80, uint8), _agentWrapper, _userWallet, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).claimAllLoot(_userWallet)


@external
def claimRevShareAndBonusLoot(
    _agentWrapper: address,
    _userWallet: address,
    _sig: Signature = empty(Signature),
) -> uint256:
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(81, uint8), _agentWrapper, _userWallet, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).claimRevShareAndBonusLoot(_userWallet)


@external
def claimDepositRewards(
    _agentWrapper: address,
    _userWallet: address,
    _sig: Signature = empty(Signature),
) -> uint256:
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(82, uint8), _agentWrapper, _userWallet, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).claimDepositRewards(_userWallet)


@view
@external
def canClaimLootFor(_agentWrapper: address, _userWallet: address) -> bool:
    return staticcall AgentWrapperInt(_agentWrapper).canClaimLootFor(_userWallet)


###############
# Wrapped ETH #
###############


@external
def convertWethToEth(_agentWrapper: address, _userWallet: address, _amount: uint256 = max_value(uint256), _sig: Signature = empty(Signature)) -> (uint256, uint256):
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(2, uint8), _agentWrapper, _userWallet, _amount, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).convertWethToEth(_userWallet, _amount)


@external
def convertEthToWeth(_agentWrapper: address, _userWallet: address, _amount: uint256 = max_value(uint256), _sig: Signature = empty(Signature)) -> (uint256, uint256):
    self._authenticateAccess(_userWallet, keccak256(abi_encode(convert(3, uint8), _agentWrapper, _userWallet, _amount, _sig.nonce, _sig.expiration)), _sig)
    return extcall AgentWrapperInt(_agentWrapper).convertEthToWeth(_userWallet, _amount)


#################
# Batch Actions #
#################


@external
def performBatchActions(
    _agentWrapper: address,
    _userWallet: address,
    _instructions: DynArray[ActionInstruction, MAX_INSTRUCTIONS],
    _sig: Signature = empty(Signature),
) -> bool:
    assert len(_instructions) > 0 # dev: no instructions
    messageHash: bytes32 = keccak256(abi_encode(convert(0, uint8), _agentWrapper, _userWallet, _instructions, _sig.nonce, _sig.expiration))
    self._authenticateAccess(_userWallet, messageHash, _sig)

    prevAmountReceived: uint256 = 0
    for instruction: ActionInstruction in _instructions:
        prevAmountReceived = self._executeAction(_agentWrapper, _userWallet, instruction, prevAmountReceived)

    return True


@internal
def _executeAction(_agentWrapper: address, _userWallet: address, instruction: ActionInstruction, _prevAmount: uint256) -> uint256:
    nextAmount: uint256 = instruction.amount
    if instruction.usePrevAmountOut and _prevAmount != 0:
        nextAmount = _prevAmount

    txUsdValue: uint256 = 0

    # transfer funds (strictly whitelisted recipients only)
    if instruction.action == 1:
        self._assertWhitelistedRecipient(_userWallet, instruction.target)
        nextAmount, txUsdValue = extcall AgentWrapperInt(_agentWrapper).transferFunds(_userWallet, instruction.target, instruction.asset, nextAmount)
        return nextAmount

    # convert weth to eth
    elif instruction.action == 2:
        nextAmount, txUsdValue = extcall AgentWrapperInt(_agentWrapper).convertWethToEth(_userWallet, nextAmount)
        return nextAmount

    # convert eth to weth
    elif instruction.action == 3:
        nextAmount, txUsdValue = extcall AgentWrapperInt(_agentWrapper).convertEthToWeth(_userWallet, nextAmount)
        return nextAmount

    # withdraw from yield
    elif instruction.action == 11:
        underlyingAmount: uint256 = 0
        underlyingToken: address = empty(address)
        underlyingAmount, underlyingToken, nextAmount, txUsdValue = extcall AgentWrapperInt(_agentWrapper).withdrawFromYield(_userWallet, convert(instruction.legoId, uint256), instruction.asset, nextAmount, instruction.extraData)
        return nextAmount

    # remove collateral
    elif instruction.action == 41:
        nextAmount, txUsdValue = extcall AgentWrapperInt(_agentWrapper).removeCollateral(_userWallet, convert(instruction.legoId, uint256), instruction.asset, nextAmount, instruction.extraData)
        return nextAmount

    # repay debt
    elif instruction.action == 43:
        nextAmount, txUsdValue = extcall AgentWrapperInt(_agentWrapper).repayDebt(_userWallet, convert(instruction.legoId, uint256), instruction.asset, nextAmount, instruction.extraData)
        return nextAmount

    # confirm whitelist addr
    elif instruction.action == 60:
        assert not instruction.usePrevAmountOut # dev: cannot use prev amount
        extcall AgentWrapperInt(_agentWrapper).confirmWhitelistAddr(_userWallet, instruction.target)
        return 0

    # claim all loot
    elif instruction.action == 80:
        assert not instruction.usePrevAmountOut # dev: cannot use prev amount
        success: bool = extcall AgentWrapperInt(_agentWrapper).claimAllLoot(_userWallet)
        return convert(success, uint256)

    # claim rev-share and bonus loot
    elif instruction.action == 81:
        assert not instruction.usePrevAmountOut # dev: cannot use prev amount
        return extcall AgentWrapperInt(_agentWrapper).claimRevShareAndBonusLoot(_userWallet)

    # claim deposit rewards
    elif instruction.action == 82:
        assert not instruction.usePrevAmountOut # dev: cannot use prev amount
        return extcall AgentWrapperInt(_agentWrapper).claimDepositRewards(_userWallet)

    else:
        raise "Invalid action"


##################
# Authentication #
##################


@internal
def _authenticateAccess(_userWallet: address, _messageHash: bytes32, _sig: Signature):
    owner: address = ownership.owner
    if msg.sender != owner:
        # check expiration first to prevent DoS
        assert _sig.expiration >= block.timestamp # dev: signature expired

        # check nonce is valid
        assert _sig.nonce == self.currentNonce[_userWallet] # dev: invalid nonce

        # verify signature and check it's from owner
        signer: address = self._verify(_messageHash, _sig)
        assert signer == owner # dev: invalid signer

        # increment nonce for next use
        self._incrementNonce(_userWallet)
    else:
        assert _sig.signature == empty(Bytes[65]) # dev: must be empty
        assert _sig.nonce == 0 # dev: must be 0
        assert _sig.expiration == 0 # dev: must be 0


@view
@internal
def _verify(_messageHash: bytes32, _sig: Signature) -> address:
    # extract signature components
    r: bytes32 = convert(slice(_sig.signature, 0, 32), bytes32)
    s: bytes32 = convert(slice(_sig.signature, 32, 32), bytes32)
    v: uint8 = convert(slice(_sig.signature, 64, 1), uint8)

    # validate v parameter (27 or 28)
    if v < 27:
        v = v + 27
    assert v == 27 or v == 28 # dev: invalid v parameter

    # prevent signature malleability by ensuring s is in lower half of curve order
    s_uint: uint256 = convert(s, uint256)
    assert s_uint != 0 # dev: invalid s value (zero)
    assert s_uint <= convert(0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0, uint256) # dev: invalid s value

    # create digest with EIP-712
    digest: bytes32 = keccak256(concat(SIG_PREFIX, self._domainSeparator(), _messageHash))

    # call ecrecover precompile
    result: Bytes[32] = raw_call(
        ECRECOVER_PRECOMPILE,
        abi_encode(digest, v, r, s),
        max_outsize=32,
        is_static_call=True
    )

    # return recovered address or empty if failed
    if len(result) != 32:
        return empty(address)

    recovered: address = abi_decode(result, address)
    assert recovered != empty(address) # dev: signature recovery failed
    return recovered


@view
@internal
def _domainSeparator() -> bytes32:
    return keccak256(abi_encode(
        keccak256('EIP712Domain(string name,uint256 chainId,address verifyingContract)'),
        keccak256('UnderscoreAgent'),
        chain.id,
        self
    ))


@external
def incrementNonce(_userWallet: address):
    assert msg.sender == ownership.owner # dev: no perms
    self._incrementNonce(_userWallet)


@internal
def _incrementNonce(_userWallet: address):
    oldNonce: uint256 = self.currentNonce[_userWallet]
    self.currentNonce[_userWallet] = oldNonce + 1
    log NonceIncremented(userWallet=_userWallet, oldNonce=oldNonce, newNonce=oldNonce + 1)


@view
@external
def getNonce(_userWallet: address) -> uint256:
    return self.currentNonce[_userWallet]
