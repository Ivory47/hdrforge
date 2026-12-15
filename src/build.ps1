# Builds HDRForge.exe (one file) and puts it in the repository's top folder.
# PyInstaller is a build-time tool only; it goes into src\.venv-build, never into the app.
#
#   .\src\build.ps1               # release build (asks for Administrator when started)
#   .\src\build.ps1 -NoAdmin      # test build without the UAC manifest (live apply won't work);
#                                 # written to src\dist\ only, the top-folder exe is left alone
#   .\src\build.ps1 -SkipTests

param(
    [switch]$NoAdmin,
    [switch]$SkipTests
)

# Not "Stop": Windows PowerShell 5.1 turns a native tool's stderr logging into errors.
# Every step checks $LASTEXITCODE instead.
$ErrorActionPreference = "Continue"
$src = $PSScriptRoot
$root = Split-Path $src -Parent
Push-Location $src   # restored in finally, so the caller's folder doesn't change
try {

    $venv = Join-Path $src ".venv-build"
    $py = Join-Path $venv "Scripts\python.exe"
    if (-not (Test-Path $py)) {
        python -m venv $venv
        if ($LASTEXITCODE) { throw "Could not create $venv" }
    }
    & $py -m pip install --quiet --disable-pip-version-check --upgrade "pyinstaller>=6.10,<7"
    if ($LASTEXITCODE) { throw "pip install pyinstaller failed" }

    if (-not $SkipTests) {
        & $py test_mhc2.py
        if ($LASTEXITCODE) { throw "Tests failed" }
    }

    $pyiArgs = @(
        "--noconfirm", "--clean",
        "--name", "HDRForge",
        "--onefile",         # a single exe that sits in the top folder of the repository
        "--windowed",        # no console window
        "--add-data", "$src\static;static",   # absolute: relative paths resolve from --specpath
        "--exclude-module", "tkinter",
        "--exclude-module", "unittest",
        "--exclude-module", "pydoc",
        "--distpath", "dist",
        "--workpath", "build",
        "--specpath", "build"
    )
    if (-not $NoAdmin) { $pyiArgs += "--uac-admin" }   # live apply writes to the system color folder
    if (Test-Path "$src\assets\HDRForge.ico") { $pyiArgs += @("--icon", "$src\assets\HDRForge.ico") }

    & $py -m PyInstaller @pyiArgs hdrforge.py
    if ($LASTEXITCODE) { throw "PyInstaller failed" }

    if ($NoAdmin) {
        Write-Host "Built test exe: $src\dist\HDRForge.exe"
    } else {
        Copy-Item "dist\HDRForge.exe" (Join-Path $root "HDRForge.exe") -Force
        Write-Host "Built $root\HDRForge.exe"
    }
} finally {
    Pop-Location
}
