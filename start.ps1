param([switch]$Docker, [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$data = Join-Path $PSScriptRoot 'data'
New-Item -ItemType Directory -Force -Path $data | Out-Null

function Resolve-Runtime {
    if ($env:CYBERSHELF_PYTHON) { return $env:CYBERSHELF_PYTHON }
    $record = Join-Path $data 'runtime-python.txt'
    if (Test-Path -LiteralPath $record) { return (Get-Content -LiteralPath $record -Raw).Trim() }
    $local = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $local) { return $local }
    throw 'Create .venv or set CYBERSHELF_PYTHON.'
}

function Listening([int]$PortNumber) {
    $socket = [Net.Sockets.TcpClient]::new()
    try {
        $socket.Connect('127.0.0.1', $PortNumber)
        return $true
    } catch {
        return $false
    } finally {
        $socket.Dispose()
    }
}

function Launch([string]$Exe, [string]$Arguments, [string]$Name) {
    $process = Start-Process -FilePath $Exe -ArgumentList $Arguments -WorkingDirectory $PSScriptRoot `
        -WindowStyle Hidden -RedirectStandardOutput (Join-Path $data "$Name.log") `
        -RedirectStandardError (Join-Path $data "$Name.err.log") -PassThru
    Set-Content -LiteralPath (Join-Path $data "$Name.pid") -Value $process.Id -Encoding Ascii
}

$python = Resolve-Runtime
if (!(Test-Path -LiteralPath $python)) { throw "Python runtime missing: $python" }
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:ANONYMIZED_TELEMETRY = 'False'
if (!$env:OMP_NUM_THREADS) { $env:OMP_NUM_THREADS = '4' }
if (!$env:MKL_NUM_THREADS) { $env:MKL_NUM_THREADS = '4' }
# The session key must be configured explicitly. Generate it once into .env (git-ignored)
# instead of falling back to a key file under data/.
if (!$env:CYBERSHELF_SECRET_KEY) {
    $envPath = Join-Path $PSScriptRoot '.env'
    $recorded = if (Test-Path -LiteralPath $envPath) {
        Get-Content -LiteralPath $envPath | Where-Object { $_ -match '^\s*CYBERSHELF_SECRET_KEY\s*=\s*\S' } | Select-Object -First 1
    }
    if ($recorded) {
        $env:CYBERSHELF_SECRET_KEY = ($recorded -split '=', 2)[1].Trim()
    } else {
        $generated = -join (1..64 | ForEach-Object { '{0:x}' -f (Get-Random -Maximum 16) })
        Add-Content -LiteralPath $envPath -Value "CYBERSHELF_SECRET_KEY=$generated" -Encoding ascii
        $env:CYBERSHELF_SECRET_KEY = $generated
        Write-Output 'Generated a session key and wrote it to .env.'
    }
}
$configuration = & $python -m backend.config
if ($LASTEXITCODE -ne 0) { throw 'Cannot load CyberShelf configuration.' }
$ports = $configuration | ConvertFrom-Json
$redisUri = [uri]$ports.redis_url
$redisPort = if ($redisUri.Port -gt 0) { $redisUri.Port } else { 6379 }

if ($Docker) {
    docker compose up -d
    if ($LASTEXITCODE -ne 0) { throw 'Docker Compose failed.' }
} else {
    if ($ports.chroma_host -in '127.0.0.1','localhost' -and !(Listening $ports.chroma)) {
        $chroma = Join-Path (Split-Path -Parent $python) 'chroma.exe'
        if (!(Test-Path -LiteralPath $chroma)) { throw 'Chroma CLI missing in the Python environment.' }
        Launch $chroma ('run --host 127.0.0.1 --port {0} --path "{1}"' -f $ports.chroma, (Join-Path $data 'chroma')) 'chroma'
    }
    if ($redisUri.Host -in '127.0.0.1','localhost' -and !(Listening $redisPort)) {
        $redis = $env:CYBERSHELF_REDIS_EXE
        if (!$redis) { $redis = Join-Path (Split-Path -Parent $PSScriptRoot) 'cyber-window\tools\redis\redis-server.exe' }
        if (Test-Path -LiteralPath $redis) {
            $redisDir = Join-Path $data 'redis'
            New-Item -ItemType Directory -Force -Path $redisDir | Out-Null
            Launch $redis ('--bind 127.0.0.1 --protected-mode yes --port {0} --dir "{1}"' -f $redisPort, $redisDir) 'redis'
        } else {
            Write-Output 'Redis executable unavailable. Ranking will use SQLite.'
        }
    }
}

if ($ports.ollama_model) {
    $ollamaUri = [uri]$ports.ollama_url
    if ($ollamaUri.Host -in '127.0.0.1','localhost' -and !(Listening $ollamaUri.Port)) {
        $ollama = Get-Command ollama.exe -CommandType Application -ErrorAction SilentlyContinue
        if ($ollama) {
            $env:OLLAMA_HOST = "127.0.0.1:$($ollamaUri.Port)"
            $env:OLLAMA_MODELS = Join-Path $PSScriptRoot 'models/ollama'
            $env:OLLAMA_NO_CLOUD = '1'
            $env:OLLAMA_NUM_PARALLEL = '1'
            Launch $ollama.Source 'serve' 'ollama'
        } else {
            Write-Output 'Ollama unavailable. The question page can still show catalog summaries.'
        }
    }
}

if (!(Listening $ports.web)) {
    Launch $python '-u -m backend.app' 'web'
}
$workerPidPath = Join-Path $data 'worker.pid'
$workerActive = $false
if (Test-Path -LiteralPath $workerPidPath) {
    $workerId = [int](Get-Content -LiteralPath $workerPidPath -Raw)
    $worker = Get-CimInstance Win32_Process -Filter "ProcessId=$workerId"
    $workerActive = $null -ne $worker -and $worker.CommandLine -like '*backend.workers.embedding_worker*'
}
if (!$workerActive) {
    Launch $python '-u -m backend.workers.embedding_worker' 'worker'
}

for ($attempt=0; $attempt -lt 40 -and !(Listening $ports.web); $attempt++) {
    Start-Sleep -Milliseconds 500
}
if (!(Listening $ports.web)) { throw 'Web server did not start. See data\web.err.log.' }
$url = "http://127.0.0.1:$($ports.web)"
Write-Output "CyberShelf $url"
if (!$NoBrowser) { Start-Process $url }
