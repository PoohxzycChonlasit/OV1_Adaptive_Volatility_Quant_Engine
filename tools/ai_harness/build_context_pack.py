from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / ".ai" / "generated" / "CONTEXT_PACK.md"
FILES = ["PROJECT_STATUS.md", "AI_HARNESS.md", "SKILLS.md", "HANDOFF.md"]


def main() -> int:
    chunks = [
        "# OV1 Generated Context Pack\n",
        "Generated from current repository control documents. "
        "Canonical Volume I/II remain authoritative.\n",
    ]
    for rel in FILES:
        p = ROOT / rel
        chunks.append(f"\n---\n\n## FILE: `{rel}`\n\n{p.read_text(encoding='utf-8')}\n")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(chunks), encoding="utf-8")
    print(OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
