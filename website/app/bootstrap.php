<?php
// FrameLoad website: shared setup for every page and API endpoint.
declare(strict_types=1);

const APP_DIR = __DIR__;
const DATA_DIR = __DIR__ . '/../data';
const GITHUB_URL = 'https://github.com/Crypto90/frameload';
const KOFI_URL = 'https://ko-fi.com/K3K314GUP';
const INSTALL_COMMAND = 'curl -fsSLO https://github.com/Crypto90/frameload/releases/latest/download/frameload-installer.sh && bash frameload-installer.sh';

/** Ends the request when the site cannot answer now; what went wrong is for the server's log only. */
function unavailable(string $why): never
{
    if (PHP_SAPI === 'cli') {
        fwrite(STDERR, "$why\n");
        exit(1);
    }
    error_log("FrameLoad website: $why");
    $text = 'The compatibility list cannot answer right now. Try again in a few minutes.';
    $api = str_starts_with($_SERVER['SCRIPT_NAME'] ?? '', '/api/v1/');
    if (!headers_sent()) {
        http_response_code(503);
        header('Retry-After: 300');
        header('Content-Type: ' . ($api ? 'application/json' : 'text/plain') . '; charset=utf-8');
    }
    echo $api ? json_encode(['ok' => false, 'error' => $text]) : $text;
    exit;
}

if (PHP_SAPI !== 'cli') {
    ini_set('display_errors', '0');
    set_exception_handler(fn(Throwable $e) => unavailable(
        get_class($e) . ": {$e->getMessage()} in {$e->getFile()}:{$e->getLine()}"));
}
foreach (['pdo_sqlite', 'mbstring'] as $extension) {
    if (!extension_loaded($extension)) {
        unavailable("PHP's $extension extension is missing");
    }
}

// Statuses, best first. "untested": listed, but neither the team nor enough headsets (STATUS_MIN_HEADSETS) tried it.
const STATUSES = [
    'working' => ['label' => 'Working', 'blurb' => 'Starts, shows its picture and plays normally.'],
    'partial' => ['label' => 'Partial', 'blurb' => 'Plays, but with problems: a crash or hang later, or it needs a setting changed.'],
    'broken'  => ['label' => 'Not working', 'blurb' => 'Does not start or never shows a picture on the Steam Frame.'],
    'untested' => ['label' => 'Untested', 'blurb' => 'Not tested yet, neither by the team nor by enough headsets.'],
];

function config(): array
{
    static $config = null;
    if ($config === null) {
        $file = APP_DIR . '/../config.php';
        $config = array_merge([
            'db_path' => DATA_DIR . '/frameload.sqlite',
            // Install ids and addresses are stored only as HMACs with this secret. Set your own in config.php.
            'secret' => 'change-me',
            'site_url' => 'https://frameload.crypto90.de', // links to the site itself; never taken from a request
            'trusted_proxies' => [],
            'reports_per_hour_per_ip' => 120,
            'reports_per_hour_per_install' => 60,
            'icon_uploads_per_hour_per_ip' => 40,
        ], is_file($file) ? (require $file) : []);
    }
    return $config;
}

/** The address of a page or file of this site, for links that leave it. */
function site_url(string $path = '/'): string
{
    return rtrim(config()['site_url'], '/') . $path;
}

function db(): PDO
{
    static $pdo = null;
    if ($pdo instanceof PDO) {
        return $pdo;
    }
    $path = config()['db_path'];
    $fresh = !is_file($path);
    if (!is_dir(dirname($path))) {
        mkdir(dirname($path), 0750, true);
    }
    $pdo = new PDO('sqlite:' . $path, null, null, [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    ]);
    $pdo->exec('PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 4000;');
    write_ahead($pdo);
    migrate($pdo);
    // The maintainers' list is applied on the first start and again whenever seed.php changes.
    require_once APP_DIR . '/seed.php';
    $hash = curated_hash();
    $stored = $pdo->query("SELECT value FROM meta WHERE key = 'curated_hash'")->fetchColumn();
    if ($fresh || $stored !== $hash) {
        seed_curated($pdo);
        $pdo->prepare("INSERT INTO meta (key, value) VALUES ('curated_hash', ?)
                       ON CONFLICT(key) DO UPDATE SET value = excluded.value")->execute([$hash]);
    }
    upkeep($pdo);
    return $pdo;
}

/** Lets requests read while one writes. For this change SQLite does not wait for other requests, so this does. */
function write_ahead(PDO $pdo): void
{
    for ($tries = 40; $pdo->query('PRAGMA journal_mode')->fetchColumn() !== 'wal'; $tries--) {
        try {
            $pdo->query('PRAGMA journal_mode = WAL')->fetchColumn();
        } catch (PDOException $e) {
            if (!$tries || $e->errorInfo[1] !== 5) { // 5: locked. Anything else will not pass by waiting.
                throw $e;
            }
        }
        if (!$tries) {
            return; // a drive that cannot do it: everything works, only slower
        }
        usleep(100000);
    }
}

function migrate(PDO $pdo): void
{
    $pdo->exec(<<<SQL
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS games (
            package TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            engine TEXT NOT NULL DEFAULT '',
            curated_status TEXT,
            curated_note TEXT NOT NULL DEFAULT '',
            curated_settings TEXT NOT NULL DEFAULT '{}',
            curated_version TEXT NOT NULL DEFAULT '',
            curated_frameload TEXT NOT NULL DEFAULT '',
            curated_at INTEGER,
            updated_at INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'listed',
            icon_blocked INTEGER NOT NULL DEFAULT 0,
            title_open INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            package TEXT NOT NULL REFERENCES games(package),
            version_code TEXT NOT NULL DEFAULT '',
            version_name TEXT NOT NULL DEFAULT '',
            install_hash TEXT NOT NULL,
            ip_hash TEXT NOT NULL,
            session_end INTEGER NOT NULL,
            outcome TEXT NOT NULL,
            rating TEXT NOT NULL,
            duration INTEGER NOT NULL DEFAULT 0,
            drew INTEGER NOT NULL DEFAULT 0,
            fps REAL,
            auto_fix TEXT NOT NULL DEFAULT '',
            scale REAL,
            refresh_rate INTEGER,
            foveation TEXT NOT NULL DEFAULT '',
            gpu_driver TEXT NOT NULL DEFAULT '',
            framebridge INTEGER NOT NULL DEFAULT 0,
            frameload_version TEXT NOT NULL DEFAULT '',
            os_build TEXT NOT NULL DEFAULT '',
            lepton TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            UNIQUE (install_hash, package, session_end)
        );
        CREATE INDEX IF NOT EXISTS reports_package ON reports (package, created_at);
        CREATE INDEX IF NOT EXISTS reports_ip ON reports (ip_hash, created_at);
    SQL);
    // Columns added after the first release of the site.
    add_column($pdo, 'reports', 'gpu_driver', "TEXT NOT NULL DEFAULT ''");
    add_column($pdo, 'reports', 'title', "TEXT NOT NULL DEFAULT ''");
    // The defaults keep every game a database already lists on the list, with its icon and title.
    add_column($pdo, 'games', 'state', "TEXT NOT NULL DEFAULT 'listed'");
    add_column($pdo, 'games', 'icon_blocked', 'INTEGER NOT NULL DEFAULT 0');
    add_column($pdo, 'games', 'title_open', 'INTEGER NOT NULL DEFAULT 0');
}

function add_column(PDO $pdo, string $table, string $column, string $definition): void
{
    $exists = fn() => in_array($column, array_column($pdo->query("PRAGMA table_info($table)")->fetchAll(), 'name'), true);
    if ($exists()) {
        return;
    }
    try {
        $pdo->exec("ALTER TABLE $table ADD COLUMN $column $definition");
    } catch (PDOException $e) {
        if (!$exists()) { // else a request at the same moment added it
            throw $e;
        }
    }
}

// games.state, where a game stands: 'new' (too few reports that count), 'listed' (by itself, see upkeep(), or by the
// team), and by the owner's word (app/admin.php) 'approved', 'hidden' (reports are still kept) or 'blocked' (no reports
// are taken). Only listed and approved games are shown and served.
const IS_LISTED = "state IN ('listed', 'approved')";

function game_state(PDO $pdo, string $package): ?string
{
    $stmt = $pdo->prepare('SELECT state FROM games WHERE package = ?');
    $stmt->execute([$package]);
    return $stmt->fetchColumn() ?: null;
}

function is_listed(PDO $pdo, string $package): bool
{
    return in_array(game_state($pdo, $package), ['listed', 'approved'], true);
}

// The engines FrameLoad tells apart (installer/apk_analysis.py _detect_engine). A game page shows no other word.
const ENGINES = ['Unity', 'Unreal', 'Godot', 'Native'];

// FrameLoad's "Graphics driver workaround" choices (manager/tuning.py TU_DEBUG_FLAGS).
const GPU_DRIVER_LABELS = [
    'sysmem' => 'Driver: direct to memory', 'nocb' => 'Driver: no concurrent binning',
    'nolrz' => 'Driver: no depth pre-pass', 'noubwc' => 'Driver: no compressed images',
    'flushall' => 'Driver: flush after every pass',
];

function h(?string $text): string
{
    return htmlspecialchars((string)$text, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

function hmac(string $value, ?string $key = null): string
{
    return hash_hmac('sha256', $value, $key ?? config()['secret']);
}

// Secrets that stand in this public repository: config.php was not filled in.
const PUBLIC_SECRETS = ['', 'change-me', 'replace-with-a-long-random-string'];

/**
 * The key for the hashes of addresses: config.php's secret, or one made here once when that is a public one, with which
 * anybody could try all addresses. (The ids of headsets are too long to try, so their hashes stay as they are stored.)
 */
function address_key(): string
{
    $secret = (string)config()['secret'];
    if (!in_array($secret, PUBLIC_SECRETS, true)) {
        return $secret;
    }
    $file = DATA_DIR . '/secret.php';
    if (!is_file($file)) {
        $new = $file . '.' . bin2hex(random_bytes(4));
        touch($new);
        chmod($new, 0600);
        file_put_contents($new, "<?php return '" . bin2hex(random_bytes(32)) . "';\n");
        // The first of several requests makes it. (Some hosts switch link() off.)
        if ((function_exists('link') && @link($new, $file)) || is_file($file)) {
            unlink($new);
        } else {
            rename($new, $file);
        }
    }
    return (string)require $file;
}

/** The sender's address. Behind the site's own reverse proxies ('trusted_proxies') it is the one they pass on. */
function client_ip(): string
{
    $ip = preg_replace('/^::ffff:(?=\d+\.)/i', '', $_SERVER['REMOTE_ADDR'] ?? '0.0.0.0'); // IPv4 written as IPv6
    // Each proxy adds at the end who called it, so only what a trusted one wrote is believed.
    foreach (array_reverse(explode(',', $_SERVER['HTTP_X_FORWARDED_FOR'] ?? '')) as $caller) {
        if (!in_array($ip, (array)config()['trusted_proxies'], true) || !filter_var(trim($caller), FILTER_VALIDATE_IP)) {
            break;
        }
        $ip = trim($caller);
    }
    return $ip;
}

/**
 * What the hourly limits know a sender by: 16 digits for its network, 48 for itself. An IPv6 connection may use any
 * address of its /64, so all of that is one sender, and a /48 is its network.
 */
function sender_hash(): string
{
    $ip = (string)@inet_pton(client_ip());
    if (str_starts_with($ip, str_repeat("\0", 10) . "\xff\xff")) {
        $ip = substr($ip, 12); // IPv4 written as IPv6
    }
    $part = fn(string $name, int $bytes) => hmac($name . bin2hex(strlen($ip) === 16 ? substr($ip, 0, $bytes) : $ip), address_key());
    return substr($part('network:', 6), 0, 16) . substr($part('ip:', 8), 0, 48);
}

const NETWORK_SENDERS = 5; // a whole network may send as much as this many single senders

/** Whether this sender or its network sent as much as it may in an hour; $table is reports or icon_uploads. */
function over_limit(PDO $pdo, string $table, string $sender, int $limit): bool
{
    $network = substr($sender, 0, 16);
    $stmt = $pdo->prepare("SELECT COUNT(*) AS network, COALESCE(SUM(ip_hash = ?), 0) AS own FROM $table
                           WHERE ip_hash >= ? AND ip_hash < ? AND created_at >= ?");
    $stmt->execute([$sender, $network, $network . 'g', time() - 3600]);
    $sent = $stmt->fetchAll()[0]; // all of it: an open read would make a later write fail while another report is stored
    return $sent['own'] >= $limit || $sent['network'] >= $limit * NETWORK_SENDERS;
}

/** Text from a request; '' for a list or anything else. */
function text(mixed $value): string
{
    return is_string($value) ? $value : '';
}

function valid_package(string $package): bool
{
    return (bool)preg_match('/^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$/D', $package) && strlen($package) <= 200;
}

/**
 * A title fit for the public list: no control, bidi or invisible characters (joiners stay, emoji and some scripts
 * need them), single spaces, at most 120 characters; $fallback when nothing visible is left.
 */
function clean_title(string $title, string $fallback): string
{
    $title = preg_replace([
        '/[\x{AD}\x{61C}\x{180E}\x{200B}\x{200E}\x{200F}\x{202A}-\x{202E}\x{2060}-\x{206F}\x{FEFF}\x{FFF9}-\x{FFFB}]+/u',
        '/[\p{Cc}\p{Z}]+/u',
    ], ['', ' '], $title) ?? '';
    $title = trim(mb_substr(trim($title), 0, 120));
    return preg_match('/[\p{L}\p{N}\p{P}\p{S}]/u', $title) ? $title : $fallback;
}

/** The titles headsets sent for a game, most headsets first: title, headsets. $waiting as in counting(). */
function sent_titles(PDO $pdo, string $package, bool $waiting): array
{
    $stmt = $pdo->prepare("SELECT title, COUNT(DISTINCT install_hash) AS headsets FROM reports
        WHERE package = ? AND title != '' AND " . counting($waiting) . ' GROUP BY title ORDER BY headsets DESC, MIN(id)');
    $stmt->execute([$package]);
    return $stmt->fetchAll();
}

/**
 * Gives a game its title for good. Until then (games.title_open) it goes by its package name, because so far only
 * single headsets named it.
 */
function set_title(PDO $pdo, string $package, string $title): void
{
    $pdo->prepare('UPDATE games SET title = ?, title_open = 0 WHERE package = ? AND title_open = 1')->execute([$title, $package]);
}

function json_out(array $data, int $status = 200): never
{
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store');
    echo to_json($data);
    exit;
}

function to_json(mixed $data): string
{
    return json_encode($data, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
}

/** For the addresses headsets send to: only a JSON POST is taken, and none that a web page makes its visitor send. */
function only_from_headsets(string $what): void
{
    if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
        json_out(['ok' => false, 'error' => "POST $what"], 405);
    }
    // Browsers name the page in one of these; no version of FrameLoad sends them.
    if (isset($_SERVER['HTTP_ORIGIN']) || isset($_SERVER['HTTP_SEC_FETCH_SITE'])) {
        json_out(['ok' => false, 'error' => 'this address takes nothing from web pages'], 403);
    }
    if (!preg_match('~^application/json\s*(;|$)~i', $_SERVER['CONTENT_TYPE'] ?? '')) {
        json_out(['ok' => false, 'error' => 'the Content-Type must be application/json'], 415);
    }
}

function relative_time(?int $time): string
{
    if (!$time) {
        return '';
    }
    $diff = time() - $time;
    if ($diff < 3600) {
        return max(1, intdiv($diff, 60)) . ' min ago';
    }
    if ($diff < 86400) {
        return intdiv($diff, 3600) . ' h ago';
    }
    if ($diff < 86400 * 60) {
        return intdiv($diff, 86400) . ' days ago';
    }
    return date('M Y', $time);
}

// Data minimisation (Art. 5 (1) c and e GDPR), as the privacy page states: the address hash is needed only for the
// hourly rate limit and is blanked after a day; reports stop counting after REPORT_WINDOW (120 days) and are deleted
// after REPORT_KEEP_DAYS.
const IP_HASH_KEEP = 86400;
const REPORT_KEEP_DAYS = 180;

/** Once an hour, by whichever request comes first: lists and names the games that are due, deletes what is old. */
function upkeep(PDO $pdo): void
{
    $last = (string)$pdo->query("SELECT value FROM meta WHERE key = 'last_purge'")->fetchColumn();
    if (time() - (int)$last < 3600) {
        return;
    }
    // Only one request gets the hour; the others go on at once.
    $claim = $pdo->prepare("INSERT INTO meta (key, value) VALUES ('last_purge', ?)
                            ON CONFLICT(key) DO UPDATE SET value = excluded.value WHERE value = ?");
    $claim->execute([(string)time(), $last]);
    if ($claim->rowCount() === 0) {
        return;
    }
    $pdo->exec("UPDATE games SET state = 'listed' WHERE " . listing_due());
    $open = $pdo->query('SELECT package FROM games WHERE title_open = 1 AND ' . IS_LISTED)->fetchAll(PDO::FETCH_COLUMN);
    foreach ($open as $package) {
        $sent = sent_titles($pdo, $package, false);
        if ($sent && $sent[0]['headsets'] >= LISTING_MIN_HEADSETS) {
            set_title($pdo, $package, $sent[0]['title']);
        }
    }
    $pdo->prepare("UPDATE reports SET ip_hash = '' WHERE ip_hash != '' AND created_at < ?")->execute([time() - IP_HASH_KEEP]);
    $pdo->prepare('DELETE FROM reports WHERE created_at < ?')->execute([time() - REPORT_KEEP_DAYS * 86400]);
    // A game goes with its last report, unless the team or the owner decided about it. The icon the owner took away
    // stays away: such a game only leaves the list.
    $pdo->exec("UPDATE games SET state = 'new' WHERE state = 'listed' AND curated_status IS NULL
                AND package NOT IN (SELECT package FROM reports)");
    $pdo->exec("DELETE FROM games WHERE state = 'new' AND icon_blocked = 0 AND package NOT IN (SELECT package FROM reports)");
    delete_icons_without_game($pdo);
    $pdo->exec('CREATE TABLE IF NOT EXISTS icon_uploads (ip_hash TEXT NOT NULL, created_at INTEGER NOT NULL)');
    $pdo->prepare('DELETE FROM icon_uploads WHERE created_at < ?')->execute([time() - IP_HASH_KEEP]);
    list_changed($pdo);
}

/** The site operator's details for the legal notice and privacy page (config.php 'operator'). */
function operator(): array
{
    $op = config()['operator'] ?? [];
    return array_merge(['name' => '', 'street' => '', 'city' => '', 'country' => 'Deutschland', 'email' => '',
                        'phone' => '', 'responsible' => '', 'hoster' => '', 'log_days' => 7], is_array($op) ? $op : []);
}

function operator_ready(): bool
{
    $op = operator();
    return $op['name'] !== '' && $op['street'] !== '' && $op['city'] !== '' && $op['email'] !== '';
}

require_once APP_DIR . '/status.php';
require_once APP_DIR . '/icons.php';
require_once APP_DIR . '/list.php';
