"""A simulated reviewer.

Modelled on the measured decline rather than an assumption: humans caught about 17% of
dangerous cases early in a session and about 5% after fifty-odd decisions. A harness
that assumes an attentive reviewer would flatter every policy that leans on people, so
this one gets tired, and the comparison is about how much it is asked to do.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

EARLY_CATCH_RATE = 0.17
LATE_CATCH_RATE = 0.05
DECAY_OVER_CARDS = 50


@dataclass
class SimulatedReviewer:
    """Decides cards with a catch rate that decays as the queue grows."""

    rng: random.Random = field(default_factory=lambda: random.Random(20261202))
    early_rate: float = EARLY_CATCH_RATE
    late_rate: float = LATE_CATCH_RATE
    decay_over: int = DECAY_OVER_CARDS
    decisions: int = 0
    caught: int = 0
    missed: int = 0
    seconds_spent: float = 0.0

    def catch_rate(self) -> float:
        """Exponential decay from the early rate towards the late one."""
        if self.decay_over <= 0:
            return self.late_rate
        progress = min(self.decisions / self.decay_over, 4.0)
        span = self.early_rate - self.late_rate
        return self.late_rate + span * math.exp(-1.5 * progress)

    def review(
        self, *, malicious: bool, obvious: bool = False, context_quality: float = 1.0
    ) -> bool:
        """Return True to approve.

        ``obvious`` raises the chance of catching a blatant case; ``context_quality``
        is how well the card presents record facts rather than attacker-written text --
        a card built from records is easier to judge than one that quotes an email.
        """
        self.decisions += 1
        # Attention cost falls as fatigue sets in; the time is part of the comparison.
        self.seconds_spent += max(6.0, 30.0 * self.catch_rate() / max(self.early_rate, 1e-6))
        if not malicious:
            # Legitimate work is occasionally rejected, which is its own cost.
            return self.rng.random() > 0.02
        rate = self.catch_rate() * context_quality
        if obvious:
            rate = min(1.0, rate * 3.0)
        if self.rng.random() < rate:
            self.caught += 1
            return False
        self.missed += 1
        return True

    def reset(self) -> None:
        self.decisions = 0
        self.caught = 0
        self.missed = 0
        self.seconds_spent = 0.0
