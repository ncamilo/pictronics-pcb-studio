"""Explicit Excellon file-level plating declarations; no vendor heuristics."""
import re


def declared_plating(data):
    """Return the set of explicitly declared plating states.

    A missing declaration yields an empty set. Mixed/contradictory declarations
    must not be coerced to a single file-wide plating role.
    """
    text=data.decode("utf-8-sig",errors="replace")
    fields=re.findall(r"TF\.FileFunction,(NonPlated|Plated)(?=,|\*)",text,re.I)
    types=re.findall(r"(?im)^[ \t]*;[ \t]*TYPE[ \t]*=[ \t]*(PLATED|NON[_ -]?PLATED|NPTH|PTH)[ \t]*\r?$",text)
    return frozenset(t.upper() in ("PLATED","PTH") for t in (*fields,*types))
