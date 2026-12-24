<?php
// How a session report becomes a rating, and reports become a game's status.
declare(strict_types=1);

// Outcomes FrameLoad's session records use (frameload/manager/sessions.py).
const NORMAL_ENDS = ['quit', 'stopped_player', 'stopped_frameload', 'closed_by_steam'];
const FAILED_STARTS = ['start_failed', 'closed_early'];
const KNOWN_OUTCOMES = [
    'quit', 'stopped_player', 'stopped_frameload', 'closed_by_steam', 'start_failed', 'closed_early',
    'crashed', 'gpu_hang', 'out_of_memory', 'guard_memory', 'guard_frozen', 'interrupted',
];
// The rule against floods of made-up reports: a report counts for anything public only once the site has had it for
// COUNTS_AFTER, and then the numbers of headsets below apply. Until then app/admin.php shows the owner what it will change.
const COUNTS_AFTER = 86400;
const REPORT_WINDOW = 120 * 86400; // reports older than this no longer count
const MIN_PLAY_SECONDS = 120;      // a working session showed its picture at least this long
const STATUS_MIN_HEADSETS = 3;     // headsets before results are published, for a game and for each of its versions
const LISTING_MIN_HEADSETS = 3;    // headsets that reported a new game before it is listed, or sent a title before it is shown
const TEAM_MIN_HEADSETS = 5;       // headsets with another result than the team's before it replaces the team's
const SETTINGS_MIN_HEADSETS = 5;   // headsets that played well with settings before the site recommends them
const NEWEST_MIN_SHARE = 0.2;      // of a game's headsets, how many played a version before it speaks for the game
const NO_VOTES = ['working' => 0, 'partial' => 0, 'broken' => 0];

/**
 * One session: working, partial or broken. The same rule as rating() in frameload/manager/compat_reports.py.
 * $drew: a 2D app reports no frames; since FrameLoad 1.6.2 it counts as shown when the app started. Older versions
 * sent false for every 2D app, so their reports can never say "working": that ends as headsets update.
 */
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
const AGAINST_SETTINGS = ['gpu_hang', 'crashed', 'guard_frozen', 'start_failed', 'closed_early'];

/** SQL condition for the reports that count; $waiting: as if those that still wait for COUNTS_AFTER counted, too. */
function counting(bool $waiting = false): string
{
    return sprintf('created_at BETWEEN %d AND %d', time() - REPORT_WINDOW, time() - ($waiting ? 0 : COUNTS_AFTER));
}

/**
 * SQL condition for a short look: the game showed its picture and was closed normally within MIN_PLAY_SECONDS, without a
 * fix. It says nothing about how the game runs, so the headset's report before it goes on speaking.
 */
function short_look(): string
{
    return "(rating = 'partial' AND auto_fix = '' AND duration < " . MIN_PLAY_SECONDS
        . " AND outcome IN ('" . implode("', '", NORMAL_ENDS) . "'))";
}

/** SQL condition for the new games that enough headsets reported to list them. */
function listing_due(bool $waiting = false): string
{
    return "state = 'new' AND (SELECT COUNT(DISTINCT install_hash) FROM reports WHERE package = games.package AND "
        . counting($waiting) . ') >= ' . LISTING_MIN_HEADSETS;
}

/** SQL to limit a query to these games; null: all of them. */
function among(PDO $pdo, ?array $packages): string
{
    return $packages === null ? '' : 'AND package IN (' . implode(',', array_map([$pdo, 'quote'], $packages)) . ')';
}

/**
 * The reports that decide: of those that count each headset's latest of a game, and of each version etc. with $per,
 * short looks passed over. So a headset's older report stands until a newer one that says something counts. The latest is
 * by when the session ended: a report that did not get through arrives after the next one. (With MAX(), SQLite takes
 * the other columns from the row that has it.)
 */
function latest_reports(PDO $pdo, ?array $packages, bool $waiting, string $per = ''): PDOStatement
{
    $counting = counting($waiting) . ' AND NOT ' . short_look() . ' ' . among($pdo, $packages);
    // A version of fewer headsets is shown nowhere: masses of made-up version codes must not fill PHP's memory.
    $played = $per === '' ? '' : "AND (package, version_code) IN (SELECT package, version_code FROM reports WHERE $counting
        GROUP BY package, version_code HAVING COUNT(DISTINCT install_hash) >= " . STATUS_MIN_HEADSETS . ')';
    return $pdo->query("SELECT package, version_code, outcome, rating, drew, fps, foveation, gpu_driver, created_at FROM reports
        WHERE id IN (SELECT id FROM (SELECT id, MAX(session_end) FROM reports WHERE $counting $played
                                     GROUP BY package, install_hash $per))");
}

/**
 * Whether these votes are enough for a status of their own. A result unlike the team's ($team, null for a game the
 * team did not test) takes TEAM_MIN_HEADSETS headsets that did not see what the team saw.
 */
function reports_decide(array $votes, ?string $team): bool
{
    $headsets = array_sum($votes);
    return $headsets >= STATUS_MIN_HEADSETS && ($team === null || status_from_votes($votes) === $team
        || $headsets - $votes[$team] >= TEAM_MIN_HEADSETS);
}

/**
 * The version that speaks for the whole game: the newest one that enough of its headsets played (NEWEST_MIN_SHARE), so
 * that a few reports with a made-up version code do not. $headsets: per version code, newest first. Null when there is none.
 */
function leading_version(array $headsets, int $all): ?string
{
    foreach ($headsets as $version => $played) {
        if ($played >= STATUS_MIN_HEADSETS && $played >= $all * NEWEST_MIN_SHARE) {
            return (string)$version;
        }
    }
    return null;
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
 * Only settings that at least SETTINGS_MIN_HEADSETS headsets played well with count, so an odd report decides nothing.
 */
function best_settings(array $combos): ?array
{
    $default = implode('|', SETTING_DEFAULTS);
    $best = null;
    $bestScore = -1.0;
    foreach ($combos as $combo => [$sum, $n, $good]) {
        if ($good < SETTINGS_MIN_HEADSETS) {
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
 * Recommended settings learnt from reports: per game [version_code => settings], newest version first. Each headset's
 * latest session per version and settings counts once.
 */
function derived_settings(PDO $pdo, ?array $packages, bool $waiting): array
{
    $combos = [];
    foreach (latest_reports($pdo, $packages, $waiting, ', version_code, foveation, gpu_driver') as $row) {
        if ($row['foveation'] === '') {
            continue; // sent without its settings
        }
        $combo = $row['foveation'] . '|' . ($row['gpu_driver'] ?: SETTING_DEFAULTS['gpu_driver']);
        $cell = &$combos[$row['package']][$row['version_code']][$combo];
        $cell ??= [0.0, 0, 0];
        $score = settings_score($row['outcome'], $row['rating'], (bool)$row['drew']);
        $cell[0] += $score;
        $cell[1]++;
        $cell[2] += $score === 1.0 ? 1 : 0;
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
        if ($byVersion) {
            uksort($byVersion, fn($a, $b) => (int)$b <=> (int)$a);
            $out[$package] = $byVersion;
        }
    }
    return $out;
}

/** Votes per game and version code (newest first): each headset's latest report of that version counts once. */
function version_votes(PDO $pdo, ?array $packages, bool $waiting): array
{
    $out = [];
    foreach (latest_reports($pdo, $packages, $waiting, ', version_code') as $row) {
        if ($row['version_code'] !== '') {
            $out[$row['package']][$row['version_code']] ??= NO_VOTES;
            $out[$row['package']][$row['version_code']][$row['rating']]++;
        }
    }
    foreach ($out as &$versions) {
        uksort($versions, fn($a, $b) => (int)$b <=> (int)$a);
    }
    unset($versions);
    return $out;
}

/**
 * Every listed game (IS_LISTED) with its status; $packages limits the list. What it returns may be shown to anyone:
 * results of fewer than STATUS_MIN_HEADSETS headsets are left out, for they would be single sessions. $waiting is for
 * the owner only: the list as it will be once the waiting reports count, new games included.
 */
function games_with_status(?array $packages = null, bool $waiting = false): array
{
    $pdo = db();
    $votes = $fps = $lastReport = [];
    foreach (latest_reports($pdo, $packages, $waiting) as $row) {
        $pkg = $row['package'];
        $votes[$pkg] ??= NO_VOTES;
        $votes[$pkg][$row['rating']]++;
        $lastReport[$pkg] = max($lastReport[$pkg] ?? 0, (int)$row['created_at']);
        if ($row['fps']) {
            $fps[$pkg][] = (float)$row['fps'];
        }
    }
    $byVersion = version_votes($pdo, $packages, $waiting);
    $derived = derived_settings($pdo, $packages, $waiting);
    $where = '(' . IS_LISTED . ($waiting ? ' OR ' . listing_due(true) : '') . ') ' . among($pdo, $packages);
    $games = [];
    foreach ($pdo->query("SELECT * FROM games WHERE $where") as $row) {
        $pkg = $row['package'];
        $team = $row['curated_status'];
        $shown = array_sum($votes[$pkg] ?? []) >= STATUS_MIN_HEADSETS;
        $game = [
            'package' => $pkg,
            'title' => clean_title($row['title'], $pkg),
            'icon_blocked' => (bool)$row['icon_blocked'],
            'engine' => in_array($row['engine'], ENGINES, true) ? $row['engine'] : '',
            'curated' => $team,
            'note' => $row['curated_note'],
            'settings' => json_decode($row['curated_settings'] ?: '{}', true) ?: [],
            'settings_by_version' => [],
            'settings_source' => $row['curated_settings'] && $row['curated_settings'] !== '{}' ? 'team' : '',
            'tested_version' => $row['curated_version'],
            'tested_frameload' => $row['curated_frameload'],
            'tested_at' => $row['curated_at'] ? (int)$row['curated_at'] : null,
            'votes' => $shown ? $votes[$pkg] : NO_VOTES,
        ];
        $game['reports'] = array_sum($game['votes']);
        $game['community'] = status_from_votes($game['votes']);
        // Each version on its own: an update can break a game that worked, or fix one that did not. 'decides': enough
        // headsets for a verdict of its own.
        $game['status_by_version'] = [];
        foreach ($byVersion[$pkg] ?? [] as $version => $cell) {
            if (array_sum($cell) >= STATUS_MIN_HEADSETS) {
                $game['status_by_version'][(string)$version] = [
                    'status' => status_from_votes($cell), 'reports' => array_sum($cell),
                    'votes' => $cell, 'decides' => reports_decide($cell, $team),
                ];
            }
        }
        $all = array_sum($votes[$pkg] ?? []);
        $headsets = array_map('array_sum', $byVersion[$pkg] ?? []);
        $leading = leading_version($headsets, $all);
        $game['status_version'] = null;
        if ($leading !== null && $game['status_by_version'][$leading]['decides']) {
            $game['status'] = $game['status_by_version'][$leading]['status'];
            $game['status_version'] = $leading;
        } else { // the team's test stands until enough reports say otherwise
            $game['status'] = $team !== null && !reports_decide($game['votes'], $team) ? $team : $game['community'];
        }
        // Nor may anything else point to one headset's session: the frame rate needs several, the time is only the day.
        $rates = $fps[$pkg] ?? [];
        $game['fps'] = count($rates) >= STATUS_MIN_HEADSETS ? round(array_sum($rates) / count($rates)) : null;
        $game['updated'] = intdiv(max((int)$game['tested_at'], $shown ? $lastReport[$pkg] : 0), 86400) * 86400 ?: null;
        // Settings learnt from reports. A version without evidence of its own gets those of the leading one that has some.
        // Where the team gave settings, the team's stand: app/admin.php shows the owner the learnt ones as a proposal.
        $learnt = $derived[$pkg] ?? [];
        $headsets = array_intersect_key($headsets, $learnt);
        $leading = leading_version($headsets, $all) ?? ($headsets ? array_search(max($headsets), $headsets, true) : '');
        $game['learnt'] = $learnt[$leading] ?? null;
        if ($learnt && !team_settings($game['settings'])) {
            $game['settings_by_version'] = $learnt;
            if ($game['learnt']) {
                $game['settings'] += $game['learnt']; // beside what else the team noted ("FrameLoad x or newer")
                $game['settings_source'] = 'reports';
            }
        }
        $games[$pkg] = $game;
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
