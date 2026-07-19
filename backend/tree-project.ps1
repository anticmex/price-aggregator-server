# tree-project.ps1
# Структура проекта price-aggregator с исключениями

$root = "."
$excludeDirs = @(
    "chrome_profiles",
    "migrations",
    "scripts_archive",
    "__pycache__",
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    ".pytest_cache",
    ".mypy_cache",
    ".idea",
    ".vscode"
)
$includeExts = @(".py", ".js", ".sql", ".json", ".md", ".html", ".css", ".yaml", ".yml", ".toml", ".txt", ".sh", ".ps1", ".ini", ".env")

$maxDepth = 10

function Should-Exclude($path) {
    foreach ($ed in $excludeDirs) {
        if ($path -like "*\$ed*") { return $true }
    }
    return $false
}

function Has-RelevantChildren($dir, $depth) {
    if ($depth -ge $maxDepth) { return $false }
    try {
        $items = Get-ChildItem -Path $dir.FullName -ErrorAction SilentlyContinue
        foreach ($item in $items) {
            if (Should-Exclude $item.FullName) { continue }
            if ($item.PSIsContainer) {
                if (Has-RelevantChildren $item ($depth + 1)) { return $true }
            } else {
                $ext = $item.Extension.ToLower()
                if ($includeExts -contains $ext -or $includeExts -contains $ext.ToLower()) { return $true }
            }
        }
    } catch {}
    return $false
}

function Print-Tree($dir, $prefix, $depth) {
    if ($depth -ge $maxDepth) { return }
    try {
        $items = Get-ChildItem -Path $dir.FullName -ErrorAction SilentlyContinue |
            Where-Object { -not (Should-Exclude $_.FullName) } |
            Sort-Object { -not $_.PSIsContainer }, Name

        $dirs = $items | Where-Object { $_.PSIsContainer }
        $files = $items | Where-Object { -not $_.PSIsContainer } |
            Where-Object { $includeExts -contains $_.Extension.ToLower() }

        $all = @($dirs) + @($files)
        $total = $all.Count
        $i = 0

        foreach ($item in $all) {
            $i++
            $isLast = ($i -eq $total)
            $branch = if ($isLast) { "└── " } else { "├── " }
            $childPrefix = if ($isLast) { "$prefix    " } else { "$prefix│   " }

            if ($item.PSIsContainer) {
                Write-Output "$prefix$branch$($item.Name)/"
                Print-Tree $item $childPrefix ($depth + 1)
            } else {
                $size = if ($item.Length -lt 1024) { "$($item.Length)B" }
                        elseif ($item.Length -lt 1048576) { "{0:N1}KB" -f ($item.Length / 1024) }
                        else { "{0:N1}MB" -f ($item.Length / 1048576) }
                Write-Output "$prefix$branch$($item.Name)  ($size)"
            }
        }
    } catch {
        Write-Output "$prefix[Ошибка доступа: $($_.Exception.Message)]"
    }
}

$rootDir = Get-Item $root
Write-Output "$($rootDir.Name)/"
Print-Tree $rootDir "" 0

# Статистика
$allFiles = Get-ChildItem -Path $root -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { -not (Should-Exclude $_.FullName) -and ($includeExts -contains $_.Extension.ToLower()) }
$totalLines = 0
$extStats = @{}
foreach ($f in $allFiles) {
    $ext = $f.Extension.ToLower()
    $extStats[$ext] = ($extStats[$ext] ?? 0) + 1
    try {
        $lines = (Get-Content $f.FullName -ErrorAction SilentlyContinue | Measure-Object).Count
        $totalLines += $lines
    } catch {}
}
Write-Output ""
Write-Output "=== СТАТИСТИКА ==="
Write-Output "Всего файлов: $($allFiles.Count)"
Write-Output "Всего строк: ~$totalLines"
Write-Output "По расширениям:"
$extStats.GetEnumerator() | Sort-Object Name | ForEach-Object { Write-Output "  $($_.Key): $($_.Value)" }