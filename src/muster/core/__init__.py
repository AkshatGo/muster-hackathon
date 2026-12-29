"""Pure domain logic: deterministic gates decide, models only rank and explain.

Nothing in this package performs I/O, reads the clock, or touches a database. Every
function takes the facts it needs as arguments and returns a decision, which is what
makes the gates unit-testable and the property tests meaningful.
"""
