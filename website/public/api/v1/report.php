<?php
// POST /api/v1/report.php: one finished game session from a headset whose player turned on
// "Share compatibility reports" in FrameLoad. Nothing personal is sent; the random install id and
// the sender's address are stored only as HMACs, the address only for rate limiting. A game nobody listed yet
// joins the list once three headsets reported it over at least 24 hours, under its package name until as many sent the
// same title. An optional `icon` (base64 image) waits for the owner's approval.
declare(strict_types=1);
require __DIR__ . '/../../../app/bootstrap.php';

if (($_SERVER['REQUEST_METHOD'] ?? '') === 'OPTIONS') {
    header('Access-Control-Allow-Origin: *');
    header('Access-Control-Allow-Methods: POST, OPTIONS');
    header('Access-Control-Allow-Headers: Content-Type');
    exit;
}
if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
    json_out(['ok' => false, 'error' => 'POST a JSON report'], 405);
}
// 8 KB of report, plus room for an icon (base64) when the game has none yet.
$maxBody = 8192 + 4 * intdiv(ICON_MAX_BYTES + 2, 3);
$raw = file_get_contents('php://input', false, null, 0, $maxBody + 1);
if ($raw === false || strlen($raw) > $maxBody) {
    json_out(['ok' => false, 'error' => 'report too large'], 413);
}
$in = json_decode($raw, true);
if (!is_array($in)) {
    json_out(['ok' => false, 'error' => 'invalid JSON'], 400);
}

function field(array $in, string $key, string $pattern, string $default = ''): string
{
    $value = $in[$key] ?? $default;
    if (!is_string($value) && !is_int($value)) {
        return $default;
    }
    $value = trim((string)$value);
    return preg_match($pattern, $value) ? $value : $default;
}

$installId = field($in, 'install_id', '/^[A-Za-z0-9-]{16,64}$/');
$package = (string)($in['package'] ?? '');
$outcome = (string)($in['outcome'] ?? '');
if ($installId === '' || !valid_package($package) || !in_array($outcome, KNOWN_OUTCOMES, true)) {
    json_out(['ok' => false, 'error' => 'install_id, package and a known outcome are required'], 422);
}
$sessionEnd = (int)($in['session_end'] ?? 0);
if ($sessionEnd < time() - 30 * 86400 || $sessionEnd > time() + 3600) {
    json_out(['ok' => false, 'error' => 'session_end is not a recent time'], 422);
}

$pdo = db();
purge_old_data($pdo);
if (game_state($pdo, $package) === 'blocked') {
    json_out(['ok' => false, 'error' => 'the list takes no reports for this game'], 403);
}
$installHash = hmac('install:' . $installId);
$ipHash = hmac('ip:' . client_ip());
$hour = time() - 3600;
$count = $pdo->prepare('SELECT COUNT(*) FROM reports WHERE ip_hash = ? AND created_at >= ?');
$count->execute([$ipHash, $hour]);
$sent = (int)$count->fetchColumn();
$count->closeCursor();  // an open read would make the write below fail at once when another report is being stored
if ($sent >= config()['reports_per_hour_per_ip']) {
    json_out(['ok' => false, 'error' => 'too many reports, try later'], 429);
}
$count = $pdo->prepare('SELECT COUNT(*) FROM reports WHERE install_hash = ? AND created_at >= ?');
$count->execute([$installHash, $hour]);
$sent = (int)$count->fetchColumn();
$count->closeCursor();
if ($sent >= config()['reports_per_hour_per_install']) {
    json_out(['ok' => false, 'error' => 'too many reports, try later'], 429);
}

$duration = max(0, min(86400, (int)($in['duration'] ?? 0)));
$drew = !empty($in['drew']);
$fps = isset($in['fps']) && is_numeric($in['fps']) ? max(0.0, min(240.0, (float)$in['fps'])) : null;
$autoFix = field($in, 'auto_fix', '/^[a-z_]{0,40}$/');
$settings = is_array($in['settings'] ?? null) ? $in['settings'] : [];
$scale = isset($settings['scale']) && is_numeric($settings['scale']) ? max(0.5, min(2.0, (float)$settings['scale'])) : null;
$refresh = isset($settings['refresh_rate']) && in_array((int)$settings['refresh_rate'], [0, 72, 80, 90, 96, 108, 120, 144], true)
    ? (int)$settings['refresh_rate'] : null;
$foveation = in_array($settings['foveation'] ?? '', ['gaze', 'fixed', 'off'], true) ? $settings['foveation'] : '';
$gpuDriver = isset(GPU_DRIVER_LABELS[$settings['gpu_driver'] ?? '']) ? $settings['gpu_driver'] : '';
$title = clean_title(is_string($in['title'] ?? null) ? strip_tags($in['title']) : '', '');
$title = $title === $package ? '' : $title;
$engine = field($in, 'engine', '/^[A-Za-z0-9 ]{0,20}$/');
$rating = rate_report($outcome, $duration, $drew, $autoFix);

$pdo->exec('BEGIN IMMEDIATE');  // waits for its turn (busy_timeout)
// A report adds a game nobody listed yet, without a title of its own (settle_title).
$pdo->prepare("INSERT OR IGNORE INTO games (package, title, engine, updated_at, state, title_open) VALUES (?, ?, ?, ?, 'new', 1)")
    ->execute([$package, $package, $engine, time()]);
$stmt = $pdo->prepare(<<<SQL
    INSERT OR IGNORE INTO reports (package, version_code, version_name, install_hash, ip_hash, session_end, outcome,
        rating, duration, drew, fps, auto_fix, scale, refresh_rate, foveation, gpu_driver, framebridge,
        frameload_version, os_build, lepton, created_at, title)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
SQL);
$stmt->execute([
    $package, field($in, 'version_code', '/^\d{1,20}$/'), mb_substr(field($in, 'version_name', '/^[\w.+\- ]{0,40}$/u'), 0, 40),
    $installHash, $ipHash, $sessionEnd, $outcome, $rating, $duration, $drew ? 1 : 0, $fps, $autoFix,
    $scale, $refresh, $foveation, $gpuDriver, !empty($in['framebridge']) ? 1 : 0,
    field($in, 'frameload_version', '/^\d+\.\d+\.\d+$/'), field($in, 'os_build', '/^[\w.\- ]{0,40}$/'),
    field($in, 'lepton', '/^[\w.() \-]{0,60}$/'), time(), $title,
]);
$pdo->prepare('UPDATE games SET updated_at = ? WHERE package = ?')->execute([time(), $package]);
$pdo->prepare("UPDATE games SET state = 'listed' WHERE package = ? AND state = 'new' AND
    (SELECT COUNT(DISTINCT install_hash) >= " . LISTING_MIN_HEADSETS . ' AND MAX(created_at) - MIN(created_at) >= ' . ONE_DAY . '
     FROM reports WHERE package = games.package)')->execute([$package]);
settle_title($pdo, $package);
$pdo->exec('COMMIT');
// The game's launcher icon, which FrameLoad sends only while the list has none.
$iconError = isset($in['icon']) ? accept_icon_upload($pdo, $package, $in['icon'], $ipHash) : 'no icon';

$game = games_with_status([$package])[$package] ?? null;
json_out(['ok' => true, 'rating' => $rating, 'status' => $game['status'] ?? 'untested',
          'duplicate' => $stmt->rowCount() === 0, 'icon' => $iconError === '' ? 'waiting' : $iconError]);
