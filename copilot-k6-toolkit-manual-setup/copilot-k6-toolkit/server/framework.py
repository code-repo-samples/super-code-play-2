"""Verify that a repository's shared k6 framework is safe to target."""
import json
import re
from pathlib import Path
from cfg import CFG

REQUIRED_EXPORTS = {
    "request_handler": "createRequestHandler",
    "timeout_resolver": "resolveRequestTimeoutSeconds",
    "options_builder": "buildOptions",
    "summary_wrapper": "handleSummaryWrapper",
    "sla_resolver": "resolveSLA",
}
REQUIRED_PROFILE_EXPORTS = ["loadProfile", "stressProfile", "spikeProfile", "warmupProfile"]
REQUIRED_METRICS = ["httpErrorRate", "slowResponses", "requestElapsed"]


def _find_up(start: Path, relative: str):
    if not relative:
        return None
    for parent in [start, *list(start.parents)[:10]]:
        candidate = parent / relative
        if candidate.exists():
            return candidate.resolve()
    return None


def _has_export(source: str, name: str) -> bool:
    escaped = re.escape(name)
    patterns = [
        rf"\bexport\s+(?:async\s+)?function\s+{escaped}\b",
        rf"\bexport\s+(?:const|let|var|class)\s+{escaped}\b",
        rf"\bexport\s*\{{[^}}]*\b{escaped}\b[^}}]*\}}",
    ]
    return any(re.search(p, source) for p in patterns)


def _missing_relative_imports(source_path: Path, source: str):
    missing = []
    for specifier in re.findall(r"(?:from\s*|import\s*)['\"](\.[^'\"]+)['\"]", source):
        target = (source_path.parent / specifier)
        candidates = [target, target.with_suffix(".js"), target.with_suffix(".mjs"), target.with_suffix(".json"), target / "index.js"]
        if not any(candidate.exists() for candidate in candidates):
            missing.append(specifier)
    return missing


def inspect(out_dir, service, needs_csv=False, needs_basic_auth=False):
    """Return a compatibility report. No text-score is used as proof of compatibility."""
    start = Path(out_dir).resolve() if out_dir else Path.cwd()
    paths = CFG.get("paths", {})
    framework_file = _find_up(start, paths.get("framework_file", "common-functionalities-k6/performance-framework.js"))
    profiles_file = _find_up(start, paths.get("profiles_file", "config/profiles/load-profiles.js"))
    manifest_file = _find_up(start, paths.get("manifest_file", "performance-framework.manifest.json"))
    sla_dir = _find_up(start, paths.get("sla_dir", "config"))
    sla_file = (sla_dir / f"{service.lower()}_sla.json") if sla_dir else None

    missing = []
    if not framework_file: missing.append(paths.get("framework_file", "common-functionalities-k6/performance-framework.js"))
    if not profiles_file: missing.append(paths.get("profiles_file", "config/profiles/load-profiles.js"))
    if not manifest_file: missing.append(paths.get("manifest_file", "performance-framework.manifest.json"))
    if not sla_file or not sla_file.is_file(): missing.append(str(sla_file) if sla_dir else f"config/{service.lower()}_sla.json")

    errors = []
    manifest = {}
    if manifest_file:
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"Capability manifest is not valid JSON: {exc}")

    if framework_file and profiles_file and manifest:
        declared_framework = manifest.get("framework")
        declared_profiles = manifest.get("profiles")
        if not declared_framework:
            errors.append("Capability manifest must declare the framework file path.")
        if not declared_profiles:
            errors.append("Capability manifest must declare the profiles file path.")
        if not isinstance(manifest.get("exports"), dict) or not manifest.get("exports"):
            errors.append("Capability manifest must declare the framework exports map.")
        if not manifest.get("profileExports"):
            errors.append("Capability manifest must declare profileExports.")
        if not manifest.get("customMetrics"):
            errors.append("Capability manifest must declare customMetrics.")
        if declared_framework:
            actual = framework_file.relative_to(manifest_file.parent).as_posix() if framework_file.is_relative_to(manifest_file.parent) else None
            if actual != Path(declared_framework).as_posix():
                errors.append(f"Manifest framework path ({declared_framework}) does not match detected path ({actual or framework_file}).")
        if declared_profiles:
            actual = profiles_file.relative_to(manifest_file.parent).as_posix() if profiles_file.is_relative_to(manifest_file.parent) else None
            if actual != Path(declared_profiles).as_posix():
                errors.append(f"Manifest profiles path ({declared_profiles}) does not match detected path ({actual or profiles_file}).")
        fw_source = framework_file.read_text(encoding="utf-8", errors="replace")
        prof_source = profiles_file.read_text(encoding="utf-8", errors="replace")
        for missing_import in _missing_relative_imports(framework_file, fw_source):
            errors.append(f"Framework relative import cannot be resolved: {missing_import}")
        for missing_import in _missing_relative_imports(profiles_file, prof_source):
            errors.append(f"Profiles relative import cannot be resolved: {missing_import}")
        declared = manifest.get("exports", {})
        configured_names = CFG.get("names", {})
        required = dict(REQUIRED_EXPORTS)
        if needs_csv:
            required.update({"csv_loader": "loadCSVData", "row_reader": "readParameterFileRow"})
        if needs_basic_auth:
            required["basic_auth"] = "encodeBasicAuth"
        for semantic, default_name in required.items():
            configured_name = configured_names.get(semantic, default_name)
            name = declared.get(semantic)
            if not name:
                errors.append(f"Manifest does not declare required export '{semantic}'.")
            elif name != configured_name:
                errors.append(f"Manifest export '{semantic}' is '{name}', but standard.json configures '{configured_name}'. Align the manifest and generator configuration.")
            elif not _has_export(fw_source, name):
                errors.append(f"Framework file does not export '{name}' ({semantic}).")
        profile_semantics = {"loadProfile": "profile_load", "stressProfile": "profile_stress", "spikeProfile": "profile_spike", "warmupProfile": "profile_warmup"}
        profile_names = manifest.get("profileExports", [])
        for default_name, semantic in profile_semantics.items():
            expected_name = configured_names.get(semantic, default_name)
            if expected_name not in profile_names:
                errors.append(f"Capability manifest does not declare configured profile export '{expected_name}'.")
            elif not _has_export(prof_source, expected_name):
                errors.append(f"Profiles file does not export '{expected_name}'.")
        metrics = manifest.get("customMetrics", [])
        metric_semantics = {"httpErrorRate": "metric_error_rate", "slowResponses": "metric_slow", "requestElapsed": "metric_elapsed"}
        for default_name, semantic in metric_semantics.items():
            expected_name = configured_names.get(semantic, default_name)
            if expected_name not in metrics or not _has_export(fw_source, expected_name):
                errors.append(f"Required custom metric export '{expected_name}' is missing or not declared.")

    if missing:
        errors = [f"Required framework asset is missing: {item}" for item in missing] + errors
    compatible = not missing and not errors
    return {
        "compatible": compatible,
        "mode": "framework" if compatible else "native",
        "framework_file": str(framework_file) if framework_file else None,
        "profiles_file": str(profiles_file) if profiles_file else None,
        "manifest_file": str(manifest_file) if manifest_file else None,
        "sla_file": str(sla_file) if sla_file and sla_file.is_file() else None,
        "missing_files": missing,
        "errors": errors,
        "message": "Framework compatibility verified." if compatible else "Framework files/capabilities are missing or incompatible; standalone native k6 will be generated instead.",
    }


def missing_sla_entries(sla_file, transactions):
    """Return transaction SLA keys absent from a detected service SLA file."""
    if not sla_file:
        return list(transactions)
    try:
        data = json.loads(Path(sla_file).read_text(encoding="utf-8"))
    except Exception:
        return list(transactions)
    if isinstance(data, dict) and isinstance(data.get("apis"), dict):
        data = data["apis"]
    if not isinstance(data, dict):
        return list(transactions)
    missing = []
    for name in transactions:
        entry = data.get(name)
        p90 = entry.get("p90") if isinstance(entry, dict) else None
        if not isinstance(p90, (int, float)) or isinstance(p90, bool) or p90 <= 0:
            missing.append(name)
    return missing
