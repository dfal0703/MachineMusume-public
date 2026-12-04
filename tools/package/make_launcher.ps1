# Builds the game launcher: ONE file, MachineMusume.exe (Windows only).
#   powershell -ExecutionPolicy Bypass -File tools\package\make_launcher.ps1 -Server host:7979 -HostPython C:\Python312\python.exe
# The exe contains: the launcher window (tools\launcher_gui, tkinter), the launcher library (launcher\, update signature public key),
# and the Python runtime as a zip (tools\runtime\build_runtime.ps1). The user just runs MachineMusume.exe: it unpacks the runtime
# (first time), downloads the program files from the server (signature checked), and the [Play] button starts the client.
# The server address goes into the exe only (defaults.json in the bundle), never into the repository, and it is stored HIDDEN ("server_enc", tools\package\encode_address.py):
# the launcher window, the log and the game never show it. This is obfuscation, not encryption: it keeps the address out of sight (strings, config files, screens),
# but a connected client's address is visible to netstat. Without -Server the window asks for it.
# -Fingerprint: the server certificate's SHA-256 fingerprint (64 hex digits) to embed in the exe, HIDDEN like the address (defaults.json "fingerprint_enc"), instead of the one in the repository
# (launcher\config.py DEFAULT_FINGERPRINT, client\net\settings.py). Use it after the server got a NEW certificate: the new fingerprint then never enters the repository.
# The TLS name (SNI) the server may require is derived from the fingerprint (common\sniname.py), so nothing else has to be passed around.
# -Fingerprint can also carry BACKUP fingerprints: "primary,backup" (up to 4 in total, separated by commas, no spaces). The exe then trusts a server whose
# certificate matches ANY of them, and the TLS name is derived from the FIRST (primary) one. Put the fingerprint of a spare certificate (generated in advance and kept
# offline) here, so that the server can switch to the spare certificate later WITHOUT a new exe.
# -RuntimeDir: use an already built runtime (a folder with python.exe) instead of building one. -Out must not exist (nothing is overwritten).
param(
    [string]$Server = "",
    [string]$Fingerprint = "",               # server certificate SHA-256 (64 hex digits). Embedded hidden (encode_address.py --fingerprint), kept out of the repository. See above
    [string]$Out = (Join-Path $PSScriptRoot "..\..\dist\launcher"),
    [string]$RuntimeDir = "",
    [string]$RuntimeZip = "",                # the runtime zip to embed AS IS. The signed runtime list (launcher\runtime_manifest.json) must have been made from this exact file
    [string]$HostPython = "python",          # a Python 3.12 with pip and tkinter (venv for PyInstaller, wheels for the runtime)
    [string]$LauncherVersion = "",           # release tag the launcher code inside the exe belongs to (vX.Y.Z). Default: the newest tag (git describe). The exe refuses downloaded launcher code older than this
    [string]$PublicKeyFile = "",             # TEST BUILDS ONLY: embed this update public key instead of launcher\update_public_key.txt. Such an exe trusts only a test server (it cannot verify the real one); the signed runtime list is not embedded then
    [string]$SparePublicKey = "",            # the SPARE update public key (64 hex digits; a PUBLIC key, not a secret). The exe then trusts a signed list from EITHER launcher\update_public_key.txt (the current key, which must hold exactly one line) OR this spare key, so a lost or replaced signing key does not force a new exe. The spare PRIVATE key stays offline. Needs launcher code that reads two key lines (v0.7.10 or newer)
    [string]$SpareCertFile = "",             # the spare certificate (PEM, e.g. server.crt from the offline spare-key folder). The build checks that its fingerprint is in -Fingerprint as a BACKUP entry (a typo in the spare fingerprint cannot be seen before the server really rotates)
    [int]$ExeBuild = 1,                  # exe build number: raise it when something only a new exe can bring changes (a new standard library module, Python, runtime). Code updates may demand a minimum (min_exe)
    [string]$Icon = (Join-Path $PSScriptRoot "..\launcher_gui\assets\launcher_icon.ico"),        # icon of MachineMusume.exe (the LAUNCHER): the square launcher icon (.ico or .png)
    [string]$WindowIcon = (Join-Path $PSScriptRoot "..\launcher_gui\assets\launcher_icon.png"),   # the same square icon as .png, kept as icon.png for a window code that cannot read the .ico
    [string]$LogoDir = (Join-Path $PSScriptRoot "..\launcher_gui\assets")                          # folder with launcher_icon.ico and launcher_logo_64/96/128.png: the window icon and the logo next to the title
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Out = [System.IO.Path]::GetFullPath($Out)
if (Test-Path $Out) { throw "$Out already exists. Delete it first (the build never overwrites)." }
if ($Server -and $Server -notmatch '^[A-Za-z0-9._\[\]:-]{1,255}$') { throw "-Server must look like host or host:port (letters, digits, . - _ : only)" }
if ($Fingerprint -and $Fingerprint -notmatch '^[0-9A-Fa-f]{64}(,[0-9A-Fa-f]{64}){0,3}$') { throw "-Fingerprint must be 64 hex digits (the SHA-256 of the server certificate), optionally followed by up to 3 backup fingerprints separated by commas (no spaces)" }
foreach ($i in @($Icon, $WindowIcon)) { if ($i -and -not (Test-Path $i)) { throw "icon not found: $i" } }
if (-not (Test-Path (Join-Path $Root "launcher\update_public_key.txt"))) { throw "launcher\update_public_key.txt is missing" }
if ($SparePublicKey -and $SparePublicKey -notmatch '^[0-9A-Fa-f]{64}$') { throw "-SparePublicKey must be 64 hex digits (the spare update PUBLIC key)" }
if ($SparePublicKey -and $PublicKeyFile) { throw "-SparePublicKey cannot be combined with -PublicKeyFile (that is a test build)" }

$work = Join-Path ([System.IO.Path]::GetTempPath()) ("mmlg-" + [guid]::NewGuid().ToString("N").Substring(0, 6))
New-Item -ItemType Directory -Force $work | Out-Null
function Run($exe, $argList) { & $exe @argList; if ($LASTEXITCODE -ne 0) { throw "$exe failed ($LASTEXITCODE)" } }

if ($SpareCertFile) {
    if (-not $Fingerprint) { throw "-SpareCertFile needs -Fingerprint (primary,spare)" }
    if (-not (Test-Path $SpareCertFile)) { throw "spare certificate file not found: $SpareCertFile" }
    Run $HostPython @((Join-Path $PSScriptRoot "check_pin.py"), $SpareCertFile, $Fingerprint)   # stops the build when the spare fingerprint does not match the spare certificate (the value is never printed)
}

# 1. runtime (built in a short path: the PySide6 tree is deep) -> runtime.zip + runtime_id.txt
Add-Type -AssemblyName System.IO.Compression.FileSystem
if ($RuntimeZip) {
    if (-not (Test-Path $RuntimeZip)) { throw "runtime zip not found: $RuntimeZip" }
    $zip = (Resolve-Path $RuntimeZip).Path
} else {
    $rt = $RuntimeDir
    if (-not $rt) {
        $rt = Join-Path $work "rt"
        Run "powershell" @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $Root "tools\runtime\build_runtime.ps1"), "-Out", $rt, "-HostPython", $HostPython)
    }
    if (-not (Test-Path (Join-Path $rt "python.exe"))) { throw "$rt has no python.exe" }
    $zip = Join-Path $work "runtime.zip"
    [System.IO.Compression.ZipFile]::CreateFromDirectory($rt, $zip, [System.IO.Compression.CompressionLevel]::Optimal, $false)
}
$id = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower().Substring(0, 16)
[System.IO.File]::WriteAllText((Join-Path $work "runtime_id.txt"), $id, (New-Object System.Text.ASCIIEncoding))
Write-Host ("runtime.zip {0} MB (id {1})" -f [math]::Round((Get-Item $zip).Length / 1MB), $id)

# 2. defaults.json (server address), icon
$keySrc = Join-Path $Root "launcher\update_public_key.txt"
if ($PublicKeyFile) {
    if (-not (Test-Path $PublicKeyFile)) { throw "public key file not found: $PublicKeyFile" }
    $keySrc = Join-Path $work "update_public_key.txt"
    Copy-Item $PublicKeyFile $keySrc
    Write-Host "WARNING: TEST BUILD. The embedded update public key is $PublicKeyFile, NOT the real one. This exe works only with a test server. Do not distribute it."
}
if ($SparePublicKey) {
    # two key lines: the current key (from the repository file, which must hold exactly one) and the spare key. The repository file is NOT changed.
    $current = @(Get-Content (Join-Path $Root "launcher\update_public_key.txt") | Where-Object { $_.Trim() })
    if ($current.Count -ne 1) { throw "launcher\update_public_key.txt must hold exactly ONE key when -SparePublicKey is used" }
    if ($current[0].Trim().ToLower() -eq $SparePublicKey.ToLower()) { throw "the spare public key is the same as the current one" }
    $keySrc = Join-Path $work "update_public_key.txt"
    [System.IO.File]::WriteAllText($keySrc, ($current[0].Trim().ToLower() + "`n" + $SparePublicKey.ToLower() + "`n"), (New-Object System.Text.ASCIIEncoding))
    Write-Host "update public keys: current + spare embedded (the spare private key must stay offline)"
}
$data = @("--add-data", ($keySrc + ";."),"--add-data", ($zip + ";."), "--add-data", ((Join-Path $work "runtime_id.txt") + ";."))
# launcher code updates (launcher\bootstrap.py): which release the code inside this exe belongs to, and the exe build number
if (-not $LauncherVersion) {
    $LauncherVersion = (& git -C $Root tag --list "v[0-9]*" --sort=-v:refname | Select-Object -First 1)
}
if ($LauncherVersion -and $LauncherVersion -notmatch '^v\d+\.\d+\.\d+$') { throw "-LauncherVersion must look like v0.7.0 (got '$LauncherVersion')" }
if ($LauncherVersion) {
    [System.IO.File]::WriteAllText((Join-Path $work "launcher_version.txt"), $LauncherVersion, (New-Object System.Text.ASCIIEncoding))
    $data += @("--add-data", ((Join-Path $work "launcher_version.txt") + ";."))
    Write-Host "launcher code version in exe: $LauncherVersion (downloaded launcher code older than this is refused), exe build: $ExeBuild"
} else {
    Write-Host "launcher code version: none (no git tag found: the downgrade check is off), exe build: $ExeBuild"
}
[System.IO.File]::WriteAllText((Join-Path $work "exe_build.txt"), [string]$ExeBuild, (New-Object System.Text.ASCIIEncoding))
$data += @("--add-data", ((Join-Path $work "exe_build.txt") + ";."))
$rtList = Join-Path $Root "launcher\runtime_manifest.json"
$rtSig = Join-Path $Root "launcher\runtime_manifest.sig"
if ($PublicKeyFile) { $rtList = "none"; $rtSig = "none" }        # a test key cannot verify the list the real key signed
if ((Test-Path $rtList) -xor (Test-Path $rtSig)) { throw "launcher\runtime_manifest.json and .sig must both exist or both be absent" }
if (Test-Path $rtList) {
    $data += @("--add-data", ($rtList + ";."), "--add-data", ($rtSig + ";."))
    Write-Host "signed runtime list: embedded (the launcher checks the runtime before every start)"
} else {
    Write-Host "signed runtime list: none (launcher\runtime_manifest.json is missing, the runtime is NOT verified)"
}
if ($Server -or $Fingerprint) {
    $d = Join-Path $work "defaults.json"
    $items = @()
    if ($Server) {
        # NOT "| Select-Object -First 1": it stops the pipeline early and Windows PowerShell 5.1 then reports $LASTEXITCODE = -1 even though python succeeded
        $encoded = @(& $HostPython (Join-Path $PSScriptRoot "encode_address.py") $Server)
        $encodeExit = $LASTEXITCODE
        $token = if ($encoded.Count -gt 0) { [string]$encoded[0] } else { "" }
        if ($encodeExit -ne 0 -or $token -notmatch '^mm1\.[A-Za-z0-9_-]+$') { throw "could not hide the server address (tools\package\encode_address.py failed, exit $encodeExit)" }
        $items += ('"server_enc": "' + $token + '"')
    }
    if ($Fingerprint) {
        # the fingerprint is hidden like the address ("fingerprint_enc"): a certificate fingerprint lets anyone find the server in internet scan data
        $encodedFp = @(& $HostPython (Join-Path $PSScriptRoot "encode_address.py") "--fingerprint" $Fingerprint)
        $encodeFpExit = $LASTEXITCODE
        $tokenFp = if ($encodedFp.Count -gt 0) { [string]$encodedFp[0] } else { "" }
        if ($encodeFpExit -ne 0 -or $tokenFp -notmatch '^mm1\.[A-Za-z0-9_-]+$') { throw "could not hide the server certificate fingerprint (tools\package\encode_address.py --fingerprint failed, exit $encodeFpExit)" }
        $items += ('"fingerprint_enc": "' + $tokenFp + '"')
    }
    [System.IO.File]::WriteAllText($d, ('{' + ($items -join ', ') + '}'), (New-Object System.Text.ASCIIEncoding))
    $data += @("--add-data", ($d + ";."))
    if ($Server) { Write-Host "server address: embedded (hidden)" }
    if ($Fingerprint) { Write-Host "server certificate fingerprint: embedded (hidden, not printed)" }
}
$extra = @()
$pipExtra = @()
if ($WindowIcon) {
    Copy-Item $WindowIcon (Join-Path $work "icon.png")
    $data += @("--add-data", ((Join-Path $work "icon.png") + ";."))
}
# window assets: the launcher (this exe and its window) uses ONLY the square launcher icon: launcher_icon.ico (several sizes) in the title bar and taskbar,
# launcher_logo_64/96/128.png (three sizes for the screen scale) next to the title. The round exe icon and the running icon belong to the GAME window (client\assets), not here.
if ($LogoDir -and (Test-Path $LogoDir)) {
    $found = @()
    foreach ($pattern in @("launcher_icon.ico", "launcher_logo_*.png")) { $found += @(Get-ChildItem $LogoDir -Filter $pattern -File) }
    if ($found.Count -lt 4) { throw "expected launcher_icon.ico and launcher_logo_64/96/128.png in $LogoDir (found $($found.Count) files): run tools\launcher_gui\assets\make_icons.py" }
    foreach ($f in $found) { $data += @("--add-data", ($f.FullName + ";.")) }
    Write-Host ("window assets embedded: " + (($found | ForEach-Object { $_.Name }) -join ", "))
}
if ($Icon) {
    $ext = [System.IO.Path]::GetExtension($Icon)
    $exeIcon = Join-Path $work ("exeicon" + $ext)
    Copy-Item $Icon $exeIcon
    if ($ext -eq ".png") { $pipExtra = @("pillow") }          # PyInstaller converts a png with Pillow
    $extra = @("--icon", $exeIcon)
}

# 3. PyInstaller in a fresh venv, one file, no console window
$venv = Join-Path $work "venv"
Run $HostPython @("-m", "venv", $venv)
$py = Join-Path $venv "Scripts\python.exe"
Run $py (@("-m", "pip", "--disable-pip-version-check", "install", "-q", "pyinstaller") + $pipExtra)
Run $py @("-m", "PyInstaller", "--version")
Run $py (@("-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--noconsole", "--name", "MachineMusume", "--hidden-import", "launcher.__main__", "--paths", $Root, "--paths", (Join-Path $Root "tools"),
           "--distpath", $Out, "--workpath", (Join-Path $work "build"), "--specpath", $work) + $data + $extra + @((Join-Path $Root "tools\launcher_gui\entry.py")))
$exe = Join-Path $Out "MachineMusume.exe"
if (-not (Test-Path $exe)) { throw "PyInstaller did not produce $exe" }

# exposure check: the server address must not be readable in the exe (plain text, UTF-16, or inside the zlib entries PyInstaller stores). The check never prints the address.
if ($Server) {
    Run $HostPython @((Join-Path $PSScriptRoot "check_exposure.py"), $Server, $exe)
    Write-Host "exposure check: the server address is not readable in the exe"
}
# the same for the certificate fingerprint (a fingerprint found in internet scan data leads to the server). Skipped when it is the repository's own default (launcher\config.py holds that one as plain text on purpose).
# -Fingerprint may carry backup fingerprints ("primary,backup,..."): every one is checked on its own.
if ($Fingerprint) {
    $checked = 0
    foreach ($pin in ($Fingerprint.ToLower() -split ',')) {
        if (-not (Select-String -Path (Join-Path $Root "launcher\config.py") -SimpleMatch $pin -Quiet)) {
            Run $HostPython @((Join-Path $PSScriptRoot "check_exposure.py"), $pin, $exe)
            $checked++
        }
    }
    if ($checked -gt 0) { Write-Host "exposure check: the server certificate fingerprint(s) are not readable in the exe" }
}

# self test: every module of the launcher code that a code update could ship must import with the standard library INSIDE this exe
# (a code update that needs a module the exe lacks would be refused at the user's PC; catch it here). The exe has no console: the result comes as exit code + file.
$asm = Join-Path $work "code-tree"
Run $py @((Join-Path $Root "launcher\make_update.py"), "assemble", "--root", $Root, "--out", $asm)
$res = Join-Path $work "selftest.txt"
$st = Start-Process -FilePath $exe -ArgumentList @("--selftest", "`"$asm`"", "--selftest-out", "`"$res`"") -Wait -PassThru
if ($st.ExitCode -ne 0) {
    $why = if (Test-Path $res) { (Get-Content $res -Encoding UTF8 -Raw) } else { "(no result file)" }
    throw "exe self test failed (exit $($st.ExitCode)): $why`nAdd the missing module with --hidden-import in this script, or fix the launcher code."
}
Write-Host "exe self test: passed (launcher code tree imports inside the exe)"
$h = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
[System.IO.File]::WriteAllText("$exe.sha256", "$h  MachineMusume.exe`r`n", (New-Object System.Text.ASCIIEncoding))
Write-Host ("exe: {0} ({1} MB)" -f $exe, [math]::Round((Get-Item $exe).Length / 1MB))
Write-Host "SHA-256: $h"
Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
