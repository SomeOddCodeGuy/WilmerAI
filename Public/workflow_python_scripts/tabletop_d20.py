"""Resolve a single check for the tabletop game master workflow."""

import random


def Invoke() -> str:
    """Roll one twenty-sided die.

    Returns:
        str: The roll and its outcome, with success on 11 or higher.
    """
    roll = random.randint(1, 20)
    outcome = "success" if roll >= 11 else "setback"
    return f"d20 {roll} ({outcome})"
