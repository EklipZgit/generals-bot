Set-StrictMode -Version Latest

# Pester 3 syntax (the version installed with Windows PowerShell on this machine):
#   powershell.exe -NoProfile -Command "Invoke-Pester -Path Tests/PowerShell/ReplayTestImportFormat.Tests.ps1"
Describe 'ReplayTestImportFormat' {
    BeforeAll {
        . (Join-Path $PSScriptRoot '..\..\game-result-analysis-utils-helpers\ReplayTestImportFormat.ps1')
    }

    It 'escapes Python single-quoted string literals without damaging unicode' {
        $unicodeSnowman = [char]0x2603
        $unicodeEmoji = [char]::ConvertFromUtf32(0x1F600)
        $value = "o'neil\$unicodeSnowman$unicodeEmoji"
        $expected = "'o\'neil\\" + $unicodeSnowman + $unicodeEmoji + "'"
        ConvertTo-PythonStringLiteral $value | Should Be $expected
        ConvertTo-PythonStringLiteral "a`nb" | Should Be "'a\nb'"
    }

    It 'uses general.player and enemyGeneral.player for 1v1 games' {
        $footer = @{
            'mode' = '1v1'
            'aUsername' = 'Human.exe'
            'bUsername' = 'imp25'
        }
        $layout = Get-ReplayGamePlayerLayout -Footer $footer
        $layout.ReferenceStyle | Should Be 'OneVOne'
        Get-ReplayMovePlayerExpression -PlayerIndex 0 -BotPlayerIndex 0 -Layout $layout -Username 'Human.exe' -Footer $footer | Should Be 'general.player'
        Get-ReplayMovePlayerExpression -PlayerIndex 1 -BotPlayerIndex 0 -Layout $layout -Username 'imp25' -Footer $footer | Should Be 'enemyGeneral.player'
    }

    It 'uses general/ally/enemy general variables for exact 2v2 games' {
        $footer = @{
            'mode' = 'team'
            'teams' = '1,1,2,2'
            'bot_target_player' = '2'
            'aUsername' = 'Human.exe'
            'bUsername' = 'Ally.exe'
            'cUsername' = 'EnemyOne.exe'
            'dUsername' = 'EnemyTwo.exe'
        }
        $layout = Get-ReplayGamePlayerLayout -Footer $footer
        $layout.ReferenceStyle | Should Be 'TwoVTwo'
        Get-ReplayMovePlayerExpression -PlayerIndex 0 -BotPlayerIndex 0 -Layout $layout -Username 'Human.exe' -Footer $footer | Should Be 'general.player'
        Get-ReplayMovePlayerExpression -PlayerIndex 1 -BotPlayerIndex 0 -Layout $layout -Username 'Ally.exe' -Footer $footer | Should Be 'allyGen.player'
        Get-ReplayMovePlayerExpression -PlayerIndex 2 -BotPlayerIndex 0 -Layout $layout -Username 'EnemyOne.exe' -Footer $footer | Should Be 'enemyGeneral.player'
        Get-ReplayMovePlayerExpression -PlayerIndex 3 -BotPlayerIndex 0 -Layout $layout -Username 'EnemyTwo.exe' -Footer $footer | Should Be 'enemyAllyGen.player'
    }

    It 'uses username lookup for non-1v1 two-player custom or FFA formats' {
        foreach ($mode in @('custom_team', 'ffa')) {
            $footer = @{
                mode = $mode
                aUsername = 'Human.exe'
                bUsername = 'imp25'
            }
            if ($mode -eq 'custom_team') {
                $footer['teams'] = '1,2'
            }
            $layout = Get-ReplayGamePlayerLayout -Footer $footer

            Get-ReplayMovePlayerExpression -PlayerIndex 1 -BotPlayerIndex 0 -Layout $layout -Username 'imp25' -Footer $footer |
                Should Be "self.get_player_index_by_name(map, 'imp25')"
        }
    }

    It 'uses username lookup for FFA and larger team games' {
        $footer = @{
            'mode' = 'ffa'
            'aUsername' = 'Human.exe'
            'bUsername' = 'imp25'
            'cUsername' = 'third player'
        }
        $layout = Get-ReplayGamePlayerLayout -Footer $footer
        $layout.ReferenceStyle | Should Be 'PlayerNames'
        Get-ReplayMovePlayerExpression -PlayerIndex 1 -BotPlayerIndex 0 -Layout $layout -Username 'imp25' -Footer $footer | Should Be "self.get_player_index_by_name(map, 'imp25')"

        $largeTeamFooter = @{
            'mode' = 'team'
            'teams' = '1,1,1,1,2,2,2,2'
            'aUsername' = 'Human.exe'
            'bUsername' = 'imp25'
        }
        $largeTeamLayout = Get-ReplayGamePlayerLayout -Footer $largeTeamFooter
        $largeTeamLayout.ReferenceStyle | Should Be 'PlayerNames'
        Get-ReplayMovePlayerExpression -PlayerIndex 1 -BotPlayerIndex 0 -Layout $largeTeamLayout -Username 'imp25' -Footer $largeTeamFooter | Should Be "self.get_player_index_by_name(map, 'imp25')"
    }

    It 'preserves whitespace-only usernames in generated lookups' {
        $footer = @{
            'mode' = 'ffa'
            'aUsername' = 'Human.exe'
            'bUsername' = '   '
            'cUsername' = 'third player'
        }
        $layout = Get-ReplayGamePlayerLayout -Footer $footer

        Get-ReplayMovePlayerExpression -PlayerIndex 1 -BotPlayerIndex 0 -Layout $layout -Username '   ' -Footer $footer |
            Should Be "self.get_player_index_by_name(map, '   ')"
    }

    It 'does not treat uneven four-player team splits as 2v2' {
        $footer = @{
            'mode' = 'team'
            'teams' = '1,1,1,2'
            'aUsername' = 'Human.exe'
            'bUsername' = 'imp25'
        }
        $layout = Get-ReplayGamePlayerLayout -Footer $footer
        $layout.ReferenceStyle | Should Be 'PlayerNames'
    }
}
