<?php
/**
 * 가치투자 종목 발굴 - 비공개 HTML 출력 (필요하면 워드프레스 로그인 확인)
 * 웹 공개 폴더: value/web (~/wordpress/value 심볼릭링크)
 * 실제 화면 HTML: value/web_private (웹에서 직접 열 수 없음, 배치가 생성)
 * 이 파일은 web_build/php/ 원본을 배치가 web/ 으로 복사합니다. web/ 쪽을 직접 고치지 마세요.
 */
// 로그인 필요 여부: true 로 바꾸면 워드프레스에 로그인한 회원만 볼 수 있음 (2026-12-10 사용자 요청으로 끔)
define('VALUE_REQUIRE_LOGIN', false);

if (!defined('VALUE_PAGE')) { http_response_code(404); exit; }

if (VALUE_REQUIRE_LOGIN) {
    $wp_load = rtrim($_SERVER['DOCUMENT_ROOT'] ?? '', '/') . '/wp-load.php';
    if (!is_file($wp_load)) { $wp_load = '/Users/jsshin/wordpress/wp-load.php'; }
    require_once $wp_load;
    if (!is_user_logged_in()) {
        auth_redirect();  // 워드프레스 로그인 화면으로 이동, 로그인 후 이 페이지로 복귀
        exit;
    }
}

$allowed = array('index', 'analysis', 'recommend', 'analysis_us', 'recommend_us', 'buffett', 'allweather', 'bridgewater');
if (!in_array(VALUE_PAGE, $allowed, true)) { http_response_code(404); exit; }

$file = dirname(__DIR__) . '/web_private/' . VALUE_PAGE . '.html';
if (!is_readable($file)) {
    http_response_code(503);
    header('Content-Type: text/html; charset=utf-8');
    echo '<p>페이지를 준비 중입니다. 배치가 끝난 뒤 다시 열어 주세요.</p>';
    exit;
}
header('Cache-Control: no-cache, must-revalidate, max-age=0');
header('Content-Type: text/html; charset=utf-8');
readfile($file);
exit;
