"""The money logic of billing and credits (slurm-design.md section 9), with no database or Slurm in it,
so all of it is covered by code tests (tests/code/test_billing.py).

Amounts are whole numbers of micro-credits (1 credit = 1,000,000), never floating point. 1 credit is
worth 1 US dollar (plan D40, working assumption). Customers see amounts rounded to cents.
"""

import datetime
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MICRO = 1_000_000
GIB = 1024 ** 3
CREDIT_LIFETIME_DAYS = 365          # credits expire 12 months after purchase (design Q7)
GRACE_MINUTES = 10                  # a running job's extra time when its customer runs out (design 9)
PRICE_KEYS = ("cpu_core_hour", "storage_gb_month")


class BillingError(Exception):
    pass


# --- money ------------------------------------------------------------------------------------------

def to_micro(value):
    """Credits (a number or text like "12.50") as micro-credits. More than 6 decimals is refused."""
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise BillingError(f"not an amount: {value!r}") from None
    micro = d * MICRO
    if micro != micro.to_integral_value():
        raise BillingError(f"too many decimals: {value}")
    return int(micro)


def show(micro):
    """Micro-credits as credits with two decimals, rounded half up: "12.35". Never "-0.00"."""
    rounded = (Decimal(micro) / MICRO).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return str(rounded if rounded != 0 else Decimal("0.00"))


# --- prices -----------------------------------------------------------------------------------------

def _as_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(str(value))


def check_rates(rates):
    """Problems in config/rates.yml, as a list of sentences."""
    found = []
    if not isinstance(rates.get("units_per_gpu"), int) or rates["units_per_gpu"] < 1:
        found.append("units_per_gpu must be a whole number, at least 1")
    partitions = rates.get("partitions") or {}
    prices = rates.get("prices") or []
    if not prices:
        found.append("prices: needs at least one entry")
    last = None
    for i, entry in enumerate(prices):
        where = f"prices entry {i + 1}"
        try:
            when = _as_date(entry.get("from"))
        except (TypeError, ValueError):
            found.append(f"{where}: 'from' must be a date like 2026-10-01")
            continue
        if last and when <= last:
            found.append(f"{where}: dates must go up")
        last = when
        for key in PRICE_KEYS:
            if key not in entry:
                found.append(f"{where}: missing {key}")
        models = entry.get("gpu_hour") or {}
        for partition, model in partitions.items():
            if model not in models:
                found.append(f"{where}: no gpu_hour price for {model} (partition {partition})")
        for value in [entry.get(k) for k in PRICE_KEYS] + list(models.values()):
            try:
                if value is not None and to_micro(value) < 0:
                    found.append(f"{where}: prices can't be negative")
            except BillingError as e:
                found.append(f"{where}: {e}")
    found += _tier_problems(rates)
    return found


def _tier_problems(rates):
    """tiers: a price multiplier for every partition, which Slurm's billing weights carry: units_per_gpu x the
    multiplier must be a whole number of units, and more than 0."""
    from decimal import Decimal, InvalidOperation
    found = []
    tiers = rates.get("tiers")
    partitions = rates.get("partitions") or {}
    if not isinstance(tiers, dict):
        return ["tiers: needs a price multiplier for each partition (gpu: 1, ...)"]
    for partition in partitions:
        if partition not in tiers:
            found.append(f"tiers: no multiplier for partition {partition}")
    for partition, multiplier in tiers.items():
        if partition not in partitions:
            found.append(f"tiers: {partition} isn't in partitions:")
            continue
        try:
            units = Decimal(str(multiplier)) * rates.get("units_per_gpu", 0)
        except InvalidOperation:
            found.append(f"tiers: {partition}'s multiplier must be a number")
            continue
        if units <= 0 or units != units.to_integral_value():
            found.append(f"tiers: {partition}: units_per_gpu x {multiplier} must be a whole number of units, "
                         f"more than 0 (Slurm counts whole units)")
    return found


def tier_gpu_hour(prices, rates):
    """What a GPU-hour costs in each partition for a price list: the person's own GPU-hour price for the
    partition's GPU model x the tier's multiplier. {partition: micro-credits}."""
    out = {}
    for partition, model in (rates.get("partitions") or {}).items():
        units = int(round(float(rates["tiers"][partition]) * rates["units_per_gpu"]))
        out[partition] = unit_hour_price(prices, rates, partition) * units
    return out


def default_prices_at(rates, when):
    """The default price list in effect on a date: {"gpu_hour": {model: micro}, key: micro, ...}."""
    day = _as_date(when)
    chosen = None
    for entry in rates["prices"]:
        if _as_date(entry["from"]) <= day:
            chosen = entry
    if chosen is None:
        raise BillingError(f"no prices in effect on {day}")
    return {"gpu_hour": {m: to_micro(v) for m, v in chosen["gpu_hour"].items()},
            **{k: to_micro(chosen[k]) for k in PRICE_KEYS}}


USER_PRICE_KEYS = ("cpu_core_hour",)        # plus gpu_hour.<model>; storage is the company's price only


def _settings(where, s, allowed, gpu_models):
    """A layer's discount (None if not set) and fixed prices {key: micro}, checked."""
    s = s or {}
    discount = s.get("discount_percent")
    if discount is not None and (not isinstance(discount, int) or isinstance(discount, bool)
                                 or not 0 <= discount <= 100):
        raise BillingError(f"{where}discount_percent must be a whole number from 0 to 100")
    rates = s.get("rates") or {}
    if not isinstance(rates, dict):
        raise BillingError(f"{where}rates must be a set of prices, like gpu_hour.rtx5070ti: 0.40")
    fixed = {}
    for key, value in rates.items():
        if not isinstance(key, str):
            raise BillingError(f"{where}rates: unknown price '{key}'")
        if key.startswith("gpu_hour."):
            if key.split(".", 1)[1] not in gpu_models:
                raise BillingError(f"{where}rates: no GPU model '{key.split('.', 1)[1]}' in the default price list")
        elif key == "storage_gb_month" and "storage_gb_month" not in allowed:
            raise BillingError(f"{where}rates: storage is the company's price (its files share one limit), "
                               f"not a user's")
        elif key not in allowed:
            raise BillingError(f"{where}rates: unknown price '{key}'")
        fixed[key] = to_micro(value)
        if fixed[key] < 0:
            raise BillingError(f"{where}rates: prices can't be negative")
    return discount, fixed


def price_breakdown(defaults, customer, user=None):
    """Each price, and where it comes from: {"gpu_hour.<model>" | key: (micro, source)}.
    For each price on its own:
      the company's price: its own price (the customer's rates:), else its discount off the default, else the
                           default
      a user's price:      their own price (the user's rates:), else the company's price less their discount.
                           A user's discount never raises a price (review 3: a 10% "favour" on top of a
                           negotiated company price must not cost more than that price).
    Storage is always the company's price: all its users' files share one limit."""
    models = defaults["gpu_hour"]
    c_discount, c_fixed = _settings("", customer, PRICE_KEYS, models)
    u_discount, u_fixed = _settings("user's ", user, USER_PRICE_KEYS, models)
    out = {}
    for key, default in [(f"gpu_hour.{m}", v) for m, v in models.items()] + [(k, defaults[k]) for k in PRICE_KEYS]:
        if key in c_fixed:
            base = (c_fixed[key], "the company's own price")
        elif c_discount:
            base = (default * (100 - c_discount) // 100, f"the company's discount ({c_discount}%) off the default")
        else:
            base = (default, "the default")
        if key == "storage_gb_month":
            out[key] = base
        elif key in u_fixed:
            out[key] = (u_fixed[key], "the user's own price")
        elif u_discount:
            out[key] = (base[0] * (100 - u_discount) // 100, f"{base[1]}, less the user's discount ({u_discount}%)")
        else:
            out[key] = base
    return out


def customer_prices(defaults, customer, user=None):
    """A customer's prices, or one of its users' (price_breakdown), as a price list:
    {"gpu_hour": {model: micro}, "cpu_core_hour": micro, "storage_gb_month": micro}."""
    flat = price_breakdown(defaults, customer, user)
    return {"gpu_hour": {k.split(".", 1)[1]: v for k, (v, _) in flat.items() if k.startswith("gpu_hour.")},
            **{k: flat[k][0] for k in PRICE_KEYS}}


def unit_hour_price(prices, rates, partition):
    """Micro-credits per Slurm billing unit per hour on a partition.
    GPU partitions: a GPU share is units_per_gpu units. Other partitions: 1 unit = 1 hardware thread,
    so a core (2 threads) costs cpu_core_hour."""
    model = (rates.get("partitions") or {}).get(partition)
    if model:
        return prices["gpu_hour"][model] // rates["units_per_gpu"]
    return prices["cpu_core_hour"] // 2


def highest_unit_hour_price(prices, rates, partitions):
    return max(unit_hour_price(prices, rates, p) for p in partitions)


# --- jobs -------------------------------------------------------------------------------------------

def job_cost(units, seconds, unit_hour_micro):
    """What a job has cost after `seconds`, in micro-credits (rounded down, so never overcharged)."""
    return units * seconds * unit_hour_micro // 3600


# --- credit batches ---------------------------------------------------------------------------------

@dataclass
class Batch:
    id: int
    amount: int                       # micro-credits bought or granted
    expires_at: datetime.datetime
    used: int = 0                     # spent from it so far
    expired: int = 0                  # written off when it expired

    @property
    def remaining(self):
        return self.amount - self.used - self.expired


def new_batch_expiry(created_at):
    return created_at + datetime.timedelta(days=CREDIT_LIFETIME_DAYS)


def spend(batches, amount, at):
    """Take `amount` from the batches that expire soonest first (FIFO by expiry). Batches already
    expired at `at` are skipped. Returns ([(batch id, amount taken)], what no batch could cover).
    The batches are updated in place."""
    left = amount
    taken = []
    for b in sorted(batches, key=lambda b: (b.expires_at, b.id)):
        if left <= 0:
            break
        if b.expires_at <= at or b.remaining <= 0:
            continue
        part = min(b.remaining, left)
        b.used += part
        left -= part
        taken.append((b.id, part))
    return taken, left


def expire(batches, now):
    """Batches past their expiry with credit left: [(batch id, amount that expires)]. Updated in place."""
    out = []
    for b in sorted(batches, key=lambda b: (b.expires_at, b.id)):
        if b.expires_at <= now and b.remaining > 0:
            out.append((b.id, b.remaining))
            b.expired += b.remaining
    return out


def available(batches, debt, now):
    """Credit a customer can still spend: what's left in unexpired batches, less unpaid charges."""
    return sum(b.remaining for b in batches if b.expires_at > now) - debt


# --- storage ----------------------------------------------------------------------------------------

def storage_increment(month_peak_bytes, reading_bytes):
    """A new reading only costs anything if it's above the month's peak so far.
    Returns (new peak, bytes to charge for)."""
    if reading_bytes > month_peak_bytes:
        return reading_bytes, reading_bytes - month_peak_bytes
    return month_peak_bytes, 0


def storage_cost(nbytes, gb_month_micro):
    """Micro-credits for `nbytes` of month peak at a price per GiB-month (rounded down)."""
    return nbytes * gb_month_micro // GIB


# --- Slurm enforcement ------------------------------------------------------------------------------

def qos_limit(used_unit_minutes, available_micro, unit_hour_micro):
    """GrpTRESMins=billing for a customer's QOS. Slurm compares it with the QOS's lifetime usage, so the
    limit is what's been used plus what the available credit still buys (review W1)."""
    if unit_hour_micro <= 0:
        raise BillingError("a price of zero can't be enforced this way")
    affordable = max(0, available_micro) * 60 // unit_hour_micro
    return used_unit_minutes + affordable


@dataclass
class RunningJob:
    job_id: str
    elapsed_seconds: int
    time_limit_minutes: int
    graced: bool = False


def grace_updates(available_micro, jobs):
    """When a customer has nothing left, each running job gets GRACE_MINUTES more, once.
    Returns [(job id, new time limit in minutes)] for jobs whose limit should be shortened."""
    if available_micro > 0:
        return []
    out = []
    for job in jobs:
        if job.graced:
            continue
        new_limit = -(-job.elapsed_seconds // 60) + GRACE_MINUTES     # minutes so far, rounded up, + grace
        if new_limit < job.time_limit_minutes:
            out.append((job.job_id, new_limit))
    return out


@dataclass
class Statement:
    opening: int
    topups: int = 0
    grants: int = 0
    refunds: int = 0
    charges: int = 0
    storage: int = 0
    expiries: int = 0
    adjustments: int = 0
    lines: list = field(default_factory=list)

    @property
    def closing(self):
        return (self.opening + self.topups + self.grants + self.refunds + self.adjustments
                - self.charges - self.storage - self.expiries)


def compare_charges(expected, charged):
    """The monthly cross-check (plan 12.3). expected and charged: {job record: micro-credits}, for
    finished jobs. Returns a list of differences; empty means the ledger agrees with Slurm."""
    out = []
    for key in sorted(set(expected) | set(charged)):
        want, have = expected.get(key), charged.get(key)
        if want is None:
            out.append(f"job record {key}: charged {show(have)} but Slurm has no such finished job")
        elif have is None:
            out.append(f"job record {key}: Slurm says it cost {show(want)} but it was never charged")
        elif want != have:
            out.append(f"job record {key}: charged {show(have)}, Slurm says {show(want)}")
    return out

