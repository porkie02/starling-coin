"""Lets SHA-256 mining machines (ASICs) mine on this node, using the Stratum protocol.

Machines only understand Bitcoin's 80-byte block header, so Starling Coin accepts one as proof of
work. Our own header is hashed, and that hash goes where Bitcoin puts the previous block's
hash. The proof therefore commits to everything in our block, and can't be reused elsewhere.

    version 4 | hash of our header 32 | anything 32 | time 4 | bits 4 | nonce 4

Machines connect over the local network. They never see the wallet or any key.
"""
import ipaddress
import json
import secrets
import socket
import socketserver
import struct
import threading
import time

import starlingcoin

DEFAULT_PORT = 3333
EASIEST_SHARE = 0xFFFF << 208           # "difficulty 1": about 4.3 billion hashes
ROLLING = 0x1FFFE000                    # version bits that machines may change
START_DIFFICULTY = 512
SECONDS_PER_SHARE = 5
REFRESH_SECONDS = 10                    # picks up new payments and the falling difficulty
MAX_MACHINES = 32
MAX_LINE = 8192


def swap_words(data):
    """Stratum sends this one field with each group of 4 bytes reversed."""
    return b"".join(data[i:i + 4][::-1] for i in range(0, len(data), 4))


def compact(target):
    """Bitcoin's short form of a target. Machines only use it for display."""
    size = (target.bit_length() + 7) // 8
    value = target >> 8 * (size - 3) if size > 3 else target << 8 * (3 - size)
    if value & 0x800000:
        value, size = value >> 8, size + 1
    return size << 24 | value


def coinbase_parts(height, seal):
    """A well-formed Bitcoin-style transaction, split where the machine adds its own bytes."""
    tall = height.to_bytes(height.bit_length() // 8 + 1, "little")
    tag = b"/Starling Coin/"
    script = bytes([len(tall)]) + tall + bytes([len(tag)]) + tag + b"\x08"
    first = (struct.pack("<I", 1) + b"\x01" + bytes(32) + b"\xff" * 4
             + bytes([len(script) + 8]) + script)
    last = b"\xff" * 4 + b"\x01" + bytes(8) + b"\x22\x6a\x20" + seal + bytes(4)
    return first, last


class Refused(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


class Job:
    def __init__(self, number, block, height, difficulty):
        self.id, self.block, self.made = f"{number:x}", block, time.time()
        self.difficulty, self.seen = difficulty, set()
        self.seal = starlingcoin.seal(block)
        self.target = int(block["target"], 16)
        self.first, self.last = coinbase_parts(height, self.seal)

    def message(self, clean):
        return [self.id, swap_words(self.seal).hex(), self.first.hex(), self.last.hex(), [],
                "20000000", f"{compact(self.target):08x}", f"{self.block['time']:08x}", clean]


class Machine(socketserver.StreamRequestHandler):
    """One connected mining machine."""
    timeout = 600
    disable_nagle_algorithm = True

    def setup(self):
        super().setup()
        self.hub = self.server.hub
        self.write_lock = threading.Lock()
        self.extra = secrets.token_hex(4)
        self.name, self.address, self.agent = "", None, ""
        self.difficulty, self.fixed, self.mask = START_DIFFICULTY, False, 0
        self.jobs, self.tip, self.told = {}, None, None
        self.shares = self.late = self.rejected = self.junk = 0
        self.history, self.tuned, self.last_share = [], time.time(), 0
        self.joined = time.time()

    def send(self, message):
        data = json.dumps(message).encode() + b"\n"
        with self.write_lock:
            self.connection.sendall(data)

    def tell(self, method, params):
        self.send({"id": None, "method": method, "params": params})

    def handle(self):
        if not self.hub.join(self):
            return
        try:
            while line := self.rfile.readline(MAX_LINE):
                if not line.endswith(b"\n"):
                    return
                if line.strip():
                    self.answer(line)
                if self.junk > 100:         # nothing useful is coming from this connection
                    return
        except (OSError, ValueError):
            pass
        finally:
            self.hub.leave(self)

    def answer(self, line):
        number = None
        try:
            request = starlingcoin.parse_json(line)
            number, method, params = request.get("id"), request["method"], request.get("params") or []
            action = getattr(self, "on_" + method.removeprefix("mining.").replace(".", "_"), None)
            if not method.startswith("mining.") or not action:
                raise Refused(20, "Unknown method")
            self.send({"id": number, "result": action(params), "error": None})
            if method == "mining.authorize" or method == "mining.suggest_difficulty":
                self.hub.give_work(self, clean=True)
        except Refused as e:
            self.junk += 1
            self.send({"id": number, "result": None, "error": [e.code, str(e), None]})
        except (starlingcoin.Invalid, KeyError, IndexError, TypeError, ValueError, AttributeError, struct.error):
            self.junk += 1
            self.send({"id": number, "result": None, "error": [20, "Malformed request", None]})

    # -- what machines ask for
    def on_configure(self, params):
        wanted, options, reply = params[0], params[1] if len(params) > 1 else {}, {}
        for name in wanted[:10]:
            if name == "version-rolling":
                self.mask = ROLLING & int(options.get("version-rolling.mask", "ffffffff"), 16)
                reply.update({"version-rolling": True, "version-rolling.mask": f"{self.mask:08x}"})
            else:
                reply[str(name)] = False
        return reply

    def on_subscribe(self, params):
        self.agent = str(params[0])[:40] if params else ""
        return [[["mining.set_difficulty", self.extra], ["mining.notify", self.extra]], self.extra, 4]

    def on_extranonce_subscribe(self, _):
        return True

    def on_authorize(self, params):
        """The user name can be an address to pay. Otherwise coins go to this wallet."""
        user, password = str(params[0]), str(params[1]) if len(params) > 1 else ""
        payee = user.split(".")[0].strip()
        address = payee if starlingcoin.is_address(payee) else self.hub.address()
        if payee.startswith("ST") and len(payee) > 40 and address != payee:
            raise Refused(24, "That Starling Coin address isn't valid")
        if not address:
            raise Refused(24, "Use a Starling Coin address as the user name")
        for part in password.split(","):
            if part.strip().startswith("d="):
                self.set_difficulty(float(part.strip()[2:]))
                self.fixed = True
        # Show the part after an address as the machine's name, as in ADDRESS.garage
        self.name = (user.partition(".")[2] if address == payee else user)[:40] or self.agent or "Unnamed"
        self.address = address
        return True

    def on_suggest_difficulty(self, params):
        if not self.fixed:
            self.set_difficulty(float(params[0]))
        return True

    def set_difficulty(self, value):
        if not 0.0001 <= value <= 2 ** 48:          # also refuses "nan"
            raise Refused(20, "Difficulty is out of range")
        self.difficulty = int(value) if value == int(value) else value

    def on_submit(self, params):
        if not self.address:
            raise Refused(24, "Not authorised")
        _, job_id, extra2, when, nonce = params[:5]
        job = self.jobs.get(job_id)
        try:
            if not job or job.block["prev"] != self.hub.chain.tip:
                raise Refused(21, "Stale: a new block has been found")
            if not (starlingcoin.is_hex(extra2, 8) and starlingcoin.is_hex(when, 8) and starlingcoin.is_hex(nonce, 8)):
                raise Refused(20, "Malformed share")
            version = 0x20000000
            if len(params) > 5 and self.mask:
                version = version & ~self.mask | int(params[5], 16) & self.mask
            root = starlingcoin.sha256d(job.first + bytes.fromhex(self.extra + extra2) + job.last)
            proof = (struct.pack("<I", version) + root + bytes.fromhex(when)[::-1]
                     + struct.pack("<I", compact(job.target)) + bytes.fromhex(nonce)[::-1]).hex()
            if proof in job.seen:
                raise Refused(22, "Duplicate share")
            value = int(starlingcoin.proof_hash(job.seal, proof), 16)
            if value > max(EASIEST_SHARE / job.difficulty, job.target):
                raise Refused(23, "Share is too easy")
        except Refused as e:
            if e.code == 21:                        # normal just after a block, so not junk
                self.late += 1
                self.junk -= 1
            else:
                self.rejected += 1
            raise
        job.seen.add(proof)
        self.junk = 0
        self.shares += 1
        self.last_share = time.time()
        self.history.append((self.last_share, job.difficulty))
        if value <= job.target:
            self.hub.found_block(self, {**job.block, "nonce": proof})
        return True

    # -- keeping shares at a steady pace
    def tune(self):
        """Aim for a share every few seconds, whatever the machine's speed."""
        now = time.time()
        self.history = [x for x in self.history if now - x[0] < 600]
        waited = now - self.tuned
        recent = sum(t > self.tuned for t, _ in self.history)
        if self.fixed or not self.address or (recent < 12 and waited < 60):
            return False
        change = max(0.25, min(4, recent * SECONDS_PER_SHARE / max(waited, 1)))
        self.tuned = now
        if 0.67 < change < 1.5:
            return False
        self.difficulty = max(1, round(self.difficulty * change))
        return True

    def rate(self):
        now = time.time()
        recent = [d for t, d in self.history if now - t < 300]
        return sum(recent) * 2 ** 32 / max(10, min(300, now - self.joined)) if recent else 0


class Listener(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = starlingcoin.os.name != "nt"

    def verify_request(self, request, client_address):
        address = ipaddress.ip_address(client_address[0])
        return self.hub.public or address.is_private or address.is_loopback

    def handle_error(self, request, client_address):
        pass


class Stratum:
    """Hands out work to every connected machine and collects the results."""

    def __init__(self, chain, address, blocked, port=DEFAULT_PORT, public=False):
        self.chain, self.address, self.blocked = chain, address, blocked
        self.port, self.public = port, public
        self.machines, self.lock = [], threading.Lock()
        self.number, self.found, self.listener = 0, 0, None
        self.stopping = threading.Event()

    def start(self):
        self.listener = Listener(("0.0.0.0", self.port), Machine)
        self.listener.hub = self
        self.port = self.listener.server_address[1]
        self.stopping.clear()
        threading.Thread(target=self.listener.serve_forever, daemon=True).start()
        threading.Thread(target=self.run, args=(self.stopping,), daemon=True).start()

    def stop(self):
        self.stopping.set()
        self.stopping = threading.Event()
        if self.listener:
            self.listener.shutdown()
            self.listener.server_close()
            self.listener = None
        with self.lock:
            machines = list(self.machines)
        for m in machines:
            try:
                m.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def join(self, machine):
        with self.lock:
            if len(self.machines) >= MAX_MACHINES or not self.listener:
                return False
            self.machines.append(machine)
            return True

    def leave(self, machine):
        with self.lock:
            if machine in self.machines:
                self.machines.remove(machine)

    def run(self, stopping):
        """Send new work when a block arrives, and every few seconds in between."""
        while not stopping.wait(0.1):
            with self.lock:
                machines = [m for m in self.machines if m.address]
            for m in machines:
                newest = max((j.made for j in list(m.jobs.values())), default=0)
                try:
                    if m.tip != self.chain.tip:
                        self.give_work(m, clean=True)
                    elif m.tune() or time.time() - newest > REFRESH_SECONDS:
                        self.give_work(m)
                except OSError:
                    self.leave(m)

    def give_work(self, machine, clean=False):
        if not machine.address or self.blocked():
            return
        with self.chain.lock:
            block, height = self.chain.make_template(machine.address), self.chain.height + 1
        with self.lock:
            self.number += 1
            job = Job(self.number, block, height, machine.difficulty)
            old = {} if machine.tip != block["prev"] else {
                k: j for k, j in machine.jobs.items() if time.time() - j.made < 120}
            machine.jobs, machine.tip = {**old, job.id: job}, block["prev"]
        if machine.told != job.difficulty:
            machine.told = job.difficulty
            machine.tell("mining.set_difficulty", [job.difficulty])
        machine.tell("mining.notify", job.message(clean))

    def found_block(self, machine, block):
        try:
            if self.chain.add_block(block):
                self.found += 1
                print(f"{machine.name or 'A mining machine'} found block {self.chain.height:,}.", flush=True)
        except starlingcoin.Invalid as e:
            print("A machine's block was rejected:", e, flush=True)

    def status(self):
        with self.lock:
            machines = [m for m in self.machines if m.address]
        return {"on": bool(self.listener), "port": self.port, "found": self.found,
                "machines": [{"name": m.name, "address": m.address, "late": m.late, "agent": m.agent, "rate": int(m.rate()),
                              "shares": m.shares, "rejected": m.rejected, "difficulty": m.difficulty,
                              "last": m.last_share} for m in machines]}


def local_address():
    """This computer's address on the home network. Nothing is actually sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"
