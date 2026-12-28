<?php
// Reverse proxy for https://www.alahazratnetwork.org/chat/... -> local Python service 127.0.0.1:8095.
// Loaded by wp-content/mu-plugins/alahazrat-chat-path.php only for /chat paths.
// Rewrites absolute app paths and Location/Set-Cookie headers so the app works under /chat.

$raw_uri = $_SERVER['REQUEST_URI'] ?? '/';
$parts = parse_url($raw_uri);
$path = $parts['path'] ?? '/';
if ($path !== '/chat' && strpos($path, '/chat/') !== 0) {
    return;
}
$sub = substr($path, 5);
if ($sub === '' || $sub === false) $sub = '/';
if ($sub[0] !== '/') $sub = '/' . $sub;
$qs = $parts['query'] ?? '';
$target = 'http://127.0.0.1:8095' . $sub . ($qs !== '' ? '?' . $qs : '');

while (ob_get_level() > 0) { @ob_end_clean(); }
@ini_set('zlib.output_compression', '0');
@ini_set('output_buffering', '0');
if (function_exists('set_time_limit')) @set_time_limit(0);
header('Cache-Control: no-store, no-cache, must-revalidate, private, max-age=0', true);
header('Pragma: no-cache', true);
header('X-Accel-Expires: 0', true);

$method = strtoupper($_SERVER['REQUEST_METHOD'] ?? 'GET');
$headers = [];
foreach ($_SERVER as $k => $v) {
    if (strpos($k, 'HTTP_') !== 0) continue;
    $name = str_replace(' ', '-', ucwords(strtolower(substr($k, 5)), '_'));
    $low = strtolower($name);
    if (in_array($low, ['host', 'connection', 'content-length', 'accept-encoding', 'x-forwarded-prefix', 'x-forwarded-proto', 'x-forwarded-host'], true)) continue;
    $headers[] = $name . ': ' . $v;
}
if (!empty($_SERVER['CONTENT_TYPE'])) $headers[] = 'Content-Type: ' . $_SERVER['CONTENT_TYPE'];
$headers[] = 'Host: www.alahazratnetwork.org';
$headers[] = 'X-Forwarded-Proto: https';
$headers[] = 'X-Forwarded-Host: www.alahazratnetwork.org';
$headers[] = 'X-Forwarded-Prefix: /chat';

$body = in_array($method, ['POST', 'PUT', 'PATCH'], true) ? file_get_contents('php://input') : null;
$ch = curl_init($target);
$rewrite = false;
$is_html = false;
$buffer = '';
curl_setopt_array($ch, [
    CURLOPT_CUSTOMREQUEST => $method,
    CURLOPT_HTTPHEADER => $headers,
    CURLOPT_RETURNTRANSFER => false,
    CURLOPT_HEADER => false,
    CURLOPT_FOLLOWLOCATION => false,
    CURLOPT_TIMEOUT => 0,
    CURLOPT_CONNECTTIMEOUT => 15,
]);
if ($method === 'HEAD') curl_setopt($ch, CURLOPT_NOBODY, true);
if ($body !== null && $body !== '') curl_setopt($ch, CURLOPT_POSTFIELDS, $body);

curl_setopt($ch, CURLOPT_HEADERFUNCTION, function ($ch, $line) use (&$rewrite, &$is_html) {
    $len = strlen($line);
    $trim = trim($line);
    if ($trim === '') return $len;
    if (preg_match('~^HTTP/\S+\s+(\d+)~', $trim, $m)) {
        http_response_code((int)$m[1]);
        return $len;
    }
    if (stripos($line, 'Transfer-Encoding:') === 0 || stripos($line, 'Connection:') === 0 || stripos($line, 'Content-Length:') === 0) {
        return $len;
    }
    $lowline = strtolower(trim($line));
    if (strpos($lowline, 'cache-control:') === 0 || strpos($lowline, 'expires:') === 0
        || strpos($lowline, 'etag:') === 0 || strpos($lowline, 'last-modified:') === 0
        || strpos($lowline, 'age:') === 0 || strpos($lowline, 'pragma:') === 0) {
        return $len;
    }
    if (stripos($line, 'Location:') === 0) {
        $val = trim(substr($line, 9));
        if ($val !== '' && $val[0] === '/' && strpos($val, '/chat') !== 0) {
            $val = '/chat' . $val;
        } elseif (preg_match('~^https?://www\.alahazratnetwork\.org/(?!chat(?:/|$))~i', $val)) {
            $val = preg_replace('~^(https?://www\.alahazratnetwork\.org)~i', '$1/chat', $val);
        }
        header('Location: ' . $val, true);
        return $len;
    }
    if (stripos($line, 'Set-Cookie:') === 0) {
        $line = preg_replace_callback('~;\s*Path=([^;\r\n]*)~i', function ($m) {
            $p = trim($m[1]);
            if ($p === '' || $p === '/') {
                $p = '/chat';
            } elseif (strpos($p, '/chat') !== 0) {
                $p = '/chat' . $p;
            }
            return '; Path=' . $p;
        }, $line);
        header(trim($line), false);
        return $len;
    }
    if (stripos($line, 'Content-Type:') === 0) {
        $ct = strtolower(trim(substr($line, 13)));
        $is_html = strpos($ct, 'text/html') !== false;
        $rewrite = (strpos($ct, 'text/html') !== false
            || strpos($ct, 'javascript') !== false
            || strpos($ct, 'text/css') !== false
            || strpos($ct, 'application/json') !== false
            || strpos($ct, 'application/xml') !== false
            || strpos($ct, 'text/xml') !== false
            || strpos($ct, 'application/rss+xml') !== false);
    }
    header($trim, false);
    return $len;
});

curl_setopt($ch, CURLOPT_WRITEFUNCTION, function ($ch, $chunk) use (&$rewrite, &$buffer) {
    if ($rewrite) {
        $buffer .= $chunk;
        return strlen($chunk);
    }
    echo $chunk;
    if (ob_get_level() > 0) @ob_flush();
    @flush();
    return strlen($chunk);
});

curl_exec($ch);
if (curl_errno($ch)) {
    http_response_code(502);
    echo 'Proxy error';
}
curl_close($ch);

if ($rewrite && $buffer !== '') {
    $pattern = '~(?<=["\'`(=])/(?=(?:static|api|auth|share|feed|audio|read|classic|sw\.js|manifest\.webmanifest|icon\.svg|offline\.html)(?:[/?#"\'&]|$))~';
    $buffer = preg_replace($pattern, '/chat/', $buffer);
    // Root-relative app navigation in JS/HTML (keep other '/' usages intact).
    $buffer = str_replace(["'/?", '"/?'], ["'/chat/?", '"/chat/?'], $buffer);
    $buffer = str_replace("encodeURIComponent(id) : '/');", "encodeURIComponent(id) : '/chat/');", $buffer);
    $buffer = str_replace("|| '/'", "|| '/chat/'", $buffer);
    $buffer = str_replace(['href="/"', "href='/'"], ['href="/chat/"', "href='/chat/'"], $buffer);
    if ($is_html) {
        $buffer = preg_replace_callback(
            '~(/chat/static/[A-Za-z0-9._/-]+)(\?[^"\'<>\s]*)?~',
            function ($m) { return $m[1] . (!empty($m[2]) ? $m[2] . '&pc=2' : '?pc=2'); },
            $buffer
        );
    }
    echo $buffer;
}
