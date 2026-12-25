"""Framework adapter: lets teams rename framework helpers in config/standard.json ("names") without touching code."""
import re
from cfg import CFG
DEFAULTS = {"request_handler": "createRequestHandler", "timeout_resolver": "resolveRequestTimeoutSeconds", "options_builder": "buildOptions",
            "summary_wrapper": "handleSummaryWrapper", "sla_resolver": "resolveSLA", "csv_loader": "loadCSVData", "row_reader": "readParameterFileRow",
            "basic_auth": "encodeBasicAuth", "metric_error_rate": "httpErrorRate", "metric_slow": "slowResponses", "metric_elapsed": "requestElapsed",
            "profile_load": "loadProfile", "profile_stress": "stressProfile", "profile_spike": "spikeProfile", "profile_warmup": "warmupProfile"}
def _custom(): return {k: CFG.get("names", {})[k] for k in DEFAULTS if CFG.get("names", {}).get(k) not in (None, DEFAULTS[k])}
def to_canonical(t):
    for k, c in _custom().items(): t = re.sub(rf"(?<![\w$.]){re.escape(c)}(?![\w$])", DEFAULTS[k], t)
    return t
def from_canonical(t):
    for k, c in _custom().items(): t = re.sub(rf"(?<![\w$.]){re.escape(DEFAULTS[k])}(?![\w$])", c, t)
    return t
