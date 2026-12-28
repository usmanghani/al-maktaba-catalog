<?php
// Route /chat and /chat/... on the main alahazratnetwork.org WordPress site to the
// Maktaba chat reverse proxy, without changing WordPress pages or themes.
if (!defined('ABSPATH')) { return; }
$__chat_uri = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH);
if ($__chat_uri === '/chat' || strpos($__chat_uri, '/chat/') === 0) {
    $__chat_proxy = '/home/wp_n7efp3/alahazrat-chat/path-proxy.php';
    if (function_exists('opcache_invalidate')) { @opcache_invalidate($__chat_proxy, true); }
    require $__chat_proxy;
    exit;
}
