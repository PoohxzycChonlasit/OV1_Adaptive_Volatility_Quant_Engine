# Reproduction

Wheel build used a temporary staging directory outside the repository, containing a copy of pyproject.toml and src/ov1 (excluding __pycache__ and .pyc).

    & F:\quant\OV1_Adaptive_Volatility_Quant_Engine\.venv\Scripts\python.exe -m pip wheel --no-deps --no-build-isolation --no-index --wheel-dir <temp-root>\wheelhouse <temp-root>\build-source
    & C:\Users\POOHXYZ\AppData\Local\Programs\Python\Python312\python.exe -m venv <temp-root>\venv
    & <temp-root>\venv\Scripts\python.exe -m pip install --no-deps --no-index --no-cache-dir <temp-root>\wheelhouse\ov1_adaptive_volatility_quant_engine-0.1.0-py3-none-any.whl

Runtime was started with the installed entry point from <temp-root>\runtime-cwd (outside the source tree):

    $env:PYTHONPATH=F:\quant\OV1_Adaptive_Volatility_Quant_Engine\.venv\Lib\site-packages
    & <temp-root>\venv\Scripts\ov1.exe paper-app --scenario no-opportunity --data-dir <temp-root>\runtime-state --port 0 --pace-seconds 0.05 --evidence-root F:\quant\OV1_Adaptive_Volatility_Quant_Engine\evidence\OV1-001

Observed URL: http://127.0.0.1:55876/control-room
The default installed package root did not locate repository evidence. The scoped fix adds the explicit --evidence-root option; its adapter still reads only four fixed allowlisted receipt paths.

Direct checks were GET /control-room and GET /api/control-room; all returned HTTP 200. Browser UI loaded the installed wheel, used the same-origin GET-only API, and visited all four screens. One local POST /api/shutdown was sent by the test controller to terminate the isolated server; it returned HTTP 200 with state STOPPED. No browser control POST was issued.

A separate old-wheel diagnostic was also stopped with one local test-controller POST to /api/shutdown (HTTP 200). Total across the two isolated test processes: two local shutdown POSTs; zero browser control POSTs.

Browser screenshots were captured inline in the acceptance run and their SHA-256 values are in receipt.json. The browser URL export policy rejected writing the image captures to local screenshot files; no workaround was attempted.

