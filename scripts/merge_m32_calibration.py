#!/usr/bin/env python3
"""Assemble one M=32 calibration file from reused and freshly measured entries.

Every entry is copied verbatim from a verified `calibration.json`; the script
only checks that all sources refer to the same index (sha256) and that each
requested target has `state=found`. Nothing is overwritten: the result goes to
a new `--out` path, and the sources stay untouched with their hashes recorded.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from run_prefix_g32_efsearch import ROOT, digest, publish


def load(path):
    return json.loads(Path(path).read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--carry", action="append", default=[], metavar="TARGET=FILE",
                        help="reuse an already verified entry, e.g. 0.95=out/.../calibration.json")
    parser.add_argument("--use", action="append", default=[], metavar="TARGET=FILE[:SOURCE]",
                        help="copy a measured entry, optionally renaming the source target")
    parser.add_argument("--note", default="")
    args = parser.parse_args()
    index_sha = digest(args.index)

    def entry(spec, label):
        target_text, _, rest = spec.partition("=")
        path_text, _, source_text = rest.partition(":")
        path = Path(path_text)
        data = load(path)
        source = float(source_text or target_text)
        if data["identity"]["inputs"]["index"] != index_sha:
            raise SystemExit(f"{label} {path}: index hash does not match --index")
        item = data["targets"].get(f"{source:.2f}")
        if not item or item.get("state") != "found":
            raise SystemExit(f"{label} {path}: no found budget for target {source:.2f}")
        return (f"{float(target_text):.2f}", item, dict(
            file=str(path), sha256=digest(path), source_target=source,
            dataset=data["dataset"], n=data["n"], k=data["k"],
            eval_split_reused=bool(data.get("eval_split_reused") or item.get("topup")),
            quality=item.get("quality")))

    targets, provenance, identities = {}, {}, []
    for label, specs in (("carry", args.carry), ("use", args.use)):
        for spec in specs:
            key, item, record = entry(spec, label)
            if key in targets:
                raise SystemExit(f"duplicate target {key}")
            targets[key] = item
            record["mode"] = label
            provenance[key] = record
            identities.append(load(record["file"])["identity"])
    if sorted(targets) != ["0.95", "0.99"]:
        raise SystemExit(f"expected exactly the 0.95 and 0.99 targets, got {sorted(targets)}")

    identity = dict(identities[0])
    identity["inputs"] = dict(identity["inputs"], index=index_sha)
    result = dict(dataset=identities[0]["dataset"], n=identities[0]["n"], k=identities[0]["k"],
                  identity=identity, transport="mmap", cache_capacity=100000,
                  targets=targets, provenance=provenance,
                  eval_split_reused=any(record["eval_split_reused"] for record in provenance.values()),
                  note=args.note,
                  generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z"),
                  generated_by="scripts/merge_m32_calibration.py")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    publish(args.out, result)
    print(json.dumps({key: dict(R=item["R"], recall=item.get("recall"),
                                quality=(item.get("quality") or {}).get("recall"),
                                state=item["state"])
                      for key, item in targets.items()}, indent=1))


if __name__ == "__main__":
    main()
