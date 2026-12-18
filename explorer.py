"""Looks things up in the chain for the wallet's Explorer page. It only ever reads.

Every page is a dictionary: a title, facts as (name, value, link), and a table whose rows
each have a link. A link is "block:HASH", "payment:ID", "address:ADDRESS" or "miners:".
"""
import re

import starlingcoin
from starlingcoin import Invalid, address_from_public_key, format_amount, txid

PAGE_ROWS = 25
ADDRESS_ROWS = 200
RECENT_BLOCKS = 1000


class Explorer:
    def __init__(self, chain):
        self.chain = chain
        self.found = {}             # payment id -> (block hash, place in the block)

    def blocks(self, newest=None):
        """The latest blocks, or the ones from `newest` down."""
        chain = self.chain
        with chain.lock:
            top = chain.height if newest is None else max(0, min(newest, chain.height))
            rows = []
            for height in range(top, max(-1, top - PAGE_ROWS), -1):
                h = chain.main[height]
                block = chain.blocks[h]
                miner = block["txs"][0]["to"] if height else "None, this is the first block"
                rows.append(([f"{height:,}", block["time"], max(0, len(block["txs"]) - 1), miner], f"block:{h}"))
            return {"title": "Latest blocks", "facts": [], "columns": ["Block", "Found", "Payments", "Mined by"],
                    "rows": rows, "older": top - PAGE_ROWS if top >= PAGE_ROWS else None,
                    "newer": top + PAGE_ROWS if top < chain.height else None}

    def search(self, text):
        """Turn what someone typed into a link."""
        text, chain = str(text).strip(), self.chain
        if re.fullmatch(r"[0-9][0-9,]{0,19}", text):
            height = int(text.replace(",", ""))
            with chain.lock:
                if height > chain.height:
                    raise Invalid(f"There's no block {height:,} yet. The newest is {chain.height:,}.")
                return f"block:{chain.main[height]}"
        if starlingcoin.is_address("ST" + text[2:].lower()) and text[:2].upper() == "ST":
            return "address:ST" + text[2:].lower()
        if starlingcoin.is_hex(text.lower(), 64):
            text = text.lower()
            if text in chain.blocks:
                return f"block:{text}"
            if self._find(text):
                return f"payment:{text}"
            raise Invalid("No block or payment has that ID.")
        raise Invalid("Enter a block number, a block or payment ID, or an address starting with ST.")

    def open(self, link):
        kind, _, key = link.partition(":")
        return {"block": self._block, "payment": self._payment, "address": self._address,
                "miners": self._miners}[kind](key)

    def _miners(self, _=None):
        """Who found the blocks, most first. Addresses aren't people: a pool shares one between many."""
        chain = self.chain
        with chain.lock:
            main = list(chain.main)
        found, recent, last = {}, {}, {}
        for height in range(1, len(main)):
            block = chain.blocks.get(main[height])
            if not block:
                continue
            who = block["txs"][0]["to"]
            found[who] = found.get(who, 0) + 1
            last[who] = height
            if height > len(main) - 1 - RECENT_BLOCKS:
                recent[who] = recent.get(who, 0) + 1
        total = sum(found.values())
        latest = min(RECENT_BLOCKS, total)

        def share(n, of):
            return f"{100 * n / of:.1f}%" if of else ""
        rows = [([who, f"{n:,}", share(n, total), share(recent.get(who, 0), latest), f"{last[who]:,}"], f"address:{who}")
                for who, n in sorted(found.items(), key=lambda x: (-x[1], x[0]))]
        facts = [("Addresses that have mined", f"{len(found):,}", None), ("Blocks mined", f"{total:,}", None),
                 ("Note", "One person can use several addresses, and a pool shares one address between many miners.", None)]
        return {"title": "Miners", "facts": facts,
                "columns": ["Mined by", "Blocks", "Share", f"Last {latest:,} blocks", "Latest block"], "rows": rows}

    def _find(self, key):
        """Where a payment is: "waiting", (block hash, place), or None."""
        chain = self.chain
        with chain.lock:
            if key in chain.mempool:
                return "waiting"
            place = self.found.get(key)
            if place and chain.is_main(place[0]):
                return place
            main = list(chain.main)
        # ponytail: reads the whole chain, without holding up the node. Add an index if it gets slow.
        for h in reversed(main[1:]):
            block = chain.blocks.get(h)         # can vanish if the chain switches branch
            for i, tx in enumerate(block["txs"] if block else []):
                if txid(tx) == key:
                    self.found[key] = (h, i)
                    return h, i
        return None

    def _state(self, height, needed):
        checks = self.chain.height - height + 1
        signed = self.chain.checkpoint
        final = ", final" if signed and height <= signed["height"] else ""
        return f"{checks:,} {'confirmation' if checks == 1 else 'confirmations'}" + (
            final if checks >= needed else f", needs {needed}")

    def _block(self, h):
        chain = self.chain
        with chain.lock:
            block = chain.blocks.get(h)
            if not block:
                raise Invalid("That block is no longer on this computer.")
            height, main = chain.height_of[h], chain.is_main(h)
            facts = [("Block ID", h, None), ("Found", block["time"], None),
                     ("State", self._state(height, 1) if main else "Replaced by another block, so it doesn't count", None),
                     ("Average hashes needed", f"{2 ** 256 // (int(block['target'], 16) + 1):,}", None),
                     ("Previous block", block["prev"], f"block:{block['prev']}" if height else None)]
            if main and height < chain.height:
                after = chain.main[height + 1]
                facts.append(("Next block", after, f"block:{after}"))
            rows = []
            for tx in block["txs"]:
                mined = "coinbase" in tx
                rows.append((["Mined" if mined else "Payment", "New coins" if mined else address_from_public_key(tx["from"]),
                              tx["to"], format_amount(tx["amount"])], f"payment:{txid(tx)}" if main else None))
                if main:
                    self.found[txid(tx)] = (h, len(rows) - 1)
            return {"title": f"Block {height:,}", "facts": facts, "columns": ["Type", "From", "To", "Amount"], "rows": rows}

    def _payment(self, key):
        place, chain = self._find(key), self.chain
        with chain.lock:
            if place == "waiting":
                tx, block = chain.mempool.get(key), None
            else:
                block = chain.blocks.get(place[0]) if place else None
                tx = block["txs"][place[1]] if block else None
            if not tx:
                raise Invalid("That payment is no longer on this computer.")
            mined, amount = "coinbase" in tx, f"{format_amount(tx['amount'])} {starlingcoin.TICKER}"
            facts = [("Payment ID", key, None), ("Amount", amount, None)]
            if not mined:
                sender = address_from_public_key(tx["from"])
                facts += [("Miner fee", f"{format_amount(tx['fee'])} {starlingcoin.TICKER}", None),
                          ("From", sender, f"address:{sender}")]
            facts.append(("To", tx["to"], f"address:{tx['to']}"))
            if block:
                height = chain.height_of[place[0]]
                facts += [("Block", f"{height:,}", f"block:{place[0]}"), ("Found", block["time"], None),
                          ("State", self._state(height, starlingcoin.MATURITY if mined else starlingcoin.PAYMENT_CHECKS), None)]
            else:
                facts.append(("State", "Waiting to go into a block", None))
            return {"title": "Mining reward" if mined else "Payment", "facts": facts, "columns": [], "rows": []}

    def _address(self, address):
        chain = self.chain
        with chain.lock:
            main, waiting = list(chain.main), list(chain.mempool.items())
            balance, maturing = chain.account(address)[0], chain.maturing(address)
        rows, total = [], 0

        def look(tx, where, when, key=None):
            nonlocal total
            mined = "coinbase" in tx
            sender = None if mined else address_from_public_key(tx["from"])
            if address not in (tx["to"], sender):
                return
            total += 1
            if len(rows) < ADDRESS_ROWS:
                if mined:
                    cells = ["Mined", "+" + format_amount(tx["amount"]), ""]
                elif sender == address:
                    cells = ["Sent", "-" + format_amount(tx["amount"] + tx["fee"]), tx["to"]]
                else:
                    cells = ["Received", "+" + format_amount(tx["amount"]), sender]
                rows.append(([*cells, where, when], f"payment:{key or txid(tx)}"))
        for key, tx in waiting:
            look(tx, "Waiting", None, key)
        for height in range(len(main) - 1, 0, -1):
            block = chain.blocks.get(main[height])
            for tx in reversed(block["txs"] if block else []):
                look(tx, f"{height:,}", block["time"])
        facts = [("Address", address, None), ("Balance", f"{format_amount(balance)} {starlingcoin.TICKER}", None),
                 ("Still maturing", f"{format_amount(maturing)} {starlingcoin.TICKER}", None),
                 ("Transactions", f"{total:,}" + (f", showing the newest {ADDRESS_ROWS}" if total > ADDRESS_ROWS else ""), None)]
        return {"title": "Address", "facts": facts, "columns": ["Type", "Amount", "Other address", "Block", "Found"], "rows": rows}
