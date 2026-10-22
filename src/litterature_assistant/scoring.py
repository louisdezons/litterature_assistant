"""Shared presentation of current and legacy paper assessments."""

LEGACY_SCORES = {"high": 5, "medium": 3, "low": 1}


def score(value):
    if type(value) is int and 1 <= value <= 5:
        return value
    return LEGACY_SCORES.get(value) if isinstance(value, str) else None


def score_label(value):
    number = score(value)
    if number is None:
        return "Not assessed"
    suffix = " (legacy)" if isinstance(value, str) else ""
    return f"{number}/5{suffix}"


def keywords(assessment):
    """Normalize cached keywords for safe, compact display."""
    values = assessment.get("keywords", [])
    if not isinstance(values, list):
        return []
    unique = {}
    for value in values:
        if isinstance(value, str) and (value := " ".join(value.split())):
            unique.setdefault(value.casefold(), value)
    return list(unique.values())[:5]
