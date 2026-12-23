Set-StrictMode -Version Latest

# Pester 3 syntax (the version installed with Windows PowerShell on this machine):
#   powershell.exe -NoProfile -Command "Invoke-Pester -Path Tests/PowerShell/CreateTestContinuingGameFrom.Tests.ps1"
Describe 'CreateTestContinuingGameFrom MovesTurns' {
    BeforeAll {
        # Dot-sourcing the utils script initializes its run config eagerly; seed
        # an empty one so StrictMode does not trip over the unset variable.
        $Script:RunConfig = @{}
        . (Join-Path $PSScriptRoot '..\..\game-result-analysis-utils.ps1')
    }

    BeforeEach {
        $script:srcFolder = Join-Path $TestDrive 'game---abc123'
        New-Item -ItemType Directory -Path $script:srcFolder -Force | Out-Null
        $script:mapPath = Join-Path $script:srcFolder '229.txtmap'
        @(
            'mode=1v1'
            'player_index=0'
            'aUsername=Human.exe'
            'bUsername=imp25'
        ) | Set-Content -Path $script:mapPath -Encoding UTF8

        $script:trueMapPath = Join-Path $TestDrive 'dummy.truemap.txtmap'
        @(
            'mode=1v1'
            'aUsername=Human.exe'
            'bUsername=imp25'
        ) | Set-Content -Path $script:trueMapPath -Encoding UTF8

        $script:destRoot = Join-Path $TestDrive 'TestsDest'
        New-Item -ItemType Directory -Path $script:destRoot -Force | Out-Null
        '# dummy test file' | Set-Content -Path (Join-Path $script:destRoot 'test_Dummy.py') -Encoding UTF8

        $script:capturedMovesTurns = $null
    }

    function Mock-ReplayDumpWithMoves {
        Mock Invoke-ReplayTrueMapDump {
            param($Map, $Turn, $PlayerIndex, $MovesTurns, $NoVerify)
            $script:capturedMovesTurns = $MovesTurns
            $moves = @(
                [PSCustomObject]@{ PlayerIndex = 0; Username = 'Human.exe'; Moves = 'none' }
                [PSCustomObject]@{ PlayerIndex = 1; Username = 'imp25'; Moves = 'none' }
            )
            return [PSCustomObject]@{ Map = (Get-Item $script:trueMapPath); Moves = $moves }
        }
    }

    function Mock-ReplayDumpNull {
        Mock Invoke-ReplayTrueMapDump {
            param($Map, $Turn, $PlayerIndex, $MovesTurns, $NoVerify)
            $script:capturedMovesTurns = $MovesTurns
            return $null
        }
    }

    function Invoke-Ctc {
        param([hashtable]$ExtraParams = @{})
        $params = @{
            TestMapFile = $script:mapPath
            TestCategory = 'Dummy'
            TestName = 'should_do_the_thing'
            DestFolderRoot = $script:destRoot
        }
        foreach ($key in $ExtraParams.Keys) { $params[$key] = $ExtraParams[$key] }
        $null = Create-TestContinuingGameFrom @params
        return Get-Content -Path (Join-Path $script:destRoot 'test_Dummy.py') -Raw -Encoding UTF8
    }

    function Invoke-Cuc {
        param([hashtable]$ExtraParams = @{})
        $unitRoot = Join-Path $TestDrive 'UnitTestsDest'
        New-Item -ItemType Directory -Path $unitRoot -Force | Out-Null
        '# dummy unit test file' | Set-Content -Path (Join-Path $unitRoot 'test_Dummy.py') -Encoding UTF8
        $params = @{
            TestMapFile = $script:mapPath
            TestCategory = 'Dummy'
            TestName = 'should_do_the_thing'
            DestFolderRoot = $unitRoot
        }
        foreach ($key in $ExtraParams.Keys) { $params[$key] = $ExtraParams[$key] }
        $null = Create-UnitTestContinuingGameFrom @params
        return Get-Content -Path (Join-Path $unitRoot 'test_Dummy.py') -Raw -Encoding UTF8
    }

    It 'ctc without -MovesTurns imports 30 moves and emits turns=5' {
        Mock-ReplayDumpWithMoves
        $content = Invoke-Ctc
        $script:capturedMovesTurns | Should Be 30
        $content | Should Match '# replay moves for the 30 turns after turn 229'
        $content | Should Match 'turns=5\)'
    }

    It 'ctc with -MovesTurns 21 imports 21 moves and emits turns=21' {
        Mock-ReplayDumpWithMoves
        $content = Invoke-Ctc -ExtraParams @{ MovesTurns = 21 }
        $script:capturedMovesTurns | Should Be 21
        $content | Should Match '# replay moves for the 21 turns after turn 229'
        $content | Should Match 'turns=21\)'
    }

    It 'ctc with explicit -MovesTurns 30 emits turns=30' {
        Mock-ReplayDumpWithMoves
        $content = Invoke-Ctc -ExtraParams @{ MovesTurns = 30 }
        $script:capturedMovesTurns | Should Be 30
        $content | Should Match '# replay moves for the 30 turns after turn 229'
        $content | Should Match 'turns=30\)'
    }

    It 'ctc with -MovesTurns 0 disables capture and keeps turns=5' {
        Mock-ReplayDumpNull
        $content = Invoke-Ctc -ExtraParams @{ MovesTurns = 0 }
        $script:capturedMovesTurns | Should Be 0
        $content | Should Match 'turns=5\)'
    }

    It 'cuc without -MovesTurns imports 30 moves and emits turns=5' {
        Mock-ReplayDumpWithMoves
        $content = Invoke-Cuc
        $script:capturedMovesTurns | Should Be 30
        $content | Should Match '# replay moves for the 30 turns after turn 229'
        $content | Should Match 'turns=5\)'
    }

    It 'cuc with -MovesTurns 17 imports 17 moves and emits turns=17' {
        Mock-ReplayDumpWithMoves
        $content = Invoke-Cuc -ExtraParams @{ MovesTurns = 17 }
        $script:capturedMovesTurns | Should Be 17
        $content | Should Match '# replay moves for the 17 turns after turn 229'
        $content | Should Match 'turns=17\)'
    }

    It 'Invoke-ReplayTrueMapDump defaults MovesTurns to 30' {
        $tokens = $null
        $parseErrors = $null
        $utilsPath = Join-Path $PSScriptRoot '..\..\game-result-analysis-utils.ps1'
        $fileAst = [System.Management.Automation.Language.Parser]::ParseFile($utilsPath, [ref]$tokens, [ref]$parseErrors)
        $funcAst = $fileAst.Find({
            param($node)
            $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
                $node.Name -eq 'Invoke-ReplayTrueMapDump'
        }, $true)
        $funcAst | Should Not BeNullOrEmpty
        $paramAst = $funcAst.Body.ParamBlock.Parameters |
            Where-Object { $_.Name.VariablePath.UserPath -eq 'MovesTurns' }
        $paramAst | Should Not BeNullOrEmpty
        $paramAst.DefaultValue.Extent.Text | Should Be '30'
    }
}
