<# Removes the two shortcuts install-shortcuts.ps1 made for the current user. Touches nothing else. #>
foreach ($dir in @([Environment]::GetFolderPath("Startup"), [Environment]::GetFolderPath("Programs"))) {
    $p = Join-Path $dir "Pattern Research.lnk"
    if (Test-Path $p) { Remove-Item $p -Force; Write-Host "Removed $p" }
}
