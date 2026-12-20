$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
& "$PSScriptRoot\runner\.venv\Scripts\python.exe" -m zoom_classroom.local_web @args
