# Internal formatting/classification helpers for game-result-analysis-utils.ps1.
# This file is dot-sourced by the root importer script; it is not a standalone CLI tool.

function ConvertTo-PythonStringLiteral {
    param(
        [Parameter(Mandatory = $true)]
        [AllowEmptyString()]
        [string]$Value
    )

    $builder = New-Object System.Text.StringBuilder
    [void]$builder.Append("'")
    foreach ($char in $Value.ToCharArray()) {
        $code = [int]$char
        if ($char -eq [char]0x27) {
            [void]$builder.Append("\'")
        }
        elseif ($char -eq [char]0x5c) {
            [void]$builder.Append("\\")
        }
        elseif ($char -eq "`n") {
            [void]$builder.Append("\n")
        }
        elseif ($char -eq "`r") {
            [void]$builder.Append("\r")
        }
        elseif ($char -eq "`t") {
            [void]$builder.Append("\t")
        }
        elseif ($code -lt 32 -or $code -eq 127) {
            [void]$builder.Append(('\x{0:x2}' -f $code))
        }
        else {
            [void]$builder.Append($char)
        }
    }
    [void]$builder.Append("'")
    return $builder.ToString()
}

function ConvertTo-TxtmapKeyValueData {
    param(
        [Parameter(Mandatory = $true)]
        [AllowEmptyString()]
        [string[]]$Lines
    )

    $data = @{}
    foreach ($line in $Lines) {
        if ($null -eq $line) {
            continue
        }
        $separatorIndex = $line.IndexOf('=')
        if ($separatorIndex -le 0) {
            continue
        }
        $key = $line.Substring(0, $separatorIndex).Trim()
        if ($key.Length -eq 0) {
            continue
        }
        $data[$key] = $line.Substring($separatorIndex + 1).Trim()
    }
    return $data
}

function Read-TxtmapKeyValueData {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    return ConvertTo-TxtmapKeyValueData -Lines ([string[]](Get-Content -Path $Path -Encoding UTF8))
}

function Get-ReplayGamePlayerLayout {
    param(
        [Parameter(Mandatory = $true)]
        [hashtable]$Footer
    )

    $usernames = @{}
    $playerCount = 0
    foreach ($key in @($Footer.Keys)) {
        if ("$key" -match '^([a-p])Username$') {
            $index = 'abcdefghijklmnop'.IndexOf($Matches[1])
            $usernames[$index] = [string]$Footer[$key]
            if ($index + 1 -gt $playerCount) {
                $playerCount = $index + 1
            }
        }
    }

    $teams = $null
    if ($Footer.ContainsKey('teams') -and -not [string]::IsNullOrWhiteSpace([string]$Footer['teams'])) {
        $teamList = New-Object 'System.Collections.Generic.List[int]'
        foreach ($part in ([string]$Footer['teams']).Split(',')) {
            $team = 0
            if (-not [int]::TryParse($part.Trim(), [ref]$team)) {
                throw "Unable to parse teams footer value '$($Footer['teams'])'"
            }
            $teamList.Add($team)
        }
        $teams = $teamList.ToArray()
        if ($teamList.Count -gt $playerCount) {
            $playerCount = $teamList.Count
        }
    }

    $mode = ''
    if ($Footer.ContainsKey('mode')) {
        $mode = [string]$Footer['mode']
    }

    $isExactly2v2 = $false
    if ($null -ne $teams -and $teams.Count -eq 4) {
        $teamCounts = @{}
        foreach ($team in $teams) {
            if (-not $teamCounts.ContainsKey($team)) {
                $teamCounts[$team] = 0
            }
            $teamCounts[$team] = [int]$teamCounts[$team] + 1
        }
        if ($teamCounts.Count -eq 2) {
            $isExactly2v2 = $true
            foreach ($count in $teamCounts.Values) {
                if ($count -ne 2) {
                    $isExactly2v2 = $false
                }
            }
        }
    }

    $referenceStyle = 'PlayerNames'
    if ($isExactly2v2) {
        $referenceStyle = 'TwoVTwo'
    }
    elseif ($mode -ieq '1v1' -or ([string]::IsNullOrWhiteSpace($mode) -and $playerCount -eq 2)) {
        $referenceStyle = 'OneVOne'
    }

    return [PSCustomObject]@{
        ReferenceStyle = $referenceStyle
        IsExactly2v2 = $isExactly2v2
        PlayerCount = $playerCount
        Teams = $teams
        Mode = $mode
        Usernames = $usernames
    }
}

function Get-Expected2v2EnemyGeneralPlayerIndex {
    param(
        [Parameter(Mandatory = $true)]
        $Layout,

        [Parameter(Mandatory = $true)]
        [int]$BotPlayerIndex,

        [Parameter(Mandatory = $true)]
        [hashtable]$Footer
    )

    if ($null -eq $Layout.Teams -or $BotPlayerIndex -lt 0 -or $BotPlayerIndex -ge $Layout.Teams.Count) {
        throw "Cannot resolve 2v2 enemies for bot player $BotPlayerIndex without a valid teams footer."
    }

    $botTeam = $Layout.Teams[$BotPlayerIndex]
    $enemyIndexes = New-Object 'System.Collections.Generic.List[int]'
    for ($index = 0; $index -lt $Layout.Teams.Count; $index++) {
        if ($Layout.Teams[$index] -ne $botTeam) {
            $enemyIndexes.Add($index)
        }
    }
    if ($enemyIndexes.Count -eq 0) {
        throw "Cannot resolve 2v2 enemies for bot player ${BotPlayerIndex}: teams footer has no opposing team."
    }

    if ($Footer.ContainsKey('bot_target_player')) {
        $targetPlayer = -1
        if ([int]::TryParse([string]$Footer['bot_target_player'], [ref]$targetPlayer) -and $enemyIndexes.Contains($targetPlayer)) {
            return $targetPlayer
        }
    }

    foreach ($index in $enemyIndexes) {
        $char = 'abcdefghijklmnop'[$index]
        $deadKey = "${char}Dead"
        if ($Footer.ContainsKey($deadKey) -and ([string]$Footer[$deadKey]) -ieq 'true') {
            continue
        }
        return $index
    }

    return $enemyIndexes[0]
}

function Get-ReplayMovePlayerExpression {
    param(
        [Parameter(Mandatory = $true)]
        [int]$PlayerIndex,

        [Parameter(Mandatory = $true)]
        [int]$BotPlayerIndex,

        [Parameter(Mandatory = $true)]
        $Layout,

        [Parameter(Mandatory = $true)]
        [AllowEmptyString()]
        [string]$Username,

        [Parameter(Mandatory = $true)]
        [hashtable]$Footer
    )

    if ($PlayerIndex -eq $BotPlayerIndex) {
        return 'general.player'
    }

    if ($Layout.ReferenceStyle -eq 'OneVOne') {
        return 'enemyGeneral.player'
    }

    if ($Layout.ReferenceStyle -eq 'TwoVTwo') {
        if ($PlayerIndex -lt 0 -or $PlayerIndex -ge $Layout.Teams.Count -or $BotPlayerIndex -lt 0 -or $BotPlayerIndex -ge $Layout.Teams.Count) {
            throw "Cannot resolve 2v2 player reference for player $PlayerIndex (bot $BotPlayerIndex) without a valid teams footer."
        }
        if ($Layout.Teams[$PlayerIndex] -eq $Layout.Teams[$BotPlayerIndex]) {
            return 'allyGen.player'
        }
        $enemyGeneralIndex = Get-Expected2v2EnemyGeneralPlayerIndex -Layout $Layout -BotPlayerIndex $BotPlayerIndex -Footer $Footer
        if ($PlayerIndex -eq $enemyGeneralIndex) {
            return 'enemyGeneral.player'
        }
        return 'enemyAllyGen.player'
    }

    if ($Layout.ReferenceStyle -eq 'PlayerNames') {
        if ([string]::IsNullOrEmpty($Username)) {
            throw "Cannot generate a username lookup for replay player $PlayerIndex because the replay username is blank."
        }
        $usernameLiteral = ConvertTo-PythonStringLiteral -Value $Username
        return "self.get_player_index_by_name(map, $usernameLiteral)"
    }

    throw "Unknown replay player reference style '$($Layout.ReferenceStyle)'."
}
