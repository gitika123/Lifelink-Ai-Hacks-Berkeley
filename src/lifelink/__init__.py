"""LifeLink shared package.

The ``lifelink.domain`` subpackage contains the pure, deterministic domain
foundation (schemas + medical/allocation/custody/payment rules) that every other
LifeLink issue builds on. Nothing in ``lifelink.domain`` performs network calls
or depends on MongoDB, Stripe, ASI:One, or Agentverse.
"""

__version__ = "0.1.0"
