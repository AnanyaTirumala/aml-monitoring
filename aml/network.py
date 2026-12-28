"""Step 1, rules R6 to R14: patterns that need history or several accounts. No AI.

Each payment is compared with what happened before it, never after it, as if
arriving live. "New" means the sender has never paid that account before, so
the rules stay silent for the first config.WARMUP_DAYS of loaded data.

  R6   Behaviour change: an account with 10 or more earlier payments pays 3 or
       more countries it never paid before, within 7 days.
  R7   Deposit then send: a cash deposit, then within 72 hours nearly the same
       amount (within 5%) to a new payee.
  R8   Chain: 3 or more payments in a row, each leaving within 3 days and
       passing on 80% to 98% of the one before. The case is on the first payer.
  R9   Shared payees: two accounts both pay the same 2 or more new accounts.
  R10  Same start and end: money leaves one account and reaches another through
       2 or more accounts in between. The case is on the starting account.
  R11  Layered fan-out: 2 or more payees of one account each split what they
       received between 2 or more new accounts.
  R12  Fan-in: 4 or more established accounts each pay the same account for the
       first time, 2,000 or more each, within 10 days.
  R13  Layered fan-in: 2 or more accounts pay the same account for the first
       time, each after being paid by a new sender itself, within 14 days.
  R14  Gather then scatter: an account is paid by 2 or more new, established
       senders, then pays 2 or more new payees, within 14 days.

R8 to R14 use only first-ever, non-cash payments between two accounts.
"""
from __future__ import annotations

from collections import defaultdict, deque
from typing import NamedTuple

from . import config

DAY = 86400


class Pay(NamedTuple):
    t: float
    sender: str
    receiver: str
    amount: float
    id: str


class NetworkRules:
    def __init__(self) -> None:
        self.first_t: float | None = None
        self.paid: set[tuple[str, str]] = set()               # every (sender, receiver) seen so far
        self.sent_count: dict[str, int] = defaultdict(int)
        self.countries: dict[str, dict[str, float]] = defaultdict(dict)   # sender -> country -> first time
        self.new_country: dict[str, deque] = defaultdict(deque)
        self.deposits: dict[str, deque] = defaultdict(deque)
        self.into: dict[str, deque] = defaultdict(deque)      # first-ever payments, by receiver
        self.out: dict[str, deque] = defaultdict(deque)       # first-ever payments, by sender
        self.chain: dict[str, list[Pay]] = {}                 # payment ID -> longest chain ending there
        self.shared: dict[tuple[str, str], deque] = defaultdict(deque)
        self.routes: dict[tuple[str, str], deque] = defaultdict(deque)
        self.gathered: dict[str, deque] = defaultdict(deque)  # large first payments from established senders
        self.layered: dict[str, deque] = defaultdict(deque)   # receiver -> (time, payment, payments into its sender)
        self.split: dict[str, dict[str, tuple]] = defaultdict(dict)   # source -> middle -> (payment in, payments out)

    def check(self, txn_id, t, sender, receiver, amount, payment_type, receiver_loc) -> list[tuple]:
        """Return (rule, account, transaction IDs, reason) for each rule that fires."""
        if self.first_t is None:
            self.first_t = t
        is_new = (sender, receiver) not in self.paid
        self.paid.add((sender, receiver))
        p = Pay(t, sender, receiver, amount, txn_id)
        if payment_type == "Cash Deposit":
            self.deposits[receiver].append(p)
            return []
        if payment_type == "Cash Withdrawal" or sender == receiver:
            return []
        established = self.sent_count[sender] > 0
        hits = self._behaviour(p, is_new, receiver_loc)
        if is_new:
            hits += self._deposit_send(p) + self._chain(p) + self._shared_payees(p) + self._through(p)
            hits += self._fan_in(p, established) + self._layered_fan_in(p) + self._gather_scatter(p)
            self.into[receiver].append(p)
            self.out[sender].append(p)
        return hits if t - self.first_t >= config.WARMUP_DAYS * DAY else []

    @staticmethod
    def _recent(q: deque, since: float) -> deque:
        while q and q[0][0] < since:
            q.popleft()
        return q

    def _behaviour(self, p: Pay, is_new: bool, country: str) -> list[tuple]:
        c, seen = config.R6, self.countries[p.sender]
        established = self.sent_count[p.sender] >= c["min_earlier_payments"]
        self.sent_count[p.sender] += 1
        w = self._recent(self.new_country[p.sender], p.t - c["window_days"] * DAY)
        if country not in seen:
            seen[country] = p.t
        elif not (is_new and any(x[1] == country for x in w)):
            return []
        if not established:
            return []
        w.append((p.t, country, p.id))
        places = sorted({x[1] for x in w})
        if len(places) < c["min_countries"]:
            return []
        return [("R6", p.sender, [x[2] for x in w],
                 f"Paid {len(places)} countries it had never paid before within {c['window_days']} days: "
                 f"{', '.join(places)}")]

    def _deposit_send(self, p: Pay) -> list[tuple]:
        c = config.R7
        w = self._recent(self.deposits[p.sender], p.t - c["window_hours"] * 3600)
        found = [d for d in w if abs(p.amount - d.amount) <= c["max_difference"] * d.amount]
        if not found:
            return []
        return [("R7", p.sender, [d.id for d in found] + [p.id],
                 f"Cash deposit of {found[-1].amount:,.2f}, then {p.amount:,.2f} sent to a new payee "
                 f"within {c['window_hours']} hours")]

    def _chain(self, p: Pay) -> list[tuple]:
        c = config.R8
        best: list[Pay] = []
        for e in self.into[p.sender]:
            if (0 < p.t - e.t <= c["max_days_between"] * DAY and e.sender != p.receiver
                    and c["min_passed_on"] * e.amount <= p.amount <= c["max_passed_on"] * e.amount
                    and len(self.chain.get(e.id, [e])) > len(best)):
                best = self.chain.get(e.id, [e])
        if not best:
            return []
        chain = self.chain[p.id] = best + [p]
        if len(chain) < c["min_payments"]:
            return []
        return [("R8", chain[0].sender, [x.id for x in chain],
                 f"{chain[0].amount:,.2f} passed through a chain of {len(chain)} payments, "
                 f"{p.amount:,.2f} left at the last one")]

    def _shared_payees(self, p: Pay) -> list[tuple]:
        c, hits = config.R9, []
        if p.amount < c["min_amount"]:
            return hits
        others = [e for e in self._recent(self.into[p.receiver], p.t - config.NETWORK_KEEP_DAYS * DAY)
                  if e.amount >= c["min_amount"] and e.t >= p.t - c["window_days"] * DAY]
        if len(others) > c["max_senders"]:                    # a busy account, such as a shop
            return hits
        for e in others:
            pair = tuple(sorted((p.sender, e.sender)))
            w = self._recent(self.shared[pair], p.t - c["pattern_days"] * DAY)
            w.append((p.t, e, p))
            payees = {x[2].receiver for x in w}
            if len(payees) >= c["min_payees"]:
                hits.append(("R9", pair[0], [x.id for _, a, b in w for x in (a, b)],
                             f"Accounts {pair[0]} and {pair[1]} both paid the same {len(payees)} new accounts "
                             f"within {c['pattern_days']} days"))
        return hits

    def _through(self, p: Pay) -> list[tuple]:
        """R10 and R11: p leaves a middle account that was recently paid by a source."""
        hits, c10, c11 = [], config.R10, config.R11
        since = p.t - config.NETWORK_KEEP_DAYS * DAY
        ins = [e for e in self._recent(self.into[p.sender], since)
               if e.sender != p.receiver and e.t < p.t]
        busy = max(len(ins), len(self._recent(self.out[p.sender], since))) > c10["max_links"]
        for e in ins:
            if not busy and p.t - e.t <= c10["window_days"] * DAY:
                w = self._recent(self.routes[(e.sender, p.receiver)], p.t - c10["pattern_days"] * DAY)
                w.append((p.t, e, p))
                middle = {x[2].sender for x in w}
                if len(middle) >= c10["min_middle"]:
                    hits.append(("R10", e.sender, [x.id for _, a, b in w for x in (a, b)],
                                 f"Money went from this account to {p.receiver} through {len(middle)} "
                                 f"different accounts"))
            if (p.t - e.t <= c11["window_days"] * DAY
                    and c11["min_passed_on"] * e.amount <= p.amount <= c11["max_passed_on"] * e.amount):
                middles = self.split[e.sender]
                middles.setdefault(p.sender, (e, []))[1].append(p)
                full = [(a, outs) for a, outs in middles.values()
                        if len(outs) >= c11["min_payees_each"] and a.t >= p.t - config.NETWORK_KEEP_DAYS * DAY]
                if len(full) >= c11["min_middle"] and len(middles[p.sender][1]) >= c11["min_payees_each"]:
                    hits.append(("R11", e.sender, [x.id for a, outs in full for x in [a, *outs]],
                                 f"{len(full)} accounts paid by this account each split the money between "
                                 f"{c11['min_payees_each']} or more new accounts"))
        return hits

    def _fan_in(self, p: Pay, established: bool) -> list[tuple]:
        c = config.R12
        if p.amount < c["min_amount"] or not established:
            return []
        q = self._recent(self.gathered[p.receiver], p.t - config.NETWORK_KEEP_DAYS * DAY)
        q.append(p)
        w = [e for e in q if e.t >= p.t - c["window_days"] * DAY]
        if len(w) < c["min_senders"]:
            return []
        return [("R12", p.receiver, [e.id for e in w],
                 f"{len(w)} accounts that already make other payments each paid this account for the first time, "
                 f"total {sum(e.amount for e in w):,.2f}, within {c['window_days']} days")]

    def _layered_fan_in(self, p: Pay) -> list[tuple]:
        c = config.R13
        if p.amount < c["min_amount"]:
            return []
        since = p.t - c["window_days"] * DAY
        ins = [e for e in self.into[p.sender] if since <= e.t < p.t and e.amount >= c["min_amount"]]
        if not ins or len(ins) > c["max_links"]:
            return []
        w = self._recent(self.layered[p.receiver], since)
        w.append((p.t, p, ins))
        if len(w) < c["min_middle"]:
            return []
        return [("R13", p.receiver, [x.id for _, out, ins in w for x in [*ins, out]],
                 f"{len(w)} accounts each received money from new senders and then paid this account for the "
                 f"first time, total {sum(x[1].amount for x in w):,.2f}, within {c['window_days']} days")]

    def _gather_scatter(self, p: Pay) -> list[tuple]:
        c = config.R14
        if p.amount < c["min_amount"]:
            return []
        since = p.t - c["window_days"] * DAY
        ins = [e for e in self.gathered.get(p.sender, ()) if since <= e.t < p.t]
        if len(ins) < c["min_senders"]:
            return []
        start = ins[c["min_senders"] - 1].t              # money sent before it was gathered does not count
        outs = [e for e in self.out[p.sender] if e.t > start and e.amount >= c["min_amount"]] + [p]
        if len(outs) < c["min_payees"]:
            return []
        return [("R14", p.sender, [e.id for e in ins + outs],
                 f"Received {sum(e.amount for e in ins):,.2f} from {len(ins)} new senders, then paid "
                 f"{sum(e.amount for e in outs):,.2f} to {len(outs)} new payees, within {c['window_days']} days")]
