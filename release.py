#!/usr/bin/env python3
"""Builds the downloads for a launch.

It puts the launch settings into the ready-made Windows and Linux apps in builds/,
and makes a source download for servers and other systems.

python release.py --network starlingcoin-mainnet --launch "2027-01-16 18:00" \\
    --bitcoin-block 0000... --seed node1.example.org --seed node2.example.org
"""
import argparse
import calendar
import gzip
import hashlib
import io
import json
import os
import re
import tarfile
import time
import zipfile

import starlingcoin

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ["starlingcoin.py", "network.json", "seeds.txt", "wordlist.txt", "test_starlingcoin.py",
         "setup-server.sh", "README.md", "LICENSE", "mining.py", "stratum.py", "explorer.py", "mascot.py", "checkpoint.py", "starlingcoind.py", "starlingcoin_qt.py", "qt_wallet.py", "starlingcoin.spec", "build.py", "THIRD-PARTY.txt"]
STAMP = (2026, 1, 1, 0, 0, 0)         # fixed, so anyone can rebuild identical files


def write_zip(path, entries):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            info = zipfile.ZipInfo(name, STAMP)
            info.create_system, info.external_attr = 3, 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return path


def read_zip(path):
    with zipfile.ZipFile(path) as z:
        return [(n, z.read(n)) for n in sorted(z.namelist()) if not n.endswith("/")]


def stamped(entries, base, swaps):
    """Rename the top folder and swap in the launch settings."""
    used = set()
    for name, data in entries:
        inner = name.split("/", 1)[1]
        if inner in {f"app/{k}" for k in swaps}:
            data = swaps[inner[4:]]
            used.add(inner[4:])
        yield f"{base}/{inner}", data
    if used != set(swaps):
        raise SystemExit("The ready-made app is missing its settings files.")


def restamp_tar(source, target, base, swaps):
    used = set()
    with tarfile.open(source) as old, open(target, "wb") as raw, \
            gzip.GzipFile("", "wb", mtime=0, fileobj=raw) as packed, \
            tarfile.open(fileobj=packed, mode="w") as new:
        for item in sorted(old.getmembers(), key=lambda m: m.name):
            inner = item.name.partition("/")[2]
            data = old.extractfile(item).read() if item.isfile() else None
            if inner.startswith("app/") and inner[4:] in swaps:
                data = swaps[inner[4:]]
                used.add(inner[4:])
            item.name = f"{base}/{inner}" if inner else base
            item.mtime, item.uid, item.gid, item.uname, item.gname = 1767225600, 0, 0, "", ""
            item.pax_headers = {}
            if data is not None:
                item.size = len(data)
            new.addfile(item, io.BytesIO(data) if data is not None else None)
    if used != set(swaps):
        raise SystemExit("The ready-made app is missing its settings files.")
    return target


def main():
    p = argparse.ArgumentParser(description="Build the release for a launch.")
    p.add_argument("--network", required=True, help="unique id, such as starlingcoin-mainnet")
    p.add_argument("--launch", required=True, help="launch time in UTC, as 'YYYY-MM-DD HH:MM'")
    p.add_argument("--bitcoin-block", required=True, help="hash of the newest Bitcoin block")
    p.add_argument("--seed", action="append", required=True, help="one of your servers (repeatable)")
    p.add_argument("--name", default=starlingcoin.NAME)
    p.add_argument("--ticker", default=starlingcoin.TICKER)
    p.add_argument("--checkpoint-key", default=starlingcoin.CHECKPOINT_KEY,
                   help="public key from 'checkpoint.py new-key'")
    p.add_argument("--asic-mining", action="store_true",
                   help="allow Bitcoin mining machines, which also makes rented attacks easier")
    a = p.parse_args()
    if a.checkpoint_key and not starlingcoin.is_hex(a.checkpoint_key, 64):
        p.error("--checkpoint-key should be 64 characters, using 0-9 and a-f")
    if not re.fullmatch(r"[a-z0-9-]{3,40}", a.network):
        p.error("--network can use lower-case letters, numbers and hyphens")
    if not re.fullmatch(r"[A-Za-z0-9 ]{2,30}", a.name) or not re.fullmatch(r"[A-Za-z0-9]{2,8}", a.ticker):
        p.error("--name or --ticker has characters that aren't allowed")
    if not re.fullmatch(r"0{16}[0-9a-f]{48}", a.bitcoin_block):
        p.error("--bitcoin-block should be 64 characters, starting with lots of zeros")
    try:
        launch = calendar.timegm(time.strptime(a.launch, "%Y-%m-%d %H:%M"))
        seeds = [starlingcoin.join_peer(*starlingcoin.split_peer(s)) for s in a.seed]
    except ValueError as e:
        p.error(str(e))
    hours = (launch - time.time()) / 3600
    if hours < 0:
        print("Warning: the launch time is in the past, so mining can start immediately.")
    elif hours > 3:
        print("Warning: launch is over 3 hours away. A short gap gives nobody time to mine ahead.")

    config = {"name": a.name, "ticker": a.ticker, "network": a.network,
              "launch_time": launch, "bitcoin_block": a.bitcoin_block,
              "checkpoint_key": a.checkpoint_key, "asic_mining": a.asic_mining}
    contents = {}
    for name in FILES:
        with open(os.path.join(HERE, name), "rb") as f:
            contents[name] = f.read()
    contents["network.json"] = (json.dumps(config, indent=2) + "\n").encode()
    contents["seeds.txt"] = ("# Public nodes to connect to first\n" + "\n".join(seeds) + "\n").encode()

    out = os.path.join(HERE, "dist")
    os.makedirs(out, exist_ok=True)
    base, swaps = f"{a.network}-{starlingcoin.VERSION}", {k: contents[k] for k in ("network.json", "seeds.txt")}
    made = [write_zip(os.path.join(out, f"{base}-source.zip"),
                      [(f"{base}/{name}", contents[name]) for name in FILES])]
    builds = os.path.join(HERE, "builds", f"starlingcoin-{starlingcoin.VERSION}")
    if os.path.exists(builds + "-windows-x64.zip"):
        made.append(write_zip(os.path.join(out, f"{base}-windows-x64.zip"),
                              stamped(read_zip(builds + "-windows-x64.zip"), base, swaps)))
    else:
        print("No Windows app found in builds, so it was skipped.")
    if os.path.exists(builds + "-linux-x64.tar.gz"):
        made.append(restamp_tar(builds + "-linux-x64.tar.gz",
                                os.path.join(out, f"{base}-linux-x64.tar.gz"), base, swaps))
    else:
        print("No Linux app found in builds, so it was skipped.")
    with open(os.path.join(out, "SHA256SUMS"), "w", newline="\n") as sums:
        for path in made:
            with open(path, "rb") as f:
                line = f"{hashlib.sha256(f.read()).hexdigest()}  {os.path.basename(path)}"
            sums.write(line + "\n")
            print(line)
    print("Saved in the dist folder.")


if __name__ == "__main__":
    main()
