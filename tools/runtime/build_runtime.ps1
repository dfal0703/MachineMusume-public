# Builds the Python runtime that the launcher uses to run the client (Windows only).
#   powershell -ExecutionPolicy Bypass -File tools\runtime\build_runtime.ps1 -Out C:\path\to\runtime [-Zip] [-KeepTestModule]
# What it does (see tools\runtime\README.md for the reasons and the measured numbers):
#   1. download python.org's embeddable Python, verify its SHA-256 and the Python Software Foundation signature
#   2. install the pinned dependencies of client\requirements.txt into Lib\site-packages (binary wheels only)
#   3. remove what the client does not use at run time (translations, dev tools, unused Qt modules and styles, ...)
#   4. write python312._pth so that the install folder (the parent of the runtime folder) is on sys.path
#   5. smoke test: import numpy, mujoco, wasmtime, PySide6 (Qt Quick 3D)
# The result goes to <install folder>\runtime so the launcher can run:  runtime\python.exe -E -s -B -m client
param(
    [string]$Out = (Join-Path $PSScriptRoot "..\..\dist\runtime"),
    [string]$HostPython = "python",          # any Python 3 with pip (used only to download the wheels)
    [switch]$Zip,                            # also write <Out>.zip
    [switch]$KeepTestModule                  # keep QtTest (only for running the client tests with this runtime)
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Version = "3.12.10"
$EmbedSha256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"   # python-3.12.10-embed-amd64.zip
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Out = [System.IO.Path]::GetFullPath($Out)

function SizeMB($p) { [math]::Round((Get-ChildItem $p -Recurse -File -Force | Measure-Object Length -Sum).Sum / 1MB) }

if (Test-Path $Out) { throw "$Out already exists. Delete it first (the build never overwrites)." }
$work = Join-Path ([System.IO.Path]::GetTempPath()) ("mm-runtime-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Force $work, $Out | Out-Null

# 1. embeddable Python
$zipFile = Join-Path $work "embed.zip"
Invoke-WebRequest -Uri "https://www.python.org/ftp/python/$Version/python-$Version-embed-amd64.zip" -OutFile $zipFile -UseBasicParsing
$hash = (Get-FileHash $zipFile -Algorithm SHA256).Hash.ToLower()
if ($hash -ne $EmbedSha256) { throw "SHA-256 of the downloaded Python differs: $hash (expected $EmbedSha256)" }
Expand-Archive $zipFile $Out -Force
$sig = Get-AuthenticodeSignature (Join-Path $Out "python.exe")
if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Python Software Foundation") { throw "python.exe is not signed by the Python Software Foundation ($($sig.Status))" }
Write-Host "Python $Version OK (hash and signature verified)"

# 2. pinned dependencies
$sp = Join-Path $Out "Lib\site-packages"
& $HostPython -m pip --disable-pip-version-check install -q --target $sp --no-warn-script-location --only-binary=:all: --python-version 3.12 --platform win_amd64 --implementation cp -r (Join-Path $Root "client\requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
$before = SizeMB $Out

# 3. prune what the client does not use at run time
$ps = Join-Path $sp "PySide6"
function Remove-All($items) { foreach ($i in $items) { if ($i -and (Test-Path $i)) { Remove-Item $i -Recurse -Force } } }
Remove-All @("$ps\translations", "$ps\metatypes", "$ps\include", "$ps\typesystems", "$ps\glue", "$ps\scripts", "$ps\examples", "$ps\support")
Remove-All (Get-ChildItem $ps -File -Force | Where-Object { $_.Extension -in ".pyi", ".exe" } | ForEach-Object FullName)
Remove-All (Get-ChildItem $ps -Filter "Qt6Designer*.dll" -File | ForEach-Object FullName)
$unused = "3DAnimation","3DCore","3DExtras","3DInput","3DLogic","3DRender","Charts","ChartsQml","DataVisualization","DataVisualizationQml","Graphs","GraphsWidgets",
          "Location","Nfc","Pdf","PdfQuick","PdfWidgets","Positioning","PositioningQuick","RemoteObjects","RemoteObjectsQml","Scxml","ScxmlQml","Sensors","SensorsQuick",
          "SerialPort","SerialBus","SpatialAudio","TextToSpeech","WebChannel","WebSockets","HttpServer","VirtualKeyboard","Multimedia","MultimediaQuick","MultimediaWidgets",
          "Bluetooth","Help","Designer","DesignerComponents","UiTools","Sql","Svg","SvgWidgets","PrintSupport","Xml","Concurrent","StateMachine","StateMachineQml","NetworkAuth"
if (-not $KeepTestModule) { $unused += "Test" }
foreach ($m in $unused) { Remove-All (Get-ChildItem $ps -File | Where-Object { $_.Name -in "Qt6$m.dll", "Qt$m.pyd" } | ForEach-Object FullName) }
Remove-All (Get-ChildItem $ps -File | Where-Object { $_.Name -match "^(avcodec|avformat|avutil|swresample|swscale)-" } | ForEach-Object FullName)
# Quick Controls: the client and the viewer set the "Basic" style explicitly (QQuickStyle.setStyle), so the other styles are not needed
foreach ($s in "Material", "Universal", "Imagine", "Fusion", "Windows", "FluentWinUI3", "Fluent") {
    Remove-All (Get-ChildItem $ps -Filter "Qt6QuickControls2$s*.dll" -File | ForEach-Object FullName)
    Remove-All @("$ps\qml\QtQuick\Controls\$s")
}
Remove-All @("$ps\plugins\multimedia", "$ps\plugins\sensors", "$ps\plugins\position", "$ps\plugins\sqldrivers", "$ps\plugins\designer", "$ps\plugins\texttospeech", "$ps\plugins\geoservices", "$ps\plugins\printsupport", "$ps\plugins\imageformats\qpdf.dll")
# build leftovers shipped inside the PySide6 wheel (they make the longest paths of the whole runtime)
Remove-All (Get-ChildItem $ps -Recurse -Directory -Force | Where-Object { $_.Name -like "objects-*" } | ForEach-Object FullName)
Remove-All (Get-ChildItem $ps -Recurse -File -Force | Where-Object { $_.Extension -in ".obj", ".lib" } | ForEach-Object FullName)
# packages that mujoco pulls in for its own viewer window (we only use the simulation) and the wheels' metadata
Remove-All @("$sp\OpenGL", "$sp\glfw", "$sp\mujoco_studio", "$sp\mujoco_studio_wasm", "$sp\websockets")
Remove-All (Get-ChildItem $sp -Directory -Filter "*.dist-info" | ForEach-Object FullName)
# files the signed runtime list (launcher\make_runtime.py) cannot accept because of its path rules, and which nothing uses at run time:
# numpy's f2py test sources (dot files) and MuJoCo Studio's font (brackets in the name)
Remove-All @("$sp\numpy\f2py\tests")
Remove-All (Get-ChildItem -LiteralPath "$sp\mujoco\studio\assets" -File -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "Atkinson*" } | ForEach-Object FullName)

# 4. sys.path: paths in the _pth file are relative to the file. ".." is the install folder (client, sim, sdk, common live there).
Set-Content (Join-Path $Out "python312._pth") -Encoding ascii -Value "python312.zip`r`n.`r`nLib\site-packages`r`n.."

# 5. smoke test (same flags the launcher uses)
$probe = Join-Path $work "probe"
& (Join-Path $Out "python.exe") -E -s -B -c "import numpy, mujoco, wasmtime, PySide6; from PySide6 import QtQuick, QtQuick3D, QtQml, QtQuickControls2; print('runtime OK: numpy', numpy.__version__, 'mujoco', mujoco.__version__, 'PySide6', PySide6.__version__)"
if ($LASTEXITCODE -ne 0) { throw "smoke test failed" }

$files = Get-ChildItem $Out -Recurse -File -Force
$longest = ($files | ForEach-Object { $_.FullName.Substring($Out.Length + 1).Length } | Measure-Object -Maximum).Maximum
Write-Host ("{0} MB -> {1} MB, {2} files, longest relative path {3} chars" -f $before, (SizeMB $Out), $files.Count, $longest)
if ($Zip) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($Out, "$Out.zip", [System.IO.Compression.CompressionLevel]::Optimal, $false)
    Write-Host ("zip: {0} MB -> {1}.zip" -f [math]::Round((Get-Item "$Out.zip").Length / 1MB), $Out)
}
Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
