<?php
declare(strict_types=1);
/**
 * JSON + image API for the Alahazratnetwork OCR viewer and eval-set manager.
 *
 * Public GET: list sets, read sets/manifests/zips, view page images and prefill.
 * Mutations (POST/PATCH/DELETE) require X-Eval-Admin-Key matching EVAL_ADMIN_KEY
 * in ~/.config/alahazrat-chat/env.
 */
set_time_limit(180);
ini_set('display_errors', '0');
header('X-Content-Type-Options: nosniff');
if (function_exists('session_cache_limiter')) session_cache_limiter('');

$home = rtrim((string)(getenv('HOME') ?: $_SERVER['HOME'] ?? '/home/wp_n7efp3'), '/');

// CORS for same-family subdomains (viewers hosted under /ocr-viewer or /chat/ocr).
$origin = (string)($_SERVER['HTTP_ORIGIN'] ?? '');
$allowedOrigins = [
    'https://ocr.alahazratnetwork.org',
    'https://alahazratnetwork.org',
    'https://www.alahazratnetwork.org',
    'https://chat.alahazratnetwork.org',
];
if ($origin !== '' && in_array($origin, $allowedOrigins, true)) {
    header('Access-Control-Allow-Origin: ' . $origin);
    header('Vary: Origin');
    header('Access-Control-Allow-Methods: GET, POST, PATCH, DELETE, OPTIONS');
    header('Access-Control-Allow-Headers: Content-Type, X-Eval-Admin-Key');
}
if (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'OPTIONS') {
    http_response_code(204);
    exit;
}

function load_env(string $home): array {
    $env = [];
    $path = $home . '/.config/alahazrat-chat/env';
    if (is_file($path) && is_readable($path)) {
        foreach (file($path, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES) ?: [] as $line) {
            $line = trim($line);
            if ($line === '' || $line[0] === '#') continue;
            if (preg_match('/^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$/', $line, $m)) {
                $val = trim($m[2]);
                if (strlen($val) >= 2 && (($val[0] === '"' && substr($val, -1) === '"') || ($val[0] === "'" && substr($val, -1) === "'"))) {
                    $val = substr($val, 1, -1);
                }
                $env[$m[1]] = $val;
            }
        }
    }
    return $env;
}

function json_out($data, int $status = 200, array $headers = []): void {
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store, no-cache, must-revalidate, max-age=0');
    header('Pragma: no-cache');
    foreach ($headers as $k => $v) header($k . ': ' . $v);
    echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    exit;
}

function run_cli(string $home, string $action, string $arg1 = '', string $arg2 = '', array $body = []): array {
    $script = $home . '/alahazrat-chat/scripts/eval_store_cli.py';
    $cmd = ['/usr/bin/python3', $script, $action, $arg1, $arg2];
    $descriptors = [
        0 => ['pipe', 'r'],
        1 => ['pipe', 'w'],
        2 => ['pipe', 'w'],
    ];
    $cfg = load_env($home);
    $env = array_merge([
        'HOME' => $home,
        'PATH' => '/usr/local/bin:/usr/bin:/bin',
        'PYTHONUNBUFFERED' => '1',
        'EVAL_IMAGE_BASE' => 'https://www.alahazratnetwork.org/ocr-viewer/eval_api.php?route=images',
    ], $cfg);
    $proc = proc_open($cmd, $descriptors, $pipes, null, $env);
    if (!is_resource($proc)) {
        error_log('eval_api: failed to start python CLI');
        json_out(['error' => 'eval backend unavailable'], 503);
    }
    fwrite($pipes[0], json_encode($body, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES));
    fclose($pipes[0]);
    stream_set_blocking($pipes[1], true);
    stream_set_blocking($pipes[2], true);
    $out = stream_get_contents($pipes[1]);
    $err = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    $rc = proc_close($proc);
    $decoded = json_decode((string)$out, true);
    if ($rc !== 0) {
        $status = is_array($decoded) && isset($decoded['status']) ? (int)$decoded['status'] : 502;
        $msg = is_array($decoded) && isset($decoded['error']) ? (string)$decoded['error'] : 'eval backend error';
        if ($status < 400 || $status > 599) $status = 502;
        if ($rc !== 2 && $status === 200) $status = 502;
        error_log('eval_api CLI rc=' . $rc . ' stderr=' . substr((string)$err, 0, 400));
        json_out(['error' => $msg], $status);
    }
    if (!is_array($decoded)) {
        error_log('eval_api non-json CLI output: ' . substr((string)$out, 0, 400));
        json_out(['error' => 'invalid eval backend response'], 502);
    }
    return $decoded;
}

$method = strtoupper((string)($_SERVER['REQUEST_METHOD'] ?? 'GET'));
$route = isset($_GET['route']) ? trim((string)$_GET['route'], '/') : trim((string)($_SERVER['PATH_INFO'] ?? ''), '/');
$rawBody = in_array($method, ['POST', 'PUT', 'PATCH', 'DELETE'], true) ? (string)file_get_contents('php://input') : '';
if (strlen($rawBody) > 16 * 1024 * 1024) {
    json_out(['error' => 'request body too large'], 413);
}
$body = [];
if ($rawBody !== '') {
    $decodedBody = json_decode($rawBody, true);
    if (!is_array($decodedBody)) json_out(['error' => 'invalid JSON body'], 400);
    $body = $decodedBody;
}
// Some WordPress/nginx hardening rules reject PATCH/DELETE verbs with 405;
// allow POST with an explicit method override.
$override = '';
if ($method === 'POST') {
    if (!empty($_SERVER['HTTP_X_METHOD_OVERRIDE'])) $override = strtoupper((string)$_SERVER['HTTP_X_METHOD_OVERRIDE']);
    elseif (isset($body['_method'])) $override = strtoupper((string)$body['_method']);
    if (in_array($override, ['PATCH', 'PUT', 'DELETE'], true)) {
        $method = $override;
        unset($body['_method']);
    }
}

// Public page images.
if (str_starts_with($route, 'images/')) {
    $name = basename(substr($route, strlen('images/')));
    if (!preg_match('/^[0-9a-f]{32,64}\.jpg$/', $name)) {
        json_out(['error' => 'not found'], 404);
    }
    $fp = $home . '/ocr-eval/images/' . $name;
    if (!is_file($fp)) json_out(['error' => 'image not found'], 404);
    http_response_code(200);
    header('Content-Type: image/jpeg');
    header('Content-Length: ' . (string)filesize($fp));
    header('Cache-Control: public, max-age=3600');
    readfile($fp);
    exit;
}

// Public page-image renderer (serves cached page JPEG directly; renders on first miss).
if ($route === 'page-image' && $method === 'GET') {
    $bookId = (string)($_GET['book_id'] ?? ($_GET['id'] ?? ''));
    $page = (int)($_GET['page'] ?? ($_GET['page_no'] ?? 1));
    if ($bookId === '' || !preg_match('/^[A-Za-z0-9:_-]{1,220}$/', $bookId) || $page < 1 || $page > 100000) {
        json_out(['error' => 'invalid book_id or page'], 400);
    }
    $key = substr(sha1($bookId . ':' . $page), 0, 24);
    $fp = $home . '/ocr-eval/page-cache/' . $key . '.jpg';
    if (!is_file($fp) || (int)filesize($fp) < 1000) {
        $r = run_cli($home, 'page_image', '', '', [
            'lang' => (string)($_GET['lang'] ?? ''), 'book_id' => $bookId, 'page_no' => $page,
        ]);
        $fn = isset($r['file']) ? basename((string)$r['file']) : '';
        if ($fn !== '' && preg_match('/^[0-9a-f]{24}\.jpg$/', $fn)) {
            $fp = $home . '/ocr-eval/page-cache/' . $fn;
        }
    }
    if (!is_file($fp) || (int)filesize($fp) < 100) {
        json_out(['error' => 'page image is not available on this server for this page'], 404);
    }
    http_response_code(200);
    header('Content-Type: image/jpeg');
    header('Content-Length: ' . (string)filesize($fp));
    header('Cache-Control: public, max-age=86400');
    readfile($fp);
    exit;
}

// Public stored OCR/page text for one page or a bounded range (from MySQL library_pages).
if (($route === 'page-text' || $route === 'pages') && $method === 'GET') {
    $bookId = (string)($_GET['book_id'] ?? ($_GET['id'] ?? ''));
    if ($bookId === '' || !preg_match('/^[A-Za-z0-9:_-]{1,220}$/', $bookId)) {
        json_out(['error' => 'invalid book_id'], 400);
    }
    $start = (int)($_GET['start'] ?? ($_GET['page'] ?? 1));
    $end = (int)($_GET['end'] ?? ($_GET['page'] ?? $start));
    if ($route === 'page-text') { $end = $start; }
    $start = max(1, $start);
    $end = max($start, min($end, $start + 49));
    $r = run_cli($home, 'page_text', '', '', [
        'lang' => (string)($_GET['lang'] ?? ''), 'book_id' => $bookId, 'start' => $start, 'end' => $end,
    ]);
    if ($route === 'page-text') {
        $pages = isset($r['pages']) && is_array($r['pages']) ? $r['pages'] : [];
        $txt = isset($pages[(string)$start]) ? (string)$pages[(string)$start] : '';
        json_out([
            'page' => $start,
            'page_count' => (int)($r['page_count'] ?? 0),
            'title' => (string)($r['title'] ?? ''),
            'content_source' => (string)($r['content_source'] ?? ''),
            'text' => $txt,
            'chars' => mb_strlen($txt, 'UTF-8'),
        ]);
    }
    json_out($r);
}

// Public full-book extracted text download with page-number markers.
if ($route === 'book-text' && $method === 'GET') {
    $bookId = (string)($_GET['book_id'] ?? ($_GET['id'] ?? ''));
    if ($bookId === '' || !preg_match('/^[A-Za-z0-9:_-]{1,220}$/', $bookId)) {
        json_out(['error' => 'invalid book_id'], 400);
    }
    $r = run_cli($home, 'book_text', '', '', ['book_id' => $bookId]);
    $txt = (string)($r['text'] ?? '');
    $fname = trim((string)preg_replace('/[^A-Za-z0-9_.-]+/', '-', $bookId), '-');
    if ($fname === '') $fname = 'book';
    $fname .= '-extracted-text.txt';
    http_response_code(200);
    header('Content-Type: text/plain; charset=utf-8');
    header('Content-Disposition: attachment; filename="' . $fname . '"');
    header('Content-Length: ' . (string)strlen($txt));
    header('Cache-Control: private, max-age=300');
    echo $txt;
    exit;
}

// Authenticate all mutations.
if ($method !== 'GET') {
    $cfg = load_env($home);
    $expected = (string)($cfg['EVAL_ADMIN_KEY'] ?? getenv('EVAL_ADMIN_KEY') ?: '');
    $provided = (string)($_SERVER['HTTP_X_EVAL_ADMIN_KEY'] ?? '');
    if ($provided === '' && !empty($_SERVER['HTTP_AUTHORIZATION'])) {
        $auth = (string)$_SERVER['HTTP_AUTHORIZATION'];
        if (stripos($auth, 'Bearer ') === 0) $provided = trim(substr($auth, 7));
    }
    if ($expected === '') {
        json_out(['error' => 'eval admin key is not configured on server'], 503);
    }
    if ($provided === '' || !hash_equals($expected, $provided)) {
        header('Cache-Control: no-store');
        json_out(['error' => 'eval admin key required or invalid'], 401);
    }
}

$parts = $route === '' ? [] : explode('/', $route);

// /sets
if (count($parts) === 1 && $parts[0] === 'sets') {
    if ($method === 'GET') {
        $r = run_cli($home, 'list_sets');
        json_out($r);
    }
    if ($method === 'POST') {
        $r = run_cli($home, 'create_set', '', '', $body);
        $st = isset($r['_http_status']) ? (int)$r['_http_status'] : 201;
        unset($r['_http_status']);
        json_out($r, 201);
    }
    json_out(['error' => 'method not allowed'], 405);
}

// /prefill
if (count($parts) === 1 && $parts[0] === 'prefill' && $method === 'GET') {
    $r = run_cli($home, 'prefill', '', '', [
        'lang' => (string)($_GET['lang'] ?? ''),
        'book_id' => (string)($_GET['book_id'] ?? ($_GET['id'] ?? '')),
        'page_no' => (int)($_GET['page'] ?? 1),
    ]);
    json_out($r);
}

// /sets/<id>...
if (count($parts) >= 2 && $parts[0] === 'sets') {
    $setId = $parts[1];
    if (count($parts) === 3 && $parts[2] === 'update' && $method === 'POST') {
        json_out(run_cli($home, 'update_set', $setId, '', $body));
    }
    if (count($parts) === 3 && $parts[2] === 'delete' && $method === 'POST') {
        json_out(run_cli($home, 'delete_set', $setId));
    }
    if (count($parts) === 2) {
        if ($method === 'GET') json_out(run_cli($home, 'get_set', $setId));
        if ($method === 'PATCH' || $method === 'POST') json_out(run_cli($home, 'update_set', $setId, '', $body));
        if ($method === 'DELETE') json_out(run_cli($home, 'delete_set', $setId));
        json_out(['error' => 'method not allowed'], 405);
    }
    if (count($parts) === 3 && $parts[2] === 'export' && $method === 'GET') {
        $fmt = (string)($_GET['format'] ?? '');
        $safe = preg_replace('/[^A-Za-z0-9_.-]/', '_', $setId);
        if ($fmt === 'zip') {
            $r = run_cli($home, 'export_zip', $setId);
            $zp = (string)($r['zip_path'] ?? '');
            $realBase = realpath($home . '/ocr-eval');
            $realZip = $zp !== '' ? realpath($zp) : false;
            if (!$realZip || !$realBase || strpos($realZip, $realBase . DIRECTORY_SEPARATOR) !== 0 || !is_file($realZip)) {
                json_out(['error' => 'export failed'], 500);
            }
            header('Content-Type: application/zip');
            header('Content-Length: ' . (string)filesize($realZip));
            header('Content-Disposition: attachment; filename="' . $safe . '.zip"');
            header('Cache-Control: no-store');
            readfile($realZip);
            exit;
        }
        $r = run_cli($home, 'export_manifest', $setId);
        json_out($r['manifest'] ?? [], 200, ['Content-Disposition' => 'attachment; filename="' . $safe . '-manifest.json"']);
    }
    if (count($parts) === 3 && $parts[2] === 'import' && $method === 'POST') {
        json_out(run_cli($home, 'import_items', $setId, '', $body));
    }
    if (count($parts) === 3 && $parts[2] === 'items') {
        if ($method === 'POST') {
            $r = run_cli($home, 'add_item', $setId, '', $body);
            $st = isset($r['_http_status']) ? (int)$r['_http_status'] : 200;
            unset($r['_http_status']);
            json_out($r, $st);
        }
        json_out(['error' => 'method not allowed'], 405);
    }
    if (count($parts) === 4 && $parts[2] === 'items') {
        $itemId = $parts[3];
        if ($method === 'PATCH' || $method === 'POST') {
            if ($method === 'POST' && ($body['_method'] ?? '') === 'DELETE') {
                json_out(run_cli($home, 'delete_item', $setId, $itemId));
            }
            json_out(run_cli($home, 'update_item', $setId, $itemId, $body));
        }
        if ($method === 'DELETE') json_out(run_cli($home, 'delete_item', $setId, $itemId));
        json_out(['error' => 'method not allowed'], 405);
    }
    if (count($parts) === 5 && $parts[2] === 'items' && $parts[4] === 'update' && $method === 'POST') {
        json_out(run_cli($home, 'update_item', $setId, $parts[3], $body));
    }
    if (count($parts) === 5 && $parts[2] === 'items' && $parts[4] === 'delete' && $method === 'POST') {
        json_out(run_cli($home, 'delete_item', $setId, $parts[3]));
    }
    if (count($parts) === 5 && $parts[2] === 'items' && $parts[4] === 'reimport' && $method === 'POST') {
        json_out(run_cli($home, 'reimport', $setId, $parts[3]));
    }
}

json_out(['error' => 'not found'], 404);
