<?php
// The public list, ready to be sent. Working it out reads every report, so that is done at most every
// LIST_KEEP_SECONDS and kept in data/cache/. A change that has to show at once calls list_changed().
declare(strict_types=1);

const CACHE_DIR = DATA_DIR . '/cache';
const LIST_KEEP_SECONDS = 300;
const LIST_FORMAT = 1;            // raise it with the fields of games_with_status() or list_entry()
const LIST_MAX_BYTES = 3500000;   // no released FrameLoad reads more than 4 MB of compat.php
const LIST_MAX_GAMES = 5000;      // more would not fit into PHP's memory, and then nobody got the list
const LIST_MAX_VERSIONS = 20;     // version codes named for a game, the ones most headsets played

/** What is kept so far is served no more. */
function list_changed(PDO $pdo): void
{
    $pdo->prepare("INSERT INTO meta (key, value) VALUES ('list_version', ?)
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value")->execute([bin2hex(random_bytes(8))]);
}

/** The text $make returns, or the one kept from the last time if it is not too old and nothing was decided since. */
function kept(string $name, callable $make): string
{
    $pdo = db();
    // Read before the list itself: what is worked out while the owner decides is kept under the old version, so not served.
    $version = LIST_FORMAT . '-' . $pdo->query("SELECT value FROM meta WHERE key = 'list_version'")->fetchColumn();
    $file = CACHE_DIR . "/$name";
    $read = function (int $seconds) use ($file, $version): ?string {
        [$head, $text] = explode("\n", (string)@file_get_contents($file), 2) + ['', ''];
        [$of, $time] = explode(' ', $head) + ['', '0'];
        return $of === $version && abs(time() - (int)$time) < $seconds ? $text : null;
    };
    $text = $read(LIST_KEEP_SECONDS);
    if ($text !== null) {
        return $text;
    }
    if (!is_dir(CACHE_DIR)) {
        @mkdir(CACHE_DIR, 0750, true);
    }
    // One request works it out. The others take the last one for that moment, or wait when there is none.
    $lock = @fopen("$file.lock", 'c');
    if ($lock && !flock($lock, LOCK_EX | LOCK_NB)) {
        $text = $read(2 * LIST_KEEP_SECONDS);
        if ($text === null) {
            flock($lock, LOCK_EX);
            $text = $read(LIST_KEEP_SECONDS);
        }
        if ($text !== null) {
            return $text;
        }
    }
    $text = $make();
    if ($lock && @file_put_contents("$file.tmp", $version . ' ' . time() . "\n" . $text) !== false) {
        rename("$file.tmp", $file);
    }
    return $text;
}

/** A game as compat.php serves it. Released versions of FrameLoad read these fields: add some, but never change one. */
function list_entry(array $game): array
{
    $most = $game['status_by_version'];
    uasort($most, fn($a, $b) => $b['reports'] <=> $a['reports']);
    $most = array_slice($most, 0, LIST_MAX_VERSIONS, true);
    // Released FrameLoad versions take a version's own status from three headsets on: one unlike the team's test is
    // named here only with enough headsets to decide beside it.
    $versions = array_filter(array_intersect_key($game['status_by_version'], $most), fn($v) => $v['decides']);
    // They take a version's own settings in place of the game's, so what else the team noted is in both.
    $team = array_diff_key($game['settings'], SETTING_DEFAULTS);
    $settings = array_intersect_key($game['settings_by_version'], $most);
    $icon = icon_answer($game['package'], $game['icon_blocked']);
    return [
        'title' => $game['title'],
        'status' => $game['status'],
        'label' => STATUSES[$game['status']]['label'],
        // Released versions show an untested game as "team test": the note says what it really is.
        'note' => $game['note'] ?: ($game['status'] === 'untested' ? STATUSES['untested']['blurb'] : ''),
        'settings' => (object)$game['settings'],
        // Per version code, each headset's latest session of it counting once; status_version names the version
        // the status is about when enough headsets played it.
        'status_by_version' => (object)array_map(fn($v) => array_diff_key($v, ['decides' => 1]), $versions),
        'status_version' => $game['status_version'],
        'settings_text' => settings_text($game['settings']),
        // Learnt from reports for each version code, only for games without settings from the team.
        'settings_by_version' => (object)array_map(fn($s) => (object)($s + $team), $settings),
        'settings_source' => $game['settings_source'],
        'reports' => $game['reports'],
        'votes' => $game['votes'],
        'fps' => $game['fps'],
        'tested_version' => $game['tested_version'],
        'tested_frameload' => $game['tested_frameload'],
        'updated' => $game['updated'],
        'icon' => $icon !== null ? site_url($icon) : null,
        'url' => site_url(game_path($game['package'])),
    ];
}

function game_path(string $package): string
{
    return '/game.php?package=' . rawurlencode($package);
}

/** These games, or as many as fit into LIST_MAX_BYTES: the team's first, then those with the most headsets. */
function list_with_room(array $games): array
{
    $sizes = array_map(fn($game) => strlen(to_json([$game['package'] => list_entry($game)])), $games);
    if (array_sum($sizes) <= LIST_MAX_BYTES) {
        return $games;
    }
    $rank = fn($package) => [$games[$package]['curated'] !== null, $games[$package]['reports']];
    uksort($sizes, fn($a, $b) => $rank($b) <=> $rank($a));
    $used = 0;
    foreach ($sizes as $package => $size) {
        $used += $size;
        if ($used > LIST_MAX_BYTES) {
            unset($games[$package]);
        }
    }
    return $games;
}

/** null when all games fit into the list, else which: the team's and approved ones, then those with the most headsets. */
function most_reported(PDO $pdo): ?array
{
    if ($pdo->query('SELECT COUNT(*) FROM games WHERE ' . IS_LISTED)->fetchColumn() <= LIST_MAX_GAMES) {
        return null;
    }
    return $pdo->query('SELECT package FROM games LEFT JOIN (SELECT package AS p, COUNT(DISTINCT install_hash) AS headsets
        FROM reports GROUP BY package) ON p = package WHERE ' . IS_LISTED . "
        ORDER BY curated_status IS NULL, state != 'approved', headsets DESC LIMIT " . LIST_MAX_GAMES)->fetchAll(PDO::FETCH_COLUMN);
}

/** The games on the list by title, as games_with_status() has them, for the home page, the sitemap and compat.php. */
function list_games(): array
{
    return json_decode(kept('games.json', fn() => to_json(list_with_room(games_with_status(most_reported(db()))))), true);
}
