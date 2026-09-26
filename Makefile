.PHONY: preflight test smoke lint context
preflight:
	python tools/ai_harness/preflight.py

test:
	python -m unittest discover -s tests -v

smoke:
	python -m ov1 smoke

context:
	python tools/ai_harness/build_context_pack.py

lint:
	ruff check src tests tools
