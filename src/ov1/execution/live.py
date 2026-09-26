from __future__ import annotations


def place_live_order(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError(
        "Live execution is intentionally not implemented in the OV1 starter. "
        "Complete promotion gates and build a separately reviewed adapter."
    )
