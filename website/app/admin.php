<?php
// The owner's tool for the compatibility list, on the server's command line: php app/admin.php
// Prints what waits for a decision; "help" lists the commands. Never answers a web request.
declare(strict_types=1);
if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit;
}
ini_set('memory_limit', '-1'); // the overview reads every game, also when there are far more than the site shows
require __DIR__ . '/bootstrap.php';

const HELP = <<<TEXT
    php app/admin.php                                what changes within 24 hours, what is new and waits for a decision
    php app/admin.php list [state]                   every game with its state (new, listed, approved, hidden, blocked)
    php app/admin.php approve <package> ...          put a game on the list, whatever the reports say, under the title
                                                     most headsets sent (rename gives it another)
    php app/admin.php show <package> ...             the same word for a game that was hidden or blocked
    php app/admin.php hide <package> ...             take a game off the list; its reports are still collected
    php app/admin.php block <package> ...            take a game off the list and refuse its reports from now on
    php app/admin.php rename <package> <new title>
    php app/admin.php delete <package> ...           delete a game with its reports and icon (for a game of the
                                                     team's list: only its reports)
    php app/admin.php icon-approve <package> ...     make the waiting icon public
    php app/admin.php icon-remove <package> ...      delete a game's icon, public or waiting, and take no other
    php app/admin.php icon-allow <package> ...       take an icon again after icon-remove; it waits like any other

    TEXT;

const NEW_LIMIT = 200; // lines per part of the overview
const STATES = ['new', 'listed', 'approved', 'hidden', 'blocked'];

function in_team_list(string $package): bool
{
    return in_array($package, array_column(CURATED, 0), true);
}

function say(string $line): void
{
    echo $line, "\n";
}

/** Prints a part of the overview; nothing when it is empty. */
function part(string $heading, array $lines): bool
{
    if ($lines) {
        say("$heading (" . count($lines) . ')');
        foreach (array_slice($lines, 0, NEW_LIMIT) as $line) {
            say("  $line");
        }
        if (count($lines) > NEW_LIMIT) {
            say('  ... and ' . (count($lines) - NEW_LIMIT) . ' more: php app/admin.php list');
        }
        say('');
    }
    return (bool)$lines;
}

/** For a game without a title of its own: what headsets call it, with how many do. */
function titles_sent(PDO $pdo, string $package): string
{
    $sent = array_map(fn($t) => "\"{$t['title']}\" ({$t['headsets']})", sent_titles($pdo, $package, true));
    $more = count($sent) - 5;
    return 'no title yet' . ($sent ? ', sent: ' . implode(' ', array_slice($sent, 0, 5)) : '') . ($more > 0 ? " and $more more" : '');
}

/** One line per game, by package: its title, headsets and when the last report came. */
function game_lines(PDO $pdo, string $where): array
{
    $lines = [];
    foreach ($pdo->query(<<<SQL
        SELECT g.package, g.title, g.title_open, g.state, COUNT(DISTINCT r.install_hash) AS headsets, MAX(r.created_at) AS last_report
        FROM games g LEFT JOIN reports r ON r.package = g.package
        WHERE $where GROUP BY g.package ORDER BY headsets DESC, last_report DESC, g.package
    SQL) as $row) {
        $title = $row['title_open'] ? titles_sent($pdo, $row['package'])
            : '"' . clean_title($row['title'], $row['package']) . '"';
        $lines[$row['package']] = sprintf('%-9s %s  %s, %d headset%s%s', $row['state'], $row['package'], $title,
            $row['headsets'], (int)$row['headsets'] === 1 ? '' : 's',
            $row['last_report'] ? ', last report ' . date('Y-m-d H:i', (int)$row['last_report']) : '');
    }
    return $lines;
}

function values(array $settings): string
{
    return implode(' ', array_map(fn($k, $v) => "$k=$v", array_keys($settings), $settings)) ?: 'unchanged settings';
}

/** Settings learnt for a game, by version. */
function learnt(array $game): string
{
    $byVersion = $game['settings_by_version'];
    return implode(', ', array_map(fn($version, $s) => "version $version " . values($s), array_keys($byVersion), $byVersion)) ?: 'none';
}

/** What FrameLoad shows for a game: its status, and that of each version named beside it. */
function statuses(array $game): array
{
    $named = array_filter($game['status_by_version'], fn($v) => $v['decides']);
    return ['status' => $game['status']] + array_map(fn($v) => $v['status'], $named);
}

/** What changes for a game when it goes from $was to $soon: results that showed so far, and learnt settings. */
function changes(array $was, array $soon): string
{
    $changes = [];
    [$old, $new] = [statuses($was), statuses($soon)];
    foreach ($new + $old as $version => $_) {
        [$from, $to] = [$old[$version] ?? $was['status'], $new[$version] ?? $soon['status']];
        if ($from !== $to && $from !== 'untested') {
            $changes["$from -> $to"][] = $version === 'status' ? 'status' : "version $version";
        }
    }
    if ($was['settings'] != $soon['settings']
        || array_filter($was['settings_by_version']) != array_filter($soon['settings_by_version'])) {
        $changes[learnt($was) . ' -> ' . learnt($soon)][] = 'learnt settings';
    }
    return implode('; ', array_map(fn($what, $change) => implode(', ', $what) . " $change", $changes, array_keys($changes)));
}

function overview(PDO $pdo): void
{
    $games = games_with_status();
    $lines = [];
    $soon = games_with_status(null, true);
    foreach ($soon as $package => $game) {
        $was = $games[$package] ?? ['status' => 'untested', 'status_by_version' => [], 'settings' => [], 'settings_by_version' => []];
        $changes = changes($was, $game);
        if ($changes !== '') {
            $lines[] = sprintf('%s  "%s", %d headsets: %s', $package, $game['title'], $game['reports'], $changes);
        }
    }
    $any = part('Changes within 24 hours, when the waiting reports count: delete, hide or block a game to stop it', $lines);
    $new = game_lines($pdo, "g.state = 'new'");
    $any = part('New games, on the list within 24 hours: block what should not be there', array_intersect_key($new, $soon)) || $any;
    $any = part('New games, not shown until ' . LISTING_MIN_HEADSETS . ' headsets reported them or you approve them',
        array_diff_key($new, $soon)) || $any;
    $any = part('On the list without your word: approve, hide or block',
        game_lines($pdo, "g.state = 'listed' AND g.curated_status IS NULL")) || $any;

    $icons = [];
    foreach (glob(ICON_WAITING_DIR . '/*') ?: [] as $file) {
        $package = pathinfo($file, PATHINFO_FILENAME);
        if (is_listed($pdo, $package) && icon_file($package, ICON_WAITING_DIR) === $file) {
            $icons[] = "$package  " . realpath($file);
        }
    }
    $any = part('Icons to look at: icon-approve or icon-remove', $icons) || $any;

    $results = $settings = $used = [];
    foreach ($games as $package => $game) {
        if ($game['curated'] !== null && $game['reports'] >= STATUS_MIN_HEADSETS
            && ($game['community'] !== $game['curated'] || $game['status'] !== $game['curated'])) {
            $results[] = sprintf('%s  "%s": team %s, %d headsets %s, shown as %s', $package, $game['title'],
                $game['curated'], $game['reports'], $game['community'], $game['status']);
        }
        if (array_filter($game['settings_by_version'])) {
            $used[] = sprintf('%s  "%s": %s', $package, $game['title'], learnt($game));
            continue;
        }
        $team = team_settings($game['settings']);
        if ($team && $game['learnt'] !== null && $game['learnt'] != $team) {
            $settings[] = sprintf('%s  "%s": team %s, reports %s', $package, $game['title'], values($team), values($game['learnt']));
        }
    }
    $left = array_diff_key($games, list_with_room($games));
    $any = part('Not on the list for lack of room, FrameLoad could not read a longer one: hide or block what should not be there',
        array_map(fn($game) => "{$game['package']}  \"{$game['title']}\", {$game['reports']} headsets", $left)) || $any;
    $any = part("Reports that see a team result differently: test again, then change app/seed.php", $results) || $any;
    $any = part("Settings learnt from reports that differ from the team's: not used unless you put them into app/seed.php",
        $settings) || $any;
    $any = part('Settings learnt from reports, which FrameLoad applies: to set your own, put the game into app/seed.php with them',
        $used) || $any;
    if (!$any) {
        say('Nothing waits for a decision.');
    }
}

/** Runs a command for one game; returns what happened, or throws a RuntimeException with the reason it did not. */
function decide(PDO $pdo, string $command, string $package): string
{
    if (!valid_package($package)) {
        throw new RuntimeException('not a package name');
    }
    $state = game_state($pdo, $package);
    if ($command === 'block' && $state === null) { // blocked before anybody reports it
        $pdo->prepare("INSERT INTO games (package, title, updated_at, state, title_open) VALUES (?, ?, ?, 'blocked', 1)")
            ->execute([$package, $package, time()]);
        return 'blocked';
    }
    if ($state === null) {
        throw new RuntimeException('no such game');
    }
    $set = fn(string $new) => $pdo->prepare('UPDATE games SET state = ? WHERE package = ?')->execute([$new, $package]);
    $forget = function (string $dir) use ($package): bool {
        $file = icon_file($package, $dir);
        if ($file !== null && !unlink($file)) {
            throw new RuntimeException("could not delete $file");
        }
        return $file !== null;
    };
    switch ($command) {
        case 'approve':
        case 'show':
            $set('approved');
            set_title($pdo, $package, sent_titles($pdo, $package, true)[0]['title'] ?? $package);
            return 'on the list as "' . games_with_status([$package])[$package]['title'] . '"';
        case 'hide':
            $set('hidden');
            return 'off the list, reports are still collected';
        case 'block':
            $set('blocked');
            $forget(ICON_WAITING_DIR);
            return 'off the list, reports are refused';
        case 'delete':
            $reports = $pdo->prepare('DELETE FROM reports WHERE package = ?');
            $reports->execute([$package]);
            if (in_team_list($package)) {
                return $reports->rowCount() . " reports deleted. The game is in the team's list (app/seed.php) and stays: "
                    . 'use hide or block to take it off the list';
            }
            $leftOut = in_array($package, LEFT_OUT, true); // without its place such a game would be a new one again
            if ($leftOut) {
                $set($state === 'blocked' ? 'blocked' : 'hidden');
            } else {
                $pdo->prepare('DELETE FROM games WHERE package = ?')->execute([$package]);
            }
            $forget(ICON_DIR);
            $forget(ICON_WAITING_DIR);
            if ($leftOut) {
                return $reports->rowCount() . ' reports deleted. The site leaves this game out (app/seed.php), so it stays off the list';
            }
            return 'deleted with ' . $reports->rowCount() . ' reports. New reports make it a new game again; block it to prevent that';
        case 'icon-approve':
            $file = icon_file($package, ICON_WAITING_DIR);
            if ($file === null) {
                throw new RuntimeException('no icon waits');
            }
            $forget(ICON_DIR);
            if (!rename($file, ICON_DIR . '/' . basename($file))) {
                throw new RuntimeException('the icon could not be moved');
            }
            return 'icon public';
        case 'icon-remove':
            $pdo->prepare('UPDATE games SET icon_blocked = 1 WHERE package = ?')->execute([$package]);
            $removed = array_filter([$forget(ICON_DIR), $forget(ICON_WAITING_DIR)]);
            return ($removed ? 'icon deleted' : 'there was no icon') . ', no other is taken';
        case 'icon-allow':
            $pdo->prepare('UPDATE games SET icon_blocked = 0 WHERE package = ?')->execute([$package]);
            return 'the next icon sent waits for your approval';
    }
    throw new RuntimeException('unknown command');
}

function main(array $args): int
{
    $command = array_shift($args) ?? 'new';
    if ($command === 'list' && $args && !in_array($args[0], STATES, true)) {
        say("{$args[0]}: no such state\n");
        $command = '';
    }
    $decisions = ['approve', 'show', 'hide', 'block', 'delete', 'icon-approve', 'icon-remove', 'icon-allow'];
    if (!in_array($command, ['new', 'list'], true)
        && !($command === 'rename' && count($args) >= 2) && !(in_array($command, $decisions, true) && $args)) {
        echo HELP;
        return $command === 'help' ? 0 : 1;
    }
    try {
        $config = APP_DIR . '/../config.php';
        if (is_file($config) && !is_readable($config)) {
            throw new RuntimeException('config.php cannot be read');
        }
        $pdo = db();
    } catch (RuntimeException $e) { // PDOException too: started by a user who may not write the database
        say('Cannot open the database: ' . $e->getMessage());
        say('Run this as the user PHP runs as, for example: sudo -u www-data php app/admin.php');
        return 1;
    }
    if ($command === 'new') {
        list_changed($pdo); // also what was changed in the database by hand shows from now on
        overview($pdo);
        return 0;
    }
    if ($command === 'list') {
        $state = $args[0] ?? '';
        foreach (game_lines($pdo, $state === '' ? '1' : 'g.state = ' . $pdo->quote($state)) as $line) {
            say($line);
        }
        return 0;
    }
    if ($command === 'rename') {
        $package = array_shift($args);
        $title = clean_title(implode(' ', $args), '');
        if (game_state($pdo, $package) === null || $title === '') {
            say("$package: " . ($title === '' ? 'the title is empty' : 'no such game'));
            return 1;
        }
        if (in_team_list($package)) {
            say("$package: this game is in the team's list, change its title in app/seed.php");
            return 1;
        }
        $pdo->prepare('UPDATE games SET title = ?, title_open = 0 WHERE package = ?')->execute([$title, $package]);
        list_changed($pdo);
        say("$package: now \"$title\"");
        return 0;
    }
    $failed = 0;
    foreach ($args as $package) {
        try {
            $done = decide($pdo, $command, $package);
        } catch (RuntimeException $e) {
            $done = $e->getMessage();
            $failed = 1;
        }
        list_changed($pdo); // before the owner reads that it is done; a command that failed may have done a part
        say("$package: $done");
    }
    return $failed;
}

exit(main(array_slice($argv, 1)));
