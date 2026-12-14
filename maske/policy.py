"""Policy: data class x model location -> action.

The policy file is TOML. It is re-read when its modification time changes, so edits
apply without a restart. A file that fails to parse or validate is rejected and the
last good policy stays in force.
"""

from __future__ import annotations

import copy
import os
import threading
import tomllib
from dataclasses import dataclass, field

from .recognizers import ENTITY_TYPES

ALLOW = "allow"
MASK = "mask"
ROUTE_LOCAL = "route_local"
BLOCK = "block"
ACTIONS = (ALLOW, MASK, ROUTE_LOCAL, BLOCK)
_SEVERITY = {ALLOW: 0, MASK: 1, ROUTE_LOCAL: 2, BLOCK: 3}

LOCAL = "local"
EXTERNAL = "external"
LOCATIONS = (LOCAL, EXTERNAL)

# Pseudo data class for content the recognizers cannot read (images, audio, files).
UNSCANNED = "UNSCANNED"
DATA_CLASSES = ENTITY_TYPES + (UNSCANNED,)


class PolicyError(ValueError):
    pass


@dataclass
class Decision:
    action: str  # overall action: allow, mask, route_local, block
    location: str  # location of the model that will be called
    target_model: str | None  # gateway model name to call; None when blocked
    mask_types: set[str] = field(default_factory=set)
    reasons: list[str] = field(default_factory=list)


@dataclass
class AppPolicy:
    min_confidence: dict[str, float]
    defaults: dict[str, str]
    rules: dict[str, dict[str, str]]
    local_fallback_model: str | None
    local_embedding_model: str | None
    placeholder_hint: bool
    unmask: bool
    notice_enabled: bool
    notice_language: str

    def action_for(self, data_class: str, location: str) -> str:
        rule = self.rules.get(data_class, {})
        return rule.get(location, self.defaults[location])


@dataclass
class Policy:
    version: str
    base: AppPolicy
    apps: dict[str, AppPolicy]

    def for_app(self, app: str) -> AppPolicy:
        return self.apps.get(app, self.base)

    def evaluate(
        self,
        app: str,
        found: dict[str, int],
        requested_model: str,
        model_locations: dict[str, str],
        endpoint: str = "chat",
    ) -> Decision:
        """found: data class -> count of entities above that class's threshold."""
        ap = self.for_app(app)
        location = model_locations[requested_model]
        actions = {dc: ap.action_for(dc, location) for dc, n in found.items() if n > 0}
        reasons = [f"{dc}:{location}:{a}" for dc, a in sorted(actions.items())]
        overall = max(actions.values(), key=_SEVERITY.__getitem__, default=ALLOW)

        if overall == BLOCK:
            return Decision(BLOCK, location, None, reasons=reasons)

        target = requested_model
        if overall == ROUTE_LOCAL:
            fallback = ap.local_embedding_model if endpoint == "embeddings" else ap.local_fallback_model
            if not fallback or model_locations.get(fallback) != LOCAL:
                reasons.append("no local fallback model configured")
                return Decision(BLOCK, location, None, reasons=reasons)
            target, location = fallback, LOCAL
            actions = {dc: ap.action_for(dc, LOCAL) for dc in actions}
            reasons += [f"{dc}:{LOCAL}:{a}" for dc, a in sorted(actions.items())]
            if BLOCK in actions.values():
                return Decision(BLOCK, location, None, reasons=reasons)

        mask_types = {dc for dc, a in actions.items() if a == MASK and dc != UNSCANNED}
        action = ROUTE_LOCAL if target != requested_model else (MASK if mask_types else ALLOW)
        return Decision(action, location, target, mask_types=mask_types, reasons=reasons)


# --------------------------------------------------------------------------- parsing


def _check_action(value, where: str, location: str) -> str:
    if value not in ACTIONS:
        raise PolicyError(f"{where}: unknown action {value!r}; expected one of {', '.join(ACTIONS)}")
    if location == LOCAL and value == ROUTE_LOCAL:
        raise PolicyError(f"{where}: route_local is not valid for local models")
    return value


def _parse_rules(raw: dict, where: str) -> dict[str, dict[str, str]]:
    rules: dict[str, dict[str, str]] = {}
    for data_class, by_location in raw.items():
        if data_class not in DATA_CLASSES:
            raise PolicyError(f"{where}.{data_class}: unknown data class; expected one of {', '.join(DATA_CLASSES)}")
        if not isinstance(by_location, dict):
            raise PolicyError(f"{where}.{data_class}: expected a table with 'local' and/or 'external'")
        rules[data_class] = {}
        for location, action in by_location.items():
            if location not in LOCATIONS:
                raise PolicyError(f"{where}.{data_class}.{location}: expected 'local' or 'external'")
            rules[data_class][location] = _check_action(action, f"{where}.{data_class}.{location}", location)
    return rules


def _parse_app_policy(raw: dict, base: AppPolicy | None, where: str) -> AppPolicy:
    ap = copy.deepcopy(base) if base else AppPolicy(
        min_confidence={dc: 0.5 for dc in ENTITY_TYPES},
        defaults={LOCAL: ALLOW, EXTERNAL: MASK},
        rules={UNSCANNED: {EXTERNAL: BLOCK}},
        local_fallback_model=None,
        local_embedding_model=None,
        placeholder_hint=True,
        unmask=True,
        notice_enabled=False,
        notice_language="tr",
    )
    allowed = {"min_confidence", "defaults", "rules", "local_fallback_model", "local_embedding_model",
               "placeholder_hint", "unmask", "notice", "version", "apps"}
    unknown = set(raw) - allowed
    if unknown:
        raise PolicyError(f"{where}: unknown keys {sorted(unknown)}")

    mc = raw.get("min_confidence")
    if isinstance(mc, (int, float)) and not isinstance(mc, bool):
        if not 0 <= mc <= 1:
            raise PolicyError(f"{where}.min_confidence: expected a number in 0..1")
        ap.min_confidence = {dc: float(mc) for dc in ENTITY_TYPES}
    elif isinstance(mc, dict):
        for dc, value in mc.items():
            if dc not in ENTITY_TYPES or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise PolicyError(f"{where}.min_confidence.{dc}: expected a known type and a number in 0..1")
            ap.min_confidence[dc] = float(value)
    elif mc is not None:
        raise PolicyError(f"{where}.min_confidence: expected a number or a table")

    for location, action in raw.get("defaults", {}).items():
        if location not in LOCATIONS:
            raise PolicyError(f"{where}.defaults.{location}: expected 'local' or 'external'")
        ap.defaults[location] = _check_action(action, f"{where}.defaults.{location}", location)

    for data_class, by_location in _parse_rules(raw.get("rules", {}), f"{where}.rules").items():
        ap.rules.setdefault(data_class, {}).update(by_location)

    for key in ("local_fallback_model", "local_embedding_model"):
        if key in raw:
            if not isinstance(raw[key], str):
                raise PolicyError(f"{where}.{key}: expected a model name")
            setattr(ap, key, raw[key])
    for key in ("placeholder_hint", "unmask"):
        if key in raw:
            if not isinstance(raw[key], bool):
                raise PolicyError(f"{where}.{key}: expected true or false")
            setattr(ap, key, raw[key])
    notice = raw.get("notice", {})
    if "enabled" in notice:
        ap.notice_enabled = bool(notice["enabled"])
    if "language" in notice:
        if notice["language"] not in ("tr", "en"):
            raise PolicyError(f"{where}.notice.language: expected 'tr' or 'en'")
        ap.notice_language = notice["language"]
    return ap


def parse_policy(raw: dict, known_models: dict[str, str] | None = None) -> Policy:
    base = _parse_app_policy(raw, None, "policy")
    apps = {}
    for app_name, app_raw in raw.get("apps", {}).items():
        if not isinstance(app_raw, dict):
            raise PolicyError(f"policy.apps.{app_name}: expected a table")
        apps[app_name] = _parse_app_policy(app_raw, base, f"policy.apps.{app_name}")
    if known_models is not None:
        for name, ap in [("policy", base)] + [(f"policy.apps.{a}", p) for a, p in apps.items()]:
            for key in ("local_fallback_model", "local_embedding_model"):
                model = getattr(ap, key)
                if model and known_models.get(model) != LOCAL:
                    raise PolicyError(f"{name}.{key}: {model!r} is not a configured local model")
    return Policy(version=str(raw.get("version", "unversioned")), base=base, apps=apps)


def load_policy(path: str, known_models: dict[str, str] | None = None) -> Policy:
    with open(path, "rb") as f:
        try:
            raw = tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            raise PolicyError(f"{path}: {exc}") from exc
    return parse_policy(raw, known_models)


class PolicyStore:
    """Holds the current policy and reloads it when the file changes."""

    def __init__(self, path: str, known_models: dict[str, str] | None = None):
        self.path = path
        self._known_models = known_models
        self._lock = threading.Lock()
        self.last_error: str | None = None
        self._policy = load_policy(path, known_models)  # the first load must succeed
        self._mtime = os.stat(path).st_mtime_ns

    def get(self) -> Policy:
        try:
            mtime = os.stat(self.path).st_mtime_ns
        except OSError as exc:
            self.last_error = str(exc)
            return self._policy
        if mtime != self._mtime:
            with self._lock:
                if mtime != self._mtime:
                    try:
                        self._policy = load_policy(self.path, self._known_models)
                        self.last_error = None
                    except (PolicyError, OSError) as exc:
                        self.last_error = str(exc)
                    self._mtime = mtime
        return self._policy
