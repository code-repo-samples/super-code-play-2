"""Secret-safe renderers for JSON and form request bodies."""
import json
import re

SECRET_KEY = re.compile(r"(?:password|passwd|secret|token|api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token)", re.I)


def env_name(service, key):
    clean = re.sub(r"[^A-Za-z0-9]+", "_", str(key).upper()).strip("_") or "SECRET"
    return f"{service.upper()}_{clean}"


def is_secret_key(key):
    return bool(SECRET_KEY.search(str(key)))


def json_body_expression(value, service, env_vars):
    """Render a JSON value as a JS expression, moving sensitive-key values to __ENV."""
    def emit(item, key=None, depth=0):
        if key is not None and is_secret_key(key):
            name = env_name(service, key)
            env_vars.add(name)
            return f"__ENV.{name}"
        if isinstance(item, dict):
            if not item:
                return "{}"
            pad = "  " * (depth + 1)
            entries = [f"{pad}{json.dumps(str(k), ensure_ascii=False)}: {emit(v, k, depth + 1)}" for k, v in item.items()]
            return "{\n" + ",\n".join(entries) + "\n" + ("  " * depth) + "}"
        if isinstance(item, list):
            if not item:
                return "[]"
            pad = "  " * (depth + 1)
            return "[\n" + ",\n".join(pad + emit(v, None, depth + 1) for v in item) + "\n" + ("  " * depth) + "]"
        return json.dumps(item, ensure_ascii=False)
    return "JSON.stringify(" + emit(value) + ")"


def form_body_expression(value, service, env_vars):
    """Preserve raw form/text bodies, replacing obvious secret assignments with env values."""
    pattern = re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token)=([^&\s]*)")
    parts, cursor, found = [], 0, False
    for match in pattern.finditer(value):
        parts.append(value[cursor:match.start()])
        name = env_name(service, match.group(1))
        env_vars.add(name)
        found = True
        parts.append(match.group(1) + "=${encodeURIComponent(__ENV." + name + ")}")
        cursor = match.end()
    parts.append(value[cursor:])
    if re.search(r"(?i)[\"']?(?:password|passwd|secret|token|api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token)[\"']?\s*:\s*", value):
        raise ValueError("A secret-like field was found in a non-JSON request body and could not be safely parameterized. Supply valid JSON or move the value to an environment variable.")
    if not found:
        if SECRET_KEY.search(value) and re.search(r"(?i)(password|passwd|secret|token|api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token)\s*[:=]", value):
            raise ValueError("A secret-like field was found in a non-JSON request body and could not be safely parameterized. Supply valid JSON or move the value to an environment variable.")
        return json.dumps(value, ensure_ascii=False)
    # Template literal with generated runtime interpolation.
    raw = "".join(parts).replace("\\", "\\\\").replace("`", "\\`").replace("${", "\x00INTERP\x00")
    raw = raw.replace("\x00INTERP\x00", "${")
    return "`" + raw + "`"
