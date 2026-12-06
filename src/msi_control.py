#!/usr/bin/env python3
"""msi_control, the shared core: model registry, registers, paths, protocol.

Everything the daemon, the CLI and the GUI have to agree about lives here:
the paths, the wire protocol, the validation, and the **model registry** -
one JSON file per laptop model under `models/`, holding the EC addresses,
feature flags and built-in profiles that differ between MSI machines.

A model is chosen once, at import.  MSI_MODEL forces one by id (the tests
use that); otherwise every `models/*/model.json` is scored against this
machine's DMI identity and EC firmware.  Matching nothing is a working state
rather than a broken one: the *unsupported* model still reads and writes
everything the msi-ec driver exposes by itself (temperatures, shift and fan
modes, cooler boost, the charge threshold) and refuses what needs
model-specific register knowledge (fan curves, RPM, the graphics switch)
instead of guessing at it.  `msi-control detect` prints the report a
contributor needs in order to add their model to the registry.

Everything here is stdlib-only on purpose: the daemon runs as root and the
CLI must work in a recovery shell.
"""

from __future__ import annotations

import glob
import json
import os
import re
import socket

# --------------------------------------------------------------------------
# Version
#
# One number, in the shared core, so the CLI, the daemon, the GUI and a bug
# report can never disagree about which build is running.  Follows the
# usual `MAJOR.MINOR.PATCH` shape; bump PATCH for a fix, MINOR for a feature,
# MAJOR for a change that breaks an installed config or protocol.
# --------------------------------------------------------------------------

VERSION = "1.2.0"

# --------------------------------------------------------------------------
# Paths: every one overridable through the environment so the whole stack
# can be exercised against a fake sysfs tree without root (see tests/).
# --------------------------------------------------------------------------

def sysfs_root() -> str:
    return os.environ.get("MSI_SYSFS", "/sys")


def sock_path() -> str:
    return os.environ.get("MSI_SOCK", "/run/msi-controld.sock")


def config_path() -> str:
    return os.environ.get("MSI_CONFIG", "/etc/msi-control/config.json")


def state_dir() -> str:
    return os.environ.get("MSI_STATE", "/var/lib/msi-control")


def msi_ec_dir() -> str:
    return os.path.join(sysfs_root(), "devices", "platform", "msi-ec")


def power_dir() -> str:
    return os.path.join(sysfs_root(), "class", "power_supply")


def dmi_dir() -> str:
    return os.path.join(sysfs_root(), "class", "dmi", "id")


def models_dir() -> str:
    """Where `models/<id>/model.json` live.

    Source tree: `<repo>/models`, since this file is `<repo>/src/...`.
    Installed: `/usr/local/lib/msi-control/models`, beside this module.  The
    first candidate that exists wins; `MSI_MODELS` overrides both, which is
    how the tests point at a throwaway registry and how a contributor can
    try out a model without installing it.
    """
    override = os.environ.get("MSI_MODELS")
    if override:
        return override
    here = os.path.dirname(os.path.realpath(__file__))
    candidates = [os.path.join(here, "models"),
                  os.path.join(here, os.pardir, "models"),
                  "/usr/local/lib/msi-control/models",
                  "/usr/lib/msi-control/models"]
    for cand in candidates:
        if os.path.isdir(cand):
            return os.path.realpath(cand)
    # Nothing on disk yet: name the source-tree location so an error message
    # points at the directory a contributor would create.
    return os.path.realpath(candidates[1])


def cpufreq_dir() -> str:
    """The kernel's cpufreq policy directory, one sub-directory per core."""
    return os.path.join(sysfs_root(), "devices", "system", "cpu", "cpufreq")


def dev_cpu_dir() -> str:
    """`/dev/cpu`, which holds one `msr` character device per logical CPU.

    Overridable for the same reason as every other path: the offline test
    suite replaces it with a RAM-backed fake and runs the real daemon.
    """
    return os.environ.get("MSI_CPU_DEV", "/dev/cpu")


# --------------------------------------------------------------------------
# The model registry
#
# This is what makes the program about MSI laptops in general instead of
# about one of them.  A model file describes only the parts that differ
# between machines:
#
#   match      how a machine is recognised (DMI + EC firmware globs)
#   ec         fan-curve and tachometer addresses, the RPM constant
#   charge     the charge-threshold bounds the firmware accepts
#   features   what this firmware can actually do
#   profiles   this model's built-in profiles (curves are model-specific)
#
# Shift modes, fan modes, cooler boost and the charge threshold are NOT here,
# because the msi-ec driver exposes them through sysfs on every machine it
# binds to; they are model-independent facts, and the driver's own
# `available_*_modes` attributes say which values a given firmware accepts.
#
# A model file is validated when it is loaded, not when it is used: a typo in
# a register address is then a message naming the file and the field, rather
# than a wrong number written into the embedded controller.
# --------------------------------------------------------------------------

MODEL_SCHEMA = 1

# Feature flags a model may declare.  The first four are driver-provided and
# are additionally checked at runtime against the attributes that exist; the
# next four need raw EC knowledge and are refused outright when false; the
# last five are optional driver features that only some firmwares have.
MODEL_FEATURES = (
    "shift", "fan", "cooler_boost", "charge_limit",
    "fan_curve", "rpm", "mux",
    "webcam", "webcam_block", "super_battery", "fn_key", "win_key",
    "display_overdrive",
)

# What a machine can do when nobody has written a model file for it: exactly
# what the driver exposes by itself.  Deliberately not optimistic: every
# `False` here is a control the user would otherwise be offered and then
# refused, and one of them (mux) can leave a laptop with no display.
UNKNOWN_FEATURES = {
    "shift": True, "fan": True, "cooler_boost": True, "charge_limit": True,
    "fan_curve": False, "rpm": False, "mux": False,
    "webcam": False, "webcam_block": False, "super_battery": False,
    "fn_key": False, "win_key": False, "display_overdrive": False,
}

UNKNOWN_ID = "unknown"

CHARGE_MIN_DEFAULT = 20
CHARGE_MAX_DEFAULT = 100

# Fields of `match` and how much each one is worth when it hits.  The DMI
# product name is the strongest signal; the EC firmware is weaker because
# firmwares are shared across a model family, and it is what saves a machine
# whose DMI string the vendor changed between BIOS revisions.
MATCH_WEIGHTS = (("product_name", 50), ("board_name", 40), ("ec_firmware", 30))


class ModelError(RuntimeError):
    """A model file is malformed.  The message names the file and the field."""


def _glob_match(pattern, value) -> bool:
    """Case-insensitive glob, anchored at both ends (`16V1EMS1.*`)."""
    if not isinstance(pattern, str) or not isinstance(value, str):
        return False
    return re.fullmatch(pattern.strip(), value.strip(), re.IGNORECASE) is not None


def _as_addr(value, what: str = "EC address") -> int:
    """An EC address as an int.  Accepts 106, "106" and "0x6a".

    Addresses are written in hex in the model files because that is how the
    EC documentation, the runbook and the driver's own `ec_get` all speak;
    reading them back as ints is the one place that formatting stops.
    """
    if isinstance(value, bool):
        raise ModelError(f"{what}: {value!r} is not an address")
    if isinstance(value, int):
        addr = value
    elif isinstance(value, str):
        text = value.strip().lower()
        try:
            addr = int(text, 16) if text.startswith("0x") else int(text, 10)
        except ValueError:
            raise ModelError(
                f"{what}: {value!r} is not an address "
                "(use hex like \"0x6a\", or a decimal integer)") from None
    else:
        raise ModelError(f"{what}: {value!r} is not an address")
    if not 0 <= addr <= 0xFF:
        raise ModelError(f"{what}: {value!r} is outside 0x00..0xff")
    return addr


def _as_int(value, what: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ModelError(f"{what}: {value!r} is not an integer")
    if not lo <= value <= hi:
        raise ModelError(f"{what}: {value} is outside {lo}..{hi}")
    return value


def _as_text(value, what: str, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise ModelError(f"missing required field {what!r}")
        return None
    if not isinstance(value, str) or not value.strip():
        raise ModelError(f"{what} must be a non-empty string")
    return value.strip()


class Model:
    """One laptop model: its EC addresses, features and built-in profiles."""

    def __init__(self, data: dict, source: str | None = None):
        if not isinstance(data, dict):
            raise ModelError("a model file must contain a JSON object")
        self.source = source
        self.where = source or "<built-in>"

        schema = data.get("schema", MODEL_SCHEMA)
        if schema != MODEL_SCHEMA:
            raise ModelError(
                f"unsupported model schema {schema!r} "
                f"(this build understands schema {MODEL_SCHEMA})")

        self.id = self._text(data, "id", required=True)
        if not PROFILE_NAME_RE.match(self.id):
            raise ModelError(
                f"id {self.id!r} must be lower-case letters, digits and "
                "hyphens (it is used as a directory name and a lookup key)")
        self.name = self._text(data, "name") or self.id
        self.vendor = self._text(data, "vendor") or \
            "Micro-Star International Co., Ltd."
        self.status = self._text(data, "status") or "stable"
        self.notes = self._text(data, "notes") or ""
        prov = data.get("provenance") or []
        self.provenance = [str(p) for p in prov] if isinstance(prov, list) \
            else [str(prov)]

        self.match = self._match(data.get("match") or {})

        ec = data.get("ec") or {}
        if not isinstance(ec, dict):
            raise ModelError("`ec` must be an object")
        self.curve_regs, self._n_temps, self._n_speeds = \
            self._curve(ec.get("curve") or {})
        self.rpm_regs, self.rpm_numerator = self._rpm(ec.get("rpm") or {})
        self.overdrive_regs = self._overdrive(ec.get("overdrive"))

        # `_features` cross-checks the flags against the registers, so it has
        # to run *after* the EC block above.
        self.features = dict(UNKNOWN_FEATURES)
        self._features(data.get("features") or {})

        charge = data.get("charge") or {}
        if not isinstance(charge, dict):
            raise ModelError("`charge` must be an object")
        self.charge_min = _as_int(charge.get("min", CHARGE_MIN_DEFAULT),
                                  "charge.min", 1, 100)
        self.charge_max = _as_int(charge.get("max", CHARGE_MAX_DEFAULT),
                                  "charge.max", 1, 100)
        if self.charge_min >= self.charge_max:
            raise ModelError(
                f"charge: min {self.charge_min} is not below max "
                f"{self.charge_max}")

        self.profiles = self._profiles(data.get("profiles") or {})

    # -- parsing helpers ---------------------------------------------------

    def _text(self, data, key, required=False) -> str | None:
        try:
            return _as_text(data.get(key), key, required)
        except ModelError as e:
            raise ModelError(f"{self.where}: {e}") from None

    def _match(self, match: dict) -> dict:
        if not isinstance(match, dict):
            raise ModelError(f"{self.where}: `match` must be an object")
        out = {}
        for field, _weight in MATCH_WEIGHTS:
            raw = match.get(field) or []
            if isinstance(raw, str):
                raw = [raw]
            if not isinstance(raw, list) or \
                    not all(isinstance(p, str) and p.strip() for p in raw):
                raise ModelError(
                    f"{self.where}: match.{field} must be a string or a list "
                    "of non-empty strings")
            out[field] = [p.strip() for p in raw]
        if not any(out.values()):
            raise ModelError(
                f"{self.where}: `match` names nothing, so this model could "
                "never be selected")
        return out

    def _features(self, given: dict) -> None:
        if not isinstance(given, dict):
            raise ModelError(f"{self.where}: `features` must be an object")
        for key, value in given.items():
            if key not in MODEL_FEATURES:
                raise ModelError(
                    f"{self.where}: unknown feature {key!r} "
                    f"(want one of {', '.join(MODEL_FEATURES)})")
            if not isinstance(value, bool):
                raise ModelError(
                    f"{self.where}: feature {key!r} must be true or false")
            self.features[key] = value
        if self.features["rpm"] and not self.rpm_regs:
            raise ModelError(
                f"{self.where}: \"rpm\": true but ec.rpm has no addresses")
        if self.features["fan_curve"] and not self.curve_regs:
            raise ModelError(
                f"{self.where}: \"fan_curve\": true but ec.curve has no "
                "registers")
        if self.features["display_overdrive"] and not self.overdrive_regs:
            raise ModelError(
                f"{self.where}: \"display_overdrive\": true but ec.overdrive "
                "names no register")

    def _curve(self, curve) -> tuple:
        """`{"cpu": {...}}` from the file; also the curve *shape*."""
        if not curve:
            return {}, N_TEMPS_DEFAULT, N_SPEEDS_DEFAULT
        if not isinstance(curve, dict):
            raise ModelError(f"{self.where}: ec.curve must be an object")
        regs = {}
        shape = None
        for which, spec in curve.items():
            if which not in ("cpu", "gpu"):
                raise ModelError(
                    f"{self.where}: ec.curve has unknown fan {which!r} "
                    "(want cpu and/or gpu)")
            if not isinstance(spec, dict):
                raise ModelError(
                    f"{self.where}: ec.curve.{which} must be an object")
            temps = [_as_addr(a, f"ec.curve.{which}.temps")
                     for a in spec.get("temps") or []]
            speeds = [_as_addr(a, f"ec.curve.{which}.speeds")
                      for a in spec.get("speeds") or []]
            if len(speeds) != len(temps) + 1:
                raise ModelError(
                    f"{self.where}: ec.curve.{which} has {len(temps)} "
                    f"thresholds and {len(speeds)} speeds: a step function "
                    "always has one more speed than threshold")
            if not temps:
                raise ModelError(f"{self.where}: ec.curve.{which} is empty")
            if shape is None:
                shape = (len(temps), len(speeds))
            elif shape != (len(temps), len(speeds)):
                raise ModelError(
                    f"{self.where}: every fan's curve must have the same "
                    f"shape ({which} has {len(temps)}/{len(speeds)}, "
                    f"another fan has {shape[0]}/{shape[1]})")
            regs[which] = {"temps": temps, "speeds": speeds}
        n_temps, n_speeds = shape
        return regs, n_temps, n_speeds

    def _rpm(self, rpm) -> tuple:
        if not rpm:
            return {}, RPM_NUMERATOR_DEFAULT
        if not isinstance(rpm, dict):
            raise ModelError(f"{self.where}: ec.rpm must be an object")
        numerator = _as_int(rpm.get("numerator", RPM_NUMERATOR_DEFAULT),
                            "ec.rpm.numerator", 1, 10 ** 9)
        regs = {}
        for which in ("cpu", "gpu"):
            if which in rpm:
                regs[which] = _as_addr(rpm[which], f"ec.rpm.{which}")
        if not regs:
            raise ModelError(
                f"{self.where}: ec.rpm names no fan (want cpu and/or gpu)")
        return regs, numerator

    def _overdrive(self, spec) -> dict | None:
        """`ec.overdrive`: the register and bit that toggle panel overdrive.

        Dragon Center exposes this as "Display Overdrive"; on the machines it
        was measured on it is one bit of a register the model already knows
        (the GS66's webcam and MUX state live in the same byte), so it is a
        read-modify-write of that bit, never a whole-byte poke.
        """
        if spec is None:
            return None
        if not isinstance(spec, dict):
            raise ModelError(f"{self.where}: ec.overdrive must be an object")
        out = {"address": _as_addr(spec.get("address"),
                                   "ec.overdrive.address"),
               "bit": _as_int(spec.get("bit"), "ec.overdrive.bit", 0, 7)}
        # Optional: the whole byte's neutral value, for firmwares where the
        # EC rewrites the rest of the byte and "off" is not "clear the bit"
        # but "this exact value".  Neither field is guessed from a dump; a
        # model that knows only the bit uses the RMW and nothing else.
        for key in ("off", "on"):
            val = spec.get(key)
            if val is None:
                out[key] = None
                continue
            if isinstance(val, str) and val.strip():
                out[key] = _as_addr(val, f"ec.overdrive.{key}")
            else:
                raise ModelError(
                    f"ec.overdrive.{key} must be a byte value "
                    '(hex, like "0x00")')
        return out

    def _profiles(self, given: dict) -> dict:
        if not isinstance(given, dict):
            raise ModelError(f"{self.where}: `profiles` must be an object")
        out = {}
        for name, prof in given.items():
            if name == "factory":
                raise ModelError(
                    f"{self.where}: a built-in profile may not be called "
                    "\"factory\"; that name is reserved for the curve "
                    "captured from the EC on first run")
            if not isinstance(name, str) or not PROFILE_NAME_RE.match(name):
                raise ModelError(
                    f"{self.where}: bad profile name {name!r} "
                    "(want 1-32 chars of [A-Za-z0-9_-])")
            try:
                out[name] = clean_profile(prof, self.n_temps, self.n_speeds,
                                          self.charge_min, self.charge_max)
            except ValidationError as e:
                raise ModelError(
                    f"{self.where}: profile {name!r}: {e}") from None
        return out

    # -- what the rest of the program asks a model -------------------------

    @property
    def n_temps(self) -> int:
        return self._n_temps

    @property
    def n_speeds(self) -> int:
        return self._n_speeds

    @property
    def supported(self) -> bool:
        return self.id != UNKNOWN_ID

    def feature(self, name: str) -> bool:
        return bool(self.features.get(name, False))

    def summary(self) -> dict:
        """The model as the front-ends and `/api`-style callers want it."""
        return {
            "id": self.id,
            "name": self.name,
            "vendor": self.vendor,
            "status": self.status,
            "supported": self.supported,
            "source": self.source,
            "features": dict(self.features),
        }

    @classmethod
    def unknown(cls) -> "Model":
        return cls({"id": UNKNOWN_ID,
                    "name": "Unrecognised MSI laptop",
                    "status": "unknown",
                    "match": {"product_name": ["*"]}})

    def __repr__(self) -> str:
        return f"<Model {self.id} from {self.where}>"



# --------------------------------------------------------------------------
# Loading and choosing a model
# --------------------------------------------------------------------------

# Shape defaults, used only when a model declares no curve at all (in which
# case `features.fan_curve` must be false and nothing ever asks the shape).
N_TEMPS_DEFAULT, N_SPEEDS_DEFAULT = 6, 7
RPM_NUMERATOR_DEFAULT = 478000


def model_files(root: str | None = None) -> list:
    """Every `models/<id>/model.json`, sorted by id."""
    root = root or models_dir()
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    out = []
    for name in names:
        path = os.path.join(root, name, "model.json")
        if os.path.isfile(path):
            out.append((name, path))
    return out


def load_model_file(path: str) -> Model:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as e:
        raise ModelError(f"cannot read {path}: {e.strerror or e}") from e
    except json.JSONDecodeError as e:
        raise ModelError(f"{path} is not valid JSON: {e}") from e
    model = Model(data, source=path)
    # The directory name and the `id` are two ways of saying the same thing;
    # letting them disagree would make the registry depend on how it is read.
    want = os.path.basename(os.path.dirname(os.path.realpath(path)))
    if want != model.id:
        raise ModelError(
            f"{path}: id {model.id!r} does not match its directory {want!r}")
    return model


def load_models(root: str | None = None) -> tuple:
    """`(models, errors)`: a broken model file never stops the others.

    A malformed file is reported rather than raised, because the machine it
    breaks for is most likely *not* the machine its author is sitting at, and
    the person who can fix it is reading `msi-control detect` on theirs.
    """
    models, errors = [], []
    for _id, path in model_files(root):
        try:
            models.append(load_model_file(path))
        except ModelError as e:
            errors.append(str(e))
    return models, errors


def machine_facts() -> dict:
    """This machine's identity: DMI strings plus the EC firmware revision.

    All of it is world-readable, so `detect` works without root and works
    with the daemon down, which is exactly when somebody is most likely to
    be asking what this laptop is.
    """
    ec = msi_ec_dir()

    def dmi(field):
        return _read_opt(os.path.join(dmi_dir(), field))

    return {
        "sys_vendor": dmi("sys_vendor"),
        "product_name": dmi("product_name"),
        "product_version": dmi("product_version"),
        "board_vendor": dmi("board_vendor"),
        "board_name": dmi("board_name"),
        "board_version": dmi("board_version"),
        "bios_version": dmi("bios_version"),
        "ec_firmware": _read_opt(os.path.join(ec, "fw_version")),
        "ec_firmware_date": _read_opt(os.path.join(ec, "fw_release_date")),
    }


def match_score(model: Model, facts: dict) -> int:
    """How well `model` describes `facts`.  0 means "not this machine"."""
    score = 0
    for field, weight in MATCH_WEIGHTS:
        value = facts.get(field)
        if value and any(_glob_match(p, value)
                         for p in model.match.get(field, [])):
            score += weight
    return score


def select_model(hint: str | None = None, root: str | None = None) -> Model:
    """Pick this machine's model, or the unsupported one.

    `hint` (or MSI_MODEL) forces an id: an *explicit* request for a model
    that is not there is an error, because silently falling back would make a
    typo look like a machine the registry has never heard of.
    """
    models, errors = load_models(root)
    hint = (hint if hint is not None
            else os.environ.get("MSI_MODEL", "")).strip()
    if hint:
        for model in models:
            if model.id == hint:
                return model
        known = ", ".join(m.id for m in models) or \
            "none found in " + (root or models_dir())
        raise ModelError(
            f"MSI_MODEL={hint!r} is not in the registry (known models: "
            f"{known})" + ("\n  " + "\n  ".join(errors) if errors else ""))
    facts = machine_facts()
    best, best_score = None, 0
    for model in sorted(models, key=lambda m: m.id):
        score = match_score(model, facts)
        if score > best_score:
            best, best_score = model, score
    return best if best is not None else Model.unknown()


# --------------------------------------------------------------------------
# What the contributor-facing `detect` command reports
# --------------------------------------------------------------------------

# The sysfs attributes of the msi-ec driver this program cares about.
# `detect` lists which of them a machine actually has, because absence is the
# only reliable statement a firmware makes about a feature it lacks.
DRIVER_ATTRS = ("shift_mode", "fan_mode", "cooler_boost", "webcam",
                "webcam_block", "super_battery", "fn_key", "win_key",
                "fw_version", "fw_release_date", "cpu", "gpu", "debug")


def driver_facts() -> dict:
    """What the msi-ec driver exposes here: no root, no daemon."""
    ec = msi_ec_dir()
    bat = find_battery()
    present = [a for a in DRIVER_ATTRS if os.path.exists(os.path.join(ec, a))]
    return {
        "present": os.path.isdir(ec),
        "debug": os.path.isdir(os.path.join(ec, "debug")),
        "attributes": present,
        "missing_attributes": [a for a in DRIVER_ATTRS if a not in present],
        "shift_modes": _lines(_read_opt(os.path.join(
            ec, "available_shift_modes"))),
        "fan_modes": _lines(_read_opt(os.path.join(ec, "available_fan_modes"))),
        "cpu": {"temp": _read_int(os.path.join(
                    ec, "cpu", "realtime_temperature")),
                "fan_pct": _read_int(os.path.join(
                    ec, "cpu", "realtime_fan_speed"))},
        "gpu": {"temp": _read_int(os.path.join(
                    ec, "gpu", "realtime_temperature")),
                "fan_pct": _read_int(os.path.join(
                    ec, "gpu", "realtime_fan_speed"))},
        "battery": bool(bat),
        "charge_limit": bool(bat and os.path.exists(os.path.join(
            bat, "charge_control_end_threshold"))),
    }


def detect(include_dump: bool = True) -> dict:
    """Everything needed to tell whether a model exists, and to write one."""
    models, errors = load_models()
    facts = machine_facts()
    scored = sorted(((match_score(m, facts), m) for m in models),
                    key=lambda pair: (-pair[0], pair[1].id))
    matched = next(({"id": m.id, "name": m.name, "score": s}
                    for s, m in scored if s > 0), None)
    report = {
        "machine": facts,
        "driver": driver_facts(),
        "registry": {"dir": models_dir(),
                     "models": [m.id for m in models],
                     "errors": errors},
        "matched": matched,
        "candidates": [{"id": m.id, "name": m.name, "score": s}
                       for s, m in scored],
    }
    if include_dump:
        dump = read_ec_dump()
        report["ec_dump"] = (
            {"readable": True,
             "bytes": {f"{a:02x}": f"{v:02x}" for a, v in sorted(dump.items())}}
            if dump is not None else {"readable": False})
    return report


def render_detect(report: dict) -> str:
    """The report as plain text: the block a contributor pastes into a PR."""
    m, d = report["machine"], report["driver"]
    add = []
    add.append("MSI Linux Control: model detection")
    add.append("=" * 38)
    add.append("")
    add.append("machine")
    for key in ("sys_vendor", "product_name", "product_version", "board_name",
                "board_version", "bios_version"):
        add.append(f"  {key:<16} {m.get(key) or '-'}")
    add.append(f"  {'ec_firmware':<16} {m.get('ec_firmware') or '-'}"
               f"  {m.get('ec_firmware_date') or ''}".rstrip())
    add.append("")
    add.append("driver (msi-ec)")
    add.append(f"  {'present':<16} {'yes' if d['present'] else 'NO'}"
               f"   debug interface: {'yes' if d['debug'] else 'no'}")
    add.append(f"  {'shift modes':<16} {', '.join(d['shift_modes']) or '-'}")
    add.append(f"  {'fan modes':<16} {', '.join(d['fan_modes']) or '-'}")
    add.append(f"  {'attributes':<16} {', '.join(d['attributes']) or '-'}")
    if d["missing_attributes"]:
        add.append(f"  {'absent':<16} {', '.join(d['missing_attributes'])}")
    add.append("")
    add.append("registry")
    add.append(f"  directory       {report['registry']['dir']}")
    add.append(f"  models          "
               f"{', '.join(report['registry']['models']) or 'none'}")
    for err in report["registry"]["errors"]:
        add.append(f"  BROKEN          {err}")
    add.append("")
    if report["matched"]:
        who = report["matched"]
        add.append(f"matched: {who['name']}  ({who['id']}, score "
                   f"{who['score']})")
    else:
        add.append("matched: NOTHING.  This laptop has no model file yet.")
        add.append("")
        add.append("  Everything the msi-ec driver exposes already works:")
        add.append("  temperatures, shift and fan modes, cooler boost and the")
        add.append("  charge limit.  Fan curves, RPM and the graphics switch")
        add.append("  need this model's registers.  See CONTRIBUTING.md ->")
        add.append("  \"Adding your model\", or run")
        add.append("      msi-control detect --write <dir>")
        add.append("  for a model.json to fill in.")
    if report["candidates"]:
        add.append("")
        add.append("candidates")
        for cand in report["candidates"]:
            add.append(f"  {cand['score']:>3}  {cand['id']:<24} {cand['name']}")
    dump = report.get("ec_dump") or {}
    if dump:
        add.append("")
        if dump.get("readable"):
            add.append("EC dump (256 registers, from the driver's debug iface)")
            data = dump["bytes"]
            for row in range(0, 256, 16):
                cells = []
                for i in range(16):
                    val = data.get(f"{row + i:02x}")
                    cells.append(f"{val:02x}" if isinstance(val, int)
                                 else (val or "--"))
                add.append(f"  {row:02x}  " + " ".join(cells))
        else:
            add.append("EC dump: not readable (needs msi-ec with debug=1)")
    return "\n".join(add)


def model_id_from_name(name: str) -> str:
    """`"GS66 Stealth 10SE"` -> `"gs66-stealth-10se"`."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", (name or "").strip().lower())
    return slug.strip("-") or "my-msi-laptop"


def firmware_glob(firmware: str) -> str:
    """`"16V1EMS1.118"` -> `"16V1EMS1.*"`.

    The trailing revision arrives with every firmware update, so a pattern
    that pinned it would stop working for every user who updated, which is
    the opposite of what a registry entry is for.
    """
    text = (firmware or "").strip()
    if not text:
        return ""
    head = text.rsplit(".", 1)[0] if "." in text else text
    return f"{head}.*" if head != text else text


def draft_model(facts: dict | None = None) -> dict:
    """A starting `model.json` for the machine we are running on.

    Deliberately *valid* and deliberately modest: it carries the match rules
    that are read from the hardware and claims no feature that would need a
    register nobody has identified yet.  Filling in the `ec` block is the
    whole job, and doing it is what turns a sysfs-only entry into a full one.
    """
    facts = facts or machine_facts()
    name = facts.get("product_name") or "MSI laptop"
    match = {}
    if facts.get("product_name"):
        match["product_name"] = [facts["product_name"]]
    if facts.get("board_name"):
        match["board_name"] = [facts["board_name"]]
    fw = firmware_glob(facts.get("ec_firmware") or "")
    if fw:
        match["ec_firmware"] = [fw]
    return {
        "schema": MODEL_SCHEMA,
        "id": model_id_from_name(name),
        "name": f"MSI {name}",
        "vendor": facts.get("sys_vendor") or "Micro-Star International Co., Ltd.",
        "status": "draft",
        "match": match,
        "ec": {},
        "charge": {"min": CHARGE_MIN_DEFAULT, "max": CHARGE_MAX_DEFAULT,
                   "step": 10},
        "features": {
            "shift": True, "fan": True, "cooler_boost": True,
            "charge_limit": True,
            "fan_curve": False, "rpm": False, "mux": False,
            "webcam": False, "webcam_block": False, "super_battery": False,
            "fn_key": False, "win_key": False,
        },
        "profiles": {
            "silent": {"shift": "eco", "fan": "silent",
                       "cooler_boost": False},
            "balanced": {"shift": "comfort", "fan": "auto",
                         "cooler_boost": False},
            "battery": {"shift": "eco", "fan": "auto",
                        "cooler_boost": False, "charge_end": 60},
        },
        "provenance": [
            "DMI identity and EC firmware read from this machine by "
            "`msi-control detect --write`",
        ],
        "notes": "DRAFT. Fill in the \"ec\" block with this machine's "
                 "fan-curve and tachometer registers, then set the matching "
                 "\"features\" flags to true. CONTRIBUTING.md explains how to "
                 "find them (the driver's debug/ec_dump plus the worked EC "
                 "map under models/) and how to test the result before "
                 "opening a pull request.",
    }


def write_draft(directory: str, facts: dict | None = None) -> str:
    """Write `draft_model()` into `<directory>/model.json`.  Returns the path."""
    path = os.path.join(directory, "model.json")
    if os.path.exists(path):
        raise ModelError(f"{path} already exists; refusing to overwrite it")
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(draft_model(facts), fh, indent=2)
        fh.write("\n")
    return path


# --------------------------------------------------------------------------
# The active model
#
# `MODEL`, `CURVE_REGS`, `N_TEMPS`, `RPM_REGS`, `RPM_NUMERATOR`,
# `BUILTIN_PROFILES` and `CHARGE_MIN`/`CHARGE_MAX` are published at the END of
# this file, once every helper they need has been defined; see "select this
# machine's model" at the bottom.  Everything here about the embedded
# controller is *this model's*, never a generic MSI layout.
# --------------------------------------------------------------------------

# NOTE: the fan registers are per-model and live in the registry; the
# graphics-mode addresses below are not.  See the MUX block.

# --------------------------------------------------------------------------
# Graphics mode switch (the "MUX")
#
# Unlike the fan registers, these addresses are not per-model: the reference
# tool ElXreno/msi-gpu-switcher drives the identical trio on MSI hardware from
# other model lines, so the addresses live here and every model file that
# declares "mux": true uses them.  What *is* per-model is whether anybody has
# established that the switch works there; see CONTRIBUTING.md.
#
# The firmware can run the panel off the discrete GPU alone, or off the Intel
# iGPU with the dGPU as a render offload (Optimus).  Three places encode the
# same single fact, and all three agree on this machine:
#
#   * EC register 0x2e, bit 6: MSI's "PXCT" bit.  1 = the panel is wired to
#     the dGPU (discrete); 0 = the iGPU drives the panel (hybrid).
#   * the UEFI variable MsiDCVarData, byte 1: the same polarity, read by the
#     firmware at POST, so it is what decides the *next* boot.
#   * whether an Intel PCI display controller exists at all: the firmware
#     powers the iGPU down in discrete mode, so its absence is the only
#     observation of what the machine is *actually* doing right now.
#
# The mechanism is cross-checked against ElXreno/msi-gpu-switcher, which
# drives the identical trio on MSI laptops; msi-ec itself has no MUX support
# at all (its G1_3 config lists webcam/fn_win/cooler_boost/shift/fan/cpu/
# gpu/leds and nothing else), so these addresses are the only route to it.
#
# ⚠️ 0x2e bit 6, 0xd1 and the UEFI variable are the *only* addresses outside
# the documented setting map this program will ever write, and a graphics
# switch is the only setting here that cannot be taken back without a reboot.
# Everything else stays behind AllowRaw.  See msi_controld.Service.set_graphics().
#
# The UEFI variable carries the request in one of two layouts, and knowing
# which is which is the difference between reporting a switch and inventing
# one:
#
#   * "three-mode" (the MSI Center era; provenance:
#     ege-adam/msi-gpu-mode, which first worked out the layout, and
#     ElXreno/msi-gpu-switcher + Krishna0607/Mystic-Center, which implement
#     it): data byte 5, bits 0-1 = the requested mode (0 hybrid, 1 discrete,
#     2 integrated), bits 2-3 = the mode applied at the last boot, bit 4 =
#     "this firmware speaks three-mode" marker, bit 5 = integrated mode is
#     supported, bit 6 = discrete mode is NOT supported.  A write is only
#     complete when the EC has raised the acknowledge bit.
#
#   * "legacy" (MSI Alpha 17, EC 17KKIMS1): data byte 1, 1 = discrete
#     request, 0 = hybrid, plus the EC trio.  Proven on that machine by
#     ElXreno/msi-gpu-switcher and nowhere else.
#
# The 16V1EMS1 (GS66 Stealth 10SE) speaks *neither*: its variable carries no
# three-mode marker, and the firmware itself rewrites the variable at every
# POST (its mtime lands one second after boot) with byte 1 = 0x01 while the
# BIOS is set to hybrid and the machine runs hybrid.  Reading byte 1 as a
# pending discrete request on this firmware was an import of the Alpha 17
# semantics onto a machine they do not hold for, and it produced a permanent
# phantom "next boot: Discrete, reboot required" on the reference laptop
# (measured 2026-11-15).  So the variable only names a request when the
# marker is set; otherwise it names nothing, and `requested` falls back to
# what the EC bit and the running machine say.
MUX_EC_ADDR = 0x2E
MUX_EC_MASK = 0x40             # bit 6: 1 = discrete, 0 = hybrid
MUX_TRIGGER_ADDR = 0xD1
MUX_TRIGGER_MASK = 0x03         # bits 0-1: request (0x01) and ack (0x02)
MUX_TRIGGER_ARM = 0x01          # bit 0: "apply the requested mode at POST".
                                # Arming clears the ack bit first, matching
                                # msi-gpu-switcher's requestECSwitch.
MUX_TRIGGER_ACK = 0x02          # bit 1: the firmware stored the request

MUX_VAR_NAME = "MsiDCVarData"
MUX_VAR_GUID = "dd96baaf-145e-4f56-b1cf-193256298e99"
MUX_VAR_BASENAME = f"{MUX_VAR_NAME}-{MUX_VAR_GUID}"
MUX_VAR_SKIP = 4               # efivarfs prefixes the payload with 4 attr bytes
MUX_VAR_LEGACY_BYTE = 1        # the legacy (17KK) request byte
MUX_VAR_GPU_BYTE = 5           # the three-mode request / status byte
MUX_VAR_REQ_MASK = 0x03         # three-mode: bits 0-1 hold the request
MUX_VAR_APPLIED_MASK = 0x0C    # three-mode: bits 2-3 hold what last booted
MUX_VAR_APPLIED_SHIFT = 2
MUX_VAR_THREE_MODE = 0x10      # three-mode: the marker bit itself
MUX_VAR_INTEGRATED = 0x20      # three-mode: integrated mode is supported
MUX_VAR_NO_DISCRETE = 0x40      # three-mode: discrete mode is NOT supported

MUX_HYBRID = "hybrid"
MUX_DISCRETE = "discrete"
MUX_MODES = (MUX_HYBRID, MUX_DISCRETE)
MUX_LABELS = {
    MUX_HYBRID: "Hybrid (Intel + NVIDIA)",
    MUX_DISCRETE: "Discrete (NVIDIA only)",
}

# --------------------------------------------------------------------------
# Temperature bands: ONE definition, shared by the CLI and the GUI.
#
# They used to live in both places and disagreed (the CLI called 60 °C "warm",
# the GUI called the same reading "cool"), so a colour meant different things
# depending on which front-end you were looking at.
# --------------------------------------------------------------------------

# The bands are anchored to this project's own reference curve, not to
# desktop-server numbers: the GS66's firmware first ramps its fans at 58
# and has them maxed by 85, and the CPU throttles near 100 (Tjmax). So
# "cool" covers idle through ordinary work (below 65, fans barely
# trying), "warm" is the firmware actively managing a real load (65-80,
# nothing wrong), "hot" is approaching the curve's ceiling (80-90, loud
# and worth watching), and only 90+ is "critical": the curve has already
# given everything it has and throttling is the next thing the machine
# does. The old 50/70/85 called a normal 60 °C idle-plus-load "warm" on
# every card, which reads as a warning that is not one.
TEMP_OK_MAX = 65      # below this: cool
TEMP_WARM_MAX = 80    # below this: warm
TEMP_HOT_MAX = 90     # below this: hot, at/above: critical

# Stable band names, so a caller can pick its own colour if it needs to.
BAND_COOL, BAND_WARM, BAND_HOT, BAND_CRIT = "cool", "warm", "hot", "critical"


def temp_band(temp) -> str | None:
    """Band name for a °C reading, or None when there is no reading."""
    if temp is None:
        return None
    if temp < TEMP_OK_MAX:
        return BAND_COOL
    if temp < TEMP_WARM_MAX:
        return BAND_WARM
    if temp < TEMP_HOT_MAX:
        return BAND_HOT
    return BAND_CRIT


# --------------------------------------------------------------------------
# Human-readable setting names, used by every "what changed" summary.
# --------------------------------------------------------------------------

SETTING_LABELS = {
    "shift": "performance",
    "fan": "fan mode",
    "cooler_boost": "cooler boost",
    "charge_end": "charge limit",
    "webcam": "webcam",
    "webcam_block": "webcam block",
    "super_battery": "super battery",
    "fn_key": "Fn key",
    "win_key": "Win key",
}

# The activity form reads as a sentence, so it wants its own labels: the
# diff's "performance" is fine as "performance eco -> sport", but as a verb
# phrase "Set performance to sport" is missing the word that tells you it is
# a *mode*.  Only the keys whose diff label reads awkwardly as a verb
# subject need overriding; the rest carry over unchanged.
ACTIVITY_LABELS = {
    "shift": "performance mode",
}


def format_setting(key: str, value) -> str:
    """Render one setting value the way a human would say it."""
    if value is None:
        return "unset"
    if key == "charge_end":
        return f"{value}%"
    if key == "cooler_boost":
        return "on" if value in (True, "on") else "off"
    return str(value)


def describe_change(key: str, was, now) -> str:
    """`"charge limit 60% -> 80%"`, or `"fan mode already auto"`.

    Both front-ends render an applied change through this one function, so
    the CLI and the GUI can never describe the same event differently.
    """
    label = SETTING_LABELS.get(key, key)
    if was == now:
        return f"{label} already {format_setting(key, now)}"
    return (f"{label} {format_setting(key, was)}"
            f" -> {format_setting(key, now)}")


def describe_activity(key: str, was, now) -> str:
    """`"Set charge limit to 80%"`, `"Enabled cooler boost"`.

    `describe_change` writes a *diff*, the right shape for a log line or a
    `--json` consumer, because it says exactly what moved.  A notification
    needs the other shape: the sentence describing what the person just
    *did*.  "charge limit 60% -> 80%" answers "what changed on the machine";
    "Set charge limit to 80%" answers "what did I just do", and the second is
    what a status bar or a balloon should say.

    Both are built by the daemon from the same before/after EC read-back, so
    neither can ever describe an intention the hardware did not honour.
    """
    label = ACTIVITY_LABELS.get(key, SETTING_LABELS.get(key, key))
    if was == now:
        return f"{label.capitalize()} already {format_setting(key, now)}"
    if key == "cooler_boost":
        return ("Enabled" if now in (True, "on") else "Disabled") + \
            f" {label}"
    return f"Set {label} to {format_setting(key, now)}"


def diff_settings(before: dict, after: dict) -> list:
    """Change summaries for every key whose value moved, in a stable order."""
    out = []
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            out.append(describe_change(key, before.get(key), after.get(key)))
    return out


def curve_activity(which: str, moved: int) -> str:
    """`"Set CPU fan curve (3 points)"` / `"CPU fan curve unchanged"`."""
    name = which.upper()
    if moved:
        return (f"Set {name} fan curve "
                f"({moved} point{'s' if moved != 1 else ''})")
    return f"{name} fan curve unchanged"


def curve_points_changed(before: dict, after: dict) -> int:
    """How many of the 13 EC bytes in a curve a write actually moved."""
    n = 0
    for field in ("temps", "speeds"):
        b = before.get(field) or []
        a = after.get(field) or []
        n += sum(1 for x, y in zip(b, a) if x != y)
        n += abs(len(a)-len(b))
    return n


def graphics_activity(mode: str, was: str | None, now: str | None) -> str:
    """`"Switched graphics to Hybrid (Intel + NVIDIA); reboot to apply"`.

    The graphics mode is the one setting where "done" is a lie until the
    machine restarts, so the sentence says both what was requested and what is
    still outstanding.  A no-op says so instead of implying a switch.
    """
    label = MUX_LABELS.get(mode, mode)
    if now == mode and was == mode:
        return f"Graphics mode already {label}"
    if was == mode:
        return f"Graphics mode still {label}; reboot to apply"
    return f"Switched graphics to {label}; reboot to apply"

# The charge-threshold bounds are per model (`charge.min`/`charge.max`) and
# are published as CHARGE_MIN/CHARGE_MAX at the end of this file.

# Ranges we are willing to write into EC fan-curve bytes.  These are EC-level
# limits rather than per-model facts: a fan speed is a percentage and a
# threshold is a °C reading, so the same bounds police every model's curve.
TEMP_MIN, TEMP_MAX = 10, 100
SPEED_MIN, SPEED_MAX = 0, 100

PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")

# Built-in profiles are per-model data: the `gaming` profile's curve is a
# statement about one machine's thermal envelope, so they live in
# `model.json` and are published as BUILTIN_PROFILES at the end of this file.
#
# The rule that must survive every model file:
#
# ⚠️ A profile carries a `charge_end` ONLY when setting a charge limit is the
# point of that profile.  "silent" / "balanced" / "gaming" deliberately omit
# it, so applying one changes nothing about charging, because the limit is
# the one setting a person chooses for *battery health* rather than for
# performance, and silently pushing it back to 100% (which these three used
# to do) threw away a limit the user had deliberately picked.  The journal
# showed it happening as `applied profile balanced: charge limit 60% -> 100%`.
# The rule is uniform and worth keeping: a profile that does not mention a
# charge limit does not touch one.  "battery" is the exception because
# preserving the battery IS that profile's purpose.
#
# `clean_profile` (below) is what enforces the rest of a profile's shape, and
# it is applied to *both* a model's built-ins and a saved profile: a stored
# profile is untrusted input that the next boot replays into the EC.

DEFAULT_CONFIG = {
    # Re-apply the last known state when the daemon starts (boot), so fan
    # mode / shift mode / charge limit survive reboots.
    "RestoreLast": True,
    # Explicit profile to apply at boot; wins over RestoreLast when set.
    "DefaultProfile": None,
    # Expose the raw EC peek/poke (`msi-control raw`).  Off by default:
    # an unvalidated EC byte is the one way this program can hurt you.
    "AllowRaw": False,
    # Allow the graphics-mode (MUX) switch.  Off by default for a different
    # reason than AllowRaw: the switch *is* validated, but it changes what the
    # firmware does at the next POST, and on a model whose MUX has not been
    # reverse engineered that can leave the machine with no display at all.
    # Requiring an edit here makes it a deliberate act, never a stray click.
    "AllowMuxSwitch": False,
    # Allow Intel voltage offsets (undervolting) through the OC mailbox.
    # Off by default for a third reason: the offsets are validated and
    # volatile (a reboot clears them), but too deep an offset freezes the
    # machine *now*, and the BIOS unlock it depends on (Overclocking Lock /
    # CFG Lock / Undervolt Protection off) is a setting most owners should
    # only change on purpose.
    "AllowUndervolt": False,
    # Group allowed to talk to the daemon socket.  "wheel" = admin group,
    # so socket access grants nothing its holder could not already get.
    "SocketGroup": "wheel",
    # Re-apply state after resume from suspend (firmware sometimes resets
    # the EC on S3).
    "ReapplyOnResume": True,
}


# --------------------------------------------------------------------------
# Validation: the daemon never trusts a client, and the GUI is a client.
# --------------------------------------------------------------------------

class ValidationError(ValueError):
    """A client-supplied value was rejected.  Message is safe to echo back."""


def check_profile_name(name) -> str:
    if not isinstance(name, str) or not PROFILE_NAME_RE.match(name):
        raise ValidationError(
            "invalid profile name (want 1-32 chars of [A-Za-z0-9_-])")
    return name


def check_choice(value, choices, what: str):
    if value not in choices:
        raise ValidationError(
            f"invalid {what}: {value!r} (want one of {sorted(choices)})")
    return value


def check_int(value, lo: int, hi: int, what: str) -> int:
    # bool is an int in Python, and "true" must never become speed 1.  The
    # parenthesised float clause accepts 5.0 (an honest integer that arrived
    # as a JSON number) but refuses 5.5.
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or (isinstance(value, float) and value != int(value)):
        raise ValidationError(f"invalid {what}: not an integer")
    value = int(value)
    if not (lo <= value <= hi):
        raise ValidationError(f"invalid {what}: {value} (want {lo}..{hi})")
    return value


def _published(name: str, fallback):
    """A model-published module global, or `fallback` if not published yet.

    The active model is selected at *import*, at the very bottom of this file,
    so for the short window while a model file is being parsed the published
    names (`CHARGE_MIN`, `N_TEMPS`, …) do not exist.  The model loader passes
    its own values explicitly in that window; this helper is only the belt to
    that brace, so nothing here can ever raise `NameError`.
    """
    return globals().get(name, fallback)


def check_charge_end(value, lo: int | None = None, hi: int | None = None) -> int:
    lo = _published("CHARGE_MIN", CHARGE_MIN_DEFAULT) if lo is None else lo
    hi = _published("CHARGE_MAX", CHARGE_MAX_DEFAULT) if hi is None else hi
    return check_int(value, lo, hi, "charge limit")


def check_mux_mode(value) -> str:
    return check_choice(value, MUX_MODES, "graphics mode")


def check_curve(temps, speeds, n_temps: int | None = None,
                n_speeds: int | None = None):
    """Validate one fan curve.

    Rules the EC requires (and a wrong curve is the one setting that can
    cook the machine, so this is deliberately strict):
      * exactly `n_temps` temperature thresholds, strictly increasing,
        inside TEMP_MIN..MAX
      * exactly `n_speeds` fan speeds, non-decreasing, inside SPEED_MIN..MAX

    The shape comes from the model (`ec.curve`), not from this function: 6+7
    is the GS66's shape, and hard-coding it is how a model with a different
    fan curve would silently be rejected.  The defaults are the active
    model's, which is what every caller other than the model loader wants.
    """
    n_temps = _published("N_TEMPS", N_TEMPS_DEFAULT) if n_temps is None else n_temps
    n_speeds = _published("N_SPEEDS", N_SPEEDS_DEFAULT) if n_speeds is None else n_speeds
    if not isinstance(temps, list) or not isinstance(speeds, list):
        raise ValidationError("curve must be {temps:[...], speeds:[...]}")
    if len(temps) != n_temps:
        raise ValidationError(
            f"want {n_temps} temperature points, got {len(temps)}")
    if len(speeds) != n_speeds:
        raise ValidationError(f"want {n_speeds} fan speeds, got {len(speeds)}")

    temps = [check_int(t, TEMP_MIN, TEMP_MAX, "curve temperature")
             for t in temps]
    speeds = [check_int(s, SPEED_MIN, SPEED_MAX, "curve fan speed")
              for s in speeds]

    for a, b in zip(temps, temps[1:]):
        if b <= a:
            raise ValidationError("curve temperatures must strictly increase")
    for a, b in zip(speeds, speeds[1:]):
        if b < a:
            raise ValidationError("curve fan speeds must not decrease")

    return temps, speeds


def clean_profile(data: dict, n_temps: int | None = None,
                  n_speeds: int | None = None,
                  charge_min: int | None = None,
                  charge_max: int | None = None) -> dict:
    """Keep only the known keys of a profile, validated.

    Used for a *stored* profile (untrusted input the next boot replays into
    the EC) and for a model's built-in profiles at load time: one function,
    so a built-in can never be shaped unlike a saved one.  `charge_end` is
    optional on purpose; see the note above BUILTIN_PROFILES.

    The bound arguments exist for the model loader, which parses profiles
    before the model's own bounds have been published; every other caller
    omits them and gets the active model's.
    """
    if not isinstance(data, dict):
        raise ValidationError("profile must be an object")
    out = {}
    if data.get("shift") is not None:
        out["shift"] = str(data["shift"])
    if data.get("fan") is not None:
        out["fan"] = str(data["fan"])
    if data.get("cooler_boost") is not None:
        out["cooler_boost"] = bool(data["cooler_boost"])
    if data.get("charge_end") is not None:
        out["charge_end"] = check_charge_end(data["charge_end"],
                                             charge_min, charge_max)
    if data.get("curve") is not None:
        curve = data["curve"]
        if not isinstance(curve, dict):
            raise ValidationError("curve must be an object")
        out["curve"] = {}
        for which in ("cpu", "gpu"):
            spec = curve.get(which)
            if spec is None:
                continue
            if not isinstance(spec, dict):
                raise ValidationError(f"curve.{which} must be an object")
            t, s = check_curve(spec.get("temps"), spec.get("speeds"),
                               n_temps, n_speeds)
            out["curve"][which] = {"temps": t, "speeds": s}
    # The two CPU-side optional keys, same rule as charge_end: absent means
    # "leave it alone".  freq_khz only gets a sanity bound here (the daemon
    # clamps it to what this CPU reports at apply time); undervolt keeps
    # only the planes it names, so a profile cannot zero an offset another
    # profile set.
    if data.get("freq_khz") is not None:
        out["freq_khz"] = check_int(data["freq_khz"], 100_000, 20_000_000,
                                    "frequency cap")
    if data.get("undervolt") is not None:
        uv = data["undervolt"]
        if not isinstance(uv, dict):
            raise ValidationError("undervolt must be an object "
                                  '{plane: millivolts}')
        out["undervolt"] = check_uv_values(uv, fill=False)
    if not out:
        raise ValidationError("profile has no settings")
    return out


def selftest_markdown(st: dict, results: list) -> str:
    """A paste-ready hardware report: what machine, what passed, what not.

    Deliberately markdown (a PR body), deliberately free of anything the
    user might not want public: no hostname, no serial, no paths that name
    a home directory.  The results arrive with section/name/ok/detail, and
    a check detail may be empty, in which case the checkbox is the whole
    line.
    """
    model = st.get("model") or {}
    driver = st.get("driver") or {}
    lines = [
        "## Hardware self-test report",
        "",
        f"- Machine: {model.get('name', 'unknown')} "
        f"(`{model.get('id', 'unknown')}`, status {model.get('status', 'unknown')})",
        f"- EC firmware: `{driver.get('fw') or 'unreadable'}`",
    ]
    features = model.get("features") or {}
    if features:
        on = [k for k, v in sorted(features.items()) if v]
        lines.append(f"- Features on: "
                     + (", ".join(f"`{k}`" for k in on) if on else "none"))
    lines.append("")
    section = None
    for r in results:
        if r.get("section") != section:
            section = r.get("section")
            lines.append(f"### {section}")
            lines.append("")
        mark = "x" if r.get("ok") else " "
        detail = f": {r['detail']}" if r.get("detail") else ""
        lines.append(f"- [{mark}] {r.get('name', '?')}{detail}")
    if results:
        lines.append("")
        passed = sum(1 for r in results if r.get("ok"))
        lines.append(f"**{passed}/{len(results)} checks passed.**")
    lines.append("")
    lines.append("Generated by `msi-control selftest`; every check is "
                 "reversible and the original settings were restored.")
    return "\n".join(lines)


def curve_speed_at(temps, speeds, temp: float) -> int:
    """Effective fan speed the EC will choose for `temp` on this curve."""
    speed = speeds[0]
    for threshold, level in zip(temps, speeds[1:]):
        if temp > threshold:
            speed = level
    return speed


# --------------------------------------------------------------------------
# Wire protocol: one JSON object per line, one request per connection.
# --------------------------------------------------------------------------

class ProtocolError(RuntimeError):
    pass


def send_cmd(cmd: dict, timeout: float = 5.0) -> dict:
    """Talk to msi-controld.  Returns the response dict; raises on transport error."""
    payload = (json.dumps(cmd) + "\n").encode("utf-8")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(sock_path())
        s.sendall(payload)
        with s.makefile("r", encoding="utf-8") as fh:
            line = fh.readline()
    if not line:
        raise ProtocolError("daemon closed the connection without answering")
    try:
        resp = json.loads(line)
    except json.JSONDecodeError as e:
        raise ProtocolError(f"daemon sent a bad response: {e}") from e
    if not isinstance(resp, dict):
        raise ProtocolError("daemon response is not an object")
    return resp


def call(cmd: dict, timeout: float = 5.0) -> dict:
    """Like send_cmd, but raises ProtocolError on ok:false too."""
    resp = send_cmd(cmd, timeout=timeout)
    if not resp.get("ok"):
        raise ProtocolError(resp.get("error", "unknown daemon error"))
    return resp.get("data", {})


def daemon_available() -> bool:
    try:
        send_cmd({"cmd": "ping"}, timeout=1.0)
        return True
    except (OSError, ProtocolError):
        return False


# --------------------------------------------------------------------------
# Local (unprivileged) reads: enough for a degraded `status` without the
# daemon.  Anything that needs an EC *write* (RPM tach, fan curve) is only
# reachable through the daemon.
# --------------------------------------------------------------------------

def _read(path: str):
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read().strip()


def _read_opt(path: str):
    try:
        return _read(path)
    except OSError:
        return None


def _read_int(path: str):
    text = _read_opt(path)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def find_battery() -> str | None:
    """BAT0/BAT1/…: this machine uses BAT1, others use BAT0."""
    bats = sorted(glob.glob(os.path.join(power_dir(), "BAT*")))
    return bats[0] if bats else None


def _lines(text) -> list:
    if not text:
        return []
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def local_status(mux: bool = True) -> dict:
    """Best-effort state straight from sysfs: no daemon, no root.

    Missing pieces (RPM, fan curve) come back as None so the UI can say
    "daemon offline" instead of printing a wrong number.  `mux=False` skips
    the graphics block: the daemon computes that itself from the EC and would
    otherwise pay for the PCI scan twice on every poll.
    """
    ec = msi_ec_dir()
    bat = find_battery()

    shift_avail = _lines(_read_opt(os.path.join(ec, "available_shift_modes")))
    fan_avail = _lines(_read_opt(os.path.join(ec, "available_fan_modes")))

    state = {
        "driver": {
            "present": os.path.isdir(ec),
            "debug": os.path.isdir(os.path.join(ec, "debug")),
            "fw": _read_opt(os.path.join(ec, "fw_version")),
            "fw_date": _read_opt(os.path.join(ec, "fw_release_date")),
        },
        "shift": {
            "current": _read_opt(os.path.join(ec, "shift_mode")),
            "available": shift_avail,
        },
        "fan": {
            "current": _read_opt(os.path.join(ec, "fan_mode")),
            "available": fan_avail,
        },
        "cooler_boost": _read_opt(os.path.join(ec, "cooler_boost")),
        "webcam": _read_opt(os.path.join(ec, "webcam")),
        "webcam_block": _read_opt(os.path.join(ec, "webcam_block")),
        "fn_key": _read_opt(os.path.join(ec, "fn_key")),
        "win_key": _read_opt(os.path.join(ec, "win_key")),
        "super_battery": _read_opt(os.path.join(ec, "super_battery")),
        "cpu": {
            "temp": _read_int(os.path.join(ec, "cpu", "realtime_temperature")),
            "fan_pct": _read_int(os.path.join(ec, "cpu", "realtime_fan_speed")),
            "rpm": None,
        },
        "gpu": {
            "temp": _read_int(os.path.join(ec, "gpu", "realtime_temperature")),
            "fan_pct": _read_int(os.path.join(ec, "gpu", "realtime_fan_speed")),
            "rpm": None,
        },
        "battery": _battery_status(bat),
        "graphics": local_graphics() if mux else None,
        "model": MODEL.summary(),
        # Machine-wide readings (CPU speed, GPU speed, memory) are plain
        # kernel interfaces, so the daemon-down view carries them too and
        # the Dashboard loses nothing but the EC-backed numbers.
        "sys": system_facts(),
        "curve": None,          # needs an EC write (tach/ec_get) → daemon only
        "partial": True,        # tells the UI this view is degraded
    }
    return state


def _battery_status(bat: str | None) -> dict | None:
    if not bat:
        return None
    pct = _read_int(os.path.join(bat, "capacity"))

    def attr(name: str) -> int | None:
        return _read_int(os.path.join(bat, name))

    # Two spellings of the same facts exist: `energy_*` in µWh and
    # `charge_*` in µAh.  This project's own reference laptop publishes
    # only the charge_* pair, so a reader that looked at energy_*
    # alone reported no health at all on real hardware while the test
    # fixture (energy_*) stayed green.  A wear ratio is unit-independent,
    # so the front-ends get the first pair that exists as `now`/`full`/
    # `full_design`, and the raw pairs stay in the payload for consumers
    # that care which unit their firmware speaks.
    energy_now = attr("energy_now")
    energy_full = attr("energy_full")
    energy_full_design = attr("energy_full_design")
    charge_now = attr("charge_now")
    charge_full = attr("charge_full")
    charge_full_design = attr("charge_full_design")

    def first(*vals) -> int | None:
        return next((v for v in vals if v is not None), None)

    return {
        "name": os.path.basename(bat),
        "present": _read_opt(os.path.join(bat, "present")) not in (None, "0"),
        "status": _read_opt(os.path.join(bat, "status")),
        "pct": pct,
        "energy_now": energy_now,
        "energy_full": energy_full,
        "energy_full_design": energy_full_design,
        "charge_now": charge_now,
        "charge_full": charge_full,
        "charge_full_design": charge_full_design,
        "now": first(energy_now, charge_now),
        "full": first(energy_full, charge_full),
        "full_design": first(energy_full_design, charge_full_design),
        "cycle_count": attr("cycle_count"),
        "charge_start": _read_int(os.path.join(bat, "charge_control_start_threshold")),
        "charge_end": _read_int(os.path.join(bat, "charge_control_end_threshold")),
        "ac_online": _ac_online(),
    }


def _ac_online():
    for adp in sorted(glob.glob(os.path.join(power_dir(), "ADP*"))) + \
               sorted(glob.glob(os.path.join(power_dir(), "AC*"))):
        val = _read_opt(os.path.join(adp, "online"))
        if val is not None:
            return val == "1"
    return None


# --------------------------------------------------------------------------
# Graphics mode (MUX): reading it without root
#
# The daemon reads the EC state bit with ec_read (two sysfs ops).  A client
# without the daemon cannot: msi-ec's debug/ec_get needs the address written
# to it first, and that write is root-only.  So the unprivileged view is built
# from the two sources that *are* world-readable: the UEFI variable and which
# PCI display controllers exist, and the EC bit is reported as unknown rather
# than guessed.  Deliberately NOT read here: debug/ec_dump, which is also
# world-readable but costs ~120 ms because the driver walks all 256 registers
# to build it.  That is far too expensive for a 1.5 s poll.
# --------------------------------------------------------------------------

def efivars_dir() -> str:
    return os.path.join(sysfs_root(), "firmware", "efi", "efivars")


def mux_var_path() -> str:
    return os.path.join(efivars_dir(), MUX_VAR_BASENAME)


def ec_dump_path() -> str:
    return os.path.join(msi_ec_dir(), "debug", "ec_dump")


_EC_DUMP_ROW = re.compile(r"^\|\s*0x([0-9a-f])_\s*\|(.*)\|$")
_EC_DUMP_BYTE = re.compile(r"\b([0-9a-f]{2})\b")


def parse_ec_dump(text: str) -> dict:
    """The driver's `debug/ec_dump` as `{address: byte}`.

    It is a formatted table (`| 0x2_ | xx xx … |`), so addresses come from the
    row label and never from counting bytes across the whole file; a header
    line or a width change then shifts nothing.
    """
    out = {}
    for line in (text or "").splitlines():
        m = _EC_DUMP_ROW.match(line.strip())
        if not m:
            continue
        base = int(m.group(1), 16) << 4
        for i, byte in enumerate(_EC_DUMP_BYTE.findall(m.group(2))):
            if base + i <= 0xFF:
                out[base + i] = int(byte, 16)
    return out


def read_ec_dump() -> dict | None:
    try:
        with open(ec_dump_path(), "r", encoding="utf-8", errors="replace") as fh:
            return parse_ec_dump(fh.read())
    except OSError:
        return None


def mux_from_ec_byte(val) -> str | None:
    """Mode the EC state bit claims, or None when it could not be read."""
    if val is None:
        return None
    return MUX_DISCRETE if val & MUX_EC_MASK else MUX_HYBRID


def parse_mux_var(raw) -> tuple:
    """`(attributes, payload)` from the raw bytes of the efivarfs file."""
    if not raw or len(raw) <= MUX_VAR_SKIP:
        return None, b""
    return int.from_bytes(raw[:MUX_VAR_SKIP], "little"), raw[MUX_VAR_SKIP:]


def mux_var_gpu_byte(raw) -> int | None:
    """Data byte 5 of the variable, or None when it is absent or short.

    Byte 5 is the three-mode request/status byte; the name is deliberately
    neutral so callers that only want to *check* the marker do not have to
    first pretend a mode lives there.
    """
    _attrs, data = parse_mux_var(raw)
    if len(data) <= MUX_VAR_GPU_BYTE:
        return None
    return data[MUX_VAR_GPU_BYTE]


def mux_var_three_mode(raw) -> bool:
    """Does this firmware speak the three-mode (MSI Center) protocol?

    The firmware sets bit 4 of data byte 5 itself, so this is a question the
    variable answers about its own layout, not a convention we impose.
    """
    gpu = mux_var_gpu_byte(raw)
    return gpu is not None and bool(gpu & MUX_VAR_THREE_MODE)


def mux_from_var(raw) -> str | None:
    """Mode the UEFI variable requests, or None when it names none we can read.

    Only the three-mode layout is readable: data byte 5, bits 0-1, behind
    the firmware's own marker bit.  Without the marker the variable names no
    request this program understands.  Byte 1 is *not* read as a mode: it
    means "discrete requested" on exactly one known firmware family (the
    MSI Alpha 17's EC 17KKIMS1) and demonstrably means nothing of the sort on
    the 16V1EMS1, where the firmware itself writes 0x01 there at every POST
    while the BIOS is set to hybrid.  Guessing it anyway showed this machine
    a permanent phantom "reboot to go discrete" that no reboot could ever
    clear.  `requested` falls back to the EC bit and the running mode.
    """
    gpu = mux_var_gpu_byte(raw)
    if gpu is None or not gpu & MUX_VAR_THREE_MODE:
        return None
    # Integrated (code 2) is a real third mode this program does not model;
    # None says "cannot say" rather than silently calling it hybrid.
    return {0: MUX_HYBRID, 1: MUX_DISCRETE}.get(gpu & MUX_VAR_REQ_MASK)


def mux_applied_from_var(raw) -> str | None:
    """Mode the firmware applied at the last boot (three-mode bits 2-3)."""
    gpu = mux_var_gpu_byte(raw)
    if gpu is None or not gpu & MUX_VAR_THREE_MODE:
        return None
    applied = (gpu & MUX_VAR_APPLIED_MASK) >> MUX_VAR_APPLIED_SHIFT
    return {0: MUX_HYBRID, 1: MUX_DISCRETE}.get(applied)


def mux_caps_from_var(raw) -> dict:
    """What the variable says this firmware can do (three-mode only).

    Returns `{"discrete": bool, "integrated": bool}` or Nones when the
    firmware does not name its caps.  The polarity of bit 6 is inverted on
    purpose (a SET bit means discrete is NOT supported), matching the
    variable's own layout rather than the intuition of the reader.
    """
    gpu = mux_var_gpu_byte(raw)
    if gpu is None or not gpu & MUX_VAR_THREE_MODE:
        return {"discrete": None, "integrated": None}
    return {"discrete": not (gpu & MUX_VAR_NO_DISCRETE),
            "integrated": bool(gpu & MUX_VAR_INTEGRATED)}


def igpu_present() -> bool | None:
    """Is an Intel PCI display controller present?  None if we cannot tell.

    In discrete mode the firmware powers the iGPU down, so its *absence* is
    the one observation of what the running machine is actually doing, as
    opposed to what the EC and the UEFI variable say it should do.
    """
    root = os.path.join(sysfs_root(), "bus", "pci", "devices")
    try:
        names = os.listdir(root)
    except OSError:
        return None
    for name in names:
        if _read_opt(os.path.join(root, name, "vendor")) != "0x8086":
            continue
        klass = _read_opt(os.path.join(root, name, "class")) or ""
        if klass.startswith("0x03"):        # 0x03xxxx = display controller
            return True
    return False


def local_graphics() -> dict:
    """Best-effort graphics-mode view without the daemon.

    Everything here is world-readable, so the CLI's degraded view and the GUI
    with the daemon down can still state the mode instead of showing a dash.
    `ec_bit` is None because reading one EC register needs root.
    """
    raw = None
    try:
        with open(mux_var_path(), "rb") as fh:
            raw = fh.read()
    except OSError:
        pass
    igpu = igpu_present()
    var_mode = mux_from_var(raw)
    effective = None
    if igpu is not None:
        effective = MUX_HYBRID if igpu else MUX_DISCRETE
    requested = var_mode if var_mode is not None else effective
    return {
        "supported": raw is not None or igpu is not None,
        # Whether *this model* is known to have a working switch at all.
        # `supported` above is about what this machine exposes; this one is
        # about whether anybody has established it works here, and a card
        # that greys a control out has to say which of the two it means.
        "model_supports": MODEL.feature("mux"),
        "enabled": False,           # only the daemon knows the config
        "effective": effective,
        "requested": requested,
        "reboot_required": bool(effective and requested
                                and effective != requested),
        "ec_bit": None,
        "ec_mode": None,
        "var_mode": var_mode,
        "var_three_mode": mux_var_three_mode(raw),
        "var_applied": mux_applied_from_var(raw),
        "caps": mux_caps_from_var(raw),
        "var_present": raw is not None,
        "var_path": mux_var_path(),
        "igpu_present": igpu,
        "backup": None,
    }


# --------------------------------------------------------------------------
# CPU frequency: the cpufreq sysfs interface, world-readable, root-writable
#
# intel_pstate gives every logical CPU its own policy directory
# (/sys/devices/system/cpu/cpufreq/policy*), which is why a "set the max
# speed" toggle is 16 reads and 16 writes on this machine.  The values are
# kilohertz (4000000 = 4 GHz), and the kernel clamps anything outside
# cpuinfo_min..cpuinfo_max; changing them is reversible and never survives
# a reboot, so this needs no config gate: it is a setting, not a risk.
# --------------------------------------------------------------------------

def cpufreq_policies() -> list:
    """The policy directories, sorted, [] when cpufreq is absent."""
    root = cpufreq_dir()
    try:
        subs = [d for d in os.listdir(root)
                if d.startswith("policy")
                and os.path.isfile(os.path.join(root, d, "scaling_max_freq"))]
    except OSError:
        return []
    def _num(name: str) -> int:
        try:
            return int(name[len("policy"):])
        except ValueError:
            return 1 << 30
    return sorted(subs, key=_num)


def _khz(path: str) -> int | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def read_khz(path: str) -> int | None:
    """One cpufreq sysfs value in kHz, or None when it cannot be read.

    Public because the daemon writes-and-reads-back every policy file; the
    write side stays in the daemon, the read side is core so it exactly
    matches what `cpufreq_facts` does.
    """
    return _khz(path)


def _turbo_disabled():
    """Is Turbo Boost off kernel-side? None when no knob is published.

    The two spellings have opposite polarity: intel_pstate's `no_turbo`
    is 1 when turbo is off, acpi-cpufreq's global `boost` is 0 when it
    is. Naming this state matters because a disabled turbo lowers
    cpuinfo_max_freq itself (to the CPU's max non-turbo ratio), so the
    machine reads as "capped at 2.30 GHz" when no cap was ever set;
    tuned's powersave profile does exactly that, and the front-ends
    must say so rather than let their own honest number take the blame.
    """
    root = sysfs_root()
    v = _khz(os.path.join(root, "devices", "system", "cpu",
                          "intel_pstate", "no_turbo"))
    if v is not None:
        return v == 1
    v = _khz(os.path.join(root, "devices", "system", "cpu",
                          "cpufreq", "boost"))
    if v is not None:
        return v == 0
    return None


def cpufreq_facts() -> dict:
    """What the CPU frequency page and `msi-control freq` need.

    Every value comes from the kernel, so nothing here is guessed: with no
    cpufreq (desktop tuning absent, weird BIOS) `present` is false and the
    callers refuse rather than invent numbers.
    """
    root = cpufreq_dir()
    pols = cpufreq_policies()
    if not pols:
        return {"present": False, "policies": 0}
    cpuinfo_max = _khz(os.path.join(root, pols[0], "cpuinfo_max_freq"))
    cpuinfo_min = _khz(os.path.join(root, pols[0], "cpuinfo_min_freq"))
    maxes, mins, curs = [], [], []
    for d in pols:
        maxes.append(_khz(os.path.join(root, d, "scaling_max_freq")))
        mins.append(_khz(os.path.join(root, d, "scaling_min_freq")))
        curs.append(_khz(os.path.join(root, d, "scaling_cur_freq")))
    uniq_max = sorted({v for v in maxes if v is not None})
    return {
        "present": True,
        "policies": len(pols),
        "cpuinfo_min_khz": cpuinfo_min,
        "cpuinfo_max_khz": cpuinfo_max,
        "max_khz": uniq_max[0] if len(uniq_max) == 1 else None,
        "max_khz_list": maxes,
        "min_khz": mins[0] if mins and all(v == mins[0] for v in mins)
                   else None,
        "min_khz_list": mins,
        "cur_khz_list": curs,
        "turbo_disabled": _turbo_disabled(),
    }


def check_freq_khz(value, cpuinfo_min: int, cpuinfo_max: int, what: str) -> int:
    """A frequency in kHz, clamped to what this CPU is capable of."""
    return check_int(value, cpuinfo_min, cpuinfo_max, what)


def khz_to_ghz(khz) -> str:
    """4100000 -> "4.10"; a display-only formatting, never parsed back."""
    if khz is None:
        return "?"
    return f"{khz / 1_000_000:.2f}"


# --------------------------------------------------------------------------
# System facts: memory, GPU clock, and the CPU speed it is actually running
#
# The dashboard wants more than the EC can say: how fast the CPU runs right
# now (not just its cap), what the GPU is doing, and how much memory is in
# use.  All three are plain kernel interfaces, world-readable, so they cost
# no EC transfer, no privileges and no daemon: the offline view reports the
# same numbers the daemon does.
#
# The honesty rule travels with the rest of the program: a driver that
# publishes nothing reads as None and the UI says "no reading".  The NVIDIA
# proprietary driver exposes no clock in sysfs at all, so on the reference
# laptop the dGPU has no number and the Intel iGPU (i915's gt_act_freq_mhz)
# is the one that answers.
# --------------------------------------------------------------------------

def meminfo_path() -> str:
    """`/proc/meminfo`; MSI_MEMINFO redirects it so the tests can fake it."""
    return os.environ.get("MSI_MEMINFO", "/proc/meminfo")


def read_meminfo(path: str | None = None) -> dict:
    """The meminfo fields this program cares about, as `{name: KiB}`."""
    out = {}
    try:
        with open(path or meminfo_path(), "r", encoding="utf-8",
                  errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":"):
                    try:
                        out[parts[0][:-1]] = int(parts[1])
                    except ValueError:
                        pass
    except OSError:
        return {}
    return out


def memory_facts() -> dict | None:
    """Memory in use, from the kernel's own accounting.

    `MemAvailable`, not `MemFree`: caches and reclaimable slab are "free"
    to the kernel but not to MemFree, and reporting MemFree would make a
    healthy machine look starved.  None when meminfo is unreadable.
    """
    info = read_meminfo()
    total, avail = info.get("MemTotal"), info.get("MemAvailable")
    if not total or avail is None:
        return None
    used = max(0, total - avail)
    return {"total_kib": total, "available_kib": avail, "used_kib": used,
            "used_pct": round(used * 100.0 / total, 1)}


def drm_dir() -> str:
    return os.path.join(sysfs_root(), "class", "drm")


def _drm_cards() -> list:
    """`(card_dir, device_dir, driver)` for every DRM card, sorted by name.

    `card1-HDMI-A-1` style entries are connectors, not cards, so anything
    with a dot after the card name is skipped.
    """
    root = drm_dir()
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    cards = []
    for name in names:
        if not name.startswith("card") or "." in name:
            continue
        card_dir = os.path.join(root, name)
        device_dir = os.path.join(card_dir, "device")
        if not os.path.isdir(card_dir):
            continue
        try:
            driver = os.path.basename(os.readlink(
                os.path.join(device_dir, "driver")))
        except OSError:
            driver = ""
        cards.append((card_dir, device_dir, driver))
    return cards


def _gpu_clock_of(card_dir: str, device_dir: str, driver: str) -> tuple:
    """`(mhz, source_label)` one card publishes, or `(None, label)`.

    i915 carries the two readings on the card directory itself; gt_act is
    what the GPU runs at and gt_cur is what it was asked for, so the
    actual one wins.  amdgpu's pp_dpm_sclk lists every level with the
    current one starred; it is root-readable on some kernels and not on
    others, which the caller reports as "no reading" rather than an
    error.  Drivers with no clock attribute at all (nouveau, nvidia) get
    a label and no number.
    """
    if driver == "i915":
        for attr, what in (("gt_act_freq_mhz", "Intel iGPU, actual"),
                          ("gt_cur_freq_mhz", "Intel iGPU, requested")):
            v = _read_int(os.path.join(card_dir, attr))
            if v is not None:
                return v, what
        return None, "Intel iGPU"
    if driver == "amdgpu":
        text = _read_opt(os.path.join(device_dir, "pp_dpm_sclk"))
        if text:
            for line in text.splitlines():
                if "*" not in line:
                    continue
                m = re.search(r"(\d+)\s*M", line, re.IGNORECASE)
                if m:
                    return int(m.group(1)), "AMD GPU"
        return None, "AMD GPU"
    return None, driver or None


def gpu_clock() -> dict | None:
    """The most informative GPU clock the kernel publishes, or None.

    A discrete card wins the moment one publishes a clock, because on an
    MSI laptop it is the chip the user bought; the iGPU is the fallback
    that at least always answers on a hybrid machine.
    """
    igpu = None
    for card_dir, device_dir, driver in _drm_cards():
        mhz, label = _gpu_clock_of(card_dir, device_dir, driver)
        if mhz is None:
            continue
        if driver != "i915":
            return {"mhz": mhz, "source": label}
        if igpu is None:
            igpu = {"mhz": mhz, "source": label}
    return igpu


# --------------------------------------------------------------------------
# The NVIDIA proprietary GPU: NVML, loaded only by the front-ends
#
# The proprietary driver publishes no clock anywhere under /sys, so on the
# most common MSI laptop configuration (Intel + NVIDIA) the one remaining
# honest source for the dGPU's clock is NVML, the vendor's management
# library.  ctypes keeps that stdlib-only with no subprocess, but it is
# still a vendor library, and the daemon's standing rule is that it talks
# to the kernel and nothing else: so the probe lives in the core for the
# unprivileged front-ends to call, and the daemon's own status payload
# stays kernel-only.  A missing library, a missing driver, a locked-down
# NVML: every failure is "no reading", never an error.
# --------------------------------------------------------------------------

NVML_LIBS = ("libnvidia-ml.so.1", "libnvidia-ml.so")
NVML_SUCCESS = 0
NVML_CLOCK_GRAPHICS = 0          # nvmlClockType_t: the graphics/SM clock

# Module cache for the library handle: None = not looked for yet,
# False = absent (do not retry a failed dlopen on every 1.5 s poll).
_nvml_lib = None


def _nvml_load():
    """libnvidia-ml if the driver's userland is installed, else None.

    `MSI_NO_NVML` takes the vendor library out of the picture entirely:
    a test or a user who wants the kernel's answer only (or a machine
    where NVML misbehaves) gets "no reading" deterministically instead
    of a probe whose result depends on the host's GPU stack.
    """
    global _nvml_lib
    if _nvml_lib is not None:
        return _nvml_lib or None
    if os.environ.get("MSI_NO_NVML"):
        _nvml_lib = False
        return None
    import ctypes                                   # stdlib, loaded lazily
    for name in NVML_LIBS:
        try:
            _nvml_lib = ctypes.CDLL(name)
            return _nvml_lib
        except OSError:
            continue
    _nvml_lib = False
    return None


def nvml_gpu_clock() -> dict | None:
    """The NVIDIA dGPU's clock (and utilization) through NVML, or None.

    Stateless on purpose: init, one device, clock, utilization, shutdown,
    so a driver reload between polls can never leave a stale handle in
    this process.  The utilization struct's first field is the GPU busy
    percentage, which is all this program wants from it.
    """
    lib = _nvml_load()
    if lib is None:
        return None
    import ctypes

    class _Util(ctypes.Structure):
        # nvmlUtilization_t: only `gpu` (the first field) is read, so a
        # driver that fills fewer fields than the struct declares is
        # harmless here.
        _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint),
                    ("enc", ctypes.c_uint), ("dec", ctypes.c_uint)]

    def ok(rc) -> bool:
        return rc == NVML_SUCCESS

    try:
        if not ok(lib.nvmlInit_v2()):
            return None
        try:
            dev = ctypes.c_void_p()
            handle = getattr(lib, "nvmlDeviceGetHandleByIndex_v2", None)
            if handle is None or \
                    not ok(handle(0, ctypes.byref(dev))):
                return None
            mhz = ctypes.c_uint()
            if not ok(lib.nvmlDeviceGetClockInfo(dev, NVML_CLOCK_GRAPHICS,
                                                ctypes.byref(mhz))):
                return None
            out = {"mhz": mhz.value, "source": "NVIDIA GPU (NVML)",
                   "util_pct": None}
            util = _Util()
            if ok(lib.nvmlDeviceGetUtilizationRates(dev, ctypes.byref(util))):
                out["util_pct"] = util.gpu
            return out
        finally:
            try:
                lib.nvmlShutdown()
            except Exception:                       # noqa: BLE001
                pass
    except Exception:                               # noqa: BLE001
        # Any surprise inside a vendor library is a "no reading": the
        # front-end calling this has a kernel answer to fall back to.
        return None


def gpu_clock_with_nvml(payload_gpu=None, nvml=None) -> dict | None:
    """The GPU clock a front-end should show.

    `payload_gpu` is whatever the status payload carries (the kernel's
    own answer, which is None on NVIDIA machines).  NVML wins over it,
    because on a hybrid laptop the kernel's answer is the iGPU while
    NVML names the discrete card, which is the chip this app's audience
    bought; when NVML has nothing the kernel's answer stands, and when
    the payload has no block at all the local kernel walk runs.  `nvml`
    exists so the tests can hand in a fake probe.
    """
    probe = nvml if nvml is not None else nvml_gpu_clock
    got = probe() if probe is not None else None
    if isinstance(got, dict) and got.get("mhz"):
        return got
    if isinstance(payload_gpu, dict):
        return payload_gpu
    return gpu_clock()


# --------------------------------------------------------------------------
# CPU load and load average: /proc/stat deltas and /proc/loadavg
# --------------------------------------------------------------------------

def stat_path() -> str:
    """`/proc/stat`; MSI_STAT redirects it so the tests can fake it."""
    return os.environ.get("MSI_STAT", "/proc/stat")


def loadavg_path() -> str:
    """`/proc/loadavg`; MSI_LOADAVG redirects it for the tests."""
    return os.environ.get("MSI_LOADAVG", "/proc/loadavg")


def read_cpu_times() -> tuple | None:
    """`(idle, total)` from /proc/stat's aggregate cpu line, in jiffies.

    `idle` includes iowait, which the kernel's own accounting treats as
    idle time; `total` is every field, so the difference between two
    samples is exactly the time the machine spent anywhere, and
    (total - idle) is the busy part.
    """
    try:
        with open(stat_path(), "r", encoding="utf-8", errors="replace") as fh:
            first = fh.readline()
    except OSError:
        return None
    parts = first.split()
    if len(parts) < 5 or parts[0] != "cpu":
        return None
    try:
        vals = [int(x) for x in parts[1:]]
    except ValueError:
        return None
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)   # idle + iowait
    return idle, sum(vals)


def cpu_busy_pct(prev, cur) -> float | None:
    """Busy% between two `read_cpu_times()` samples, or None.

    None rather than 0 for a non-positive delta: two samples from the
    same instant (or a fake that does not move) say nothing about load,
    and "0% busy" is a real answer this must not invent.
    """
    if not prev or not cur:
        return None
    d_total = cur[1] - prev[1]
    d_idle = cur[0] - prev[0]
    if d_total <= 0:
        return None
    return round((d_total - d_idle) * 100.0 / d_total, 1)


def read_loadavg() -> float | None:
    """The 1-minute load average from /proc/loadavg, or None."""
    text = _read_opt(loadavg_path())
    if not text:
        return None
    try:
        return float(text.split()[0])
    except (IndexError, ValueError):
        return None


def system_facts() -> dict:
    """CPU speed, GPU speed, memory and load: the machine readings.

    The CPU's current frequency is the mean of the policies' own
    `scaling_cur_freq` readings, which is what a "how fast is it running"
    question means on a machine whose cores are allowed to disagree.
    The load average rides here too, with busy% deliberately absent:
    loadavg is one stateless kernel reading, while busy% is a delta only
    a process that stays alive between polls can compute, so the daemon
    adds that one itself and the offline view honestly has none.
    """
    freq = cpufreq_facts()
    cur = None
    if freq.get("present"):
        vals = [v for v in freq.get("cur_khz_list") or [] if v]
        if vals:
            cur = sum(vals) // len(vals)
    return {
        "cpu_cur_khz": cur,
        "cpuinfo_max_khz": freq.get("cpuinfo_max_khz"),
        "gpu": gpu_clock(),
        "mem": memory_facts(),
        "loadavg": read_loadavg(),
    }


# --------------------------------------------------------------------------
# Undervolting: Intel's OC mailbox, MSR 0x150 (the ThrottleStop interface)
#
# The protocol is the Leoyzen/ThrottleStop one documented end to end in
# mihic/linux-intel-undervolt (and reimplemented by georgewhewell/undervolt):
# a command write selects a "voltage plane", the next write carries the
# offset as an 11-bit two's-complement count of 1/1.024th mV at bits 21-31.
# Five planes exist: core, gpu (the iGPU), cache (the ring, which on these
# chips also clamps the core - Intel shares the FIVR rail), uncore and
# analogio.  Our clamp is 0..-300 mV: the reference tools start warning
# around -200 and no Comet Lake-H survives much past -300 if it is honest.
#
# Everything about this interface is naturally volatile: the firmware
# clears the offsets at boot AND at suspend, which is exactly the safety
# property a tester wants (a too-aggressive offset recovers with a reboot),
# and also why the GUI re-applies a saved set when *it* starts rather than
# persisting the values anywhere the firmware would keep.
#
# Locked machines: after the Plundervolt disclosure (CVE-2019-11157) the
# microcode ignores these writes, and most OEM BIOSes ship that way.  The
# MSI route is the Advanced BIOS OC menu: disable "Overclocking Lock",
# "CFG Lock" and "Undervolt Protection" (confirmed on a same-generation
# GP65 i7-10750H).  There is no way to read the lock; a write that does not
# read back is how the program reports it.
# --------------------------------------------------------------------------

# The mailbox, and the two command words: bits 40-43 carry the plane,
# bit 35 (0x1000000000) says "the next write is data", bit 63 says "read".
UV_MSR = 0x150
UV_CMD_WRITE = 0x8000001000000000
UV_CMD_READ = 0x8000000000000000
UV_PLANE_SHIFT = 40
UV_VALUE_SHIFT = 21
UV_VALUE_MASK = 0x7FF            # 11 bits, two's complement

# The planes, in the order ThrottleStop shows them.  cache and core share
# one rail on every FIVR chip this has been tried on, so an app that lets
# the user set both to different depths silently applies the *higher*
# voltage of the two; the hint text on the page says so instead of hiding it.
UV_PLANES = (("core", 0), ("gpu", 1), ("cache", 2),
             ("uncore", 3), ("analogio", 4))
UV_MIN_MV = -300
UV_MAX_MV = 0


def uv_encode(mv: int) -> int:
    """Millivolts (0 or negative) to the mailbox's 11-bit two's complement."""
    steps = int(round(mv * 1.024))
    if not -(1 << 10) <= steps <= 0:
        # check_uv_mv can never get here; the guard catches direct callers.
        raise ValidationError(
            f"voltage offset {mv} mV cannot be represented "
            f"(want {UV_MIN_MV}..{UV_MAX_MV})")
    # two's complement in 11 bits; Python's & on a negative int does exactly
    # that, and -175 mV -> 0xE9A00000 matches the values ThrottleStop shows.
    return (steps & UV_VALUE_MASK) << UV_VALUE_SHIFT


def uv_decode(raw: int) -> int:
    """Bits 21-31 of a mailbox read, back to whole millivolts."""
    steps = (raw >> UV_VALUE_SHIFT) & UV_VALUE_MASK
    if steps >= (1 << 10):
        steps -= 1 << 11                 # sign-extend the 11-bit field
    return int(round(steps / 1.024))


def check_uv_plane(plane) -> str:
    names = [name for name, _ in UV_PLANES]
    return check_choice(plane, names, "voltage plane")


def check_uv_mv(value) -> int:
    """One plane's offset in mV: 0, or negative, never below -300."""
    return check_int(value, UV_MIN_MV, UV_MAX_MV, "voltage offset")


def check_uv_values(values, fill: bool = True) -> dict:
    """A whole apply request: {plane: mV}, every plane optional.

    fill=True (the undervolt command's shape) writes all five planes, zeros
    included, because the mailbox has no "leave alone": not mentioning a
    plane is indistinguishable from clearing it, so clearing it is the
    honest default.  fill=False (a profile's shape) keeps only the planes
    the caller named, because a profile that sets core must not silently
    zero a cache offset it never mentioned.
    """
    if not isinstance(values, dict):
        raise ValidationError("voltage offsets must be an object "
                              '{plane: millivolts}')
    if not fill:
        out = {check_uv_plane(p): check_uv_mv(v) for p, v in values.items()}
        if not out:
            raise ValidationError("voltage offsets name no plane")
        return out
    out = {name: 0 for name, _ in UV_PLANES}
    for plane, mv in values.items():
        out[check_uv_plane(plane)] = check_uv_mv(mv)
    return out


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            user = json.load(fh)
        if isinstance(user, dict):
            cfg.update(user)
    except FileNotFoundError:
        pass
    except (OSError, json.JSONDecodeError):
        # A broken config must never stop the daemon from starting; the
        # defaults are safe.
        pass
    return cfg


# --------------------------------------------------------------------------
# Select this machine's model, and publish it
#
# This runs once, at import, because "which laptop am I on" cannot change
# while the process lives and deciding it lazily would let two callers
# disagree.  The module-level names below are the model's, which is why the
# daemon, the CLI and the GUI never have to ask a second time, and why a
# per-model register address is typed in exactly one place in the program,
# `models/<id>/model.json`.
#
# A model file that will not parse is *reported*, not raised: the machine it
# breaks for is almost never the machine of the person who wrote it, and the
# one who can fix it is the one reading `msi-control detect`.  The active
# model then falls back to the unsupported one, which is a working state.
# --------------------------------------------------------------------------

MODEL: Model

try:
    MODEL = select_model()
except ModelError as _e:                    # only MSI_MODEL=… can get here
    raise SystemExit(f"msi-control: {_e}") from None

# Fan-curve and tachometer registers of the active model.
CURVE_REGS = dict(MODEL.curve_regs)
N_TEMPS, N_SPEEDS = MODEL.n_temps, MODEL.n_speeds
RPM_REGS = dict(MODEL.rpm_regs)
RPM_NUMERATOR = MODEL.rpm_numerator

# Display-overdrive register of the active model, when it has a proven one.
OVERDRIVE_REGS = dict(MODEL.overdrive_regs) if MODEL.overdrive_regs else None

# Charge-threshold bounds.
CHARGE_MIN, CHARGE_MAX = MODEL.charge_min, MODEL.charge_max

# Built-in profiles.
BUILTIN_PROFILES = dict(MODEL.profiles)


def active_model() -> Model:
    return MODEL


def feature(name: str) -> bool:
    """Does the active model declare `name`?  See MODEL_FEATURES."""
    return MODEL.feature(name)


def model_supported() -> bool:
    return MODEL.supported


def model_errors() -> list:
    """Model files that failed to load, as human sentences."""
    _models, errors = load_models()
    return errors

