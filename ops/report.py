"""Render the recorded AWS trials as a portable, network-free case study."""

import json
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"


def render():
    html = (Path(__file__).with_name("report.html.in")).read_text(encoding="utf8")
    data = [
        json.loads((DOCS / name).read_text())
        for name in [
            "trial.json",
            "stack-events.json",
            "cloud-benchmark.json",
            "edge-results.json",
        ]
    ]
    return html.replace(
        "__EVIDENCE__", json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    )


if __name__ == "__main__":
    (DOCS / "RelayFlow.html").write_bytes(render().encode())
