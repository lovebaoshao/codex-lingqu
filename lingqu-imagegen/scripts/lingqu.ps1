param(
    [Parameter(Mandatory, Position=0)]
    [ValidateSet('prepare','switch','select','generate','retry-download')]
    [string]$Action,
    [string]$Model,
    [string]$Request,
    [string]$OutputDir,
    [string]$DownloadRecord
)
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
$python = Join-Path (Split-Path -Parent (Split-Path -Parent $PSHOME)) 'python/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    $available = Get-Command python,python3,py -CommandType Application -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notmatch '[\\/]Microsoft[\\/]WindowsApps[\\/]' } |
        Select-Object -First 1
    if (-not $available) { throw '找不到可用的 Python。' }
    $python = $available.Source
}
switch ($Action) {
    'prepare' {
        $script = 'list_models.py'
        $arguments = @('--selection', 'prepare')
    }
    'switch' {
        $script = 'list_models.py'
        $arguments = @('--selection', 'switch')
    }
    'select' {
        $script = 'model_state.py'
        $arguments = @('select', $Model)
    }
    'generate' {
        $script = 'generate.py'
        $arguments = @('--request', $Request, '--output-dir', $OutputDir)
    }
    'retry-download' {
        $script = 'generate.py'
        $arguments = @('--retry-download', $DownloadRecord, '--output-dir', $OutputDir)
    }
}
& $python -B (Join-Path $PSScriptRoot $script) @arguments
exit $LASTEXITCODE
