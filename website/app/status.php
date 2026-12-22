<?php
// How a session report becomes a rating, and reports become a game's status.
declare(strict_types=1);

// Outcomes FrameLoad's session records use (frameload/manager/sessions.py).
const NORMAL_ENDS = ['quit', 'stopped_player', 'stopped_frameload', 'closed_by_steam'];
const FAILED_STARTS = ['start_failed', 'closed_early', 'could_not_start'];
const KNOWN_OUTCOMES = [
    'quit', 'stopped_player', 'stopped_frameload', 'closed_by_steam', 'start_failed', 'closed_early',
    'crashed', 'gpu_hang', 'out_of_memory', 'guard_memory', 'guard_frozen', 'interrupted',
];
const REPORT_WINDOW = 120 * 86400; // reports older than this no longer count
const MIN_PLAY_SECONDS = 120;      // a working session showed its picture at least this long
const STATUS_MIN_HEADSETS = 3;     // headsets before results are published, for a game and for each of its versions
// These take reports that lie at least ONE_DAY apart as well, so the owner sees a flood of made-up ones first.
const LISTING_MIN_HEADSETS = 3;    // headsets that reported a new game before it is listed, or sent a title before it is shown
const TEAM_MIN_HEADSETS = 5;       // headsets with another result than the team's before it replaces the team's
const SETTINGS_MIN_HEADSETS = 5;   // headsets that played well with settings before the site recommends them
const ONE_DAY = 86400;
const NO_VOTES = ['working' => 0, 'partial' => 0, 'broken' => 0];

/** One session: working, partial or broken. */
function rate_report(string $outcome, int $duration, bool $drew, string $autoFix): string
{
    if (in_array($outcome, FAILED_STARTS, true) || !$drew) {
        return $duration >= 300 && !in_array($outcome, FAILED_STARTS, true) ? 'partial' : 'broken';
    }
    if (in_array($outcome, NORMAL_ENDS, true) && $duration >= MIN_PLAY_SECONDS && $autoFix === '') {
        return 'working';
    }
    if (in_array($outcome, NORMAL_ENDS, true) && $duration < MIN_PLAY_SECONDS) {
        return 'partial';
    }
    return $duration >= 60 || $autoFix !== '' ? 'partial' : 'broken';
}

/** A game's status from its reports: each headset's latest report counts once. */
function status_from_votes(array $votes): string
{
    $total = array_sum($votes);
    if ($total === 0) {
        return 'untested';
    }
    if ($votes['working'] / $total >= 0.6) {
        return 'working';
    }
    if ($votes['broken'] / $total >= 0.6) {
        return 'broken';
    }
    return 'partial';
}

// Settings FrameLoad reports and may recommend (frameload/manager/compat_reports.py RECOMMENDABLE), with the
// value that means "unchanged". A report from before a key existed ran with that value.
const SETTING_DEFAULTS = ['foveation' => 'gaze', 'gpu_driver' => 'default'];
// How a session speaks for the settings it ran with: a hang, crash or freeze is against them.
const AGAINST_SETTINGS = ['gpu_hang', 'crashed', 'guard_frozen', 'start_failed', 'closed_early', 'could_not_start'];

/** Whether the site received these reports over at least 24 hours: many made up at once must not decide anything. */
function a_day_apart(int $first, int $last): bool
{
    return $last - $first >= ONE_DAY;
}

/**
 * SQL for each headset's latest report of a game since $since, the one that counts; with $by, a column of reports, for
 * each of its values. Also the report that counted 24 hours ago (earlier_id), and when the headset first reported what
 * the team found (first_with) and something else (first_against).
 */
function latest_reports(int $since, string $by = '', string $where = ''): string
{
    $earlier = time() - ONE_DAY;
    return <<<SQL
        SELECT r.package, MAX(r.id) AS id, MAX(CASE WHEN r.created_at <= $earlier THEN r.id END) AS earlier_id,
               MIN(CASE WHEN r.rating IS g.curated_status THEN r.created_at END) AS first_with,
               MIN(CASE WHEN r.rating IS NOT g.curated_status THEN r.created_at END) AS first_against
        FROM reports r JOIN games g ON g.package = r.package
        WHERE r.created_at >= $since $where GROUP BY r.package, r.install_hash $by
    SQL;
}

/** Adds one headset (a row made with latest_reports()) to the votes of a game or version. */
function count_headset(?array &$cell, array $row): void
{
    $cell ??= ['votes' => NO_VOTES, 'earlier' => NO_VOTES, 'with' => [0, PHP_INT_MAX, 0], 'against' => [0, PHP_INT_MAX, 0]];
    $cell['votes'][$row['rating']]++;
    if ($row['earlier_rating'] !== null) {
        $cell['earlier'][$row['earlier_rating']]++;
    }
    $side = $row['rating'] === $row['curated_status'] ? 'with' : 'against';
    [$headsets, $first, $last] = $cell[$side];
    $cell[$side] = [$headsets + 1, min($first, (int)$row["first_$side"]), max($last, (int)$row['created_at'])];
}

/**
 * Whether these votes are enough for a status of their own. For a game the team tested ($team: its result) only the
 * headsets on the side of the outcome count, with the team or against it, and the votes must have been on that side
 * 24 hours ago already: so one old report does not help many made up at once.
 */
function reports_decide(array $cell, ?string $team): bool
{
    if ($team === null) {
        return array_sum($cell['votes']) >= STATUS_MIN_HEADSETS;
    }
    $with = status_from_votes($cell['votes']) === $team;
    [$headsets, $first, $last] = $cell[$with ? 'with' : 'against'];
    return $headsets >= TEAM_MIN_HEADSETS && a_day_apart($first, $last)
        && array_sum($cell['earlier']) >= STATUS_MIN_HEADSETS && (status_from_votes($cell['earlier']) === $team) === $with;
}

/** The team's own values for the settings reports teach (app/seed.php). A game with any of them keeps the team's. */
function team_settings(array $settings): array
{
    return array_intersect_key($settings, SETTING_DEFAULTS);
}

/** How well one session went with its settings: 1 good, 0 bad, 0.5 in between. */
function settings_score(string $outcome, string $rating, bool $drew): float
{
    if (!$drew || in_array($outcome, AGAINST_SETTINGS, true)) {
        return 0.0;
    }
    return $rating === 'working' ? 1.0 : 0.5;
}

/**
 * The best settings among those reported: [] when the unchanged settings do best, null without evidence.
 * Only settings that at least SETTINGS_MIN_HEADSETS headsets played well with count, with 24 hours or more between the
 * first and the last of those good sessions, so neither an odd report nor a single evening decides anything.
 */
function best_settings(array $combos): ?array
{
    $default = implode('|', SETTING_DEFAULTS);
    $best = null;
    $bestScore = -1.0;
    foreach ($combos as $combo => [$sum, $n, $good, $first, $last]) {
        if ($good < SETTINGS_MIN_HEADSETS || !a_day_apart($first, $last)) {
            continue;
        }
        // One pseudo-session that went badly: a single good report counts less than several.
        $score = $sum / ($n + 1);
        if ($score > $bestScore || ($score === $bestScore && $combo === $default)) {
            [$best, $bestScore] = [$combo, $score];
        }
    }
    if ($best === null || $bestScore < 0.5) {
        return null;  // nothing has worked for enough headsets yet
    }
    if ($best === $default) {
        return [];
    }
    $out = [];
    foreach (array_combine(array_keys(SETTING_DEFAULTS), explode('|', $best)) as $key => $value) {
        if ($value !== SETTING_DEFAULTS[$key]) {
            $out[$key] = $value;
        }
    }
    return $out;
}

/**
 * Recommended settings learnt from reports, per game: ['settings' => for the newest version with evidence,
 * 'by_version' => [version_code => settings]]. Each headset's latest session per version and settings counts once.
 * For a game with team_settings() they are only a proposal, which app/admin.php shows the owner.
 */
function derived_settings(PDO $pdo, ?array $packages = null): array
{
    $since = time() - REPORT_WINDOW;
    $where = '';
    $args = [$since];
    if ($packages !== null) {
        $where = 'AND package IN (' . implode(',', array_fill(0, count($packages), '?')) . ')';
        $args = array_merge($args, array_values($packages));
    }
    $stmt = $pdo->prepare(<<<SQL
        SELECT r.package, r.version_code, r.foveation, r.gpu_driver, r.outcome, r.rating, r.drew, r.created_at,
               latest.first_good
        FROM reports r JOIN (
            SELECT MAX(id) AS id, MIN(CASE WHEN rating = 'working' THEN created_at END) AS first_good FROM reports
            WHERE created_at >= ? AND foveation != '' $where
            GROUP BY package, version_code, install_hash, foveation, gpu_driver
        ) latest ON latest.id = r.id
    SQL);
    $stmt->execute($args);
    $combos = [];
    foreach ($stmt as $row) {
        $combo = $row['foveation'] . '|' . ($row['gpu_driver'] ?: SETTING_DEFAULTS['gpu_driver']);
        $cell = &$combos[$row['package']][$row['version_code']][$combo];
        $cell = $cell ?? [0.0, 0, 0, PHP_INT_MAX, 0];
        $score = settings_score($row['outcome'], $row['rating'], (bool)$row['drew']);
        $cell[0] += $score;
        $cell[1]++;
        if ($score === 1.0) {
            $cell[2]++;
            $cell[3] = min($cell[3], (int)$row['first_good']);
            $cell[4] = max($cell[4], (int)$row['created_at']);
        }
        unset($cell);
    }
    $out = [];
    foreach ($combos as $package => $versions) {
        $byVersion = [];
        foreach ($versions as $version => $versionCombos) {
            $best = best_settings($versionCombos);
            if ($best !== null) {
                $byVersion[(string)$version] = $best;
            }
        }
        if (!$byVersion) {
            continue;
        }
        uksort($byVersion, fn($a, $b) => (int)$b <=> (int)$a);  // newest version first
        $out[$package] = ['settings' => reset($byVersion), 'by_version' => $byVersion];
    }
    return $out;
}

/** count_headset() per game and version code (newest first): each headset's latest report of that version counts once. */
function version_votes(PDO $pdo, ?array $packages, int $since): array
{
    $where = "AND r.version_code != ''";
    if ($packages !== null) {
        $where .= ' AND r.package IN (' . implode(',', array_fill(0, count($packages), '?')) . ')';
    }
    $latest = latest_reports($since, ', r.version_code', $where);
    $stmt = $pdo->prepare(<<<SQL
        SELECT r.package, r.version_code, r.rating, r.created_at, e.rating AS earlier_rating, g.curated_status,
               latest.first_with, latest.first_against
        FROM ($latest) latest JOIN reports r ON r.id = latest.id JOIN games g ON g.package = r.package
        LEFT JOIN reports e ON e.id = latest.earlier_id
    SQL);
    $stmt->execute(array_values($packages ?? []));
    $out = [];
    foreach ($stmt as $row) {
        count_headset($out[$row['package']][(string)$row['version_code']], $row);
    }
    foreach ($out as &$versions) {
        uksort($versions, fn($a, $b) => (int)$b <=> (int)$a);
    }
    unset($versions);
    return $out;
}

/**
 * Every listed game (IS_LISTED) with its status; $packages limits the list. What it returns may be shown to anyone:
 * results of fewer than STATUS_MIN_HEADSETS headsets are left out, for they would be single sessions.
 */
function games_with_status(?array $packages = null): array
{
    $pdo = db();
    $where = 'WHERE g.' . IS_LISTED;
    $args = [];
    if ($packages !== null) {
        if (!$packages) {
            return [];
        }
        $where .= ' AND g.package IN (' . implode(',', array_fill(0, count($packages), '?')) . ')';
        $args = array_values($packages);
    }
    $since = time() - REPORT_WINDOW;
    $latest = latest_reports($since);
    $sql = <<<SQL
        SELECT g.*, r.rating, r.created_at, r.fps, e.rating AS earlier_rating, latest.first_with, latest.first_against
        FROM games g
        LEFT JOIN ($latest) latest ON latest.package = g.package
        LEFT JOIN reports r ON r.id = latest.id
        LEFT JOIN reports e ON e.id = latest.earlier_id
        $where
    SQL;
    $stmt = $pdo->prepare($sql);
    $stmt->execute($args);
    $games = $cells = [];
    foreach ($stmt as $row) {
        $pkg = $row['package'];
        if (!isset($games[$pkg])) {
            $games[$pkg] = [
                'package' => $pkg,
                'title' => clean_title($row['title'], $pkg),
                'icon_blocked' => (bool)$row['icon_blocked'],
                'engine' => in_array($row['engine'], ENGINES, true) ? $row['engine'] : '',
                'curated' => $row['curated_status'],
                'note' => $row['curated_note'],
                'settings' => json_decode($row['curated_settings'] ?: '{}', true) ?: [],
                'settings_by_version' => [],
                'settings_source' => $row['curated_settings'] && $row['curated_settings'] !== '{}' ? 'team' : '',
                'tested_version' => $row['curated_version'],
                'tested_frameload' => $row['curated_frameload'],
                'tested_at' => $row['curated_at'] ? (int)$row['curated_at'] : null,
                'fps' => [],
            ];
        }
        if ($row['rating']) {
            count_headset($cells[$pkg], $row);
            if ($row['fps']) {
                $games[$pkg]['fps'][] = (float)$row['fps'];
            }
        }
    }
    $byVersion = version_votes($pdo, $packages, $since);
    foreach ($games as $pkg => &$game) {
        $team = $game['curated'];
        $all = $cells[$pkg] ?? null;
        $shown = $all !== null && array_sum($all['votes']) >= STATUS_MIN_HEADSETS;
        $game['votes'] = $shown ? $all['votes'] : NO_VOTES;
        $game['reports'] = array_sum($game['votes']);
        $game['community'] = status_from_votes($game['votes']);
        // Each version on its own: an update can break a game that worked, or fix one that did not. 'decides': enough
        // headsets for a verdict of its own.
        $game['status_by_version'] = [];
        foreach ($byVersion[$pkg] ?? [] as $version => $cell) {
            if (array_sum($cell['votes']) >= STATUS_MIN_HEADSETS) {
                $game['status_by_version'][(string)$version] = [
                    'status' => status_from_votes($cell['votes']), 'reports' => array_sum($cell['votes']),
                    'votes' => $cell['votes'], 'decides' => reports_decide($cell, $team),
                ];
            }
        }
        $newest = array_key_first($byVersion[$pkg] ?? []);
        $game['status_version'] = null;
        if ($newest !== null && ($game['status_by_version'][$newest]['decides'] ?? false)) {
            // Enough headsets on the newest version: they decide.
            $game['status'] = $game['status_by_version'][$newest]['status'];
            $game['status_version'] = (string)$newest;
        } elseif ($team !== null && !($shown && reports_decide($all, $team))) {
            $game['status'] = $team; // the team's test stands until enough reports say otherwise
        } else {
            $game['status'] = $game['community'];
        }
        // Nor may anything else point to one headset's session: the frame rate needs several, the time is only the day.
        $game['fps'] = count($game['fps']) >= STATUS_MIN_HEADSETS ? round(array_sum($game['fps']) / count($game['fps'])) : null;
        $lastReport = $shown ? max($all['with'][2], $all['against'][2]) : 0;
        $game['updated'] = intdiv(max((int)$game['tested_at'], $lastReport), ONE_DAY) * ONE_DAY ?: null;
    }
    unset($game);
    // Settings learnt from reports, only for games the team gave none: the team's always win.
    foreach (derived_settings($pdo, $packages) as $pkg => $derived) {
        if (!isset($games[$pkg]) || team_settings($games[$pkg]['settings'])) {
            continue;
        }
        $games[$pkg]['settings_by_version'] = $derived['by_version'];
        if ($derived['settings']) {
            $games[$pkg]['settings'] += $derived['settings']; // beside what else the team noted ("FrameLoad x or newer")
            $games[$pkg]['settings_source'] = 'reports';
        }
    }
    uasort($games, fn($a, $b) => strcasecmp($a['title'], $b['title']));
    return $games;
}

function settings_text(array $settings): array
{
    $out = [];
    if (isset($settings['foveation']) && $settings['foveation'] === 'off') {
        $out[] = 'Foveated rendering: Off';
    }
    if (isset($settings['gpu_driver'], GPU_DRIVER_LABELS[$settings['gpu_driver']])) {
        $out[] = 'Graphics ' . lcfirst(GPU_DRIVER_LABELS[$settings['gpu_driver']]);
    }
    if (!empty($settings['scale']) && (float)$settings['scale'] !== 1.0) {
        $out[] = 'Resolution ' . rtrim(rtrim(number_format((float)$settings['scale'], 2), '0'), '.') . 'x';
    }
    if (!empty($settings['refresh_rate'])) {
        $out[] = (int)$settings['refresh_rate'] . ' Hz';
    }
    if (!empty($settings['min_frameload'])) {
        $out[] = 'FrameLoad ' . $settings['min_frameload'] . ' or newer';
    }
    return $out;
}
