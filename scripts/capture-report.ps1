param([string]$Chrome = 'C:/Program Files/Google/Chrome/Application/chrome.exe')

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$reports = (Resolve-Path -LiteralPath (Join-Path $root 'reports')).Path
$assets = (Resolve-Path -LiteralPath (Join-Path $root 'assets')).Path
$profile = Join-Path $reports ('chrome-capture-' + [Guid]::NewGuid().ToString('N'))
$cancel = [Threading.CancellationTokenSource]::new(90000)
$socket = [Net.WebSockets.ClientWebSocket]::new()
$browser = $null
$script:messageId = 0

function Invoke-Cdp($method, $parameters) {
    $script:messageId += 1
    $packet = @{id=$script:messageId; method=$method; params=$parameters} |
        ConvertTo-Json -Compress -Depth 16
    $send = [ArraySegment[byte]]::new([Text.Encoding]::UTF8.GetBytes($packet))
    $socket.SendAsync($send, [Net.WebSockets.WebSocketMessageType]::Text, $true, $cancel.Token).GetAwaiter().GetResult() | Out-Null
    $buffer = [ArraySegment[byte]]::new([byte[]]::new(65536))
    do {
        $body = [IO.MemoryStream]::new()
        try {
            do {
                $part = $socket.ReceiveAsync($buffer, $cancel.Token).GetAwaiter().GetResult()
                if ($part.MessageType -ne [Net.WebSockets.WebSocketMessageType]::Text) {
                    throw 'Chrome closed the DevTools connection.'
                }
                $body.Write($buffer.Array, 0, $part.Count)
            } until ($part.EndOfMessage)
            $reply = [Text.Encoding]::UTF8.GetString($body.ToArray()) | ConvertFrom-Json
        } finally { $body.Dispose() }
    } until ($reply.id -eq $script:messageId)
    if ($reply.error) { throw "Chrome command failed: $method" }
    $reply.result
}

function Evaluate($expression) {
    $reply = Invoke-Cdp 'Runtime.evaluate' @{expression=$expression; returnByValue=$true}
    if ($reply.exceptionDetails) { throw 'Browser evaluation failed.' }
    $reply.result.value
}

function Assert-Browser($expression, $check) {
    if (-not (Evaluate $expression)) { throw "Browser check failed: $check" }
}

function Open-Report($relativePath) {
    $file = (Resolve-Path -LiteralPath (Join-Path $reports $relativePath)).Path
    $expected = [Uri]::new($file).AbsoluteUri | ConvertTo-Json -Compress
    Invoke-Cdp 'Page.navigate' @{url=[Uri]::new($file).AbsoluteUri} | Out-Null
    do {
        $ready = Evaluate "location.href === $expected && document.readyState === 'complete' && !!document.querySelector('#overview')"
        if (-not $ready) { Start-Sleep -Milliseconds 100 }
    } until ($ready)
}

function Set-Viewport($width, $height) {
    Invoke-Cdp 'Emulation.setDeviceMetricsOverride' @{
        width=$width; height=$height; deviceScaleFactor=1; mobile=$false
    } | Out-Null
}

function Set-Theme($theme) {
    Invoke-Cdp 'Emulation.setEmulatedMedia' @{
        features=@(@{name='prefers-color-scheme';value=$theme})
    } | Out-Null
}

function Save-Capture($path, $clip) {
    $image = Invoke-Cdp 'Page.captureScreenshot' @{
        format='png'; captureBeyondViewport=$true; clip=$clip
    }
    [IO.File]::WriteAllBytes($path, [Convert]::FromBase64String($image.data))
}

function Capture-Section($id, $name) {
    $r = Evaluate "(() => { const r = document.querySelector('$id').getBoundingClientRect(); return {x:r.x, y:r.y + scrollY, width:r.width, height:r.height}; })()"
    Save-Capture (Join-Path $assets $name) @{
        x=[Math]::Round($r.x-12); y=[Math]::Round($r.y-12)
        width=[Math]::Ceiling($r.width+24); height=[Math]::Ceiling($r.height+24); scale=1
    }
}

New-Item -ItemType Directory -Path $profile | Out-Null
try {
    $launch = @(
        '--headless','--disable-gpu','--no-first-run','--no-default-browser-check',
        '--disable-background-networking','--disable-sync','--no-proxy-server',
        '--disable-default-apps','--disable-extensions','--disable-component-update',
        '--host-resolver-rules="MAP * ~NOTFOUND"','--remote-debugging-address=127.0.0.1',
        '--remote-debugging-port=0',('--user-data-dir="' + $profile + '"'),'about:blank'
    )
    $browser = Start-Process -FilePath $Chrome -ArgumentList $launch -WindowStyle Hidden -PassThru
    $portFile = Join-Path $profile 'DevToolsActivePort'
    while (-not (Test-Path -LiteralPath $portFile)) {
        $cancel.Token.ThrowIfCancellationRequested()
        Start-Sleep -Milliseconds 100
    }
    $port = [int](Get-Content -LiteralPath $portFile -TotalCount 1)
    $targets = Invoke-RestMethod -Uri "http://127.0.0.1:$port/json/list" -TimeoutSec 4
    $page = $targets | Where-Object { $_.type -eq 'page' } | Select-Object -First 1
    $address = [Uri]$page.webSocketDebuggerUrl
    if ($address.Host -ne '127.0.0.1' -or $address.Port -ne $port) { throw 'Invalid Chrome address.' }
    $socket.Options.Proxy = $null
    $socket.ConnectAsync($address, $cancel.Token).GetAwaiter().GetResult() | Out-Null

    Set-Viewport 1360 960
    Open-Report 'report.html'
    Assert-Browser "document.querySelectorAll('.endpoint').length === 7 && document.querySelectorAll('.endpoint[open]').length === 5" 'demo verdicts'
    Assert-Browser "performance.getEntriesByType('resource').length === 0" 'self-contained report'
    $contrast = @"
(() => {
  const css = getComputedStyle(document.documentElement);
  const luminance = key => {
    const raw = css.getPropertyValue("--" + key).trim().slice(1);
    const hex = raw.length === 3 ? [...raw].map(value => value + value).join("") : raw;
    const rgb = hex.match(/../g).map(value => parseInt(value, 16) / 255);
    return rgb.map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055)**2.4)
      .reduce((sum, value, i) => sum + value * [.2126, .7152, .0722][i], 0);
  };
  const ratio = (foreground, background) => {
    const a = luminance(foreground), b = luminance(background);
    return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
  };
  return [["ink", "surface"], ["muted", "surface"], ["muted", "bg"], ["accent", "surface"],
    ["good", "good-bg"], ["bad", "bad-bg"], ["warn", "warn-bg"]]
    .every(([ink, bg]) => ratio(ink, bg) >= 4.5) && ratio("control", "surface") >= 3;
})()
"@
    foreach ($theme in @('light','dark')) {
        Set-Theme $theme
        $expected = if ($theme -eq 'light') { 'rgb(241, 245, 251)' } else { 'rgb(11, 18, 32)' }
        Assert-Browser "getComputedStyle(document.body).backgroundColor === '$expected'" "$theme palette"
        Assert-Browser $contrast "$theme text and control contrast"
        Save-Capture (Join-Path $assets "report-$theme.png") @{
            x=0; y=0; width=1360; height=960; scale=1
        }
    }
    Capture-Section '#drift' 'report-drift.png'
    $controls = @"
(() => {
  const visible = () => [...document.querySelectorAll(".endpoint:not([hidden])")];
  const select = (id, value) => {
    const input = document.querySelector(id);
    input.value = value;
    input.dispatchEvent(new Event("change"));
  };
  const search = value => {
    const input = document.querySelector("#query");
    input.value = value;
    input.dispatchEvent(new Event("input"));
  };
  select("#filter", "warnings");
  if (visible().length !== 1 || !visible()[0].textContent.includes("Flaky")) return false;
  select("#filter", "passed");
  if (visible().length !== 2) return false;
  select("#filter", "drift");
  if (visible().length !== 1) return false;
  select("#filter", "all");
  select("#sort", "latency");
  if (!visible().every((row, i, all) => !i || +row.dataset.latency <= +all[i-1].dataset.latency)) return false;
  select("#sort", "name");
  if (!visible()[0].textContent.includes("Broken contract")) return false;
  search("missing");
  if (visible().length || document.querySelector("#empty-filter").hidden) return false;
  search("");
  select("#filter", "failed");
  if (visible().length !== 5) return false;
  document.querySelector("#expand").click();
  if (!visible().every(item => item.open)) return false;
  document.querySelector("#collapse").click();
  if (visible().some(item => item.open)) return false;
  visible()[0].querySelector("summary").click();
  return visible()[0].open;
})()
"@
    Assert-Browser $controls 'search, filters, sorting and panel controls'
    Capture-Section '#endpoints' 'report-endpoints.png'
    Assert-Browser "document.querySelector('#theme').click(); document.documentElement.dataset.theme === 'light'" 'manual theme'
    Evaluate "try { localStorage.removeItem('endpointguard-report-theme') } catch {}" | Out-Null

    Open-Report 'visual/empty.html'
    Assert-Browser "!document.querySelector('#controls') && document.body.textContent.includes('No endpoint results')" 'empty report'
    Open-Report 'visual/passed.html'
    Assert-Browser "document.querySelectorAll('.endpoint.passed').length === 1 && document.querySelectorAll('.sample-dot').length === 1" 'single measurement'
    Open-Report 'visual/large.html'
    Assert-Browser "document.querySelectorAll('.endpoint').length === 100" 'large report'
    Open-Report 'visual/no-js.html'
    Assert-Browser "document.querySelector('#controls').hidden && document.querySelectorAll('.endpoint[open]').length === 2" 'no-script fallback'

    Set-Viewport 360 900
    Invoke-Cdp 'Emulation.setFocusEmulationEnabled' @{enabled=$true} | Out-Null
    Open-Report 'visual/text.html'
    Assert-Browser "document.documentElement.scrollWidth === document.documentElement.clientWidth" 'mobile horizontal overflow'
    Assert-Browser "!document.querySelector('.endpoint img') && !window.bad && document.querySelectorAll('.endpoint').length === 3" 'Unicode and inert markup'
    Evaluate "document.querySelector('#query').focus()" | Out-Null
    foreach ($event in @('rawKeyDown','keyUp')) {
        Invoke-Cdp 'Input.dispatchKeyEvent' @{
            type=$event; key='Tab'; code='Tab'; windowsVirtualKeyCode=9; nativeVirtualKeyCode=9
        } | Out-Null
    }
    Assert-Browser "document.activeElement.id === 'filter' && document.activeElement.matches(':focus-visible') && getComputedStyle(document.activeElement).outlineWidth === '3px'" 'keyboard focus'
    Save-Capture (Join-Path $reports 'visual/mobile.png') @{x=0; y=0; width=360; height=900; scale=1}
    Set-Theme 'light'
    Open-Report 'visual/warnings-drift.html'
    Assert-Browser "document.documentElement.scrollWidth === document.documentElement.clientWidth && document.querySelectorAll('.change').length === 2" 'mobile structural diff'
    Write-Output 'Chrome verified desktop and mobile rendering, interactions, and offline fixtures.'
} finally {
    if ($socket.State -eq [Net.WebSockets.WebSocketState]::Open) {
        try { Invoke-Cdp 'Browser.close' @{} | Out-Null } catch { }
    }
    $socket.Dispose()
    $cancel.Dispose()
    if ($null -ne $browser -and -not $browser.WaitForExit(3000)) {
        $browser.Kill()
        $null = $browser.WaitForExit(3000)
    }
    $resolved = (Resolve-Path -LiteralPath $profile).Path
    if ([IO.Path]::GetDirectoryName($resolved) -eq $reports -and
        [IO.Path]::GetFileName($resolved) -match '^chrome-capture-[a-f0-9]{32}$') {
        for ($attempt = 0; $attempt -lt 10; $attempt++) {
            try {
                Remove-Item -LiteralPath $resolved -Recurse -Force
                break
            } catch {
                if ($attempt -eq 9) { Write-Warning 'Could not remove the temporary Chrome profile.' }
                else { Start-Sleep -Milliseconds 200 }
            }
        }
    }
}
