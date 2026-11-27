@echo off
setlocal
set "OV1_REPO=%~dp0"
set "PYTHONPATH=%OV1_REPO%src"
set "OV1_PAPER_SCENARIO=%~1"
if "%OV1_PAPER_SCENARIO%"=="" set "OV1_PAPER_SCENARIO=favorable"
set "OV1_PAPER_INITIAL_CASH=%~2"
if "%OV1_PAPER_INITIAL_CASH%"=="" set "OV1_PAPER_INITIAL_CASH=100.00"
if not defined OV1_DATA_ROOT set "OV1_DATA_ROOT=F:\quant\OV1_local_evidence"
if not defined OV1_PAPER_DATA (
  if not exist "%OV1_DATA_ROOT%\" (
    echo ERROR: OV1 persistent data root is unavailable: %OV1_DATA_ROOT% 1>&2
    exit /b 2
  )
  set "OV1_PAPER_DATA=%OV1_DATA_ROOT%\OfflinePaperBot"
)

if exist "%OV1_REPO%.venv\Scripts\python.exe" (
  "%OV1_REPO%.venv\Scripts\python.exe" -m ov1.cli paper-app --terminal --scenario "%OV1_PAPER_SCENARIO%" --initial-cash-usdc "%OV1_PAPER_INITIAL_CASH%" --data-dir "%OV1_PAPER_DATA%" --port 8766 --pace-seconds 2
) else (
  py -3.12 -m ov1.cli paper-app --terminal --scenario "%OV1_PAPER_SCENARIO%" --initial-cash-usdc "%OV1_PAPER_INITIAL_CASH%" --data-dir "%OV1_PAPER_DATA%" --port 8766 --pace-seconds 2
)
exit /b %ERRORLEVEL%
