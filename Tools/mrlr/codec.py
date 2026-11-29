"""JSON codec for recipe format v0 (pure).

Decoding is strict: unknown keys, wrong types and a wrong format/version are
errors (FormatError, with a path to the offending field). Structural rules
(full state, references, topology) are checked separately by
``validate.check``; decoding only guarantees well-typed structures.
Encoding is canonical: same recipe -> same text, so files diff cleanly.
"""

from __future__ import annotations

import hashlib
import json
import math

from .model import (FORMAT, FORMAT_VERSION, Channel, Duration, Edge, EdgeOrigin,
                    Layer, LayerTarget, Node, Parent, Provenance, Recipe,
                    Setpoint, frozen_map)


class FormatError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# encode
# --------------------------------------------------------------------------- #


def _setpoint_obj(sp: Setpoint) -> dict:
    out = {}
    if sp.value is not None:
        out["value"] = sp.value
    if sp.state is not None:
        out["state"] = sp.state
    return out


def _vendor_obj(text: str):
    return json.loads(text)


def canonical_vendor(obj) -> str:
    """Opaque vendor data (a JSON object) -> the canonical JSON text stored in the model. Raises ValueError for
    anything else, or a non-finite number inside it."""
    if not isinstance(obj, dict):
        raise ValueError("vendor data must be a JSON object, got %s" % type(obj).__name__)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _edge_obj(e: Edge) -> dict:
    out = {"id": e.id, "from": e.from_node, "to": e.to_node,
           "terminate": {"duration_s": e.terminate.seconds},
           "profiles": dict(e.profiles)}
    # Optional keys only when set, so recipes without lineage encode exactly as before.
    if e.origin is not None:
        out["origin"] = {"recipe": e.origin.recipe, "fingerprint": e.origin.fingerprint,
                         "edge": e.origin.edge}
    if e.notes:
        out["notes"] = list(e.notes)
    if e.vendor is not None:
        out["vendor"] = _vendor_obj(e.vendor)
    return out


def recipe_to_obj(r: Recipe) -> dict:
    obj = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "name": r.name,
        "provenance": {
            "source_format": r.provenance.source_format,
            "source_name": r.provenance.source_name,
            "tool_tick_s": r.provenance.tool_tick_s,
            "assumptions": list(r.provenance.assumptions),
        },
        "channels": [
            {"id": c.id, "kind": c.kind, "unit": c.unit,
             "unit_provenance": c.unit_provenance, "analog": c.analog,
             "states": list(c.states)}
            for c in r.channels],
        "nodes": [
            {"id": n.id, "labels": list(n.labels),
             "setpoints": {k: _setpoint_obj(v) for k, v in n.setpoints.items()}}
            for n in r.nodes],
        "edges": [_edge_obj(e) for e in r.edges],
        "layers": [
            {"id": ly.id,
             "contributions": [{"node": n, "sign": s} for n, s in ly.contributions],
             "target": (None if ly.target is None else
                        {"thickness_nm": ly.target.thickness_nm,
                         "material": ly.target.material})}
            for ly in r.layers],
    }
    if r.parents:
        obj["parents"] = [{"recipe": p.recipe, "fingerprint": p.fingerprint, "role": p.role}
                          for p in r.parents]
    if r.vendor is not None:
        obj["vendor"] = _vendor_obj(r.vendor)
    return obj


def fingerprint(recipe: Recipe) -> str:
    """Content hash of what a run can reveal: the recipe minus its name and provenance."""
    obj = recipe_to_obj(recipe)
    # Lineage and vendor passthrough say where a recipe came from, not what it commands.
    for key in ("name", "provenance", "parents", "vendor"):
        obj.pop(key, None)
    for e in obj["edges"]:
        for key in ("origin", "notes", "vendor"):
            e.pop(key, None)
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def dumps(r: Recipe) -> str:
    return json.dumps(recipe_to_obj(r), indent=2, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- #
# decode
# --------------------------------------------------------------------------- #


def _keys(obj, path: str, required: tuple[str, ...],
          optional: tuple[str, ...] = ()) -> dict:
    if not isinstance(obj, dict):
        raise FormatError("%s: expected an object" % path)
    missing = [k for k in required if k not in obj]
    if missing:
        raise FormatError("%s: missing %s" % (path, ", ".join(missing)))
    extra = [k for k in obj if k not in required and k not in optional]
    if extra:
        raise FormatError("%s: unknown key(s) %s" % (path, ", ".join(extra)))
    return obj


def _str(v, path: str) -> str:
    if not isinstance(v, str):
        raise FormatError("%s: expected a string" % path)
    return v


def _num(v, path: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise FormatError("%s: expected a number" % path)
    if not math.isfinite(v):
        raise FormatError("%s: not finite" % path)
    return float(v)


def _bool(v, path: str) -> bool:
    if not isinstance(v, bool):
        raise FormatError("%s: expected true/false" % path)
    return v


def _list(v, path: str) -> list:
    if not isinstance(v, list):
        raise FormatError("%s: expected an array" % path)
    return v


def _strs(v, path: str) -> tuple[str, ...]:
    return tuple(_str(x, "%s[%d]" % (path, i)) for i, x in enumerate(_list(v, path)))


def _vendor(v, path: str) -> str:
    try:
        return canonical_vendor(v)
    except ValueError as exc:
        raise FormatError("%s: %s" % (path, exc)) from None


def _setpoint(obj, path: str) -> Setpoint:
    o = _keys(obj, path, (), ("value", "state"))
    return Setpoint(
        value=_num(o["value"], path + ".value") if "value" in o else None,
        state=_str(o["state"], path + ".state") if "state" in o else None)


def recipe_from_obj(obj) -> Recipe:
    o = _keys(obj, "$", ("format", "version", "name", "channels", "nodes",
                         "edges"), ("provenance", "layers", "parents", "vendor"))
    if o["format"] != FORMAT:
        raise FormatError("$.format: expected %r, got %r" % (FORMAT, o["format"]))
    if o["version"] != FORMAT_VERSION:
        raise FormatError("$.version: this tool reads version %d, got %r"
                          % (FORMAT_VERSION, o["version"]))

    p = _keys(o.get("provenance", {}), "$.provenance", (),
              ("source_format", "source_name", "tool_tick_s", "assumptions"))
    tick = p.get("tool_tick_s")
    provenance = Provenance(
        source_format=_str(p.get("source_format", ""), "$.provenance.source_format"),
        source_name=_str(p.get("source_name", ""), "$.provenance.source_name"),
        tool_tick_s=None if tick is None else _num(tick, "$.provenance.tool_tick_s"),
        assumptions=_strs(p.get("assumptions", []), "$.provenance.assumptions"))

    channels = []
    for i, c in enumerate(_list(o["channels"], "$.channels")):
        path = "$.channels[%d]" % i
        c = _keys(c, path, ("id", "kind", "unit", "analog", "states"),
                  ("unit_provenance",))
        channels.append(Channel(
            id=_str(c["id"], path + ".id"), kind=_str(c["kind"], path + ".kind"),
            unit=_str(c["unit"], path + ".unit"),
            unit_provenance=_str(c.get("unit_provenance", "inferred"),
                                 path + ".unit_provenance"),
            analog=_bool(c["analog"], path + ".analog"),
            states=_strs(c["states"], path + ".states")))

    nodes = []
    for i, n in enumerate(_list(o["nodes"], "$.nodes")):
        path = "$.nodes[%d]" % i
        n = _keys(n, path, ("id", "setpoints"), ("labels",))
        sps = n["setpoints"]
        if not isinstance(sps, dict):
            raise FormatError("%s.setpoints: expected an object" % path)
        nodes.append(Node(
            id=_str(n["id"], path + ".id"),
            setpoints=frozen_map(
                (k, _setpoint(v, "%s.setpoints.%s" % (path, k)))
                for k, v in sps.items()),
            labels=_strs(n.get("labels", []), path + ".labels")))

    edges = []
    for i, e in enumerate(_list(o["edges"], "$.edges")):
        path = "$.edges[%d]" % i
        e = _keys(e, path, ("id", "from", "to", "terminate"),
                  ("profiles", "origin", "notes", "vendor"))
        origin = None
        if "origin" in e:
            og = _keys(e["origin"], path + ".origin", ("recipe", "edge"), ("fingerprint",))
            origin = EdgeOrigin(recipe=_str(og["recipe"], path + ".origin.recipe"),
                                fingerprint=_str(og.get("fingerprint", ""), path + ".origin.fingerprint"),
                                edge=_str(og["edge"], path + ".origin.edge"))
        t = _keys(e["terminate"], path + ".terminate", ("duration_s",))
        prof = e.get("profiles", {})
        if not isinstance(prof, dict):
            raise FormatError("%s.profiles: expected an object" % path)
        edges.append(Edge(
            id=_str(e["id"], path + ".id"),
            from_node=_str(e["from"], path + ".from"),
            to_node=_str(e["to"], path + ".to"),
            terminate=Duration(_num(t["duration_s"], path + ".terminate.duration_s")),
            profiles=frozen_map(
                (k, _str(v, "%s.profiles.%s" % (path, k))) for k, v in prof.items()),
            origin=origin,
            notes=_strs(e.get("notes", []), path + ".notes"),
            vendor=_vendor(e["vendor"], path + ".vendor") if "vendor" in e else None))

    layers = []
    for i, ly in enumerate(_list(o.get("layers", []), "$.layers")):
        path = "$.layers[%d]" % i
        ly = _keys(ly, path, ("id", "contributions"), ("target",))
        contribs = []
        for j, c in enumerate(_list(ly["contributions"], path + ".contributions")):
            cp = "%s.contributions[%d]" % (path, j)
            c = _keys(c, cp, ("node", "sign"))
            sign = c["sign"]
            if sign not in (1, -1) or isinstance(sign, bool):
                raise FormatError("%s.sign: expected 1 or -1" % cp)
            contribs.append((_str(c["node"], cp + ".node"), int(sign)))
        tgt = ly.get("target")
        target = None
        if tgt is not None:
            tgt = _keys(tgt, path + ".target", ("thickness_nm", "material"))
            target = LayerTarget(
                thickness_nm=_num(tgt["thickness_nm"], path + ".target.thickness_nm"),
                material=_str(tgt["material"], path + ".target.material"))
        layers.append(Layer(id=_str(ly["id"], path + ".id"),
                            contributions=tuple(contribs), target=target))

    parents = []
    for i, pa in enumerate(_list(o.get("parents", []), "$.parents")):
        path = "$.parents[%d]" % i
        pa = _keys(pa, path, ("recipe",), ("fingerprint", "role"))
        parents.append(Parent(recipe=_str(pa["recipe"], path + ".recipe"),
                              fingerprint=_str(pa.get("fingerprint", ""), path + ".fingerprint"),
                              role=_str(pa.get("role", ""), path + ".role")))

    return Recipe(name=_str(o["name"], "$.name"), channels=tuple(channels),
                  nodes=tuple(nodes), edges=tuple(edges), layers=tuple(layers),
                  provenance=provenance, parents=tuple(parents),
                  vendor=_vendor(o["vendor"], "$.vendor") if "vendor" in o else None)


def loads(text: str) -> Recipe:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise FormatError("not JSON: %s" % exc) from None
    return recipe_from_obj(obj)
