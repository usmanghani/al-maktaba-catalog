<?php
// Reverse proxy for chat.alahazratnetwork.org -> local Python service on 127.0.0.1:8095.
// Deploy as index.php in the subdomain document root.  Streams SSE responses.
$target = 'http://127.0.0.1:8095' . ($_SERVER['REQUEST_URI'] ?? '/');
$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$headers = [];
foreach ($_SERVER as $k => $v) {
    if (strpos($k, 'HTTP_') === 0) {
        $name = str_replace(' ', '-', ucwords(strtolower(substr($k, 5)), '_'));
        if (in_array(strtolower($name), ['host', 'connection', 'content-length'], true)) continue;
        $headers[] = $name . ': ' . $v;
    }
}
if (!empty($_SERVER['CONTENT_TYPE'])) $headers[] = 'Content-Type: ' . $_SERVER['CONTENT_TYPE'];
if (!empty($_SERVER['HTTP_COOKIE'])) $headers[] = 'Cookie: ' . $_SERVER['HTTP_COOKIE'];
$body = in_array($method, ['POST', 'PUT', 'PATCH'], true) ? file_get_contents('php://input') : null;
$ch = curl_init($target);
curl_setopt_array($ch, [
    CURLOPT_CUSTOMREQUEST => $method,
    CURLOPT_HTTPHEADER => $headers,
    CURLOPT_RETURNTRANSFER => false,
    CURLOPT_HEADER => false,
    CURLOPT_FOLLOWLOCATION => false,
    CURLOPT_TIMEOUT => 0,
]);
if ($body !== null && $body !== '') curl_setopt($ch, CURLOPT_POSTFIELDS, $body);
curl_setopt($ch, CURLOPT_HEADERFUNCTION, function ($ch, $line) {
    $len = strlen($line);
    if (stripos($line, 'Transfer-Encoding:') === 0 || stripos($line, 'Connection:') === 0) return $len;
    header(rtrim($line));
    return $len;
});
curl_setopt($ch, CURLOPT_WRITEFUNCTION, function ($ch, $chunk) {
    echo $chunk;
    if (ob_get_level() > 0) @ob_flush();
    @flush();
    return strlen($chunk);
});
curl_exec($ch);
if (curl_errno($ch)) { http_response_code(502); echo 'Proxy error'; }
curl_close($ch);
