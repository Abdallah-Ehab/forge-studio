"""Prints the tool calls of the pan-tilt reference circuit as JSON, for the live test to send one by one."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "examples" / "pan-tilt" / "electronics"))

import circuit_design as design  # noqa: E402

calls = []
design.build(lambda name, /, **args: calls.append({"name": name, "args": args}) or {})
print(json.dumps({"requirements": design.REQUIREMENTS, "build": calls, "run": design.RUN}))
