<?php
// GET /sitemap.php: the pages for search engines, with every game that has a result, the team's or that of enough headsets.
declare(strict_types=1);
require __DIR__ . '/../app/bootstrap.php';

$paths = ['/' => null, '/api.php' => null];
foreach (list_games() as $package => $game) {
    if ($game['status'] !== 'untested') {
        $paths[game_path($package)] = $game['updated'];
    }
}
header('Content-Type: application/xml; charset=utf-8');
echo '<?xml version="1.0" encoding="UTF-8"?>', "\n", '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">', "\n";
foreach ($paths as $path => $day) {
    echo '<url><loc>', h(site_url($path)), '</loc>', $day ? '<lastmod>' . gmdate('Y-m-d', $day) . '</lastmod>' : '', "</url>\n";
}
echo "</urlset>\n";
