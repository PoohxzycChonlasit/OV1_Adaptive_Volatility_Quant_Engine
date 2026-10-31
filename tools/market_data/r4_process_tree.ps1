function Stop-R4ProcessTree {
    param(
        [int]$RootProcessId,
        [int[]]$TrackedProcessIds
    )

    if ($RootProcessId -gt 0) {
        $taskkill = Get-Command 'taskkill.exe' -ErrorAction SilentlyContinue
        if ($null -ne $taskkill) {
            & $taskkill.Source /PID $RootProcessId /T /F *> $null
        }
    }
    foreach ($processId in @($TrackedProcessIds | Sort-Object -Descending -Unique)) {
        if ($processId -gt 0) {
            Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
        }
    }
    if ($RootProcessId -gt 0) {
        Stop-Process -Id $RootProcessId -Force -ErrorAction SilentlyContinue
    }
}
