"""Weights and drinks in words, in the units someone chose.

Everything is stored and sent in pounds, inches and milliliters. This is only
for sentences; the apps convert the numbers they show themselves."""

UNITS = ("us", "metric")
KG = 0.45359237
ML_PER_OZ = 29.5735


def weight(lb: float, units: str = "us") -> str:
    """"140.5 lb" or "63.7 kg". Under a kilogram gets a second decimal: a week's gain is that small."""
    v = lb * KG if units == "metric" else lb
    text = f"{v:.{2 if units == 'metric' and abs(v) < 1 else 1}f}".rstrip("0").rstrip(".")
    return f"{text} {'kg' if units == 'metric' else 'lb'}"


def drinks(oz: float, units: str = "us") -> str:
    """"71 fl oz" or "2.1 liters"."""
    return f"{oz * ML_PER_OZ / 1000:.1f} liters" if units == "metric" else f"{oz:,.0f} fl oz"
