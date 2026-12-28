"""Proposed alarm rules. The team's code in sunucu/ is not changed: use(True) puts these rules
in front of it, use(False) goes back to the team's own rules.

1. NIGHT_FLOW: a tap used at night for a minute is not a leak. The warning now needs
   NIGHT_FLOW_MINUTES of flow without a stop, instead of a single reading.
2. LEAK_SUSPECTED: a tap that is only just open looks the same as a small leak, because the flow
   sensor does not turn below about 1 L/min. The difference is time: a tap is closed again, a leak
   goes on. The warning now needs water to be missing during all of the last LASTING_S seconds.
   Over that time the scale is exact enough to lower the limit from 0.6 to SMALL_LEAK_LPM.

LEAK_DETECTED (large leak, stops the pump) is not changed and reacts as fast as before.

The price: a small leak is reported after about LASTING_S seconds instead of 20, and a tap left only
just open for longer than that is still reported as a possible leak.
"""
from statistics import mean, median

from app.services import ingestion, leak_detection, leak_estimate as le

NIGHT_FLOW_MINUTES = 5
LASTING_S = 100
EDGE_S = 20                 # water must be missing at the beginning and at the end of LASTING_S too
STEADY_PART = 0.6           # ... and there at least this part of the average: a leak is steady, a tap comes and goes
SMALL_LEAK_LPM = 0.2        # with the scale; with the pump curve alone the device setting (0.6) stays
TAP_ERROR = 0.15            # the tap sensor can be this much wrong: not counted as missing water
READINGS = 60               # the server has to look back 2 minutes instead of 80 s

_team = {"evaluate": le.evaluate, "detect_leaks": leak_detection.detect_leaks, "readings": ingestion.LEAK_READINGS}


def _missing(samples, curve, scale, span):
    """Water that left the pipes without passing a flow sensor (L/min), less what the tap sensor may be wrong."""
    if scale:
        flow = le.by_scale(samples, LASTING_S, span - 5, 5)
    else:
        steady = le._steady(samples)
        flow = median(le.supply(curve, s.pressure) - s.tap - s.ret for s in steady) if len(steady) >= 4 else None
    return None if flow is None else flow - TAP_ERROR * mean(s.tap for s in samples)


def lasting_leak(samples, curve, scale, warn_lpm):
    """Amount of a small leak that went on during all of the last LASTING_S seconds, or None."""
    end = samples[-1].t
    window = [s for s in samples if end - s.t <= LASTING_S]
    start = window[0].t
    if end - start < LASTING_S - 4 or not (scale or curve):
        return None
    limit = SMALL_LEAK_LPM if scale else warn_lpm
    parts = ((window, LASTING_S), ([s for s in window if s.t - start <= EDGE_S], EDGE_S),
             ([s for s in window if end - s.t <= EDGE_S], EDGE_S))
    flows = [_missing(p, curve, scale, span) for p, span in parts]
    if any(f is None or f < limit for f in flows) or min(flows) < STEADY_PART * flows[0]:
        return None
    return flows[0]


def evaluate(samples, curve, scale_usable, warn_lpm, alarm_lpm):
    result = _team["evaluate"](samples, curve, scale_usable, warn_lpm, alarm_lpm)
    if any(f.type == "LEAK_DETECTED" for f in result.findings) or not (samples and result.source):
        return result
    scale = scale_usable and samples[-1].weight_g is not None
    result.findings = [f for f in result.findings if f.type != "LEAK_SUSPECTED"]
    flow = lasting_leak(samples, curve, scale, warn_lpm)
    if flow is not None:
        result.flow_lpm = max(flow, result.flow_lpm or 0.0)
        result.findings.append(leak_detection.Finding(
            "LEAK_SUSPECTED", leak_detection.WARNING,
            f"About {flow:.1f} L/min has been missing for {LASTING_S} s: a small leak, or a tap left slightly open"))
    return result


def detect_leaks(*args, flowing_since=None, now=None, **kwargs):
    found = _team["detect_leaks"](*args, flowing_since=flowing_since, now=now, **kwargs)
    long_enough = flowing_since is not None and (now - flowing_since).total_seconds() >= 60 * NIGHT_FLOW_MINUTES
    return [f for f in found if f.type != "NIGHT_FLOW" or long_enough]


def use(new):
    """Switch between the proposed rules (True) and the team's rules (False)."""
    le.evaluate = evaluate if new else _team["evaluate"]
    ingestion.detect_leaks = detect_leaks if new else _team["detect_leaks"]
    ingestion.LEAK_READINGS = READINGS if new else _team["readings"]
