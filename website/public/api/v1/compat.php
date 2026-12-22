<?php
// GET /api/v1/compat.php[?packages=a.b,c.d]: the compatibility status of games, for FrameLoad's library
// badges and anyone else. Without packages: every listed game (as many as list_with_room() takes).
declare(strict_types=1);
require __DIR__ . '/../../../app/bootstrap.php';

if (isset($_GET['packages'])) {
    $packages = array_values(array_filter(array_slice(explode(',', text($_GET['packages'])), 0, 500), 'valid_package'));
    $games = array_intersect_key(list_games(), array_flip($packages));
    $left = array_filter(array_diff($packages, array_keys($games)), fn($package) => is_listed(db(), $package));
    $games += $left ? games_with_status($left) : []; // listed, but the list had no room for them
    $games = to_json((object)array_map('list_entry', $games));
} else {
    $games = kept('compat.json', fn() => to_json((object)array_map('list_entry', list_games())));
}
$tag = md5($games);
header('Access-Control-Allow-Origin: *');
header("ETag: \"$tag\"");
header('Cache-Control: no-cache'); // ask again each time: what the owner took off the list must not stay in a cache
if (str_contains($_SERVER['HTTP_IF_NONE_MATCH'] ?? '', $tag)) {
    http_response_code(304);
    exit;
}
header('Content-Type: application/json; charset=utf-8');
echo '{"games":' . $games . ',"generated":' . time() . '}';
