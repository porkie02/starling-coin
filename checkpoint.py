#!/usr/bin/env python3
"""Makes and uses the project's checkpoint key. Only the project owner needs this.

    python checkpoint.py new-key
    python checkpoint.py run --node 192.168.1.50:9444
    python checkpoint.py release SHA256SUMS --node 192.168.1.50:9444
    python checkpoint.py verify SHA256SUMS

"release" signs a new version's SHA256SUMS, saves SHA256SUMS.sig to upload with it, and tells
your node, so wallets learn there's an update. Anyone can run "verify" to check a download.

Keep checkpoint-key.json private and off your servers. This program only ever sends out
signatures. The key can settle which chain is right, but can't create, move or freeze coins.
"""
import argparse
import hashlib
import getpass
import json
import os
import re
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


def read_sums(path):
    """The SHA256SUMS file, its own hash, its files and the one version they all share."""
    with open(path, "rb") as f:
        raw = f.read()
    files = {}
    for line in raw.decode("utf-8").splitlines():
        if line.strip():
            digest, name = line.split(None, 1)
            if not starlingcoin.is_hex(digest, 64):
                raise Invalid(f"{path} has a line that isn't a checksum.")
            files[name.strip().lstrip("*")] = digest
    versions = {m.group(1) for name in files for m in [re.search(r"-(\d+\.\d+\.\d+)-", name)] if m}
    if len(versions) != 1 or not files:
        raise Invalid(f"{path} should list the files for exactly one version.")
    return hashlib.sha256(raw).hexdigest(), files, versions.pop()


def sign_release(key, path):
    sums, _, version = read_sums(path)
    notice = {"version": version, "sums": sums,
              "sig": key.sign(starlingcoin.release_bytes(version, sums)).hex()}
    starlingcoin.write_private(path + ".sig", json.dumps(notice, indent=1).encode())
    return notice


def verify_release(path):
    """Check SHA256SUMS is signed by the project, then check any listed files beside it."""
    sums, files, version = read_sums(path)
    try:
        with open(path + ".sig", encoding="utf-8") as f:
            notice = json.load(f)
    except (OSError, ValueError):
        raise Invalid(f"Couldn't read {path}.sig. Download it from the same release.") from None
    if not starlingcoin.is_release(notice) or notice["sums"] != sums or notice["version"] != version:
        raise Invalid(f"{path} is NOT signed by the project's key. Don't run these files.")
    lines, folder = [f"{path} is signed by the project's key, for version {version}."], os.path.dirname(path)
    for name, digest in files.items():
        try:
            with open(os.path.join(folder, name), "rb") as f:
                ok = hashlib.sha256(f.read()).hexdigest() == digest
        except OSError:
            continue
        if not ok:
            raise Invalid(f"{name} doesn't match its checksum. Don't run it.")
        lines.append(f"{name} matches.")
    if len(lines) == 1:
        lines.append("None of its files are in this folder, so only the list was checked.")
    return "\n".join(lines)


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
    p.add_argument("action", choices=["new-key", "run", "release", "verify"])
    p.add_argument("sums", nargs="?", default="SHA256SUMS", help="the SHA256SUMS file, for release and verify")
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
        if a.action == "verify":
            print(verify_release(a.sums))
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
    if a.action == "release":
        try:
            notice = sign_release(key, a.sums)
            for node in nodes:
                if network.call(node, "/p2p/release", notice).get("version") != notice["version"]:
                    raise Invalid(f"{node} didn't accept it. Is it running {notice['version']} or newer?")
        except (Invalid, ValueError, OSError, KeyError, starlingcoin.Busy) as e:
            sys.exit(f"Couldn't announce it: {e or type(e).__name__}")
        return print(f"Signed version {notice['version']} and saved {a.sums}.sig. Upload it with the release.\n"
                 "Wallets that connect to your node will now say there's an update.")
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
