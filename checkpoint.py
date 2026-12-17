#!/usr/bin/env python3
"""Makes and uses the project's checkpoint key. Only the project owner needs this.

    python checkpoint.py new-key
    python checkpoint.py run --node 192.168.1.50:9444

Keep checkpoint-key.json private and off your servers. This program only ever sends out
signatures. The key can settle which chain is right, but can't create, move or freeze coins.
"""
import argparse
import getpass
import json
import os
import secrets
import sys
import time

import starlingcoin
from starlingcoin import AESGCM, Ed25519PrivateKey, Invalid, InvalidTag

PURPOSE = b"sterling checkpoint key"


def new_key(path, password):
    if os.path.exists(path):
        raise Invalid(f"{path} already exists. Move it somewhere safe first.")
    if len(password) < 12:
        raise Invalid("Choose a password with at least 12 characters.")
    secret, salt, nonce = secrets.token_bytes(32), secrets.token_bytes(16), secrets.token_bytes(12)
    public = starlingcoin.public_hex(Ed25519PrivateKey.from_private_bytes(secret))
    sealed = AESGCM(starlingcoin.Wallet._lock_key(password, salt)).encrypt(nonce, secret, PURPOSE)
    starlingcoin.write_private(path, json.dumps({"public": public, "salt": salt.hex(), "nonce": nonce.hex(),
                                             "sealed": sealed.hex()}, indent=1).encode())
    return public


def open_key(path, password):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    try:
        secret = AESGCM(starlingcoin.Wallet._lock_key(password, bytes.fromhex(data["salt"]))).decrypt(
            bytes.fromhex(data["nonce"]), bytes.fromhex(data["sealed"]), PURPOSE)
    except InvalidTag:
        raise Invalid("That password isn't right.") from None
    return Ed25519PrivateKey.from_private_bytes(secret)


def sign(key, height, h):
    return {"height": height, "hash": h, "sig": key.sign(starlingcoin.checkpoint_bytes(height, h)).hex()}


def sign_once(key, nodes, last, call):
    """Sign the newest settled block, but only if every node agrees on it.

    Returns (height signed or the last one, a message to show)."""
    genesis = starlingcoin.block_hash(starlingcoin.make_genesis())
    infos = [call(node, "/p2p/info") for node in nodes]
    if any(info["genesis"] != genesis for info in infos):
        raise Invalid("A node is on a different network.")
    if any("settled" not in info for info in infos):
        raise Invalid("A node is too old for checkpoints. Update it to 0.7.0 or later.")
    settled = [info["settled"] for info in infos]
    if not all(settled):
        return last, f"Waiting for the chain to reach block {starlingcoin.SETTLED_DEPTH + 1}."
    if any(s != settled[0] for s in settled):
        return last, "The nodes don't agree yet, so nothing was signed."
    height, h = settled[0]
    if not starlingcoin.is_int(height, 1, 2 ** 53) or not starlingcoin.is_hex(h, 64):
        raise Invalid("A node sent a malformed reply.")
    if height <= last:
        return last, None
    for node in nodes:
        reply = call(node, "/p2p/checkpoint", sign(key, height, h))
        if reply["height"] < height:
            raise Invalid(f"{node} didn't accept it. Is the right public key in its network.json?")
    return height, f"Signed block {height:,}. Everything up to it is now final."


def main():
    p = argparse.ArgumentParser(description="Make and use the checkpoint key.")
    p.add_argument("action", choices=["new-key", "run"])
    p.add_argument("--key", default="checkpoint-key.json", help="the key file")
    p.add_argument("--node", action="append", default=[], metavar="HOST:PORT",
                   help="a node you run and trust (repeat it for each one)")
    p.add_argument("--minutes", type=float, default=5, help="how often to sign")
    p.add_argument("--once", action="store_true", help="sign once, then stop")
    a = p.parse_args()
    try:
        if a.action == "new-key":
            password = getpass.getpass("Choose a password (12 characters or more): ")
            if getpass.getpass("Type it again: ") != password:
                raise Invalid("The passwords don't match.")
            print(f"Saved {a.key}. Back it up somewhere safe and never share it.\n\n"
                  f"Public key, which is safe to share:\n{new_key(a.key, password)}")
            return
        if not a.node:
            p.error("add --node with the address of a node you run")
        nodes = [starlingcoin.join_peer(*starlingcoin.split_peer(n)) for n in a.node]
        key = open_key(a.key, getpass.getpass("Checkpoint key password: "))
        if starlingcoin.public_hex(key) != starlingcoin.CHECKPOINT_KEY:
            raise Invalid("This key doesn't match the checkpoint_key in network.json.")
    except (Invalid, ValueError, OSError) as e:
        sys.exit(str(e))
    network, last = starlingcoin.Network(starlingcoin.Chain()), 0
    while True:
        try:
            last, message = sign_once(key, nodes, last, network.call)
        except (Invalid, OSError, KeyError, TypeError, starlingcoin.Busy) as e:
            message = f"Couldn't sign: {e or type(e).__name__}"
        if message:
            print(time.strftime("%H:%M"), message, flush=True)
        if a.once:
            return
        time.sleep(max(10, a.minutes * 60))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
