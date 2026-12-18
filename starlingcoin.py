#!/usr/bin/env python3
"""
Starling Coin: node, wallet and SHA-256 miner.

EXPERIMENTAL SOFTWARE. This code has not had an independent security audit, so don't rely
on these coins having any value.

Run:  python starlingcoin.py        Help:  python starlingcoin.py --help
"""
import argparse
import functools
import hashlib
import heapq
import hmac
import ipaddress
import json
import os
import random
import re
import secrets
import socket
import struct
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

try:
    from cryptography.exceptions import InvalidSignature, InvalidTag
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey, Ed25519PublicKey)
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
except ImportError:
    sys.exit("Missing a library. Run this first:  python -m pip install cryptography")

import mining

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = "0.11.0"

# ---------------------------------------------------------------- network rules
# network.json names the network and its launch. Changing it, or any rule below,
# makes a different network.
with open(os.path.join(HERE, "network.json"), encoding="utf-8") as _f:
    CONFIG = json.load(_f)
NAME = CONFIG["name"]
TICKER = CONFIG["ticker"]
NETWORK = CONFIG["network"]
LAUNCH_TIME = CONFIG["launch_time"]     # no block may be dated before this

DISCLAIMER = "Not connected with Starling Bank or any other company."
# Public half of the project's checkpoint key, or "" for none. See "Checkpoints" below.
CHECKPOINT_KEY = CONFIG.get("checkpoint_key", "")
# Whether blocks may be mined by Bitcoin mining machines. Every node must use the same setting.
ASIC_MINING = CONFIG.get("asic_mining", False) is True

UNIT = 100_000_000                      # 1 coin = 100,000,000 units
START_REWARD = 50 * UNIT
HALVING_INTERVAL = 1_000_000            # at most ~100 million coins
BLOCK_SECONDS = 30
DIFFICULTY_HALF_LIFE = 900              # 15 minutes without a block halves the difficulty
EASIEST_TARGET = 2 ** 232 - 1           # about 17 million hashes
MATURITY = 100                          # confirmations before mined coins can be spent
MAX_BLOCK_TXS = 1000
MAX_BLOCK_BYTES = 500_000
MAX_FUTURE_SECONDS = 120                # a wider limit would reward miners who lie about the time
PAYMENT_CHECKS = 6                      # confirmations before a payment is shown as confirmed
SPEED_BLOCKS = 30                       # blocks used to estimate the network's speed
SETTLED_DEPTH = 20                      # how far behind the newest block checkpoints are made
MAX_REORG = 200                         # never undo more than this many blocks

# Local policy. Nodes can differ on these without splitting the network.
DEFAULT_PORT = 9444
MIN_FEE = UNIT // 1000
MAX_MEMPOOL = 5000
MAX_PER_SENDER = 25
MAX_BODY = 1_500_000                    # biggest request or reply between nodes
SMALL_BODY = 64 * 1024
MAX_CONTAINERS = 20_000                 # lists and objects allowed in one message
MAX_OUTBOUND = 8
MAX_BOOK = 500
MAX_CONNECTIONS = 128
MAX_CONNECTIONS_PER_IP = 8
REQUEST_SECONDS = 60
BAN_SECONDS = 3600
RATE_PER_SECOND, RATE_BURST = 20, 200
MAX_UNITS = 2 * START_REWARD * HALVING_INTERVAL


class Invalid(Exception):
    """Breaks the rules."""


class NotNow(Invalid):
    """Can't be accepted at the moment, but the sender may be honest."""


# --------------------------------------------------------------------- helpers
def sha256d(data):
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def parse_json(raw):
    """Read JSON from a stranger. Counting brackets first stops small messages that
    would unpack into hundreds of megabytes."""
    if raw.count(b"[") + raw.count(b"{") > MAX_CONTAINERS:
        raise Invalid("Message is too complicated.")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise Invalid("Message isn't valid JSON.") from None


def is_hex(value, length):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None


def is_int(value, low, high):
    return type(value) is int and low <= value <= high


def format_amount(units):
    text = f"{units // UNIT:,}.{units % UNIT:08d}".rstrip("0")
    whole, _, part = text.partition(".")
    return f"{whole}.{part.ljust(2, '0')}"


def format_speed(rate):
    """Hashes a second in the units miners use, such as 1.21 TH/s."""
    units = ["H/s", "KH/s", "MH/s", "GH/s", "TH/s", "PH/s", "EH/s"]
    while rate >= 999.995 and len(units) > 1:
        rate, units = rate / 1000, units[1:]
    return f"{rate:,.0f} {units[0]}" if units[0] == "H/s" else f"{rate:,.2f} {units[0]}"


def parse_amount(text):
    text = str(text).strip().replace(",", "")
    if not re.fullmatch(r"[0-9]{1,12}(\.[0-9]{1,8})?", text):
        raise Invalid("Enter an amount such as 12.5 (up to 8 decimal places).")
    whole, _, part = text.partition(".")
    return int(whole) * UNIT + int(part.ljust(8, "0"))


@functools.lru_cache(maxsize=50_000)
def address_from_public_key(public_hex):
    body = "ST" + sha256d(bytes.fromhex(public_hex)).hex()[:40]
    return body + sha256d(body.encode()).hex()[:8]


def is_address(value):
    return (isinstance(value, str) and re.fullmatch(r"ST[0-9a-f]{48}", value) is not None
            and sha256d(value[:42].encode()).hex()[:8] == value[42:])


def block_reward(height):
    halvings = (height - 1) // HALVING_INTERVAL
    return START_REWARD >> halvings if halvings < 64 else 0


def write_private(path, data):
    """Replace a file in one step, readable only by its owner."""
    temp = path + ".tmp"
    if os.path.exists(temp):
        os.remove(temp)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def default_folder():
    """Next to the source code, or in the user's own folder for the packaged apps."""
    if not getattr(sys, "frozen", False):
        return os.path.join(HERE, "data")
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, NETWORK)


def lock_folder(folder):
    """Stop two copies writing to the same wallet. Keep the returned file open."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    handle = open(os.path.join(folder, ".lock"), "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise Invalid(f"{NAME} is already running with this data folder.") from None
    return handle


# ---------------------------------------------------------------- transactions
TX_FIELDS = {"network", "from", "to", "amount", "fee", "nonce", "sig"}
COINBASE_FIELDS = {"coinbase", "to", "amount"}


def txid(tx):
    return sha256d(canonical(tx)).hex()


def signing_bytes(tx):
    return canonical({k: v for k, v in tx.items() if k != "sig"})


def check_shape(tx):
    """The quick checks, which also limit how big a payment can be."""
    if not isinstance(tx, dict) or set(tx) != TX_FIELDS:
        raise Invalid("Payment has the wrong fields.")
    if tx["network"] != NETWORK:
        raise Invalid("Payment is for a different network.")
    if not is_hex(tx["from"], 64) or not is_hex(tx["sig"], 128):
        raise Invalid("Payment key or signature is malformed.")
    if not is_address(tx["to"]):
        raise Invalid("That address isn't valid. Check for a typo.")
    if not is_int(tx["amount"], 1, MAX_UNITS) or not is_int(tx["fee"], 0, MAX_UNITS):
        raise Invalid("Payment amount or fee is out of range.")
    if not is_int(tx["nonce"], 0, 2 ** 53):
        raise Invalid("Payment number is out of range.")


def check_tx(tx):
    """Check everything about a payment that doesn't depend on balances."""
    check_shape(tx)
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(tx["from"])).verify(
            bytes.fromhex(tx["sig"]), signing_bytes(tx))
    except (InvalidSignature, ValueError):
        raise Invalid("Payment signature is wrong.") from None


def check_reward_shape(tx):
    if (not isinstance(tx, dict) or set(tx) != COINBASE_FIELDS or not is_int(tx["coinbase"], 1, 2 ** 53)
            or not is_address(tx["to"]) or not is_int(tx["amount"], 0, MAX_UNITS)):
        raise Invalid("Block's mining reward is malformed.")


def apply_tx(tx, read, changes):
    """Move the money. `read` gets (spendable balance, next payment number)."""
    sender = address_from_public_key(tx["from"])
    balance, nonce = read(sender)
    if tx["nonce"] != nonce:
        raise Invalid("Payment is out of order or has already been used.")
    if balance < tx["amount"] + tx["fee"]:
        raise Invalid("Not enough spendable coins for that amount plus the fee.")
    changes[sender] = (balance - tx["amount"] - tx["fee"], nonce + 1)
    to_balance, to_nonce = read(tx["to"])
    changes[tx["to"]] = (to_balance + tx["amount"], to_nonce)


# ---------------------------------------------------------------------- blocks
def merkle_root(txs):
    level = [hashlib.sha256(b"\x00" + sha256d(canonical(tx))).digest() for tx in txs]
    while len(level) > 1:
        paired = [hashlib.sha256(b"\x01" + level[i] + level[i + 1]).digest()
                  for i in range(0, len(level) - 1, 2)]
        if len(level) % 2:
            paired.append(level[-1])
        level = paired
    return level[0].hex()


def header_prefix(block):
    return (struct.pack(">I", 1) + bytes.fromhex(block["prev"]) + bytes.fromhex(block["merkle"])
            + struct.pack(">Q", block["time"]) + bytes.fromhex(block["target"]))


def seal(block):
    """What a mining machine works on: a hash covering everything in our header but the nonce."""
    return sha256d(header_prefix(block))


def proof_hash(sealed, proof):
    """Hash a Bitcoin-style header, as explained in stratum.py. Bitcoin reads hashes backwards."""
    raw = bytes.fromhex(proof)
    return sha256d(raw[:4] + sealed + raw[4:])[::-1].hex()


def is_nonce(nonce):
    """Our own miner uses a number. Mining machines send the rest of their header."""
    return is_int(nonce, 0, 2 ** 64 - 1) or (ASIC_MINING and is_hex(nonce, 96))


def block_hash(block):
    if isinstance(block["nonce"], str):
        return proof_hash(seal(block), block["nonce"])
    return sha256d(header_prefix(block) + struct.pack(">Q", block["nonce"])).hex()


def adjust_target(target, seconds):
    """Multiply the target by 2^((seconds - 30) / half-life), using whole numbers only.

    `seconds` is the gap between this block and its parent, so difficulty also falls
    while everyone waits. The curve is the integer approximation used by ASERT.
    """
    exponent = ((seconds - BLOCK_SECONDS) << 16) // DIFFICULTY_HALF_LIFE
    shift, part = exponent >> 16, exponent & 0xFFFF
    if shift > 256:
        return EASIEST_TARGET
    if shift < -256:
        return 1
    factor = 65536 + ((195766423245049 * part + 971821376 * part ** 2
                       + 5127 * part ** 3 + (1 << 47)) >> 48)
    target = target * factor
    target = target << (shift - 16) if shift > 16 else target >> (16 - shift)
    return max(1, min(EASIEST_TARGET, target))


def make_genesis():
    # The settings identify the network. If the ticker is renamed after launch, network.json
    # keeps the original as "genesis_ticker", so the chain itself doesn't change.
    identity = dict(CONFIG)
    identity["ticker"] = identity.pop("genesis_ticker", identity["ticker"])
    identity.pop("checkpoint_key", None)    # so the key can be replaced or removed later
    identity.pop("asic_mining", None)       # so the first test network could switch it on
    return {"prev": "00" * 32, "merkle": sha256d(canonical(identity)).hex(), "time": LAUNCH_TIME,
            "target": f"{EASIEST_TARGET:064x}", "nonce": 0, "txs": []}


# ----------------------------------------------------------------- checkpoints
# A checkpoint is a block the project has signed as final. Nodes won't follow a chain that
# leaves it out, even one with more work, which protects a small coin from 51% attacks.
# The key can settle which chain is right. It can't create, move or freeze coins, because
# every block still has to pass all the usual rules.

def checkpoint_bytes(height, h):
    return b"sterling checkpoint 1\n" + canonical(
        {"genesis": block_hash(make_genesis()), "height": height, "hash": h})


# A release notice says which version is newest, signed with the same key. Nodes pass the newest
# one along, so wallets can say when to update. The message starts differently from a checkpoint,
# so one can never be passed off as the other.
RELEASES_URL = "https://github.com/porkie02/starling-coin/releases"


def version_number(v):
    return tuple(int(x) for x in v.split(".")) if isinstance(v, str) and re.fullmatch(r"\d{1,4}(\.\d{1,4}){2}", v) else None


def release_bytes(version, sums):
    return b"starling release 1\n" + canonical(
        {"genesis": block_hash(make_genesis()), "version": version, "sums": sums})


def is_release(r):
    """True only for a release notice signed by the key in network.json."""
    if not (CHECKPOINT_KEY and isinstance(r, dict) and set(r) == {"version", "sums", "sig"}
            and version_number(r["version"]) and is_hex(r["sums"], 64) and is_hex(r["sig"], 128)):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(CHECKPOINT_KEY)).verify(
            bytes.fromhex(r["sig"]), release_bytes(r["version"], r["sums"]))
        return True
    except (InvalidSignature, ValueError):
        return False


def is_checkpoint(c):
    """True only if it's signed by the key in network.json."""
    if not (CHECKPOINT_KEY and isinstance(c, dict) and set(c) == {"height", "hash", "sig"}
            and is_int(c["height"], 1, 2 ** 53) and is_hex(c["hash"], 64) and is_hex(c["sig"], 128)):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(CHECKPOINT_KEY)).verify(
            bytes.fromhex(c["sig"]), checkpoint_bytes(c["height"], c["hash"]))
        return True
    except (InvalidSignature, ValueError):
        return False


BLOCK_FIELDS = {"prev", "merkle", "time", "target", "nonce", "txs"}


class Chain:
    """Every known block, plus balances for the branch with the most work."""

    def __init__(self, folder=None):
        self.lock = threading.RLock()
        genesis = make_genesis()
        self.genesis = block_hash(genesis)
        self.blocks = {self.genesis: genesis}
        self.height_of = {self.genesis: 0}
        self.work_of = {self.genesis: 0}
        self.main = [self.genesis]
        self.accounts = {}
        self.undo = {}              # block hash -> balances before it, for recent blocks
        self.mempool = {}
        self.by_sender = {}
        self.dropped = []
        self.bad = set()
        self.checkpoint = None      # newest signed block on our chain
        self.wanted = None          # a newer signed block that we don't have yet
        self.checkpoint_path = os.path.join(folder, f"checkpoint-{self.genesis[:12]}.json") if folder else None
        self.version = 0            # goes up whenever the tip or waiting payments change
        self.on_change = lambda: None
        self._digest = (None, None)
        self.file = None
        self.path = os.path.join(folder, f"blocks-{self.genesis[:12]}.jsonl") if folder else None
        if self.path:
            self._load()

    def _load(self):
        damaged = False
        try:        # before the blocks, so that we follow the right chain from the start
            with open(self.checkpoint_path, encoding="utf-8") as f:
                self.add_checkpoint(json.load(f))
        except (OSError, ValueError, RecursionError):
            pass
        if os.path.exists(self.path):
            with open(self.path, "rb") as f:
                for line in f:
                    try:
                        self.add_block(json.loads(line), save=False)
                    except (Invalid, ValueError, RecursionError):
                        damaged = True
        if damaged:
            lines = [canonical(b) + b"\n" for h, b in self.blocks.items() if h != self.genesis]
            write_private(self.path, b"".join(lines))
        self.file = open(self.path, "ab")

    def close(self):
        with self.lock:
            if self.file:
                self.file.close()
                self.file = None

    # -- reading
    @property
    def tip(self):
        return self.main[-1]

    @property
    def height(self):
        return len(self.main) - 1

    def account(self, address):
        return self.accounts.get(address, (0, 0))

    def is_main(self, h):
        height = self.height_of.get(h)
        return height is not None and height <= self.height and self.main[height] == h

    def maturing(self, address=None):
        with self.lock:
            rewards = [self.blocks[h]["txs"][0]
                       for h in self.main[max(1, self.height - MATURITY + 2):]]
            return sum(r["amount"] for r in rewards if address in (None, r["to"]))

    def network_speed(self):
        """Estimated hashes a second across every miner, or None if it's too early to say.

        It compares the work in recent blocks with the time they took. Counting up to now,
        not just to the last block, lets the figure fall when miners stop.
        """
        with self.lock:
            first = self.main[max(1, self.height - SPEED_BLOCKS)] if self.height >= 5 else None
            if not first:
                return None
            end = max(time.time(), self.blocks[self.tip]["time"])
            seconds = max(1, end - self.blocks[first]["time"])
            return int((self.work_of[self.tip] - self.work_of[first]) / seconds)

    def median_time(self, h):
        times = []
        while h in self.blocks and len(times) < 11:
            times.append(self.blocks[h]["time"])
            h = self.blocks[h]["prev"]
        return sorted(times)[len(times) // 2]

    def next_target(self, parent, when):
        if parent == self.genesis:
            return EASIEST_TARGET
        block = self.blocks[parent]
        return adjust_target(int(block["target"], 16), when - block["time"])

    # -- adding blocks
    def add_block(self, block, save=True):
        """Check a block and store it. Returns False if we already had it."""
        if not isinstance(block, dict) or set(block) != BLOCK_FIELDS:
            raise Invalid("Block has the wrong fields.")
        if not (is_hex(block["prev"], 64) and is_hex(block["merkle"], 64)
                and is_hex(block["target"], 64) and is_int(block["time"], 0, 2 ** 40)
                and is_nonce(block["nonce"])
                and isinstance(block["txs"], list) and 1 <= len(block["txs"]) <= MAX_BLOCK_TXS):
            raise Invalid("Block is malformed.")
        h, target = block_hash(block), int(block["target"], 16)
        if not 1 <= target <= EASIEST_TARGET or int(h, 16) > target:
            raise Invalid("Block doesn't have enough proof of work.")
        with self.lock:
            if h in self.blocks:
                return False
            parent = block["prev"]
            if h in self.bad or parent in self.bad:
                raise Invalid("Block is on a branch that broke the rules.")
            if parent not in self.blocks:
                raise NotNow("Block's parent is unknown.")
            if target != self.next_target(parent, block["time"]):
                raise Invalid("Block has the wrong difficulty.")
            if block["time"] <= self.median_time(parent):
                raise Invalid("Block's time is too early.")
            if block["time"] > time.time() + MAX_FUTURE_SECONDS:
                raise NotNow("Block's time is too far in the future.")
            fork = parent
            while not self.is_main(fork):
                fork = self.blocks[fork]["prev"]
            if self.checkpoint and self.height_of[fork] < self.checkpoint["height"]:
                raise NotNow("Block leaves out a checkpoint.")
            undone = self.main[self.height_of[fork] + 1:]
            # Deep changes are allowed only while we look for a checkpoint we're missing.
            if not self.wanted and (len(undone) > MAX_REORG or any(b not in self.undo for b in undone)):
                raise NotNow("Block splits from our chain too far back.")
            # A block on a side branch is stored before its payments are fully checked,
            # so make sure now that it can't be used to fill memory with junk.
            check_reward_shape(block["txs"][0])
            for tx in block["txs"][1:]:
                check_shape(tx)
            if len(canonical(block)) > MAX_BLOCK_BYTES:
                raise Invalid("Block is too big.")
            if merkle_root(block["txs"]) != block["merkle"]:
                raise Invalid("Block's transactions don't match its header.")

            self.blocks[h] = block
            self.height_of[h] = self.height_of[parent] + 1
            self.work_of[h] = self.work_of[parent] + 2 ** 256 // (target + 1)
            moved = self.work_of[h] > self.work_of[self.tip]
            if moved:
                self._switch_to(h)
            if self.wanted:
                moved = self._follow_wanted() or moved
            if save and self.file:
                self.file.write(canonical(block) + b"\n")
                self.file.flush()
        if moved:
            self.on_change()
        return True

    def _switch_to(self, new_tip):
        branch, h = [], new_tip
        while not self.is_main(h):
            branch.append(h)
            h = self.blocks[h]["prev"]
        branch.reverse()
        fork = self.height_of[h]
        replaced = self.main[fork + 1:]
        # Work on a copy of only what changes, so a bad branch leaves nothing behind.
        view, undo, accounts, todo = {}, {}, self.accounts, branch
        if all(h in self.undo for h in replaced):
            for h in reversed(replaced):
                view.update(self.undo[h])
        else:                       # too far back to undo, so work everything out again
            accounts, todo = {}, self.main[1:fork + 1] + branch

        def read(address):
            return view.get(address) or accounts.get(address, (0, 0))

        for h in todo:
            try:
                changes = self._changes_from(self.blocks[h], self.height_of[h], read)
            except Invalid:
                self._forget(h)
                raise
            undo[h] = {address: read(address) for address in changes}
            view.update(changes)
        accounts.update(view)
        self.accounts = accounts
        self.main = self.main[:fork + 1] + branch
        for h in replaced:
            self.undo.pop(h, None)
        self.undo.update(undo)
        keep = 2 * MAX_REORG        # spare room, as a heavier branch can be shorter
        first = 1 if len(todo) > len(branch) else max(1, fork - keep)
        for h in self.main[first:max(1, self.height - keep)]:
            self.undo.pop(h, None)

        waiting = [tx for h in replaced for tx in self.blocks[h]["txs"][1:]]
        waiting += self.mempool.values()
        confirmed = {txid(tx) for h in branch for tx in self.blocks[h]["txs"][1:]}
        self.mempool, self.by_sender = {}, {}
        for tx in waiting:
            if txid(tx) not in confirmed:
                try:
                    self._queue(tx)
                except Invalid as e:
                    self.dropped = self.dropped[-49:] + [(tx, str(e))]
        self.version += 1

    def _changes_from(self, block, height, read_before):
        changes = {}

        def read(address):
            return changes.get(address) or read_before(address)

        reward, *payments = block["txs"]
        if reward["coinbase"] != height:
            raise Invalid("Block's mining reward is for the wrong height.")
        fees = 0
        for tx in payments:
            check_tx(tx)
            apply_tx(tx, read, changes)
            fees += tx["fee"]
        if reward["amount"] != block_reward(height) + fees:
            raise Invalid("Block pays the miner the wrong amount.")
        if height >= MATURITY:      # release the reward that matures with this block
            mature = block
            for _ in range(MATURITY - 1):
                mature = self.blocks[mature["prev"]]
            reward = mature["txs"][0]
            balance, nonce = read(reward["to"])
            changes[reward["to"]] = (balance + reward["amount"], nonce)
        return changes

    def _forget(self, bad_hash):
        doomed = {bad_hash}
        # Parents are always stored before children, so one pass finds every descendant.
        for h, block in self.blocks.items():
            if block["prev"] in doomed:
                doomed.add(h)
        for h in doomed:
            del self.blocks[h], self.height_of[h], self.work_of[h]
        if len(self.bad) > 10_000:
            self.bad.clear()
        self.bad |= doomed

    # -- checkpoints
    def add_checkpoint(self, c):
        """Take a signed checkpoint if it's newer than ours. Returns True if it was news."""
        with self.lock:
            newest = self.wanted or self.checkpoint
            if not isinstance(c, dict) or not is_int(c.get("height"), 1, 2 ** 53):
                return False
            if newest and c["height"] <= newest["height"] or not is_checkpoint(c):
                return False
            self.wanted = c
            self._follow_wanted()
            self.version += 1
        self.on_change()
        return True

    def _follow_wanted(self):
        """Once we have the signed block, make sure we're on a chain that includes it."""
        c, switched = self.wanted, False
        h = c["hash"]
        if h not in self.blocks:
            return False
        ancestor = h
        while self.checkpoint and self.height_of[ancestor] > self.checkpoint["height"]:
            ancestor = self.blocks[ancestor]["prev"]
        if self.height_of[h] != c["height"] or (self.checkpoint and ancestor != self.checkpoint["hash"]):
            self.wanted = None      # final means final: a later one can't overrule it
            print("Ignored a checkpoint that doesn't follow on from the last one.", flush=True)
            return False
        while h in self.blocks and not self.is_main(h):
            family, best = {h}, h
            for other, block in self.blocks.items():    # parents come before children
                if block["prev"] in family:
                    family.add(other)
                    if self.work_of[other] > self.work_of[best]:
                        best = other
            try:
                self._switch_to(best)
                switched = True
            except Invalid:
                pass                # that branch has been forgotten, so try the next best
        if h in self.blocks:
            self.checkpoint = c
            if self.checkpoint_path:
                try:
                    write_private(self.checkpoint_path, canonical(c))
                except OSError:
                    pass            # other nodes will send it again
        self.wanted = None
        return switched

    # -- waiting payments
    def next_nonce(self, public_key):
        with self.lock:
            return (self.account(address_from_public_key(public_key))[1]
                    + len(self.by_sender.get(public_key, [])))

    def _queue(self, tx):
        mine = self.by_sender.get(tx["from"], [])
        changes = {}
        for t in mine + [tx]:       # only confirmed, matured coins count
            apply_tx(t, lambda a: changes.get(a) or self.account(a), changes)
        self.by_sender[tx["from"]] = mine + [tx]
        self.mempool[txid(tx)] = tx

    def add_payment(self, tx):
        """Queue a payment that has already passed check_tx."""
        with self.lock:
            if txid(tx) in self.mempool:
                return False
            if tx["fee"] < MIN_FEE:
                raise NotNow(f"The fee must be at least {format_amount(MIN_FEE)} {TICKER}.")
            if len(self.by_sender.get(tx["from"], [])) >= MAX_PER_SENDER:
                raise NotNow("You have too many payments waiting. Try again after the next block.")
            full = len(self.mempool) >= MAX_MEMPOOL
            if full:                # make room by dropping whoever is paying least
                cheapest = min(self.by_sender.values(), key=lambda txs: txs[-1]["fee"])[-1]
                if cheapest["fee"] >= tx["fee"] or cheapest["from"] == tx["from"]:
                    raise NotNow("Too many payments are waiting. Try a higher fee, or try again later.")
            self._queue(tx)
            if full:
                del self.mempool[txid(cheapest)]
                self.by_sender[cheapest["from"]].pop()
                if not self.by_sender[cheapest["from"]]:
                    del self.by_sender[cheapest["from"]]
                self.dropped = self.dropped[-49:] + [(cheapest, "The queue was full. Try a higher fee.")]
            self.version += 1
        self.on_change()
        return True

    def pool_digest(self):
        with self.lock:
            if self._digest[0] != self.version:
                joined = "".join(sorted(self.mempool)).encode()
                self._digest = (self.version, hashlib.sha256(joined).hexdigest())
            return self._digest[1]

    # -- mining
    def make_template(self, miner_address):
        with self.lock:
            height = self.height + 1
            # Highest fee first, keeping each sender's payments in order.
            best = [(-txs[0]["fee"], sender, 0) for sender, txs in self.by_sender.items()]
            heapq.heapify(best)
            payments, changes = [], {}
            while best and len(payments) < MAX_BLOCK_TXS - 1:
                _, sender, position = heapq.heappop(best)
                txs = self.by_sender[sender]
                apply_tx(txs[position], lambda a: changes.get(a) or self.account(a), changes)
                payments.append(txs[position])
                if position + 1 < len(txs):
                    heapq.heappush(best, (-txs[position + 1]["fee"], sender, position + 1))
            reward = block_reward(height) + sum(tx["fee"] for tx in payments)
            txs = [{"coinbase": height, "to": miner_address, "amount": reward}] + payments
            when = max(int(time.time()), self.median_time(self.tip) + 1)
            return {"prev": self.tip, "merkle": merkle_root(txs), "time": when,
                    "target": f"{self.next_target(self.tip, when):064x}", "nonce": 0, "txs": txs}

    # -- syncing
    def locator(self):
        with self.lock:
            hashes, position, step = [], self.height, 1
            while position > 0:
                hashes.append(self.main[position])
                if len(hashes) >= 10:
                    step *= 2
                position -= step
            return hashes + [self.genesis]

    def blocks_after(self, locator):
        with self.lock:
            start = next((self.height_of[h] for h in locator if self.is_main(h)), 0)
            batch, tx_count = [], 0
            for h in self.main[start + 1:start + 201]:
                tx_count += len(self.blocks[h]["txs"])
                if batch and tx_count > 3000:       # keeps replies under MAX_BODY
                    break
                batch.append(self.blocks[h])
            return batch


# ---------------------------------------------------------------------- wallet
with open(os.path.join(HERE, "wordlist.txt"), encoding="ascii") as _f:
    WORDS = _f.read().split()


def phrase_from_entropy(entropy):
    """The standard 12-word BIP39 phrase, including its built-in checksum."""
    bits = f"{int.from_bytes(entropy, 'big'):0128b}" + f"{hashlib.sha256(entropy).digest()[0]:08b}"[:4]
    return " ".join(WORDS[int(bits[i:i + 11], 2)] for i in range(0, 132, 11))


def entropy_from_phrase(phrase):
    words = str(phrase).lower().split()
    if len(words) != 12:
        raise Invalid("The recovery phrase must have 12 words.")
    for position, word in enumerate(words, 1):
        if word not in WORDS:
            raise Invalid(f"Word {position} isn't on the recovery word list. Check the spelling.")
    bits = "".join(f"{WORDS.index(w):011b}" for w in words)
    entropy = int(bits[:128], 2).to_bytes(16, "big")
    if phrase_from_entropy(entropy) != " ".join(words):
        raise Invalid("That phrase isn't right. Check the words and their order.")
    return entropy


def key_from_entropy(entropy):
    # These words date from an earlier name. Changing them would change everyone's address.
    seed = hashlib.pbkdf2_hmac("sha512", phrase_from_entropy(entropy).encode(), b"mnemonic", 2048)
    secret = hmac.new(b"sterling ed25519 key 1", seed, hashlib.sha512).digest()[:32]
    return Ed25519PrivateKey.from_private_bytes(secret)


def public_hex(key):
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


class Wallet:
    """Keys are encrypted on disk and unlocked only while a payment is being signed."""

    def __init__(self, folder):
        self.path = os.path.join(folder, "wallet.json")
        self.data = None
        self.pending = None         # a new wallet whose phrase hasn't been confirmed
        self.lock = threading.Lock()
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.data = json.load(f)
            if not (isinstance(self.data, dict) and is_hex(self.data.get("public"), 64)
                    and address_from_public_key(self.data["public"]) == self.data.get("address")):
                raise Invalid("The wallet file has been damaged or changed. Move it somewhere safe, "
                              "then restore your wallet from its recovery phrase.")

    @property
    def address(self):
        return self.data and self.data["address"]

    @property
    def public(self):
        return self.data and self.data["public"]

    @staticmethod
    def _lock_key(password, salt):
        password = unicodedata.normalize("NFKC", password).encode()
        return hashlib.scrypt(password, salt=salt, n=2 ** 16, r=8, p=1,
                              maxmem=2 ** 27, dklen=32)

    @staticmethod
    def _check_new_password(password):
        if not isinstance(password, str) or len(password) < 10:
            raise Invalid("Choose a password with at least 10 characters.")

    def _refuse_if_exists(self):
        if self.data:
            raise Invalid("This folder already has a wallet.")

    def begin(self, password):
        self._refuse_if_exists()
        self._check_new_password(password)
        entropy = secrets.token_bytes(16)
        check = sorted(random.SystemRandom().sample(range(12), 3))
        self.pending = (entropy, password, check)
        return {"phrase": phrase_from_entropy(entropy), "check": [i + 1 for i in check]}

    def confirm(self, answers):
        with self.lock:
            self._refuse_if_exists()
            if not self.pending:
                raise Invalid("Start again by choosing a password.")
            entropy, password, check = self.pending
            words = phrase_from_entropy(entropy).split()
            if [str(a).strip().lower() for a in answers] != [words[i] for i in check]:
                raise Invalid("Those words don't match. Check what you wrote down.")
            self._save(entropy, password)
            self.pending = None

    def restore(self, phrase, password):
        with self.lock:
            self._refuse_if_exists()
            self._check_new_password(password)
            self._save(entropy_from_phrase(phrase), password)

    def _save(self, entropy, password):
        public = public_hex(key_from_entropy(entropy))
        address = address_from_public_key(public)
        salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
        sealed = AESGCM(self._lock_key(password, salt)).encrypt(nonce, entropy, address.encode())
        data = {"version": 1, "address": address, "public": public, "salt": salt.hex(),
                "nonce": nonce.hex(), "sealed": sealed.hex()}
        write_private(self.path, json.dumps(data, indent=1).encode())
        self.data = data

    def _open(self, password):
        if not self.data:
            raise Invalid("Create a wallet first.")
        with self.lock:             # one guess at a time, each deliberately slow
            lock_key = self._lock_key(str(password), bytes.fromhex(self.data["salt"]))
            try:
                return AESGCM(lock_key).decrypt(bytes.fromhex(self.data["nonce"]),
                                                bytes.fromhex(self.data["sealed"]),
                                                self.data["address"].encode())
            except InvalidTag:
                raise Invalid("That password isn't right.") from None

    def reveal(self, password):
        return phrase_from_entropy(self._open(password))

    def unlock(self, password):
        key = key_from_entropy(self._open(password))
        if public_hex(key) != self.public:
            raise Invalid("The wallet file is damaged. Restore it from your recovery phrase.")
        return key

    def pay(self, key, to, amount, fee, nonce):
        tx = {"network": NETWORK, "from": public_hex(key), "to": to,
              "amount": amount, "fee": fee, "nonce": nonce}
        tx["sig"] = key.sign(signing_bytes(tx)).hex()
        return tx


# ----------------------------------------------------------------------- miner
class Miner(threading.Thread):
    def __init__(self, chain, wallet, network, solo, cores=1):
        super().__init__(daemon=True)
        self.set_cores(cores)
        self.problem = None
        self.chain, self.wallet, self.network, self.solo = chain, wallet, network, solo
        self.wanted = threading.Event()
        self.rate = self.found = 0

    def blocked(self):
        """Mining alone builds a private branch that the network will throw away."""
        if not self.wallet.address:
            return "Create a wallet first."
        if time.time() < LAUNCH_TIME:
            return "The network hasn't launched yet."
        if not self.solo and not self.network.ready():
            return "Waiting to connect to the network."
        return None

    def set_cores(self, count):
        """Safe to call from any thread. The change takes effect within a moment."""
        self.cores = max(1, min(int(count), mining.available_cores()))

    def run(self):
        crew = mining.Crew()
        while True:
            if not self.wanted.is_set() or self.blocked():
                self.rate = 0
                crew.resize(0)
                self.wanted.wait()
                if self.blocked():
                    time.sleep(1)
                    continue
            try:
                self.mine_once(crew)
                self.problem = None
            except (EOFError, OSError) as e:
                self.problem = "A mining process stopped. Trying again..."
                print("Mining process problem:", e or type(e).__name__, flush=True)
                self.rate = 0
                crew.resize(0)
                time.sleep(2)

    def mine_once(self, crew):
        """Work on one template until it's solved or out of date."""
        cores = self.cores
        crew.resize(cores)
        template, began = self.chain.make_template(self.wallet.address), time.time()
        crew.assign(header_prefix(template), int(template["target"], 16))
        # A fresh template every few seconds picks up new payments and difficulty.
        while (self.wanted.is_set() and self.cores == cores
               and self.chain.tip == template["prev"] and time.time() - began < 5):
            winner = crew.collect(0.1)
            self.rate = crew.rate()
            if winner is None:
                continue
            template["nonce"] = winner
            try:
                self.chain.add_block(template)
                self.found += 1
            except Invalid as e:
                print("Mined block was rejected:", e, flush=True)
            return


# --------------------------------------------------------------------- network
class Busy(Exception):
    """The other node asked us to slow down."""


# IPv6 ranges that can be a disguise for a private IPv4 address.
DISGUISES = [ipaddress.ip_network(n) for n in
             ("::/96", "64:ff9b::/96", "64:ff9b:1::/48", "2001::/32", "2002::/16")]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None                 # a peer mustn't be able to send us to another site


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def split_peer(text):
    """'host', 'host:port' or '[ipv6]:port' -> (host, port)"""
    match = re.fullmatch(r"(?:\[([0-9a-fA-F:]+)\]|([A-Za-z0-9.-]+))(?::([0-9]{1,5}))?", text.strip())
    if not match:
        raise ValueError(f"'{text}' isn't a valid node address. Use something like node1.example.org:9444")
    port = int(match[3] or DEFAULT_PORT)
    if not 1 <= port <= 65535:
        raise ValueError("port out of range")
    return (match[1] or match[2]), port


def join_peer(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def ip_group(ip, wide=False):
    """Treat neighbouring addresses as one, because they're cheap to get in bulk."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    address = getattr(address, "ipv4_mapped", None) or address
    if address.version == 4:
        return str(ipaddress.ip_network((address, 16 if wide else 32), strict=False))
    return str(ipaddress.ip_network((address, 32 if wide else 64), strict=False))


class Network:
    """Finds other nodes, then swaps blocks and payments with them in both directions."""

    def __init__(self, chain, trusted=(), folder=None, port=DEFAULT_PORT, share=False, lan=False):
        self.chain, self.port, self.share, self.lan = chain, port, share, lan
        self.trusted = list(dict.fromkeys(join_peer(*split_peer(p)) for p in trusted))
        self.id = secrets.token_hex(8)
        self.own = set()            # names that turned out to be this node
        self.active = {}            # peer -> status text
        self.book = {}              # peer -> failures in a row
        self.bans, self.scores, self.buckets, self.hellos = {}, {}, {}, {}
        self.beats = {}             # peer -> when it last finished a round
        self.heavy = threading.Semaphore(2)     # big messages are unpacked two at a time
        self.lock = threading.RLock()
        self.changed = threading.Condition()
        self.path = os.path.join(folder, "peers.json") if folder else None
        self.release, self.release_path = None, os.path.join(folder, "release.json") if folder else None
        try:
            with open(self.release_path, encoding="utf-8") as f:
                self.add_release(json.load(f))
        except (TypeError, ValueError, OSError):
            pass
        if self.path and os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    for peer in json.load(f)[:MAX_BOOK]:
                        self.remember(peer)
            except (ValueError, TypeError, OSError):
                pass
        chain.on_change = self.notify

    def add_release(self, r):
        """Keep a signed release notice if it's newer than ours. Returns True if it was news."""
        if not is_release(r):
            return False
        with self.lock:
            if self.release and version_number(r["version"]) <= version_number(self.release["version"]):
                return False
            self.release = {k: r[k] for k in ("version", "sums", "sig")}
        if self.release_path:
            try:
                write_private(self.release_path, json.dumps(self.release).encode())
            except OSError:
                pass
        return True

    def newer_release(self):
        """The newest signed version, if it's newer than this one."""
        r = self.release
        return r["version"] if r and version_number(r["version"]) > version_number(VERSION) else None

    def notify(self):
        with self.changed:
            self.changed.notify_all()

    def ready(self):
        return "connected" in list(self.active.values())

    # -- address book
    def usable(self, peer):
        """Only accept plain public IP addresses from strangers, never names."""
        try:
            host, port = split_peer(peer)
            address = ipaddress.ip_address(host)
        except (ValueError, TypeError, AttributeError):
            return None
        if port < 1024 or address.is_multicast or address.is_unspecified:
            return None
        if address.version == 6 and not self.lan and (
                address.ipv4_mapped or any(address in n for n in DISGUISES)):
            return None
        if not self.lan and not address.is_global:
            return None
        return join_peer(str(address), port)

    def remember(self, peer):
        peer = self.usable(peer)
        if not peer:
            return
        host = split_peer(peer)[0]
        with self.lock:
            if peer in self.book or self.banned(host):
                return
            same_ip = sum(split_peer(p)[0] == host for p in self.book)
            if len(self.book) < MAX_BOOK and (same_ip == 0 or self.lan):
                self.book[peer] = 0

    def save(self):
        if self.path:
            with self.lock:
                good = [p for p, fails in self.book.items() if not fails]
            write_private(self.path, json.dumps(good).encode())

    def sample(self):
        with self.lock:
            good = [p for p, fails in self.book.items() if not fails]
        return random.sample(good, min(20, len(good)))

    # -- protection
    def banned(self, ip):
        with self.lock:
            return self.bans.get(ip_group(ip), 0) > time.time()

    def misbehaved(self, ip, points):
        group = ip_group(ip)
        with self.lock:
            self.scores[group] = self.scores.get(group, 0) + points
            if self.scores[group] >= 100:
                self.bans[group] = time.time() + BAN_SECONDS
                del self.scores[group]
                print(f"Blocked {group} for an hour: it kept sending invalid data.", flush=True)

    def allow(self, ip, cost=1):
        group, now = ip_group(ip), time.time()
        with self.lock:
            left, last = self.buckets.get(group, (RATE_BURST, now))
            left = min(RATE_BURST, left + (now - last) * RATE_PER_SECOND)
            self.buckets[group] = (left - cost if left >= cost else left, now)
            return left >= cost

    def tidy(self):
        now = time.time()
        with self.lock:
            self.bans = {k: v for k, v in self.bans.items() if v > now}
            self.buckets = {k: v for k, v in self.buckets.items() if now - v[1] < 60}
            self.hellos = {k: v for k, v in self.hellos.items() if now - v < 300}
            self.scores = {k: v - 1 for k, v in self.scores.items() if v > 1}

    # -- talking to another node
    def call(self, peer, path, data=None, timeout=10):
        request = urllib.request.Request(
            f"http://{peer}{path}", None if data is None else canonical(data),
            {"Content-Type": "application/json", "User-Agent": f"starlingcoin/{VERSION}"})
        deadline = time.time() + REQUEST_SECONDS
        limit = MAX_BODY if path in ("/p2p/blocks", "/p2p/pool", "/p2p/txs") else SMALL_BODY
        try:
            with OPENER.open(request, timeout=timeout) as reply:
                raw = b""
                while chunk := reply.read1(65536):
                    raw += chunk
                    if len(raw) > limit or time.time() > deadline:
                        raise OSError("reply too large or too slow")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise Busy from None
            if e.code == 409:
                raise NotNow("it couldn't accept our blocks") from None
            raise
        return parse_json(raw)

    def hello(self, ip, port):
        """Someone says they run a public node. Connect back to check before listing it."""
        peer = self.usable(join_peer(ip, port))
        group = ip_group(ip)
        with self.lock:
            if not peer or (not self.lan and time.time() - self.hellos.get(group, 0) < 300):
                return False
            self.hellos[group] = time.time()
        try:
            info = self.call(peer, "/p2p/info", timeout=5)
            if info["genesis"] == self.chain.genesis and info["id"] != self.id:
                self.remember(peer)
                return True
        except Exception:
            pass
        return False

    def sync(self, peer, memory):
        chain, rejected = self.chain, memory.setdefault("rejected", set())
        info = self.call(peer, "/p2p/info")
        if info["genesis"] != chain.genesis:
            return "different network"
        if info["id"] == self.id:
            return "this is me"
        theirs = info.get("checkpoint")
        if theirs:
            chain.add_checkpoint(theirs)    # ignored unless it's newer and properly signed
        ours = chain.wanted or chain.checkpoint
        if ours and "checkpoint" in info and (not theirs or theirs["height"] < ours["height"]):
            self.call(peer, "/p2p/checkpoint", ours)
        self.add_release(info.get("release"))
        mine = self.release
        if mine and "release" in info and (not is_release(info["release"]) or
                                           version_number(info["release"]["version"]) < version_number(mine["version"])):
            self.call(peer, "/p2p/release", mine)
        missing_checkpoint = bool(chain.wanted)
        if info["tip"] != chain.tip:
            their_work, our_work = int(info["work"]), chain.work_of[chain.tip]
            pull = their_work > our_work or missing_checkpoint
            locator = chain.locator() if pull else info["locator"]
            if not isinstance(locator, list) or not all(is_hex(h, 64) for h in locator[:100]):
                raise Invalid("Locator is malformed.")
            sent = False
            while pull or their_work != our_work:
                if pull:
                    batch = self.call(peer, "/p2p/blocks", {"locator": locator})
                    if not isinstance(batch, list):
                        raise Invalid("Reply is malformed.")
                    for block in batch:
                        chain.add_block(block)
                    if len(batch) >= 50:
                        self.active[peer] = f"downloading (block {chain.height:,})"
                else:
                    if memory.get("ignored") == info["tip"]:
                        return "isn't accepting our blocks"
                    batch = chain.blocks_after(locator)
                    if batch:
                        self.call(peer, "/p2p/push", {"blocks": batch, "txs": []})
                        sent = True
                if not batch or locator[0] == block_hash(batch[-1]):
                    break
                locator = [block_hash(batch[-1])]
            if sent:                # if it's still on the same block next time, stop sending
                memory["ignored"] = info["tip"]
        if info["pool"] != chain.pool_digest():
            theirs = self.call(peer, "/p2p/pool")
            if not isinstance(theirs, list) or not all(is_hex(i, 64) for i in theirs[:MAX_MEMPOOL]):
                raise Invalid("Reply is malformed.")
            theirs = set(theirs[:MAX_MEMPOOL])
            with chain.lock:
                missing = [i for i in theirs if i not in chain.mempool and i not in rejected][:500]
                extra = [tx for i, tx in chain.mempool.items() if i not in theirs][:500]
            if missing:
                for tx in self.call(peer, "/p2p/txs", {"ids": missing}):
                    check_tx(tx)
                    try:
                        chain.add_payment(tx)
                    except Invalid:
                        if len(rejected) > 10_000:
                            rejected.clear()
                        rejected.add(txid(tx))
            if extra:
                self.call(peer, "/p2p/push", {"blocks": [], "txs": extra})
        return "connected"

    def work_with(self, peer):
        """One thread per connected node, so a slow one can't hold up the others."""
        trusted, host = peer in self.trusted, split_peer(peer)[0]
        fails, stuck, rounds, memory = 0, 0, 0, {}
        while True:
            version, pause = self.chain.version, 3
            try:
                status = self.sync(peer, memory)
                fails = stuck = 0
                if status == "this is me":
                    self.own.add(peer)
                if status == "isn't accepting our blocks":
                    pause = 60
                    memory.clear()
                if status == "this is me" or (status != "connected" and not trusted):
                    with self.lock:
                        self.book.pop(peer, None)
                    break
                if rounds % 100 == 0:
                    if self.share:
                        self.call(peer, "/p2p/hello", {"port": self.port})
                    found = self.call(peer, "/p2p/peers")
                    for other in found[:20] if isinstance(found, list) else []:
                        self.remember(other)
                rounds += 1
                with self.lock:
                    if peer in self.book:
                        self.book[peer] = 0
            except Busy:
                status, pause = "busy", 5
            except NotNow as e:
                status, pause = f"on a different branch: {e}", 15
                stuck += 1
                if stuck >= 20 and not trusted:     # give the place to a node we agree with
                    with self.lock:
                        self.book.pop(peer, None)
                    break
            except Invalid:
                status, pause = "sent invalid data", 60
                if not trusted:
                    self.misbehaved(host, 100)
                    with self.lock:
                        self.book.pop(peer, None)
                    break
            except Exception:
                fails += 1
                status, pause = "can't reach", min(60, 3 * 2 ** min(fails, 5))
                if not trusted and fails >= 3:
                    with self.lock:
                        self.book[peer] = self.book.get(peer, 0) + 1
                        if self.book[peer] >= 5:
                            del self.book[peer]
                    break
            self.active[peer], self.beats[peer] = status, time.time()
            time.sleep(0.2)
            with self.changed:
                if pause > 3 or self.chain.version == version:
                    self.changed.wait(pause)
        self.active.pop(peer, None)
        self.beats.pop(peer, None)

    def pick(self):
        """Nodes to connect to next: trusted ones, then a spread of different networks."""
        with self.lock:
            chosen = [p for p in self.trusted if p not in self.active and p not in self.own]
            # A node that replies painfully slowly doesn't get to hold a place.
            lively = [p for p in self.active if time.time() - self.beats.get(p, 0) < 180]
            spaces = min(MAX_OUTBOUND - len(lively) - len(chosen), 3 * MAX_OUTBOUND - len(self.active))
            groups = [ip_group(split_peer(p)[0], wide=True) for p in self.active]
            for peer in random.sample(list(self.book), len(self.book)):
                if spaces <= 0:
                    break
                host = split_peer(peer)[0]
                group = ip_group(host, wide=True)
                if (peer in self.active or peer in chosen or self.banned(host)
                        or (not self.lan and groups.count(group) >= 2)):
                    continue
                chosen.append(peer)
                groups.append(group)
                spaces -= 1
            return chosen

    def run(self):
        rounds = 0
        while True:
            for peer in self.pick():
                self.active[peer], self.beats[peer] = "connecting", time.time()
                threading.Thread(target=self.work_with, args=(peer,), daemon=True).start()
            if rounds % 6 == 0:
                self.tidy()
                try:
                    self.save()
                except OSError:
                    pass
            rounds += 1
            time.sleep(5)


# --------------------------------------------------------------------- servers
class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"
    request_queue_size = 64
    network = None                  # set on the public server to switch on its limits

    def __init__(self, *args):
        self.open_by_ip, self.count_lock = {}, threading.Lock()
        super().__init__(*args)

    def handle_error(self, request, client_address):
        pass                        # dropped connections are normal on the internet

    def verify_request(self, request, client_address):
        if not self.network:
            return True
        ip = client_address[0]
        if self.network.banned(ip):
            return False
        with self.count_lock:
            return (self.open_by_ip.get(ip_group(ip), 0) < MAX_CONNECTIONS_PER_IP
                    and sum(self.open_by_ip.values()) < MAX_CONNECTIONS)

    def process_request(self, request, client_address):
        group = ip_group(client_address[0])
        with self.count_lock:
            self.open_by_ip[group] = self.open_by_ip.get(group, 0) + 1
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        def cut_off():
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        limit = threading.Timer(REQUEST_SECONDS, cut_off)   # stops drip-fed requests
        limit.daemon = True
        limit.start()
        try:
            super().process_request_thread(request, client_address)
        finally:
            limit.cancel()
            group = ip_group(client_address[0])
            with self.count_lock:
                self.open_by_ip[group] -= 1
                if not self.open_by_ip[group]:
                    del self.open_by_ip[group]


class JsonHandler(BaseHTTPRequestHandler):
    timeout = 15
    server_version, sys_version = "starlingcoin", ""
    body_read = False

    def log_message(self, *args):
        pass

    def reply(self, data, status=200, kind="application/json"):
        if self.command == "POST":
            self.discard_body()
        body = data if isinstance(data, bytes) else canonical(data)
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def raw_body(self, limit=SMALL_BODY):
        length = self.headers.get("Content-Length") or ""
        if not length.isascii() or not length.isdigit() or len(length) > 9 or not 0 < int(length) <= limit:
            raise Invalid("Request is empty or too large.")
        self.body_read = True
        return self.rfile.read(int(length))

    def discard_body(self):
        """Read past a refused message, so the sender gets our reply and not a dropped connection."""
        length = self.headers.get("Content-Length") or ""
        if not self.body_read and length.isascii() and length.isdigit() and len(length) < 9:
            left = min(int(length), MAX_BODY)
            while left > 0 and (chunk := self.rfile.read(min(left, 65536))):
                left -= len(chunk)
        self.body_read = True

    def body(self, raw=None):
        data = parse_json(self.raw_body() if raw is None else raw)
        if not isinstance(data, dict):
            raise Invalid("Request is malformed.")
        return data

    def attempt(self, action):
        try:
            action()
        except Invalid as e:
            self.reply({"error": str(e)}, 409 if isinstance(e, NotNow) else 400)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
            self.reply({"error": "Request is malformed."}, 400)
        except OSError:
            pass

    def do_GET(self):
        self.attempt(self.get)

    def do_POST(self):
        self.attempt(self.post)


def p2p_handler(chain, network):
    """The public side. It knows nothing about the wallet."""
    costs = {"/p2p/blocks": 10, "/p2p/push": 2, "/p2p/pool": 3, "/p2p/hello": 20,
             "/p2p/checkpoint": 5, "/p2p/release": 5}

    class Handler(JsonHandler):
        def get(self):
            if not network.allow(self.client_address[0], costs.get(self.path, 1)):
                return self.reply({"error": "Slow down."}, 429)
            if self.path == "/p2p/info":
                with chain.lock:
                    settled = chain.height - SETTLED_DEPTH
                    info = {"checkpoint": chain.wanted or chain.checkpoint,
                            "settled": [settled, chain.main[settled]] if settled > 0 else None,
                            "genesis": chain.genesis, "tip": chain.tip, "height": chain.height,
                            "work": str(chain.work_of[chain.tip]), "locator": chain.locator(),
                            "pool": chain.pool_digest(), "id": network.id, "version": VERSION,
                            "release": network.release}
                self.reply(info)
            elif self.path == "/p2p/peers":
                self.reply(network.sample())
            elif self.path == "/p2p/pool":
                with chain.lock:
                    waiting = list(chain.mempool)
                self.reply(waiting)
            else:
                self.reply({"error": "Not found."}, 404)

        def post(self):
            ip = self.client_address[0]
            if not network.allow(ip, costs.get(self.path, 1)):
                return self.reply({"error": "Slow down."}, 429)
            if self.path == "/p2p/push":
                raw = self.raw_body(MAX_BODY)
                with network.heavy:
                    return self.push(ip, raw)
            data = self.body()
            if self.path == "/p2p/blocks":
                locator = data["locator"]
                if not isinstance(locator, list) or not all(is_hex(h, 64) for h in locator[:100]):
                    raise Invalid("Locator is malformed.")
                self.reply(chain.blocks_after(locator[:100]))
            elif self.path == "/p2p/txs":
                with chain.lock:
                    found = [chain.mempool[i] for i in data["ids"][:500] if i in chain.mempool]
                self.reply(found)
            elif self.path == "/p2p/hello":
                if not is_int(data["port"], 1024, 65535):
                    raise Invalid("Port is out of range.")
                self.reply({"listed": network.hello(ip, data["port"])})
            elif self.path == "/p2p/release":
                network.add_release(data)
                self.reply({"version": network.release["version"] if network.release else None})
            elif self.path == "/p2p/checkpoint":
                chain.add_checkpoint(data)
                current = chain.wanted or chain.checkpoint
                self.reply({"height": current["height"] if current else 0})
            else:
                self.reply({"error": "Not found."}, 404)

        def push(self, ip, raw):
            try:
                data = self.body(raw)
                blocks, txs = data["blocks"][:200], data["txs"][:500]
                # Checking signatures is slow, so senders pay for it out of their allowance.
                if not network.allow(ip, len(txs) / 10):
                    return self.reply({"error": "Slow down."}, 429)
                for block in blocks:
                    chain.add_block(block)
                for tx in txs:
                    check_tx(tx)
                    try:
                        chain.add_payment(tx)
                    except Invalid:
                        pass            # honest nodes can disagree about waiting payments
            except NotNow:
                raise
            except (Invalid, TypeError, KeyError, ValueError):
                network.misbehaved(ip, 25)
                raise
            self.reply({"ok": True})

    return Handler


class View:
    """Everything a wallet screen needs to show, for both the browser and Qt versions."""

    def __init__(self, chain, wallet, miner, network, rows=10):
        self.chain, self.wallet, self.miner, self.network = chain, wallet, miner, network
        self.limit = rows
        self.key, self.rows = None, []

    def activity(self):
        """Rows of [kind, state, amount, time, other address]."""
        chain, wallet, key = self.chain, self.wallet, (self.chain.tip, self.wallet.address)
        if self.key != key:
            rows = []
            for height in range(chain.height, max(0, chain.height - 20_000), -1):
                block = chain.blocks[chain.main[height]]
                checks = chain.height - height + 1

                def state(needed):
                    return f"Block {height:,}, " + (
                        "confirmed" if checks >= needed else f"{checks} of {needed} checks")
                for tx in reversed(block["txs"]):
                    if "coinbase" in tx:
                        if tx["to"] == wallet.address:
                            rows.append(["Mined", state(MATURITY), "+" + format_amount(tx["amount"]),
                                         block["time"], ""])
                        continue
                    if tx["to"] == wallet.address:
                        rows.append(["Received", state(PAYMENT_CHECKS), "+" + format_amount(tx["amount"]),
                                     block["time"], address_from_public_key(tx["from"])])
                    if tx["from"] == wallet.public:
                        rows.append(["Sent", state(PAYMENT_CHECKS), "-" + format_amount(tx["amount"] + tx["fee"]),
                                     block["time"], tx["to"]])
                if len(rows) >= self.limit:
                    break
            self.key, self.rows = key, rows[:self.limit]
        return self.rows

    def status(self):
        chain, wallet, miner = self.chain, self.wallet, self.miner
        with chain.lock:
            blocks = [{"height": i, "hash": chain.main[i], "time": chain.blocks[chain.main[i]]["time"],
                       "txs": len(chain.blocks[chain.main[i]]["txs"])}
                      for i in range(chain.height, max(-1, chain.height - 8), -1)]
            target = chain.next_target(chain.tip, max(LAUNCH_TIME, int(time.time())))
            result = {
                "name": NAME, "ticker": TICKER, "version": VERSION, "wallet": bool(wallet.address),
                "height": chain.height, "blocks": blocks, "waiting": len(chain.mempool),
                "mining": miner.wanted.is_set(), "blocked": miner.blocked() or miner.problem,
                "rate": int(miner.rate), "network_rate": chain.network_speed(), "found": miner.found, "maturity": MATURITY,
                "difficulty": 2 ** 256 // (target + 1),
                "reward": format_amount(block_reward(chain.height + 1)),
                "checkpoint": chain.checkpoint["height"] if chain.checkpoint else 0,
                "supply": format_amount(sum(b for b, _ in chain.accounts.values()) + chain.maturing()),
                "peers": [[p, s] for p, s in list(self.network.active.items())],
                "update": self.network.newer_release()}
            if wallet.address:
                def sent(tx, where):
                    return ["Sent", where, "-" + format_amount(tx["amount"] + tx["fee"]), None, tx["to"]]
                pending = [sent(tx, "Waiting") for tx in chain.by_sender.get(wallet.public, [])]
                failed = [sent(tx, "Failed: " + why) for tx, why in chain.dropped
                          if tx["from"] == wallet.public][-3:]
                # Confirmations so far for each of our rewards that can't be spent yet.
                rewards = [(chain.height - i + 1, chain.blocks[chain.main[i]]["txs"][0])
                           for i in range(max(1, chain.height - MATURITY + 2), chain.height + 1)]
                mine = [(checks, r["amount"]) for checks, r in rewards if r["to"] == wallet.address]
                result.update(address=wallet.address,
                              track=[checks for checks, _ in mine],
                              next_amount=format_amount(mine[0][1]) if mine else None,
                              balance=format_amount(chain.account(wallet.address)[0]),
                              maturing=format_amount(chain.maturing(wallet.address)),
                              activity=pending + failed[::-1] + self.activity())
            return result


def send_payment(chain, wallet, to, amount, fee, password):
    to, amount, fee = str(to).strip(), parse_amount(amount), parse_amount(fee)
    if not is_address(to):
        raise Invalid("That address isn't valid. Check for a typo.")
    if not amount:
        raise Invalid("Enter an amount above zero.")
    key = wallet.unlock(password)
    with chain.lock:
        tx = wallet.pay(key, to, amount, fee, chain.next_nonce(wallet.public))
        check_tx(tx)
        chain.add_payment(tx)
    return txid(tx)


def dashboard_handler(chain, wallet, miner, network, port):
    """The private side, reachable only from this computer."""
    token = secrets.token_hex(16)       # stops other websites from using the wallet
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    view = View(chain, wallet, miner, network)

    class Handler(JsonHandler):
        def get(self):
            if self.headers.get("Host") not in hosts:
                return self.reply({"error": "Not allowed."}, 403)
            url = urlparse(self.path)
            if url.path == "/":
                self.reply(PAGE.replace("__TOKEN__", token).encode(), kind="text/html; charset=utf-8")
            elif url.path == "/api/status":
                self.reply(view.status())
            elif url.path == "/api/block":
                height = int(parse_qs(url.query)["height"][0])
                with chain.lock:
                    if not 0 <= height <= chain.height:
                        raise Invalid("No block at that height.")
                    self.reply({"height": height, "hash": chain.main[height],
                                **chain.blocks[chain.main[height]]})
            else:
                self.reply({"error": "Not found."}, 404)

        def post(self):
            if (self.headers.get("Host") not in hosts
                    or not secrets.compare_digest(self.headers.get("X-Token") or "", token)):
                return self.reply({"error": "Not allowed. Refresh the page."}, 403)
            data = self.body()
            if self.path == "/api/wallet/new":
                self.reply(wallet.begin(data["password"]))
            elif self.path == "/api/wallet/confirm":
                wallet.confirm(data["words"])
                self.reply({"ok": True})
            elif self.path == "/api/wallet/restore":
                wallet.restore(data["phrase"], data["password"])
                self.reply({"ok": True})
            elif self.path == "/api/wallet/reveal":
                self.reply({"phrase": wallet.reveal(data["password"])})
            elif self.path == "/api/mine":
                miner.wanted.set() if data["on"] is True else miner.wanted.clear()
                self.reply({"ok": True})
            elif self.path == "/api/send":
                self.reply({"ok": True, "txid": send_payment(
                    chain, wallet, data["to"], data["amount"], data["fee"], data["password"])})
            else:
                self.reply({"error": "Not found."}, 404)

    return Handler


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Wallet</title><style>
:root{color-scheme:light dark;--bg:#f2f5fb;--card:#fff;--ink:#14213d;--soft:#52617f;--line:#cfd8ea;--main:#1f3f8f;--on:#fff;--good:#1b7a43;--bad:#b3261e;--note:#fff3d1;--noteink:#4d3b00}
@media(prefers-color-scheme:dark){:root{--bg:#14203a;--card:#1d2c4d;--ink:#f2f5fb;--soft:#aebbd6;--line:#3a4d78;--main:#ffd24a;--on:#1a2340;--good:#74d399;--bad:#ff9b92;--note:#3a3010;--noteink:#ffe7a3}}
*{box-sizing:border-box}[hidden]{display:none!important}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1040px;margin:auto;padding:24px 16px 48px}h1{font-size:24px;margin:0 0 12px}h2{font-size:17px;margin:0 0 12px}.soft{color:var(--soft);font-size:14px}
.banner{background:var(--note);color:var(--noteink);border-radius:8px;padding:10px 14px;margin:0 0 16px;font-size:15px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}@media(max-width:760px){.grid{grid-template-columns:minmax(0,1fr)}}.wide{grid-column:1/-1}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:20px;min-width:0}
.big{font-size:36px;font-weight:650;line-height:1.2;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.big small{font-size:17px;font-weight:500;color:var(--soft)}
code{font:13px/1.5 ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
button{font:inherit;font-weight:600;background:var(--main);color:var(--on);border:1px solid var(--main);border-radius:7px;padding:9px 16px;cursor:pointer}button:disabled{opacity:.55;cursor:default}
button.plain{background:none;color:var(--main)}button:focus-visible,input:focus-visible,textarea:focus-visible,summary:focus-visible{outline:3px solid var(--main);outline-offset:2px}
label{display:block;font-size:14px;margin-bottom:12px}input,textarea{display:block;width:100%;font:inherit;padding:9px 10px;margin-top:4px;border:1px solid var(--soft);border-radius:7px;background:var(--bg);color:var(--ink)}
.two{display:grid;grid-template-columns:1fr 1fr;gap:12px}dl{display:grid;grid-template-columns:1fr auto;gap:6px 16px;margin:16px 0}dt{color:var(--soft)}dd{margin:0;text-align:right;font-variant-numeric:tabular-nums}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}td,th{text-align:left;padding:8px 8px 8px 0;border-top:1px solid var(--line);font-weight:400}th{color:var(--soft);font-size:14px;border:0}td:last-child,th:last-child{text-align:right;padding-right:0}
td button{padding:2px 10px;font-size:14px}pre{margin:12px 0 0;padding:12px;background:var(--bg);border-radius:7px;overflow:auto;max-height:320px;font:12px/1.5 ui-monospace,Consolas,monospace}
.msg{min-height:24px;margin:10px 0 0;font-size:14px;overflow-wrap:anywhere}.good{color:var(--good)}.bad{color:var(--bad)}
ol.words{columns:3;padding-left:28px;margin:16px 0;font-size:18px;line-height:1.9}@media(max-width:520px){ol.words{columns:2}}summary{cursor:pointer;color:var(--main);font-weight:600}details{margin-top:16px}ul{padding-left:20px;margin:8px 0 0}
</style></head><body><main><h1 id="title"></h1>
<p class="banner">Experimental software with no independent security audit. Don't rely on these coins having any value. Not connected with Starling Bank or any other company.</p>
<div class="grid" id="setup" hidden>
<section id="s-new"><h2>Create a wallet</h2><form id="f-new"><label>Choose a password (10 characters or more)<input id="n1" type="password" autocomplete="new-password" required minlength="10"></label>
<label>Type it again<input id="n2" type="password" autocomplete="new-password" required></label><button>Create wallet</button><p class="msg" id="m-new" role="status"></p></form></section>
<section id="s-old"><h2>Restore a wallet</h2><form id="f-old"><label>Your 12-word recovery phrase<textarea id="o0" rows="2" autocomplete="off" autocapitalize="none" spellcheck="false" required></textarea></label>
<label>Choose a new password (10 characters or more)<input id="o1" type="password" autocomplete="new-password" required minlength="10"></label><button class="plain">Restore wallet</button><p class="msg" id="m-old" role="status"></p></form></section>
<section id="s-phrase" class="wide" hidden><h2>Write down your recovery phrase</h2><p>These 12 words are the only way to get your wallet back if you lose this computer or forget your password. Write them on paper, in order. Anyone who has them can take your coins, so never type them into a website or send them to anyone.</p>
<ol class="words" id="words"></ol><button id="written">I've written them down</button>
<form id="f-check" hidden><p>Type these words from your copy:</p><div id="checks"></div><button>Finish</button> <button type="button" class="plain" id="back">Show the words again</button><p class="msg" id="m-check" role="status"></p></form></section></div>
<div class="grid" id="app" hidden>
<section><h2>Your wallet</h2><div class="big"><span id="balance"></span> <small class="tick"></small></div>
<dl><dt>Still maturing</dt><dd id="maturing"></dd></dl><p class="soft" id="mature" style="margin:0"></p>
<p class="soft" style="margin:14px 0 2px">Your address. Share it to receive coins.</p><code id="address"></code><p style="margin:14px 0 0"><button class="plain" id="copy">Copy address</button></p>
<details id="backup"><summary>Show recovery phrase</summary><form id="f-show" style="margin-top:12px"><label>Password<input id="p-show" type="password" autocomplete="current-password" required></label><button class="plain">Show phrase</button><p class="msg" id="m-show" role="status"></p></form></details></section>
<section><h2>Mining</h2><div class="big"><span id="rate"></span> <small id="rateunit"></small></div>
<dl><dt>Average hashes per block</dt><dd id="difficulty"></dd><dt>Reward for next block</dt><dd id="reward"></dd><dt>Blocks you found this session</dt><dd id="found"></dd></dl>
<button id="mine"></button><p class="msg soft" id="why" role="status"></p></section>
<section><h2>Send coins</h2><form id="f-send"><label>To address<input id="to" required autocomplete="off" spellcheck="false"></label>
<div class="two"><label>Amount<input id="amount" required inputmode="decimal" autocomplete="off"></label><label>Miner fee<input id="fee" value="0.01" required inputmode="decimal" autocomplete="off"></label></div>
<label>Wallet password<input id="pw" type="password" autocomplete="current-password" required></label><button>Send coins</button><p class="msg" id="m-send" role="status"></p></form></section>
<section><h2>Your activity</h2><table><tbody id="activity"></tbody></table></section></div>
<section style="margin-top:16px"><h2>Network</h2><p class="soft" id="net" style="margin:-8px 0 8px"></p><details style="margin:0 0 8px"><summary id="peercount"></summary><ul id="peers" class="soft"></ul></details>
<table><thead><tr><th>Block</th><th>Hash</th><th>Transactions</th><th>Found</th></tr></thead><tbody id="blocks"></tbody></table><pre id="detail" hidden></pre></section>
</main><script>
const $=id=>document.getElementById(id),num=n=>Number(n).toLocaleString('en-GB'),speed=r=>{const u=['H/s','KH/s','MH/s','GH/s','TH/s','PH/s','EH/s'];let i=0;while(r>=999.995&&i<6){r/=1000;i++}return r.toLocaleString('en-GB',{minimumFractionDigits:i?2:0,maximumFractionDigits:i?2:0})+' '+u[i]};let mining=false,shown='',check=[];
const post=(p,d)=>fetch(p,{method:'POST',headers:{'Content-Type':'application/json','X-Token':'__TOKEN__'},body:JSON.stringify(d)}).then(r=>r.json());
const el=(t,x)=>{const e=document.createElement(t);e.textContent=x;return e};
function say(id,t,c){$(id).textContent=t;$(id).className='msg '+(c||'')}
async function run(form,box,path,data,done){const b=form.querySelector('button');b.disabled=true;say(box,'Working…');try{const r=await post(path,data);if(r.error)say(box,r.error,'bad');else{say(box,'');await done(r)}}catch(e){say(box,"Couldn't reach the wallet. Check it's still running.",'bad')}b.disabled=false}
function on(id,fn){$(id).onsubmit=e=>{e.preventDefault();fn(e.target)}}
function row(cells){const r=document.createElement('tr');for(const c of cells){const d=document.createElement('td');d.append(c);r.append(d)}return r}
function ago(t){const s=Math.max(0,Math.round(Date.now()/1000-t));return s<60?s+'s ago':s<3600?Math.floor(s/60)+'m ago':s<86400?Math.floor(s/3600)+'h ago':new Date(t*1000).toLocaleDateString('en-GB')}
on('f-new',f=>{if($('n1').value!==$('n2').value)return say('m-new',"The passwords don't match.",'bad');run(f,'m-new','/api/wallet/new',{password:$('n1').value},r=>{f.reset();check=r.check;$('words').replaceChildren(...r.phrase.split(' ').map(w=>el('li',w)));$('s-new').hidden=$('s-old').hidden=true;$('s-phrase').hidden=false})});
function words(show){$('words').hidden=$('written').hidden=!show;$('f-check').hidden=show}
$('written').onclick=()=>{words(false);$('checks').replaceChildren(...check.map(n=>{const l=el('label','Word '+n),i=document.createElement('input');i.required=true;i.autocomplete='off';i.autocapitalize='none';i.spellcheck=false;l.append(i);return l}));$('checks').querySelector('input').focus()};
$('back').onclick=()=>words(true);
on('f-check',f=>run(f,'m-check','/api/wallet/confirm',{words:[...$('checks').querySelectorAll('input')].map(i=>i.value)},()=>{$('words').replaceChildren();refresh()}));
on('f-old',f=>run(f,'m-old','/api/wallet/restore',{phrase:$('o0').value,password:$('o1').value},()=>{f.reset();refresh()}));
on('f-show',f=>run(f,'m-show','/api/wallet/reveal',{password:$('p-show').value},r=>{f.reset();say('m-show',r.phrase)}));$('backup').ontoggle=()=>{if(!$('backup').open)say('m-show','')};
on('f-send',f=>run(f,'m-send','/api/send',{to:$('to').value,amount:$('amount').value,fee:$('fee').value,password:$('pw').value},()=>{$('amount').value=$('pw').value='';say('m-send','Sent. It will be confirmed in the next block.','good');refresh()}));
$('mine').onclick=async()=>{await post('/api/mine',{on:!mining});refresh()};
$('copy').onclick=async()=>{try{await navigator.clipboard.writeText($('address').textContent);$('copy').textContent='Copied'}catch(e){$('copy').textContent='Select and copy it above'}setTimeout(()=>$('copy').textContent='Copy address',1800)};
async function openBlock(h){const b=await(await fetch('/api/block?height='+h)).json();$('detail').hidden=false;$('detail').textContent=JSON.stringify(b,null,2)}
async function refresh(){try{const s=await(await fetch('/api/status')).json();mining=s.mining;document.title=$('title').textContent=s.name;document.querySelectorAll('.tick').forEach(e=>e.textContent=s.ticker);
$('setup').hidden=s.wallet;$('app').hidden=!s.wallet;
if(s.wallet){$('balance').textContent=s.balance;$('maturing').textContent=s.maturing+' '+s.ticker;$('mature').textContent='Mined coins can be spent after '+s.maturity+' blocks.';$('address').textContent=s.address;[$('rate').textContent,$('rateunit').textContent]=speed(s.rate).split(' ');$('difficulty').textContent=num(s.difficulty);$('reward').textContent=s.reward+' '+s.ticker;$('found').textContent=num(s.found);
$('mine').textContent=mining?'Stop mining':'Start mining';$('mine').className=mining?'plain':'';$('why').textContent=mining&&s.blocked?s.blocked:'';
$('activity').replaceChildren(...(s.activity.length?s.activity.map(a=>row(a.slice(0,3))):[row(['Nothing yet.'])]))}
const live=s.peers.filter(p=>p[1]==='connected').length;$('net').textContent='Block '+num(s.height)+'. '+(s.checkpoint?'Final up to block '+num(s.checkpoint)+'. ':'')+''+s.supply+' '+s.ticker+' in existence. Payments waiting: '+s.waiting+'. Estimated network speed: '+(s.network_rate===null?'not enough blocks yet':speed(s.network_rate))+'.';$('peercount').textContent='Connected to '+live+(live===1?' node':' nodes');$('peers').replaceChildren(...(s.peers.length?s.peers.map(p=>el('li',p[0]+': '+p[1])):[el('li','No nodes to connect to yet. Add one to seeds.txt or use --peer.')]));
const key=s.blocks[0].hash;if(key!==shown){shown=key;$('blocks').replaceChildren(...s.blocks.map(b=>{const o=el('button',num(b.height));o.className='plain';o.setAttribute('aria-label','Show block '+b.height);o.onclick=()=>openBlock(b.height);const t=document.createElement('span');t.dataset.t=b.time;return row([o,el('code',b.hash.slice(0,20)+'…'),String(b.txs),t])}))}
document.querySelectorAll('[data-t]').forEach(e=>e.textContent=ago(+e.dataset.t))}catch(e){$('net').textContent='The wallet has stopped. Start it again, then refresh this page.'}}
refresh();setInterval(refresh,1000);
</script></body></html>"""


# ----------------------------------------------------------------------- start
def read_seeds():
    try:
        with open(os.path.join(HERE, "seeds.txt"), encoding="utf-8") as f:
            return [line.split("#")[0].strip() for line in f if line.split("#")[0].strip()]
    except FileNotFoundError:
        return []


def main(argv=None):
    p = argparse.ArgumentParser(description=f"Run a {NAME} node, wallet and miner.")
    p.add_argument("--data", default=default_folder(), help="folder for the wallet and blocks")
    p.add_argument("--port", type=int, default=8080, help="dashboard port (this computer only)")
    p.add_argument("--p2p-port", type=int, default=DEFAULT_PORT, help="port other nodes connect to")
    p.add_argument("--share", action="store_true", help="accept connections from other computers")
    p.add_argument("--peer", action="append", default=[], metavar="HOST:PORT", help="extra node to connect to")
    p.add_argument("--server", action="store_true", help="public node only: no wallet, dashboard or mining")
    p.add_argument("--solo", action="store_true", help="allow mining with no other nodes connected")
    p.add_argument("--cores", type=int, default=1, help="processor cores to mine with")
    p.add_argument("--lan", action="store_true", help="allow private addresses, for testing on a home network")
    p.add_argument("--stratum", type=int, nargs="?", const=3333, metavar="PORT",
                   help="let mining machines on your network connect (port 3333 unless you choose another)")
    p.add_argument("--no-browser", action="store_true", help="don't open the dashboard automatically")
    args = p.parse_args(argv)
    share = args.share or args.server
    dashboard = None
    try:
        p2p = Server(("0.0.0.0" if share else "127.0.0.1", args.p2p_port), JsonHandler)
        if not args.server:
            dashboard = Server(("127.0.0.1", args.port), JsonHandler)
    except OSError:
        sys.exit(f"Port {args.p2p_port} or {args.port} is in use. Is {NAME} already running? "
                 "Otherwise pick others with --port and --p2p-port.")
    try:
        folder_lock = lock_folder(args.data)
    except Invalid as e:
        sys.exit(str(e))
    chain = Chain(args.data)
    try:
        network = Network(chain, read_seeds() + args.peer, args.data, args.p2p_port, share, args.lan)
    except ValueError as e:
        sys.exit(str(e))
    p2p.network, p2p.RequestHandlerClass = network, p2p_handler(chain, network)
    threading.Thread(target=p2p.serve_forever, daemon=True).start()
    threading.Thread(target=network.run, daemon=True).start()
    machines = None
    if args.stratum:
        import stratum
        if not ASIC_MINING:
            sys.exit("This network doesn't allow mining machines.")
        machines = stratum.Stratum(chain, lambda: None, lambda: not (args.solo or network.ready()), args.stratum)
        try:
            machines.start()
        except OSError:
            sys.exit(f"Port {args.stratum} is in use. Pick another with --stratum PORT.")
        print(f"Mining machines can connect to stratum+tcp://{stratum.local_address()}:{args.stratum}", flush=True)
    print(f"{NAME} {VERSION} on {NETWORK}. Starting at block {chain.height:,}.", flush=True)
    try:
        if args.server:
            while True:
                print(f"Block {chain.height:,}, {len(chain.mempool)} payments waiting, "
                      f"{list(network.active.values()).count('connected')} outgoing connections, "
                      f"{len(network.book)} known nodes", flush=True)
                time.sleep(600)
        try:
            wallet = Wallet(args.data)
        except Invalid as e:
            sys.exit(str(e))
        miner = Miner(chain, wallet, network, args.solo, args.cores)
        miner.start()
        if machines:
            machines.address, machines.blocked = lambda: wallet.address, miner.blocked
        dashboard.RequestHandlerClass = dashboard_handler(chain, wallet, miner, network, args.port)
        url = f"http://127.0.0.1:{args.port}"
        print(f"Dashboard: {url}\nPress Ctrl+C to stop.", flush=True)
        if not args.no_browser:
            threading.Timer(0.5, webbrowser.open, [url]).start()
        dashboard.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped. Your wallet and blocks are saved.")
    finally:
        chain.close()
        folder_lock.close()


if __name__ == "__main__":
    # stratum.py imports this file. Without this it would get a second, separate copy.
    sys.modules["starlingcoin"] = sys.modules["__main__"]
    main()
