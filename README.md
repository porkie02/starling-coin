# Starling Coin

<img src="assets/starling.png" width="140" alt="Starling the bird">

An experimental SHA-256 coin: node, wallet and miner in one small program.

**Not connected with Starling Bank or any other company.**

**This is experimental software.** It hasn't had an independent security audit, and a serious bug or attack could wipe out balances. Nobody is selling these coins, they aren't an investment, and they may never be worth anything.

## Launch

- **Mining opens:** 17 December 2026, 20:00 UTC. Nodes reject any block dated earlier.
- **Network:** `starlingcoin-mainnet`
- **Fair start:** the first block includes the hash of Bitcoin block 980572, found at 17:47 UTC that day. Nobody could have mined this chain before then.

## Get started

Download the file for your system from the project's Releases page and check it, as shown below.

**Windows 10 or 11 (64-bit)**

1. Right-click the `windows-x64.zip` file, choose **Extract All**, and open the new folder.
2. Open `starlingcoin-qt.exe`.
3. Windows may warn that it doesn't recognise the app, because it isn't signed with a paid certificate. Only choose **More info**, then **Run anyway**, if your checksum matched.

**Linux (64-bit Intel or AMD, from about 2019 onwards)**

```
tar xzf *-linux-x64.tar.gz
cd starlingcoin-*/
./starlingcoin-qt
```

**Mac, or if you'd rather run the source code**

Install Python 3.9 or newer, unzip the `source.zip` file, open a terminal in that folder and run:

```
python3 -m pip install cryptography PySide6-Essentials
python3 starlingcoin_qt.py
```

`python3 starlingcoin.py` runs the same wallet in your browser instead, and doesn't need PySide6.

Choose a password, write down your 12-word recovery phrase, then go to **Mining** and select **Start mining**. Keep the `app` folder next to the program, as it won't run without it.

To mine faster, raise **Processor cores to use** on the same tab. The browser version uses one core unless you start it with, for example, `--cores 4`.

It finds other nodes by itself. If it stays on "Waiting to connect to the network", check your internet connection and your computer's clock. Only use `--solo` for private experiments, because the public network will reject a chain you mined alone.

## Look around the chain

Open **Explorer** in the wallet to see every block, newest first. Search for a block number, a block or payment ID, or an address, and select any row to open it. **Miners** lists every address that has found blocks, with its share. It reads your own copy of the chain, so your searches never leave your computer.

## Check your download

Compare the file's SHA-256 checksum with the one on the Releases page.

- **Windows:** `certutil -hashfile FILE.zip SHA256`
- **Mac:** `shasum -a 256 FILE.zip`
- **Linux:** `sha256sum FILE.zip`

If they don't match exactly, delete the file.

From 0.11.0, each release also has a `SHA256SUMS.sig` file, signed with the project's key. It proves the checksums came from the project, not from someone copying the page. If you already have the source code from an earlier release, put `SHA256SUMS`, `SHA256SUMS.sig` and your downloads in its folder and run:

```
python checkpoint.py verify SHA256SUMS
```

The wallet also tells you when a newer signed version is out.

## Keep your wallet safe

- Your recovery phrase is the only way back in if you lose your computer or password. Keep it on paper.
- Nobody from this project will ever ask for your phrase or password.
- Your keys are made on your computer and stored encrypted in a file called `wallet.json`. They're unlocked only while a payment is being signed.
- Encryption can't protect you from malware that records your typing.
- The 12 words use the standard BIP39 list, but other wallets can't open a Starling Coin wallet with them. Don't reuse a phrase from a wallet that holds real money.

## Where your files are

| Version | Folder |
|---|---|
| Windows app | `%APPDATA%` followed by the network name |
| Linux app | `~/.local/share/` followed by the network name |
| Source code | `data`, next to the program |

In the app, **Help > About** shows the exact folder.

## How it works

| Setting | Value |
|---|---|
| Mining | Double SHA-256 proof of work, on computers or Bitcoin mining machines |
| Block time | About 30 seconds |
| Difficulty | Adjusts every block, and falls while a block is overdue |
| Reward | 50 SBIRD, halving every 1,000,000 blocks |
| Maximum supply | Just under 100 million SBIRD |
| Premine | None |
| Mined coins can be spent after | 100 confirmations, about 50 minutes |
| Payments show as confirmed after | 6 confirmations, about 3 minutes |
| Deepest rewrite a node accepts | 200 blocks, about 100 minutes |
| Signed checkpoints | 20 blocks back, when the project has switched them on |
| Smallest fee | 0.001 SBIRD (each node can choose) |
| Payments | Ed25519 signatures |

Bitcoin mining machines are allowed, so the first hour brings a burst of quick blocks while the difficulty catches up. Whoever has the fastest machine then will get most of those coins.

## Run a public node

On an Ubuntu 22.04 or 24.04 server, unzip the `source.zip` file and run:

```
sudo bash setup-server.sh
```

On a fresh rented server, add `--firewall` to block every other incoming port except SSH. Leave it off if the server does anything else.

On other systems, run `starlingcoind`, or start the wallet with `--share`. At home, also forward port 9444 on your router. Sharing exposes blocks and payments, never your wallet.

## Mining machines

SHA-256 machines, such as a Bitaxe or an Antminer, can mine if the network allows it.

1. In the wallet, open **Machines** and select **Let machines connect**. Allow it on private networks if Windows asks.
2. In the machine's pool settings, enter the address shown, such as `stratum+tcp://192.168.1.20:3333`.
3. For the user name, enter any name, such as `garage`, and the coins go to this wallet. If you enter a Starling Coin address instead, they go to **that** wallet. Use `ADDRESS.garage` to do both. For the password, enter `x`.

On a server, run `starlingcoind --stratum`, and use a Starling Coin address as the user name.

**Use a separate data folder to experiment**, with `--data asic-test --solo`. A machine is far faster than a computer, so it finds hundreds of blocks in the first half hour while the difficulty catches up. If it then leaves, an ordinary computer can wait hours for its next block.

Every node needs version 0.8.0 or later to accept blocks found by machines. Only connect machines on a network you trust, because Stratum traffic isn't encrypted. Connections from the internet are refused.

## Checkpoints

A small coin is easy to overpower, so the project can sign blocks as final. Nodes then refuse any chain that leaves out a signed block, even one with more work.

- **What the key can do:** settle which chain is right. Whoever holds it has the final say in a dispute, so this is a central control.
- **What it can't do:** create, move or freeze coins, approve a block that breaks the rules, or overrule an earlier checkpoint.
- **What it doesn't cover:** the newest blocks. Checkpoints are made 20 blocks back, every few minutes, so for a large payment, wait until its block is final. That usually takes about 30 confirmations. The **Network** screen shows which blocks are final.
- **How to turn it off:** set `checkpoint_key` to `""` in `network.json`. The plan is to remove checkpoints once the network is big enough to protect itself.

## Known limits

- **A small network is easy to overpower.** Anyone who rents enough mining power can undo recent payments that aren't covered by a checkpoint yet.
- **Long splits don't heal by themselves.** A node that has been on a separate branch for more than 200 blocks must be reset: stop it, delete the `blocks-` file from its data folder, and start again. Leave `wallet.json` alone.
- **Your computer's clock must be right**, to within two minutes.
- Connections between nodes aren't encrypted. Blocks and payments are public anyway, but others can see your IP address.
- Every node keeps the whole chain in memory.
- **Bitcoin mining machines can mine it**, if `asic_mining` is on in `network.json`. SHA-256 power is easy to rent, so this makes it much easier for an attacker to overpower the network.

## Report a security problem

Please report it privately through the **Security** tab on the project's GitHub page, not in a public post.

## Check the code

```
python -m unittest -v test_starlingcoin
```
