<?php
// Adds Privacy Policy and Terms of Use links to the site footer on every WordPress page.
if (!defined('ABSPATH')) { return; }
add_action('wp_footer', function () {
    $home = home_url('/');
    $privacy = home_url('/privacy-policy/');
    $terms = home_url('/terms-of-service/');
    $chat = home_url('/chat/');
    echo '<div class="alahazrat-legal-links" style="text-align:center;padding:12px 16px;font-size:13px;line-height:1.8;color:#5f6f62;background:transparent;">'
        . '<a href="' . esc_url($privacy) . '" style="color:#1f6d4a;margin:0 8px;">Privacy Policy</a>'
        . '<span aria-hidden="true">·</span>'
        . '<a href="' . esc_url($terms) . '" style="color:#1f6d4a;margin:0 8px;">Terms of Service</a>'
        . '<span aria-hidden="true">·</span>'
        . '<a href="' . esc_url($chat) . '" style="color:#1f6d4a;margin:0 8px;">Chat Assistant</a>'
        . '<span aria-hidden="true">·</span>'
        . '<a href="mailto:alahazratNW@gmail.com" style="color:#1f6d4a;margin:0 8px;">Contact</a>'
        . '</div>';
}, 99);

// Keep the previous terms URL working.
add_action('template_redirect', function () {
    $path = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH);
    if ($path === '/terms-of-use' || $path === '/terms-of-use/') {
        wp_redirect(home_url('/terms-of-service/'), 301);
        exit;
    }
});
