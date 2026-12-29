"""Offline quality gate. No AWS calls, publishing, or deployment."""

import os
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
bin_dir = Path(sys.executable).parent
os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
for command in [
    [sys.executable, "-m", "unittest", "discover", "-v"],
    [sys.executable, "-m", "unittest", "discover", "-s", "checks", "-v"],
    [
        bin_dir / ("ruff.exe" if os.name == "nt" else "ruff"),
        "check",
        "--isolated",
        "--select",
        "E9,F,I",
        ".",
    ],
    [
        bin_dir / ("cfn-lint.exe" if os.name == "nt" else "cfn-lint"),
        "template.yaml",
        "ops/PrivateLab.json",
        "ops/RelayFlowAccess.json",
        "ops/EdgeAccess.json",
        "ops/EdgeLab.json",
        "-r",
        "ap-south-1",
    ],
]:
    subprocess.run(command, cwd=root, check=True)
print("Local tests, simulated AWS tests, Python checks and SAM template lint passed.")
