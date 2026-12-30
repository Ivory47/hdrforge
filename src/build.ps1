# Builds HDRForge.exe (one file) and puts it in the repository's top folder.
# PyInstaller is a build-time tool only; it goes into src\.venv-build, never into the app.
#
#   .\src\build.ps1               # release build, copied to the top folder
#   .\src\build.ps1 -Test         # test build in src\dist\ only, the top-folder exe is left alone
#
# No --uac-admin manifest: hdrforge.py asks for Administrator itself on start (an unsigned exe
# that demands admin in its manifest gets more antivirus false positives).
#   .\src\build.ps1 -SkipTests
#   .\src\build.ps1 -Version 1.2.0   # before the tag exists (default: the newest v* tag)

param(
    [Alias("NoAdmin")][switch]$Test,
    [switch]$SkipTests,
    [ValidatePattern('^v?\d+\.\d+\.\d+$')][string]$Version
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
    # Compile PyInstaller's bootloader from source (needs MSVC) instead of using the prebuilt
    # one: the prebuilt bootloader is shared by every PyInstaller exe, malware included, so
    # antivirus engines flag it. A marker in the venv says this venv already has a compiled one.
    $marker = Join-Path $venv "bootloader-compiled"
    if (-not (Test-Path $marker)) {
        $env:PYINSTALLER_COMPILE_BOOTLOADER = "1"
        & $py -m pip install --disable-pip-version-check --force-reinstall --no-cache-dir `
            --no-binary pyinstaller "pyinstaller>=6.10,<7"
        Remove-Item Env:PYINSTALLER_COMPILE_BOOTLOADER
        if ($LASTEXITCODE) { throw "pip install pyinstaller (bootloader build) failed" }
        Set-Content $marker "compiled" -Encoding ascii
    }

    # Version resource (file properties). Version comes from -Version or the newest v* tag.
    $tag = if ($Version) { $Version } else { git describe --tags --abbrev=0 --match "v*" 2>$null }
    if (-not $tag) { $tag = "v0.0.0" }
    $n = @(($tag.TrimStart("v") -split "[.-]")[0..2] | ForEach-Object { [int]("0$_" -replace "\D", "") })
    while ($n.Count -lt 3) { $n += 0 }
    $ver = "$($n[0]).$($n[1]).$($n[2]).0"
    New-Item -ItemType Directory -Force build | Out-Null
    $versionFile = Join-Path $src "build\version_info.txt"
    @"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($($n[0]), $($n[1]), $($n[2]), 0), prodvers=($($n[0]), $($n[1]), $($n[2]), 0),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'HDRForge'),
      StringStruct('FileDescription', 'HDRForge - Windows HDR display profile editor'),
      StringStruct('FileVersion', '$ver'),
      StringStruct('InternalName', 'HDRForge'),
      StringStruct('LegalCopyright', 'GPL-3.0'),
      StringStruct('OriginalFilename', 'HDRForge.exe'),
      StringStruct('ProductName', 'HDRForge'),
      StringStruct('ProductVersion', '$ver')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content $versionFile -Encoding utf8

    if (-not $SkipTests) {
        & $py test_mhc2.py
        if ($LASTEXITCODE) { throw "Tests failed" }
    }

    $pyiArgs = @(
        "--noconfirm", "--clean",
        "--name", "HDRForge",
        "--onefile",         # a single exe that sits in the top folder of the repository
        "--windowed",        # no console window
        "--noupx",           # UPX-packed exes are flagged far more often
        "--version-file", $versionFile,
        "--add-data", "$src\static;static",   # absolute: relative paths resolve from --specpath
        "--exclude-module", "tkinter",
        "--exclude-module", "unittest",
        "--exclude-module", "pydoc",
        "--distpath", "dist",
        "--workpath", "build",
        "--specpath", "build"
    )
    if (Test-Path "$src\assets\HDRForge.ico") { $pyiArgs += @("--icon", "$src\assets\HDRForge.ico") }

    & $py -m PyInstaller @pyiArgs hdrforge.py
    if ($LASTEXITCODE) { throw "PyInstaller failed" }

    if ($Test) {
        Write-Host "Built test exe: $src\dist\HDRForge.exe"
    } else {
        # Stop, so a running HDRForge.exe that locks the file fails the build instead of passing.
        Copy-Item "dist\HDRForge.exe" (Join-Path $root "HDRForge.exe") -Force -ErrorAction Stop
        Write-Host "Built $root\HDRForge.exe"
    }
} finally {
    Pop-Location
}
