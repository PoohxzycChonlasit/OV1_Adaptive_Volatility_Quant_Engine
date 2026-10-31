from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = [
    "AGENTS.md",
    "AI_HARNESS.md",
    "PROJECT_STATUS.md",
    "SKILLS.md",
    "docs/canonical/VOLUME_I_CANONICAL_THESIS.md",
    "docs/canonical/VOLUME_II_QUANTITATIVE_MATHEMATICS.md",
    ".env.example",
    ".gitignore",
]


def parse_env(path: Path) -> dict[str, str]:
    out = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def main() -> int:
    errors = []
    for rel in REQUIRED:
        if not (ROOT / rel).exists():
            errors.append(f"missing required file: {rel}")
    env = parse_env(ROOT / ".env.example") if (ROOT / ".env.example").exists() else {}
    if env.get("OV1_LIVE_TRADING_ENABLED", "false").lower() != "false":
        errors.append("starter .env.example must keep OV1_LIVE_TRADING_ENABLED=false")
    if env.get("OV1_OWNER_LIVE_AUTHORIZED", "false").lower() != "false":
        errors.append("starter .env.example must keep OV1_OWNER_LIVE_AUTHORIZED=false")
    if env.get("DERIBIT_CLIENT_SECRET", ""):
        errors.append("starter .env.example must not contain DERIBIT_CLIENT_SECRET")
    if errors:
        print("PRE-FLIGHT FAIL")
        for e in errors:
            print(f"- {e}")
        return 2
    print("PRE-FLIGHT PASS")
    print("Live trading remains blocked; canonical context present; starter secrets blank.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
