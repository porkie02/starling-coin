"""Checks for the test network. Run with:  python -m unittest -v test_sterling"""
import copy
import http.client
import json
import os
import tempfile
import threading
import time
import unittest

import sterling as s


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
        self.assertEqual(network.sync(peer, set()), "connected")
        self.assertEqual(self.chain.tip, there.tip)
        for _ in range(250):
            self.mine()
        self.pay(self.alice, self.bob, s.UNIT)
        network.sync(peer, set())
        self.assertEqual(self.chain.tip, there.tip)
        self.assertEqual(list(self.chain.mempool), list(there.mempool))
        self.pay(self.alice, self.bob, s.UNIT, chain=there)
        network.sync(peer, set())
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


if __name__ == "__main__":
    unittest.main()
