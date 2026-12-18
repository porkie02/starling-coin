"""Checks for the test network. Run with:  python -m unittest -v test_starlingcoin"""
import copy
import http.client
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest

import checkpoint
import explorer
import starlingcoin as s
import stratum


def solve(block):
    block["merkle"] = s.merkle_root(block["txs"])
    block["nonce"] = 0
    prefix, target = s.header_prefix(block), int(block["target"], 16)
    while (nonce := s.mining.search_nonces(prefix, target, block["nonce"], 50_000)) is None:
        block["nonce"] += 50_000
    block["nonce"] = nonce
    return block


class Person:
    def __init__(self, number):
        self.key = s.key_from_entropy(bytes([number]) * 16)
        self.public = s.public_hex(self.key)
        self.address = s.address_from_public_key(self.public)

    def pay(self, to, amount, fee, nonce):
        return s.Wallet.pay(None, self.key, to, amount, fee, nonce)


def mock_wallet(person):
    from types import SimpleNamespace
    return SimpleNamespace(address=person.address, public=person.public)


class Base(unittest.TestCase):
    CHANGES = {"EASIEST_TARGET": 2 ** 252 - 1, "MATURITY": 1}

    def setUp(self):
        self.saved = {k: getattr(s, k) for k in [*self.CHANGES, "LAUNCH_TIME", "MAX_REORG"]}
        for k, v in self.CHANGES.items():
            setattr(s, k, v)
        s.LAUNCH_TIME = int(time.time()) - 1_000_000
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.alice, self.bob = Person(1), Person(2)
        self.chain = s.Chain()

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(s, k, v)

    def mine(self, chain=None, who=None, gap=30):
        chain = chain or self.chain
        block = chain.make_template((who or self.alice).address)
        self.date(block, chain, chain.blocks[chain.tip]["time"] + gap)
        chain.add_block(solve(block))
        return block

    def date(self, block, chain, when):
        block["time"] = when
        block["target"] = f"{chain.next_target(block['prev'], when):064x}"

    def pay(self, who, to, amount, fee=s.MIN_FEE, chain=None):
        chain = chain or self.chain
        tx = who.pay(to.address, amount, fee, chain.next_nonce(who.public))
        s.check_tx(tx)
        chain.add_payment(tx)
        return tx

    def balance(self, who, chain=None):
        return (chain or self.chain).account(who.address)[0]

    def rejected(self, block, words, kind=s.Invalid):
        before = self.chain.tip, dict(self.chain.accounts), len(self.chain.blocks)
        with self.assertRaisesRegex(kind, words):
            self.chain.add_block(block)
        self.assertEqual(before, (self.chain.tip, self.chain.accounts, len(self.chain.blocks)))


class ChainTests(Base):
    def test_payment_fee_and_supply(self):
        self.mine()
        tx = self.pay(self.alice, self.bob, 10 * s.UNIT)
        self.mine(who=self.bob)
        self.assertEqual(self.balance(self.alice), 40 * s.UNIT - s.MIN_FEE)
        self.assertEqual(self.balance(self.bob), 60 * s.UNIT + s.MIN_FEE)
        self.assertFalse(self.chain.mempool)
        with self.assertRaises(s.Invalid):                  # replay
            self.chain.add_payment(tx)

    def test_overspending_and_spam_limits(self):
        self.mine()
        with self.assertRaises(s.Invalid):
            self.pay(self.alice, self.bob, 50 * s.UNIT)
        with self.assertRaisesRegex(s.NotNow, "fee"):
            self.pay(self.alice, self.bob, 1, fee=0)
        for _ in range(s.MAX_PER_SENDER):
            self.pay(self.alice, self.bob, 1)
        with self.assertRaisesRegex(s.NotNow, "too many"):
            self.pay(self.alice, self.bob, 1)
        self.mine()
        self.assertEqual(self.chain.account(self.alice.address)[1], s.MAX_PER_SENDER)

    def test_altered_payments(self):
        tx = self.alice.pay(self.bob.address, 5, 5, 0)
        s.check_tx(tx)
        for change in ({"amount": 6}, {"from": self.bob.public}, {"fee": True}, {"amount": -1},
                       {"amount": 1.0}, {"network": "other"}, {"to": "x"}, {"extra": 1}):
            with self.subTest(change), self.assertRaises(s.Invalid):
                s.check_tx({**tx, **change})

    def test_bad_blocks(self):
        self.mine()
        good = self.chain.make_template(self.alice.address)
        self.date(good, self.chain, good["time"] - 900_000)
        solve(good)
        greedy = copy.deepcopy(good)
        greedy["txs"][0]["amount"] += 1
        self.rejected(solve(greedy), "wrong amount")
        lazy = copy.deepcopy(good)
        while int(s.block_hash(lazy), 16) <= int(lazy["target"], 16):
            lazy["nonce"] += 1
        self.rejected(lazy, "proof of work")
        swapped = copy.deepcopy(good)
        swapped["txs"][0]["to"] = self.bob.address
        self.rejected(swapped, "don't match")
        self.rejected(solve({**good, "prev": "ab" * 32}), "unknown", s.NotNow)
        early, future = copy.deepcopy(good), copy.deepcopy(good)
        self.date(early, self.chain, s.LAUNCH_TIME)
        self.rejected(solve(early), "too early")
        self.date(future, self.chain, int(time.time()) + s.MAX_FUTURE_SECONDS + 60)
        self.rejected(solve(future), "future", s.NotNow)
        easier = copy.deepcopy(good)
        self.date(easier, self.chain, self.chain.blocks[self.chain.tip]["time"] + 1)
        easier["target"] = f"{s.EASIEST_TARGET:064x}"
        self.rejected(solve(easier), "difficulty")
        self.assertTrue(self.chain.add_block(good))

    def test_renaming_the_ticker_keeps_the_chain(self):
        from unittest import mock
        old = {"name": "X", "ticker": "tOLD", "network": "x", "launch_time": 1}
        new = {**old, "ticker": "NEW", "genesis_ticker": "tOLD"}
        with mock.patch.object(s, "CONFIG", old):
            before = s.make_genesis()
        with mock.patch.object(s, "CONFIG", new):
            self.assertEqual(s.make_genesis(), before)
        with mock.patch.object(s, "CONFIG", {**old, "ticker": "NEW"}):
            self.assertNotEqual(s.make_genesis(), before)

    def test_maturity_track(self):
        s.MATURITY = 5
        wallet = mock_wallet(self.alice)
        view = s.View(self.chain, wallet, s.Miner(self.chain, wallet, None, True), s.Network(self.chain))
        self.assertEqual(view.status()["track"], [])
        for who in (self.alice, self.bob, self.alice, self.bob):
            self.mine(who=who)
        status = view.status()
        self.assertEqual((status["track"], status["next_amount"]), ([4, 2], "50.00"))
        self.mine(who=self.bob)
        self.assertEqual((view.status()["track"], view.status()["balance"]), ([3], "50.00"))

    def test_payments_confirm_after_6_and_mined_coins_after_100(self):
        s.MATURITY = self.saved["MATURITY"]
        self.assertEqual((s.MATURITY, s.PAYMENT_CHECKS), (100, 6))
        for _ in range(100):
            self.mine()
        self.pay(self.alice, self.bob, s.UNIT)
        self.mine()

        def states(who):
            wallet = mock_wallet(who)
            view = s.View(self.chain, wallet, None, None, rows=1000)
            return {(row[0], row[1]) for row in view.activity()}
        self.assertEqual(states(self.bob), {("Received", "Block 101, 1 of 6 checks")})
        self.assertIn(("Mined", "Block 101, 1 of 100 checks"), states(self.alice))
        for _ in range(4):
            self.mine()
        self.assertIn(("Sent", "Block 101, 5 of 6 checks"), states(self.alice))
        self.mine()
        self.assertIn(("Sent", "Block 101, confirmed"), states(self.alice))
        self.assertEqual(states(self.bob), {("Received", "Block 101, confirmed")})
        self.assertIn(("Mined", "Block 101, 6 of 100 checks"), states(self.alice))
        self.assertIn(("Mined", "Block 7, confirmed"), states(self.alice))
        self.assertIn(("Mined", "Block 8, 99 of 100 checks"), states(self.alice))

    def test_speeds_use_miners_units(self):
        for rate, text in ((0, "0 H/s"), (999, "999 H/s"), (1000, "1.00 KH/s"), (857_501, "857.50 KH/s"),
                           (999_999, "1.00 MH/s"), (5_213_000, "5.21 MH/s"), (500e9, "500.00 GH/s"),
                           (1.21e12, "1.21 TH/s"), (110e12, "110.00 TH/s"), (2.5e15, "2.50 PH/s"),
                           (5e18, "5.00 EH/s"), (5e21, "5,000.00 EH/s")):
            self.assertEqual(s.format_speed(rate), text)

    def test_network_speed_estimate(self):
        from unittest import mock
        for _ in range(4):
            self.mine()
        self.assertIsNone(self.chain.network_speed())
        for _ in range(60):
            self.mine(gap=40)
        tip = self.chain.blocks[self.chain.tip]["time"]
        hashes = sum(2 ** 256 // (int(self.chain.blocks[h]["target"], 16) + 1) for h in self.chain.main[-30:])
        with mock.patch.object(s.time, "time", lambda: tip):
            self.assertAlmostEqual(self.chain.network_speed(), hashes / (30 * 40), delta=1)
        with mock.patch.object(s.time, "time", lambda: tip + 30 * 40):     # miners have stopped
            self.assertAlmostEqual(self.chain.network_speed(), hashes / (60 * 40), delta=1)

    def test_nobody_can_mine_before_launch(self):
        block = self.chain.make_template(self.alice.address)
        self.date(block, self.chain, s.LAUNCH_TIME)
        self.rejected(solve(block), "too early")

    def test_rewards_mature_after_100(self):
        s.MATURITY = self.saved["MATURITY"]
        self.assertEqual(s.MATURITY, 100)
        self.mine()
        for _ in range(98):
            self.mine(who=self.bob)
        self.assertEqual(self.balance(self.alice), 0)
        with self.assertRaises(s.Invalid):
            self.pay(self.alice, self.bob, 1)
        self.mine(who=self.bob)
        self.assertEqual(self.balance(self.alice), 50 * s.UNIT)
        self.assertEqual(self.chain.maturing(self.alice.address), 0)

    def test_reorg_restores_balances_and_payments(self):
        rival = s.Chain()
        for _ in range(3):
            rival.add_block(self.mine())
        self.pay(self.alice, self.bob, s.UNIT)
        self.mine()
        self.assertEqual(self.balance(self.bob), s.UNIT)
        side = [self.mine(rival, self.bob) for _ in range(2)]
        self.chain.add_block(side[0])
        self.assertNotEqual(self.chain.tip, rival.tip)
        self.chain.add_block(side[1])
        self.assertEqual(self.chain.tip, rival.tip)
        for who in (self.alice, self.bob):
            self.assertEqual(self.chain.account(who.address), rival.account(who.address))
        self.assertEqual(len(self.chain.mempool), 1)

    def test_random_reorgs_match_fresh_replay(self):
        import random
        rng = random.Random(7)
        chains = [s.Chain(), s.Chain()]
        for _ in range(40):
            for c in chains:
                for _ in range(rng.randrange(3)):
                    self.mine(c, rng.choice([self.alice, self.bob]), rng.randrange(5, 90))
                    for who, to in ((self.alice, self.bob), (self.bob, self.alice)):
                        try:
                            self.pay(who, to, rng.randrange(1, 20 * s.UNIT), chain=c)
                        except s.Invalid:
                            pass
            for a, b in (chains, chains[::-1]):
                for block in b.blocks_after(a.locator()):
                    a.add_block(block)
        fresh = s.Chain()
        for h in chains[0].main[1:]:
            fresh.add_block(chains[0].blocks[h])
        live = {k: v for k, v in chains[0].accounts.items() if v != (0, 0)}
        self.assertEqual(live, {k: v for k, v in fresh.accounts.items() if v != (0, 0)})
        self.assertEqual(sum(v[0] for v in live.values()), 50 * s.UNIT * fresh.height)

    def test_bad_branch_leaves_nothing_behind(self):
        rival = s.Chain()
        self.mine()
        bad = rival.make_template(self.bob.address)
        bad["txs"][0]["amount"] *= 2
        self.date(bad, rival, s.LAUNCH_TIME + 31)
        self.chain.add_block(solve(bad))                    # lighter or equal, so not checked yet
        child = {"prev": s.block_hash(bad), "nonce": 0,
                 "txs": [{"coinbase": 2, "to": self.bob.address, "amount": s.START_REWARD}]}
        self.date(child, self.chain, bad["time"] + 30)
        with self.assertRaisesRegex(s.Invalid, "wrong amount"):
            self.chain.add_block(solve(child))
        self.assertEqual(len(self.chain.blocks), 2)
        self.mine()
        self.assertEqual(self.chain.height, 2)

    def test_deep_rewrites_refused(self):
        s.MAX_REORG = 5
        rival = s.Chain()
        for _ in range(12):
            self.mine()
        for _ in range(20):
            self.mine(rival, self.bob)
        with self.assertRaisesRegex(s.NotNow, "too far back"):
            self.chain.add_block(rival.blocks[rival.main[1]])
        self.assertLessEqual(len(self.chain.undo), 2 * s.MAX_REORG + 1)

    def test_saved_blocks_survive_damage(self):
        chain = s.Chain(self.folder)
        for _ in range(3):
            self.mine(chain)
        chain.close()
        with open(chain.path, "ab") as f:
            f.write(b'{"half a blo')
        for expected in (3, 4):
            chain = s.Chain(self.folder)
            self.assertEqual(chain.height, expected)
            self.mine(chain)
            chain.close()


class AttackTests(Base):
    """Each of these worked, or might have, before version 0.6.0."""

    def side_block(self, txs):
        """A block with real proof of work that competes with our second block."""
        block = {"prev": self.chain.main[1], "nonce": 0, "txs": txs}
        self.date(block, self.chain, self.chain.blocks[self.chain.main[1]]["time"] + 30)
        return solve(block)

    def test_side_blocks_cannot_store_junk(self):
        for _ in range(3):
            self.mine()
        reward = {"coinbase": 2, "to": self.bob.address, "amount": s.START_REWARD}
        payment = self.alice.pay(self.bob.address, 1, 1, 0)
        for txs in ([{"coinbase": 2, "junk": "x" * 10}], [{**reward, "coinbase": "x" * 10}], ["x"], [[]],
                    [{**reward, "amount": 10 ** 30}], [reward, {**payment, "to": "x" * 10}],
                    [reward, {**payment, "junk": 1}], [reward, {**payment, "fee": 2 ** 70}], [reward, reward]):
            with self.subTest(txs):
                self.rejected(self.side_block(txs), "malformed|fields|range|valid")
        self.assertTrue(self.chain.add_block(self.side_block([reward])))

    def test_biggest_possible_block_fits(self):
        tx = self.alice.pay(self.bob.address, s.MAX_UNITS, s.MAX_UNITS, 2 ** 53)
        tx["network"] = "n" * 40
        block = {**s.make_genesis(), "nonce": "f" * 96, "txs": [tx] * s.MAX_BLOCK_TXS}
        self.assertLess(len(s.canonical(block)), s.MAX_BLOCK_BYTES)
        self.assertLess(3 * s.MAX_BLOCK_BYTES, s.MAX_BODY + 1)

    def test_full_queue_makes_room_for_a_higher_fee(self):
        from unittest import mock
        self.mine()
        with mock.patch.object(s, "MAX_MEMPOOL", 3):
            for fee in (3, 2, 4):
                self.pay(self.alice, self.bob, 1, fee=fee * s.MIN_FEE)
            self.mine(who=self.bob)
            for _ in range(3):
                self.pay(self.alice, self.bob, 1)
            with self.assertRaisesRegex(s.NotNow, "higher fee"):
                self.pay(self.bob, self.alice, 1)
            self.pay(self.bob, self.alice, 1, fee=2 * s.MIN_FEE)
            self.assertEqual(len(self.chain.mempool), 3)
            self.assertEqual(sum(map(len, self.chain.by_sender.values())), 3)
            self.mine()
        self.assertFalse(self.chain.mempool)
        self.assertEqual(self.chain.account(self.alice.address)[1], 5)

    def test_message_bombs_refused(self):
        with self.assertRaisesRegex(s.Invalid, "complicated"):
            s.parse_json(b"[" + b"[[]]," * 100_000 + b"0]")
        for bad in (b"[" * 10_000, b"{", b"\xff", b"1" * 10_000):
            with self.subTest(bad[:5]), self.assertRaises(s.Invalid):
                s.parse_json(bad)

    def test_disguised_private_addresses_refused(self):
        network = s.Network(self.chain)
        for bad in ("[64:ff9b::7f00:1]:9444", "[64:ff9b::a00:1]:9444", "[::7f00:1]:9444",
                    "[2002:7f00:1::1]:9444", "[2001:0:1::1]:9444"):
            self.assertIsNone(network.usable(bad), bad)

    def test_random_cheating_never_creates_coins(self):
        import random
        rng = random.Random(11)
        people = [Person(i) for i in range(1, 6)]
        numbers = [0, 1, -1, 2, s.UNIT, s.START_REWARD, s.START_REWARD + 1, s.MAX_UNITS, 2 ** 63, 2 ** 64,
                   10 ** 40, True, None, 1.0, "1", [], {}]
        accepted = 0
        for step in range(1500):
            chain = self.chain
            block = chain.make_template(rng.choice(people).address)
            nonces = {p: chain.account(p.address)[1] for p in people}
            for _ in range(rng.randrange(5)):
                payer, to = rng.choice(people), rng.choice(people)
                have = chain.account(payer.address)[0]
                amount = rng.choice([1, have, have + 1, have // 2 + 1, max(1, have - s.MIN_FEE)])
                tx = payer.pay(to.address, max(1, amount), rng.choice([0, 1, s.MIN_FEE]), nonces[payer])
                nonces[payer] += rng.choice([1, 1, 1, 0])
                block["txs"].append(tx)
                block["txs"][0]["amount"] += tx["fee"]
            if rng.random() < .5:
                tx = rng.choice(block["txs"])
                tx[rng.choice(list(tx))] = rng.choice(numbers + [p.address for p in people])
            if rng.random() < .1:
                block["txs"].append(rng.choice(block["txs"]))
            self.date(block, chain, chain.blocks[chain.tip]["time"] + rng.randrange(1, 90))
            before = chain.tip, dict(chain.accounts), chain.height
            try:
                accepted += chain.add_block(solve(block))
            except s.Invalid:
                self.assertEqual(before, (chain.tip, chain.accounts, chain.height))
            balances = [b for b, _ in chain.accounts.values()]
            self.assertTrue(all(type(b) is int and b >= 0 for b in balances))
            self.assertEqual(sum(balances), chain.height * s.START_REWARD)
        self.assertGreater(accepted, 200)
        self.assertLess(accepted, 1200)


class CheckpointTests(Base):
    def setUp(self):
        super().setUp()
        self.signer = s.key_from_entropy(b"k" * 16)
        self.saved["CHECKPOINT_KEY"] = s.CHECKPOINT_KEY
        s.CHECKPOINT_KEY = s.public_hex(self.signer)

    def sign(self, height, chain=None, key=None):
        chain = chain or self.chain
        return checkpoint.sign(key or self.signer, height, chain.main[height])

    def same_money(self, a, b):
        for who in (self.alice, self.bob):
            self.assertEqual(a.account(who.address), b.account(who.address))

    def test_stops_a_51_percent_attack(self):
        attacker = s.Chain()
        for _ in range(3):
            attacker.add_block(self.mine())
        for _ in range(6):
            self.mine()
        self.assertTrue(self.chain.add_checkpoint(self.sign(5)))
        for _ in range(12):                     # twice the work, mined in secret
            self.mine(attacker, self.bob)
        good = self.chain.tip
        with self.assertRaisesRegex(s.NotNow, "leaves out a checkpoint"):
            for h in attacker.main[4:]:
                self.chain.add_block(attacker.blocks[h])
        self.assertEqual(self.chain.tip, good)
        s.CHECKPOINT_KEY = ""                   # the same attack works without one
        plain = s.Chain()
        for c in (self.chain, attacker):
            for h in c.main[1:]:
                plain.add_block(c.blocks[h])
        self.assertEqual(plain.tip, attacker.tip)

    def test_rescues_a_node_that_followed_the_attacker(self):
        s.MAX_REORG = 5
        victim, network, peer = NetworkTests.serve(self)
        for _ in range(3):
            victim.add_block(self.mine())
        for _ in range(20):
            self.mine()
        for _ in range(40):
            self.mine(victim, self.bob)
        self.assertGreater(victim.work_of[victim.tip], self.chain.work_of[self.chain.tip])
        honest = s.Network(self.chain, lan=True)
        with self.assertRaises(s.NotNow):       # too far apart to agree by themselves
            honest.sync(peer, {})
        self.chain.add_checkpoint(self.sign(15))
        there, _, honest_peer = NetworkTests.serve(self)
        there.add_checkpoint(self.sign(15))
        for h in self.chain.main[1:]:
            there.add_block(self.chain.blocks[h])
        self.assertEqual(network.sync(honest_peer, {}), "connected")
        self.assertEqual(victim.tip, self.chain.tip)
        self.assertEqual(victim.checkpoint["height"], 15)
        self.same_money(victim, self.chain)
        self.mine(victim)                       # and it carries on normally
        self.assertEqual(victim.height, 24)

    def test_spreads_in_both_directions(self):
        there, _, peer = NetworkTests.serve(self)
        for _ in range(6):
            there.add_block(self.mine())
        network = s.Network(self.chain, lan=True)
        self.chain.add_checkpoint(self.sign(3))
        network.sync(peer, {})
        self.assertEqual(there.checkpoint, self.chain.checkpoint)
        there.add_checkpoint(self.sign(5))
        network.sync(peer, {})
        self.assertEqual(self.chain.checkpoint["height"], 5)

    def test_fakes_are_ignored(self):
        for _ in range(6):
            self.mine()
        good = self.sign(4)
        other = s.key_from_entropy(b"x" * 16)
        for bad in (self.sign(4, key=other), {**good, "height": 5}, {**good, "hash": self.chain.main[5]},
                    {**good, "sig": "0" * 128}, {**good, "extra": 1}, {**good, "height": "4"},
                    {**good, "height": True}, {}, [], None, "x"):
            with self.subTest(bad):
                self.assertFalse(self.chain.add_checkpoint(bad))
        s.CHECKPOINT_KEY = ""
        self.assertFalse(self.chain.add_checkpoint(good))
        self.assertIsNone(self.chain.checkpoint)

    def test_final_means_final_even_for_the_key_holder(self):
        rival = s.Chain()
        for _ in range(8):
            self.mine()
            self.mine(rival, self.bob)
        self.chain.add_checkpoint(self.sign(5))
        self.assertFalse(self.chain.add_checkpoint(self.sign(4)))
        self.chain.add_checkpoint(self.sign(7, rival))      # signed, but contradicts the first
        with self.assertRaises(s.NotNow):
            for h in rival.main[1:]:
                self.chain.add_block(rival.blocks[h])
        self.assertEqual(self.chain.checkpoint["height"], 5)
        self.chain.add_checkpoint(self.sign(8))             # an honest one still works
        self.assertEqual(self.chain.checkpoint["height"], 8)

    def test_later_contradiction_dropped_once_its_block_is_known(self):
        rival = s.Chain()
        for _ in range(6):
            self.mine()
            self.mine(rival, self.bob)
        for h in rival.main[1:]:
            self.chain.add_block(rival.blocks[h])           # same work, so kept to one side
        self.chain.add_checkpoint(self.sign(4))
        tip = self.chain.tip
        self.chain.add_checkpoint(self.sign(6, rival))
        self.assertEqual((self.chain.tip, self.chain.wanted), (tip, None))

    def test_cannot_approve_a_cheating_block(self):
        rival = s.Chain()
        for _ in range(3):
            rival.add_block(self.mine())
        bad = rival.make_template(self.bob.address)
        bad["txs"][0]["amount"] *= 100
        self.date(bad, rival, rival.blocks[rival.tip]["time"] + 30)
        solve(bad)
        self.mine()
        self.chain.add_block(bad)                           # a side branch, not checked yet
        before, money = self.chain.tip, dict(self.chain.accounts)
        self.chain.add_checkpoint(checkpoint.sign(self.signer, 4, s.block_hash(bad)))
        self.assertEqual((self.chain.tip, self.chain.accounts), (before, money))
        self.assertIsNone(self.chain.checkpoint)
        self.mine()

    def test_remembered_after_restart(self):
        chain = s.Chain(self.folder)
        attacker = s.Chain()
        for _ in range(6):
            self.mine(chain)
        chain.add_checkpoint(self.sign(4, chain))
        chain.close()
        chain = s.Chain(self.folder)
        self.assertEqual((chain.height, chain.checkpoint["height"]), (6, 4))
        for _ in range(12):
            self.mine(attacker, self.bob)
        with self.assertRaises(s.NotNow):
            for h in attacker.main[1:]:
                chain.add_block(attacker.blocks[h])
        chain.close()

    def test_changing_the_key_keeps_the_chain(self):
        from unittest import mock
        with mock.patch.object(s, "CONFIG", {**s.CONFIG, "checkpoint_key": "ab" * 32}):
            one = s.make_genesis()
        with mock.patch.object(s, "CONFIG", {k: v for k, v in s.CONFIG.items() if k != "checkpoint_key"}):
            self.assertEqual(s.make_genesis(), one)

    def test_signing_tool(self):
        path = os.path.join(self.folder, "key.json")
        with self.assertRaisesRegex(s.Invalid, "12 characters"):
            checkpoint.new_key(path, "short")
        s.CHECKPOINT_KEY = checkpoint.new_key(path, "a long password")
        with self.assertRaisesRegex(s.Invalid, "already exists"):
            checkpoint.new_key(path, "a long password")
        with self.assertRaisesRegex(s.Invalid, "password"):
            checkpoint.open_key(path, "a wrong password")
        key = checkpoint.open_key(path, "a long password")
        self.assertEqual(s.public_hex(key), s.CHECKPOINT_KEY)
        one, _, peer1 = NetworkTests.serve(self)
        two, _, peer2 = NetworkTests.serve(self)
        call = s.Network(self.chain, lan=True).call
        self.assertIn("Waiting", checkpoint.sign_once(key, [peer1], 0, call)[1])
        for _ in range(s.SETTLED_DEPTH + 3):
            block = self.mine()
            one.add_block(block)
            two.add_block(block)
        self.assertEqual(checkpoint.sign_once(key, [peer1, peer2], 0, call)[0], 3)
        self.assertEqual((one.checkpoint, one.checkpoint["height"]), (two.checkpoint, 3))
        self.assertEqual(checkpoint.sign_once(key, [peer1, peer2], 3, call), (3, None))
        one.add_block(self.mine())
        last, message = checkpoint.sign_once(key, [peer1, peer2], 3, call)
        self.assertEqual(last, 3)
        self.assertIn("don't agree", message)


class MachineTests(Base):
    """Mining with Bitcoin-style headers, over the Stratum protocol."""
    CHANGES = {**Base.CHANGES, "ASIC_MINING": True}

    def solve_like_a_machine(self, block):
        block["merkle"] = s.merkle_root(block["txs"])
        sealed, target = s.seal(block), int(block["target"], 16)
        for n in range(10 ** 6):
            proof = (b"\x00\x00\x00\x20" + b"\xab" * 32 + b"t" * 8 + n.to_bytes(4, "little")).hex()
            if int(s.proof_hash(sealed, proof), 16) <= target:
                return {**block, "nonce": proof}

    def machine_block(self):
        block = self.chain.make_template(self.alice.address)
        self.date(block, self.chain, self.chain.blocks[self.chain.tip]["time"] + 30)
        return self.solve_like_a_machine(block)

    def test_matches_bitcoin_and_the_published_stratum_example(self):
        first_bitcoin_block = ("01000000" + "00" * 32, "3ba3edfd7a7b12b27ac72c3e67768f617fc81bc3888a51323a9fb8aa4b1e5e4a"
                               "29ab5f49ffff001d1dac2b7c")
        proof = first_bitcoin_block[0][:8] + first_bitcoin_block[1]
        self.assertEqual(s.proof_hash(bytes(32), proof),
                         "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f")
        sent = bytes.fromhex("4d16b6f85af6e2198f44ae2a6de67f78487ae5611b77c6c0440b921e00000000")
        coinbase = bytes.fromhex(
            "01000000010000000000000000000000000000000000000000000000000000000000000000ffffffff20020862062f503253"
            "482f04b8864e5008" "08000002" "00000001" "072f736c7573682f000000000100f2052a010000001976a914d23fcdf86f7e"
            "756a64a7a9688ef9903327048ed988ac00000000")
        proof = "02000000" + s.sha256d(coinbase).hex() + "ed864e50" + "afc42a1c" + "027c95b2"
        self.assertTrue(s.proof_hash(stratum.swap_words(sent), proof).startswith("00000000"))
        self.assertEqual(stratum.compact(0xFFFF << 208), 0x1D00FFFF)
        self.assertEqual(stratum.compact(0x80 << 240), 0x20008000)

    def test_both_kinds_of_block_share_a_chain(self):
        for _ in range(3):
            self.chain.add_block(self.machine_block())
            self.mine(who=self.bob)
        self.assertEqual(self.chain.height, 6)
        self.assertEqual(self.balance(self.alice), self.balance(self.bob))
        fresh = s.Chain(self.folder)
        for h in self.chain.main[1:]:
            fresh.add_block(self.chain.blocks[h])
        fresh.close()
        again = s.Chain(self.folder)
        again.close()
        self.assertEqual(again.tip, self.chain.tip)

    def test_proofs_cannot_be_faked_or_reused(self):
        # Hard enough that a changed block won't pass by luck.
        s.EASIEST_TARGET = 2 ** 238 - 1
        self.chain = s.Chain()
        good = self.machine_block()
        for change in ({"txs": [{**good["txs"][0], "to": self.bob.address}]}, {"time": good["time"] + 1}):
            stolen = {**good, **change}
            stolen["merkle"] = s.merkle_root(stolen["txs"])
            self.rejected(stolen, "proof of work")
        for nonce in (good["nonce"][:-2], good["nonce"] + "00", good["nonce"].upper(), "x" * 96, "", None, [], 1.5):
            with self.subTest(nonce):
                self.rejected({**good, "nonce": nonce}, "malformed")
        s.ASIC_MINING = False
        self.rejected(good, "malformed")
        s.ASIC_MINING = True
        self.assertTrue(self.chain.add_block(good))

    def hub(self, address=None, **options):
        hub = stratum.Stratum(self.chain, lambda: address, lambda: False, 0, **options)
        hub.start()
        self.addCleanup(hub.stop)
        return hub

    def connect(self, hub, user="rig", password="d=0.0001"):
        import socket
        c = socket.create_connection(("127.0.0.1", hub.port), timeout=10)
        self.addCleanup(c.close)
        lines, box = c.makefile("rb"), {"notes": []}

        def ask(method, params, number=[10]):
            number[0] += 1
            c.sendall(json.dumps({"id": number[0], "method": method, "params": params}).encode() + b"\n")
            while True:
                reply = json.loads(lines.readline())
                if reply.get("method"):
                    box["notes"].append(reply)
                elif reply["id"] == number[0]:
                    return reply["result"], reply["error"]

        def job():
            while not any(n["method"] == "mining.notify" for n in box["notes"]):
                box["notes"].append(json.loads(lines.readline()))
            found = [n for n in box["notes"] if n["method"] == "mining.notify"][-1]["params"]
            box["notes"].clear()
            return found
        result, _ = ask("mining.subscribe", ["test"])
        return c, ask, job, result[1], ask("mining.authorize", [user, password])

    def find_share(self, job, extra, target, start=0):
        root = s.sha256d(bytes.fromhex(job[2] + extra + "00000001" + job[3]))
        sealed = stratum.swap_words(bytes.fromhex(job[1]))
        for n in range(start, 10 ** 7):
            proof = (b"\x00\x00\x00\x20" + root + bytes.fromhex(job[7])[::-1] + bytes.fromhex(job[6])[::-1]
                     + n.to_bytes(4, "little")).hex()
            if int(s.proof_hash(sealed, proof), 16) <= target:
                return ["rig", job[0], "00000001", job[7], f"{n:08x}"]

    def test_a_machine_mines_a_block_into_the_right_wallet(self):
        hub = self.hub(self.bob.address)
        for user, paid in (("rig", self.bob), (self.alice.address + ".rig", self.alice)):
            _, ask, job, extra, (result, _) = self.connect(hub, user)
            self.assertTrue(result)
            work, height = job(), self.chain.height
            share = self.find_share(work, extra, s.EASIEST_TARGET >> 3)
            self.assertEqual(ask("mining.submit", share), (True, None))
            self.assertEqual(self.chain.height, height + 1)
            self.assertEqual(self.chain.blocks[self.chain.tip]["txs"][0]["to"], paid.address)
            self.assertEqual(ask("mining.submit", share)[1][0], 21)         # now out of date
        self.assertEqual(hub.status()["found"], 2)
        shown = {(m["name"], m["address"], m["shares"], m["late"], m["rejected"]) for m in hub.status()["machines"]}
        self.assertEqual(shown, {("rig", self.bob.address, 1, 1, 0), ("rig", self.alice.address, 1, 1, 0)})
        self.connect(hub, self.alice.address)
        self.assertIn(("test", self.alice.address), {(m["name"], m["address"]) for m in hub.status()["machines"]})

    def test_bad_shares_are_refused(self):
        hub = self.hub(self.bob.address)
        _, ask, job, extra, _ = self.connect(hub, password="d=1")
        work = job()
        target = int(self.chain.make_template(self.bob.address)["target"], 16)
        root = s.sha256d(bytes.fromhex(work[2] + extra + "00000001" + work[3]))
        easy = next(n for n in range(10 ** 6) if int(s.proof_hash(stratum.swap_words(bytes.fromhex(work[1])), (
            b"\x00\x00\x00\x20" + root + bytes.fromhex(work[7])[::-1] + bytes.fromhex(work[6])[::-1]
            + n.to_bytes(4, "little")).hex()), 16) > target)
        self.assertEqual(ask("mining.submit", ["rig", work[0], "00000001", work[7], f"{easy:08x}"])[1][0], 23)
        for bad in (["rig", work[0], "1", work[7], "00000000"], ["rig", work[0], "00000001", "zz", "00000000"],
                    ["rig"], [], {}, "x", ["rig", work[0], None, None, None]):
            with self.subTest(bad):
                self.assertIsNotNone(ask("mining.submit", bad)[1])
        self.assertEqual(ask("mining.submit", ["rig", "ffff", "00000001", work[7], "00000000"])[1][0], 21)
        self.assertEqual(self.chain.height, 0)

    def test_logging_in(self):
        nobody = self.hub(None)
        self.assertIn("address", self.connect(nobody)[4][1][1])
        typo = self.alice.address[:-1] + ("0" if self.alice.address[-1] != "0" else "1")
        self.assertIn("isn't valid", self.connect(self.hub(self.bob.address), typo)[4][1][1])
        _, ask, _, _, _ = self.connect(self.hub(self.bob.address))
        for odd in ("nan", "inf", "-1", "0", "x"):
            self.assertIsNotNone(ask("mining.authorize", ["rig", "d=" + odd])[1])
        self.assertIsNotNone(ask("mining.launch_rockets", [])[1])
        self.assertIsNotNone(ask("os.system", [])[1])

    def test_strangers_and_floods(self):
        from types import SimpleNamespace
        hub = self.hub(self.bob.address)
        allowed = stratum.Listener.verify_request
        server = SimpleNamespace(hub=hub)
        self.assertTrue(allowed(server, None, ("192.168.1.9", 1)))
        self.assertFalse(allowed(server, None, ("8.8.8.8", 1)))
        c, _, _, _, _ = self.connect(hub)
        try:
            for _ in range(300):
                c.sendall(b"junk\n")
            while c.recv(65536):
                pass
        except OSError:
            pass
        deadline = time.time() + 5
        while hub.status()["machines"] and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(hub.status()["machines"], [])

    def test_difficulty_follows_the_machine(self):
        from unittest import mock
        machine = stratum.Machine.__new__(stratum.Machine)
        machine.difficulty, machine.fixed, machine.address, machine.joined = 512, False, "x", 0
        now = [1000.0]
        with mock.patch.object(stratum.time, "time", lambda: now[0]):
            machine.history, machine.tuned = [(1000 + i / 100, 512) for i in range(1, 100)], 1000
            now[0] = 1001.0
            self.assertTrue(machine.tune())
            self.assertEqual(machine.difficulty, 2048)          # shares came far too fast
            now[0] = 1065.0
            self.assertTrue(machine.tune())
            self.assertEqual(machine.difficulty, 512)           # then stopped


class DashboardTests(Base):
    def test_other_websites_cannot_use_the_wallet(self):
        wallet = s.Wallet(self.folder)
        wallet.restore("abandon " * 11 + "about", "test password")
        network = s.Network(self.chain)
        miner = s.Miner(self.chain, wallet, network, True)
        server = s.Server(("127.0.0.1", 0), s.JsonHandler)
        port = server.server_port
        server.RequestHandlerClass = s.dashboard_handler(self.chain, wallet, miner, network, port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def ask(method, path, body=None, **headers):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                c.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
                reply = c.getresponse()
                return reply.status, reply.read().decode(), dict(reply.getheaders())
            finally:
                c.close()
        status, page, headers = ask("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        token = page.split("'X-Token':'")[1].split("'")[0]
        self.assertEqual(ask("GET", "/", Host="evil.example")[0], 403)
        self.assertEqual(ask("GET", "/api/status", Host="evil.example")[0], 403)
        body = json.dumps({"password": "test password"})
        self.assertEqual(ask("POST", "/api/wallet/reveal", body)[0], 403)
        self.assertEqual(ask("POST", "/api/wallet/reveal", body, X_Token="0" * 32)[0], 403)
        self.assertEqual(ask("POST", "/api/wallet/reveal", body, X_Token=token, Host="evil.example")[0], 403)
        self.assertEqual(ask("POST", "/api/mine", '{"on":true}')[0], 403)
        self.assertFalse(miner.wanted.is_set())
        status, reply, _ = ask("POST", "/api/wallet/reveal", json.dumps({"password": "wrong one"}), X_Token=token)
        self.assertEqual(status, 400)
        self.assertNotIn("abandon", reply)
        self.assertIn("abandon", ask("POST", "/api/wallet/reveal", body, X_Token=token)[1])
        for secret in ("sealed", "salt", "abandon"):
            self.assertNotIn(secret, ask("GET", "/api/status")[1])


class DifficultyTests(unittest.TestCase):
    def test_curve(self):
        t = 2 ** 200
        self.assertEqual(s.adjust_target(t, 30), t)
        self.assertEqual(s.adjust_target(t, 30 + 900), 2 * t)
        self.assertEqual(s.adjust_target(t, 30 - 900), t // 2)
        self.assertEqual(s.adjust_target(t, 10 ** 12), s.EASIEST_TARGET)
        self.assertEqual(s.adjust_target(t, -10 ** 12), 1)
        for gap in range(-400, 2000, 37):
            self.assertAlmostEqual(s.adjust_target(t, gap) / t, 2 ** ((gap - 30) / 900), places=3)

    def test_settles_at_30_seconds_and_recovers(self):
        """Simulate miners joining and leaving, with time passing while they search."""
        import math
        import random
        rng = random.Random(3)

        def run(target, speed, blocks):
            gaps = []
            for _ in range(blocks):
                need, done, gap = -math.log(1 - rng.random()), 0.0, 0
                while done < need:
                    gap += 1
                    done += speed * s.adjust_target(target, gap) / 2 ** 256
                target = s.adjust_target(target, gap)
                gaps.append(gap)
            return target, sum(gaps[len(gaps) // 2:]) / (len(gaps) // 2), sum(gaps)

        target, average, _ = run(s.EASIEST_TARGET, 50_000_000, 4000)
        self.assertAlmostEqual(average, 30, delta=2.5)
        target, average, _ = run(target, 5_000_000_000, 4000)
        self.assertAlmostEqual(average, 30, delta=2.5)
        _, average, total = run(target, 50_000_000, 600)    # 99% of the power leaves
        self.assertLess(total, 600 * 30 + 4 * 3600)


class MiningTests(Base):
    CHANGES = {**Base.CHANGES, "EASIEST_TARGET": 2 ** 240 - 1}

    def wait_for(self, check, seconds=30):
        end = time.time() + seconds
        while not check():
            self.assertLess(time.time(), end, "took too long")
            time.sleep(0.05)

    def test_several_processes_mine_valid_blocks(self):
        crew = s.mining.Crew()
        self.addCleanup(crew.resize, 0)
        crew.resize(3)
        for _ in range(5):
            block = self.chain.make_template(self.alice.address)
            crew.assign(s.header_prefix(block), int(block["target"], 16))
            while (nonce := crew.collect(0.1)) is None:
                pass
            block["nonce"] = nonce
            self.assertTrue(self.chain.add_block(block))
        processes = [p for p, _ in crew.members]
        self.assertEqual(len({p.pid for p in processes}), 3)
        crew.resize(1)
        self.assertEqual([p.is_alive() for p in processes], [True, False, False])
        crew.resize(0)
        self.assertFalse(any(p.is_alive() for p in processes))

    def test_process_that_dies_while_starting_is_noticed(self):
        crew = s.mining.Crew()
        self.addCleanup(crew.resize, 0)
        crew.resize(2)
        crew.members[0][0].kill()               # almost certainly before it has loaded
        with self.assertRaises((EOFError, OSError)):
            for _ in range(100):
                crew.collect(0.1)

    def test_miner_changes_cores_stops_and_survives_a_crash(self):
        import multiprocessing
        from unittest import mock
        with mock.patch.object(s.mining, "available_cores", lambda: 3):
            miner = s.Miner(self.chain, self.alice, None, True, 99)
            self.assertEqual(miner.cores, 3)
            miner.set_cores(2)
            self.addCleanup(miner.wanted.clear)
            miner.wanted.set()
            miner.start()
            running = multiprocessing.active_children
            self.wait_for(lambda: miner.found >= 3 and len(running()) == 2)
            self.assertEqual(miner.found, self.chain.height)
            miner.set_cores(3)
            self.wait_for(lambda: len(running()) == 3)
            running()[0].kill()
            found = miner.found
            self.wait_for(lambda: miner.found > found + 1 and len(running()) == 3)
            miner.wanted.clear()
            self.wait_for(lambda: not running())
            self.wait_for(lambda: miner.rate == 0)


class WalletTests(Base):
    def test_phrase_matches_the_bip39_standard(self):
        self.assertEqual(s.phrase_from_entropy(bytes(16)), "abandon " * 11 + "about")
        self.assertEqual(s.phrase_from_entropy(b"\x7f" * 16),
                         "legal winner thank year wave sausage worth useful legal winner thank yellow")
        self.assertEqual(s.entropy_from_phrase(" LEGAL winner thank year wave sausage worth "
                                               "useful legal winner thank yellow "), b"\x7f" * 16)
        for wrong in ("abandon " * 12, "abandon " * 11, "zzzz " + "abandon " * 10 + "about", 5):
            with self.subTest(wrong), self.assertRaises(s.Invalid):
                s.entropy_from_phrase(wrong)

    def test_create_unlock_restore(self):
        wallet = s.Wallet(self.folder)
        with self.assertRaisesRegex(s.Invalid, "10 characters"):
            wallet.begin("short")
        started = wallet.begin("correct horse")
        words = started["phrase"].split()
        with self.assertRaises(s.Invalid):
            wallet.confirm(["wrong"] * 3)
        self.assertFalse(os.path.exists(wallet.path))
        wallet.confirm([words[i - 1] for i in started["check"]])
        with open(wallet.path) as f:
            text = f.read()
        self.assertNotIn(s.entropy_from_phrase(started["phrase"]).hex(), text)
        if os.name != "nt":
            self.assertEqual(os.stat(wallet.path).st_mode & 0o777, 0o600)
        again = s.Wallet(self.folder)
        with self.assertRaisesRegex(s.Invalid, "password"):
            again.unlock("wrong horse!")
        self.assertEqual(s.public_hex(again.unlock("correct horse")), again.public)
        self.assertEqual(again.reveal("correct horse"), started["phrase"])
        with self.assertRaisesRegex(s.Invalid, "already"):
            again.begin("another password")
        with open(wallet.path) as f:                # someone swaps in their own address
            swapped = {**json.load(f), "address": self.bob.address}
        elsewhere = os.path.join(self.folder, "swapped")
        os.mkdir(elsewhere)
        with open(os.path.join(elsewhere, "wallet.json"), "w") as f:
            json.dump(swapped, f)
        with self.assertRaisesRegex(s.Invalid, "damaged or changed"):
            s.Wallet(elsewhere)
        other = os.path.join(self.folder, "new")
        os.mkdir(other)
        restored = s.Wallet(other)
        restored.restore(started["phrase"], "new password")
        self.assertEqual(restored.address, again.address)
        again.data["address"] = restored.address[:-1] + "x"     # tampering is noticed
        with self.assertRaises(s.Invalid):
            again.unlock("correct horse")


class NetworkTests(Base):
    def serve(self, lan=True, share=True):
        chain = s.Chain()
        server = s.Server(("127.0.0.1", 0), s.JsonHandler)
        network = s.Network(chain, port=server.server_port, share=share, lan=lan)
        server.network, server.RequestHandlerClass = network, s.p2p_handler(chain, network)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return chain, network, f"127.0.0.1:{server.server_port}"

    def ask(self, peer, method, path, body=None, headers=None):
        c = http.client.HTTPConnection(peer, timeout=5)
        try:
            c.request(method, path, body, headers or {})
            reply = c.getresponse()
            return reply.status, reply.read()
        finally:
            c.close()

    def test_sync_both_ways_and_share_payments(self):
        there, _, peer = self.serve()
        network = s.Network(self.chain, lan=True)
        for _ in range(450):
            self.mine(there)
        self.assertEqual(network.sync(peer, {}), "connected")
        self.assertEqual(self.chain.tip, there.tip)
        for _ in range(250):
            self.mine()
        self.pay(self.alice, self.bob, s.UNIT)
        network.sync(peer, {})
        self.assertEqual(self.chain.tip, there.tip)
        self.assertEqual(list(self.chain.mempool), list(there.mempool))
        self.pay(self.alice, self.bob, s.UNIT, chain=there)
        network.sync(peer, {})
        self.assertEqual(len(self.chain.mempool), 2)

    def test_strangers_cannot_point_us_at_private_addresses(self):
        network = s.Network(self.chain)
        for bad in ("127.0.0.1:9444", "10.0.0.1:9444", "192.168.1.1:9444", "169.254.169.254:9444",
                    "[::1]:9444", "[::ffff:127.0.0.1]:9444", "evil.example.org:9444", "8.8.8.8:80",
                    "8.8.8.8:99999", "8.8.8.8:9444/path", "user@8.8.8.8:9444", "", 5, None, ["x"]):
            network.remember(bad)
        self.assertEqual(network.book, {})
        for good in ("8.8.8.8:9444", "8.8.8.8:9445", "[2606:4700::1]:9444"):
            network.remember(good)
        self.assertEqual(list(network.book), ["8.8.8.8:9444", "[2606:4700::1]:9444"])

    def test_connections_spread_across_networks(self):
        network = s.Network(self.chain)
        for i in range(1, 60):
            network.remember(f"8.8.{i}.1:9444")
        self.assertEqual(len(network.pick()), 2)

    def test_hello_lists_only_real_nodes(self):
        _, network, _ = self.serve()
        _, other, other_peer = self.serve()
        port = int(other_peer.split(":")[1])
        self.assertTrue(network.hello("127.0.0.1", port))
        self.assertEqual(network.sample(), [other_peer])
        self.assertFalse(network.hello("127.0.0.1", network.port))      # itself
        self.assertFalse(network.hello("127.0.0.1", 1025))              # nobody there

    def test_flooding_is_slowed(self):
        _, _, peer = self.serve()
        codes = [self.ask(peer, "GET", "/p2p/pool")[0] for _ in range(90)]
        self.assertEqual(codes[0], 200)
        self.assertIn(429, codes)

    def test_repeat_offenders_are_blocked(self):
        chain, network, peer = self.serve()
        junk = json.dumps({"blocks": [{"prev": "00"}], "txs": []})
        for _ in range(4):
            self.assertEqual(self.ask(peer, "POST", "/p2p/push", junk)[0], 400)
        with self.assertRaises(OSError):
            self.ask(peer, "GET", "/p2p/info")
        self.assertEqual(chain.height, 0)

    def test_junk_requests_do_not_crash(self):
        _, network, peer = self.serve()
        network.misbehaved = lambda *a: None
        bodies = ["", "[]", "{", '{"blocks":5,"txs":5}', '{"locator":[1]}', "[" * 100_000,
                  '{"blocks":[null],"txs":[]}', '{"blocks":[],"txs":[{}]}', '{"ids":[[]]}', '{"port":"x"}']
        for path in ("/p2p/push", "/p2p/blocks", "/p2p/txs", "/p2p/hello"):
            for body in bodies:
                self.assertIn(self.ask(peer, "POST", path, body)[0], (200, 400), (path, body[:30]))
                network.buckets.clear()
        self.assertEqual(self.ask(peer, "POST", "/p2p/push", "x", {"Content-Length": "-5"})[0], 400)
        self.assertEqual(self.ask(peer, "POST", "/p2p/push", "x", {"Content-Length": str(10 ** 12)})[0], 400)
        self.assertEqual(self.ask(peer, "GET", "/api/status")[0], 404)
        self.assertEqual(self.ask(peer, "GET", "/p2p/info")[0], 200)

    def test_too_many_connections_refused(self):
        import socket
        _, _, peer = self.serve()
        host, port = peer.split(":")
        held = [socket.create_connection((host, int(port))) for _ in range(s.MAX_CONNECTIONS_PER_IP)]
        time.sleep(0.2)
        with self.assertRaises(OSError):
            self.ask(peer, "GET", "/p2p/info")
        for c in held:
            c.close()
        time.sleep(0.3)
        self.assertEqual(self.ask(peer, "GET", "/p2p/info")[0], 200)

    def test_signature_floods_are_slowed(self):
        _, _, peer = self.serve()
        txs = [self.alice.pay(self.bob.address, 1, s.MIN_FEE, i) for i in range(500)]
        body = json.dumps({"blocks": [], "txs": txs})
        codes = [self.ask(peer, "POST", "/p2p/push", body)[0] for _ in range(6)]
        self.assertEqual((codes[0], codes[-1]), (200, 429))

    def test_busy_reply_arrives_even_for_big_messages(self):
        _, network, peer = self.serve()
        network.allow = lambda *a: False
        for _ in range(20):
            self.assertEqual(self.ask(peer, "POST", "/p2p/push", "x" * 1_000_000)[0], 429)

    def test_bad_signature_gets_blocked(self):
        _, network, peer = self.serve()
        tx = {**self.alice.pay(self.bob.address, 1, s.MIN_FEE, 0), "amount": 2}
        for _ in range(4):
            self.ask(peer, "POST", "/p2p/push", json.dumps({"blocks": [], "txs": [tx]}))
        self.assertTrue(network.banned("127.0.0.1"))

    def evil(self, info=None, huge=False):
        seen = []

        class Evil(s.JsonHandler):
            def get(self):
                if self.path != "/p2p/info":
                    return self.reply([])
                self.reply(b"[" + b"0," * 200_000 + b"0]" if huge else info)

            def post(self):
                seen.append(self.path)
                self.raw_body(s.MAX_BODY)
                self.reply({"ok": True})
        server = s.Server(("127.0.0.1", 0), Evil)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"127.0.0.1:{server.server_port}", seen

    def test_huge_replies_are_cut_off(self):
        peer, _ = self.evil(huge=True)
        with self.assertRaisesRegex(OSError, "too large"):
            s.Network(self.chain, lan=True).call(peer, "/p2p/info")

    def test_chain_is_not_sent_again_and_again(self):
        for _ in range(3):
            self.mine()
        genesis = self.chain.genesis
        peer, seen = self.evil({"genesis": genesis, "tip": "ab" * 32, "work": "1", "locator": [genesis],
                                "pool": self.chain.pool_digest(), "id": "x"})
        network, memory = s.Network(self.chain, lan=True), {}
        results = [network.sync(peer, memory) for _ in range(4)]
        self.assertEqual(results[-1], "isn't accepting our blocks")
        self.assertEqual(seen.count("/p2p/push"), 1)

    def test_slow_nodes_do_not_hold_every_place(self):
        network = s.Network(self.chain, lan=True)
        for i in range(1, 30):
            network.remember(f"10.{i}.0.1:9444")
        for i in range(1, 9):
            network.active[f"10.{i}.0.1:9444"], network.beats[f"10.{i}.0.1:9444"] = "connecting", time.time()
        self.assertEqual(network.pick(), [])
        network.beats = {p: time.time() - 1000 for p in network.beats}
        self.assertEqual(len(network.pick()), s.MAX_OUTBOUND)

    def test_redirects_are_not_followed(self):
        class Trap(s.JsonHandler):
            def get(self):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/secret")
                self.end_headers()
        server = s.Server(("127.0.0.1", 0), Trap)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with self.assertRaises(s.urllib.error.HTTPError):
            s.Network(self.chain, lan=True).call(f"127.0.0.1:{server.server_port}", "/p2p/info")


class ReleaseTests(Base):
    def setUp(self):
        super().setUp()
        self.signer = s.key_from_entropy(b"r" * 16)
        self.saved["CHECKPOINT_KEY"] = s.CHECKPOINT_KEY
        s.CHECKPOINT_KEY = s.public_hex(self.signer)
        self.files = os.path.join(self.folder, "release")
        os.makedirs(self.files)

    def write(self, version, content=b"wallet"):
        with open(os.path.join(self.files, f"starlingcoin-mainnet-{version}-source.zip"), "wb") as f:
            f.write(content)
        sums = os.path.join(self.files, "SHA256SUMS")
        with open(sums, "w") as f:
            f.write(f"{hashlib.sha256(content).hexdigest()}  starlingcoin-mainnet-{version}-source.zip\n")
        return sums

    def test_signed_release_checks_out_and_tampering_is_caught(self):
        sums = self.write("9.0.0")
        checkpoint.sign_release(self.signer, sums)
        self.assertIn("source.zip matches", checkpoint.verify_release(sums))
        with open(os.path.join(self.files, "starlingcoin-mainnet-9.0.0-source.zip"), "ab") as f:
            f.write(b"!")
        with self.assertRaisesRegex(s.Invalid, "doesn't match"):
            checkpoint.verify_release(sums)
        self.write("9.0.1")                     # a new list without a new signature
        with self.assertRaisesRegex(s.Invalid, "NOT signed"):
            checkpoint.verify_release(sums)
        checkpoint.sign_release(s.key_from_entropy(b"x" * 16), sums)
        with self.assertRaisesRegex(s.Invalid, "NOT signed"):
            checkpoint.verify_release(sums)

    def test_nodes_pass_on_only_newer_signed_notices(self):
        network = s.Network(self.chain, folder=self.folder)
        old = checkpoint.sign_release(self.signer, self.write("0.0.1"))
        self.assertTrue(network.add_release(old))
        self.assertIsNone(network.newer_release())
        new = checkpoint.sign_release(self.signer, self.write("99.0.0"))
        self.assertTrue(network.add_release(new))
        self.assertFalse(network.add_release(old))
        self.assertEqual(network.newer_release(), "99.0.0")
        self.assertFalse(network.add_release({**new, "version": "99.0.1"}))
        self.assertFalse(network.add_release(checkpoint.sign_release(s.key_from_entropy(b"x" * 16), self.write("100.0.0"))))
        self.mine()                             # a checkpoint signature is no use as a release notice
        c = checkpoint.sign(self.signer, 1, self.chain.tip)
        self.assertFalse(s.is_release({"version": "99.0.2", "sums": c["hash"], "sig": c["sig"]}))
        self.assertEqual(s.Network(self.chain, folder=self.folder).newer_release(), "99.0.0")   # remembered

    def test_versions_compare_as_numbers(self):
        self.assertLess(s.version_number("0.9.9"), s.version_number("0.10.0"))
        for bad in ("1.2", "1.2.3.4", "a.b.c", None, 5, "01.2.3x"):
            self.assertIsNone(s.version_number(bad))


class ExplorerTests(Base):
    def test_finds_blocks_payments_and_addresses(self):
        look = explorer.Explorer(self.chain)
        for _ in range(30):
            self.mine()
        tx = self.pay(self.alice, self.bob, 5 * s.UNIT)
        key = s.txid(tx)
        self.assertEqual(dict(f[:2] for f in look.open(f"payment:{key}")["facts"])["State"], "Waiting to go into a block")
        self.assertEqual(look.open(f"address:{self.bob.address}")["rows"][0][0][3], "Waiting")
        self.mine()

        self.assertEqual(look.search(" 31 "), f"block:{self.chain.tip}")
        self.assertEqual(look.search(self.chain.tip.upper()), f"block:{self.chain.tip}")
        self.assertEqual(look.search(key), f"payment:{key}")
        self.assertEqual(look.search(self.bob.address), f"address:{self.bob.address}")
        block = look.open(f"block:{self.chain.tip}")
        self.assertEqual([r[0][0] for r in block["rows"]], ["Mined", "Payment"])
        payment = dict(f[:2] for f in look.open(block["rows"][1][1])["facts"])
        self.assertEqual((payment["From"], payment["To"], payment["Block"]), (self.alice.address, self.bob.address, "31"))
        bob = look.open(f"address:{self.bob.address}")
        self.assertIn(("Balance", f"5.00 {s.TICKER}", None), bob["facts"])
        self.assertEqual(bob["rows"][0][0][:4], ["Received", "+5.00", self.alice.address, "31"])
        self.assertEqual(len(look.open(f"address:{self.alice.address}")["rows"]), 32)

    def test_pages_cover_every_block_once(self):
        for _ in range(60):
            self.mine()
        look, page, seen = explorer.Explorer(self.chain), None, []
        page = look.blocks()
        while True:
            seen += [r[0][0] for r in page["rows"]]
            if page["older"] is None:
                break
            page = look.blocks(page["older"])
        self.assertEqual(seen, [str(i) for i in range(60, -1, -1)])

    def test_miners_are_counted(self):
        for _ in range(3):
            self.mine()
        self.mine(who=self.bob)
        page = explorer.Explorer(self.chain).open("miners:")
        self.assertEqual([r[0][:3] for r in page["rows"]],
                         [[self.alice.address, "3", "75.0%"], [self.bob.address, "1", "25.0%"]])
        self.assertEqual(page["rows"][1][1], f"address:{self.bob.address}")
        self.assertIn(("Addresses that have mined", "2", None), page["facts"])

    def test_first_block_opens(self):
        look = explorer.Explorer(self.chain)
        self.assertEqual(look.open(look.blocks()["rows"][0][1])["rows"], [])

    def test_replaced_block_and_its_payments_do_not_count(self):
        look = explorer.Explorer(self.chain)
        self.mine()
        old = self.mine()
        lost = look.open(f"block:{self.chain.tip}")["rows"][0][1]
        h, other = self.chain.tip, s.Chain()
        other.add_block(self.chain.blocks[self.chain.main[1]])
        for _ in range(3):
            self.chain.add_block(self.mine(other, self.bob))
        self.assertIn("Replaced", dict(f[:2] for f in look.open(f"block:{h}")["facts"])["State"])
        with self.assertRaises(s.Invalid):
            look.open(lost)

    def test_nonsense_is_refused_kindly(self):
        look = explorer.Explorer(self.chain)
        for text in ("", "cat", "999", "<b>", "ST" + "0" * 48, "f" * 64, "-1", "9" * 30):
            with self.assertRaises(s.Invalid, msg=text):
                look.search(text)


if __name__ == "__main__":
    unittest.main()
