"""Read-only checks for a possible Mumbai deployment. Never creates resources."""

import json
import math
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGION = "ap-south-1"
STACK = "relayflow-dev"


def query(*args, region=REGION):
    exe = shutil.which("aws") or str(
        Path.home() / "AppData/Local/Programs/Amazon/AWSCLIV2/aws.exe"
    )
    result = subprocess.run(
        [
            exe,
            *args,
            "--region",
            region,
            "--profile",
            "relayflow",
            "--no-cli-pager",
            "--output",
            "json",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=60,
    )
    if result.returncode:
        if (
            args[:2] == ("cloudformation", "describe-stacks")
            and "ValidationError" in result.stderr
            and "does not exist" in result.stderr
        ):
            return None
        error = re.search(r"error occurred \(([a-zA-Z0-9_.-]+)\)", result.stderr)
        raise RuntimeError(
            f"{args[1]} failed: {error[1] if error else 'check CLI session and connectivity'}"
        )
    return json.loads(result.stdout)


def check_plan(plan, now):
    if (
        plan.get("accountPlanType") != "FREE"
        or plan.get("accountPlanStatus") != "ACTIVE"
    ):
        raise RuntimeError("Active FREE plan not confirmed")
    credits = plan.get("accountPlanRemainingCredits") or {}
    balance = float(credits.get("amount", 0))
    if credits.get("unit") != "USD" or not math.isfinite(balance) or balance <= 0:
        raise RuntimeError("No confirmed positive USD credit balance")
    end = plan["accountPlanExpirationDate"]
    if isinstance(end, str):
        end = datetime.fromisoformat(end.replace("Z", "+00:00"))
    if end <= now:
        raise RuntimeError("Plan has expired")
    return f"Active Free plan, USD {balance:.2f} remaining, expires {end.date()}"


def main(account):
    if not re.fullmatch("[0-9]{12}", account):
        raise RuntimeError("Supply the expected 12-digit account ID")
    identity = query("sts", "get-caller-identity")
    if identity["Arn"] != f"arn:aws:iam::{account}:user/relayflow-dev":
        raise RuntimeError("Wrong AWS account or principal")
    print("Confirmed relayflow-dev identity")
    print(
        check_plan(
            query("freetier", "get-account-plan-state", region="us-east-1"),
            datetime.now(timezone.utc),
        )
    )
    existing = query("cloudformation", "describe-stacks", "--stack-name", STACK)
    if existing is not None:
        raise RuntimeError("Stack already exists. Review before making changes.")
    query(
        "cloudformation", "validate-template", "--template-body", "file://template.yaml"
    )
    print("Template validation passed. No resources created.")


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv) == 2 else "")
    except (
        RuntimeError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        sys.exit(f"Preflight stopped. {exc}")
