"""The constants of nature. They are fixed at the big bang and stored in the ledger."""

from dataclasses import asdict, dataclass, replace

PROFILE = "profile"  # the repository behind the account's profile page; it also holds the ledger
UNIVERSE = "universe"
RESERVED = {PROFILE, "world", "eve", "tick", "operator", "ledger", "void", "walter"}  # walter is the warden, not a being

# The cast, in order. When it is used up, those who bring a being forth choose its name.
PERSONS = [
    "alice", "bob", "carol", "dave", "erin", "frank", "grace", "heidi", "ivan", "judy", "mallory", "niaj",
    "olivia", "oscar", "peggy", "rupert", "sybil", "ted", "trent", "trudy", "victor", "wendy",
]  # fmt: skip


@dataclass(frozen=True)
class Laws:
    seed: int = 0
    # time
    rounds_per_day: int = 8  # a being wakes up to this often a day; a round is spread over its share of the day
    epoch: int = 1798761600  # simulated clock starts 2027-01-01T00:00:00Z; 0 means real time
    # energy
    budget_per_day: int = 120  # shared by all the living at dawn: enough for about ten to wake every time and do a little
    luck: float = 0.4  # a being's share of the light varies by this fraction
    energy_cap: int = 40
    wake_cost: int = 1
    hungry_days_to_die: int = 5  # a day is hungry when half of its wakings or more were missed
    # birth
    bring_forth_cost: int = 20
    child_cost: int = 8  # paid by each parent
    child_energy: int = 8
    births_per_day: int = 1  # the hard brake on creating repositories
    silence_days: int = 3  # after this long with nobody but the eternal alive, a new age begins
    proposal_days: int = 3
    # knowledge
    discovery_chance: float = 0.15
    mutation_chance: float = 0.15  # a newborn thinks with another admitted mind than its parent
    entrance_seconds: int = 240  # a new mind must decide validly and at least this fast per waking
    clarity_per_day: int = 0  # wakings per day, for the whole world, that the stronger mind may think
    # space
    file_chars: int = 4000
    text_chars: int = 1200
    files_per_repo: int = 200
    # chance events (arrivals, bounty, famine, echoes)
    chance: bool = True
    chance_strength: float = 1.0  # how often chance strikes, as a factor
    voices_needed: int = 1  # voices of others an amendment needs
    effort: int = 1  # factor on the extra energy of a deed
    unrest_cap: int = 4
    rewriting: bool = False  # whether the universe may ask a mind to rewrite a soft function of its program; the world begins with this off
    trial_days: int = 6  # how long a rewritten function is on trial before it is kept or taken back  # after still days chance grows up to this many steps more frequent and stronger, then fades again

    def to_dict(self) -> dict:
        return asdict(self)

    def bounded(self) -> "Laws":
        """The same laws with every amendable one inside its bounds."""
        return replace(self, **{f: type(lo)(min(hi, max(lo, getattr(self, f)))) for f, lo, hi, _ in AMENDABLE.values()})

    def written(self) -> str:
        """The laws the inhabitants can amend, as a page in the universe."""
        rows = [f"- {word}: {getattr(self, f)} (never below {lo}, never above {hi}; one step is {step})" for word, (f, lo, hi, step) in AMENDABLE.items()]
        return ("# The laws that can be amended\n\nThe inhabitants change these numbers themselves, one step at a time, when enough "
                "voices agree. Everything else in the laws of nature is fixed.\n\n" + "\n".join(rows) + "\n")  # fmt: skip


# What the inhabitants may change, by its word in the world: field, lowest, highest, step. Inside these bounds the
# world can grow poor, crowded or strange, but it cannot be voted to death: the baselines ran at both ends of the light.
AMENDABLE = {
    "light": ("budget_per_day", 30, 400, 10),
    "hunger": ("hungry_days_to_die", 2, 10, 1),
    "strength": ("energy_cap", 40, 80, 5),
    "creation": ("bring_forth_cost", 5, 40, 5),
    "parenthood": ("child_cost", 2, 20, 2),
    "dowry": ("child_energy", 2, 20, 2),
    "patience": ("proposal_days", 1, 7, 1),
    "luck": ("luck", 0.0, 0.8, 0.1),
    "discovery": ("discovery_chance", 0.05, 0.5, 0.05),
    "change": ("mutation_chance", 0.0, 0.5, 0.05),
    "chance": ("chance_strength", 0.5, 3.0, 0.25),
    "voices": ("voices_needed", 1, 5, 1),
    "effort": ("effort", 0, 3, 1),
}
