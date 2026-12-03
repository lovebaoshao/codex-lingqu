$ErrorActionPreference = 'Stop'
$allowedHosts = @(
    'ark-acg-cn-beijing.tos-cn-beijing.volces.com',
    'beauty-1378942524.cos.ap-shanghai.myqcloud.com'
)
try {
    $inputData = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $uri = [uri]$inputData.url
    if (-not $uri.IsAbsoluteUri -or $uri.Scheme -ne 'https' -or $uri.Port -ne 443 -or
        $uri.UserInfo -or $uri.DnsSafeHost -notin $allowedHosts) {
        [Console]::Error.WriteLine('unsupported-url')
        exit 2
    }
    $handler = [System.Net.Http.HttpClientHandler]::new()
    $handler.AllowAutoRedirect = $false
    $client = [System.Net.Http.HttpClient]::new($handler)
    try {
        $client.Timeout = [TimeSpan]::FromSeconds(20)
        $client.MaxResponseContentBufferSize = 67108864
        $client.DefaultRequestHeaders.Accept.ParseAdd('image/*')
        $response = $client.GetAsync($uri).GetAwaiter().GetResult()
        try {
            $status = [int]$response.StatusCode
            if ($status -ne 200) {
                [Console]::Error.WriteLine("HTTP $status")
                exit 3
            }
            $image = $response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
            $output = [Console]::OpenStandardOutput()
            $output.Write($image, 0, $image.Length)
            $output.Flush()
        } finally {
            $response.Dispose()
        }
    } finally {
        $client.Dispose()
    }
} catch {
    $errorInfo = $_.Exception
    $certificateError = $false
    while ($errorInfo) {
        if ($errorInfo -is [System.Security.Authentication.AuthenticationException] -and
            $errorInfo.Message -match 'certificate|证书') { $certificateError = $true }
        $errorInfo = $errorInfo.InnerException
    }
    if ($certificateError) {
        [Console]::Error.WriteLine('certificate')
        exit 4
    }
    [Console]::Error.WriteLine('transport')
    exit 1
}
