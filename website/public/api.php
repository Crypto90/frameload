<?php
declare(strict_types=1);
require __DIR__ . '/../app/bootstrap.php';
require __DIR__ . '/../app/layout.php';

$example = json_encode([
    'install_id' => '7f3c9a2e-41d8-4b6e-9c0a-2f5e8d1b7a64',
    'package' => 'com.VerticalRobot.RedMatter2',
    'title' => 'Red Matter 2',
    'version_code' => '75',
    'version_name' => '1.0.021',
    'engine' => 'Unreal',
    'outcome' => 'stopped_player',
    'session_end' => 1793193571,
    'duration' => 153,
    'drew' => true,
    'fps' => 72.2,
    'auto_fix' => '',
    'settings' => ['scale' => 1.0, 'refresh_rate' => 0, 'foveation' => 'off', 'gpu_driver' => 'sysmem'],
    'framebridge' => true,
    'frameload_version' => '1.4.4',
    'os_build' => '20261007.6125817',
    'lepton' => '3.0.5 (rootfs 3.0.3)',
], JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES);

page_start('Reporting API', 'How FrameLoad reports game sessions to the compatibility list, and how to read it.', 'api', '/api.php');
?>
<section class="wrap page-narrow doc">
  <h1>Reporting API</h1>
  <p class="lead">The compatibility list is built from session reports. FrameLoad sends one after each game session when the player has turned on <strong>Share compatibility reports</strong>. Reading the list is open to everyone.</p>

  <h2>Read: <code>GET /api/v1/compat.php</code></h2>
  <p><strong>A report counts for anything published here only once the site has had it for 24 hours.</strong> Until then a headset's older report counts. A short look (see <a href="#rated">below</a>) is passed over in the same way. All numbers of headsets below mean reports that count, of the last 120 days.</p>
  <p>Every listed game, or only some with <code>?packages=com.a.game,com.b.game</code> (up to 500). Each entry has <code>status</code> (<code>working</code>, <code>partial</code>, <code>broken</code>, <code>untested</code>), a <code>note</code> (the team's, or that the game is untested) and recommended <code>settings</code>. The team's own settings always stand (<code>settings_source</code> <code>team</code>). For a game without them they are learnt from reports (<code>reports</code>): for each version code (<code>settings_by_version</code>) the foveation and graphics driver settings whose sessions went best, each headset's latest session per settings counting once; a hang, crash or freeze counts against the settings it ran with. That takes at least <?= SETTINGS_MIN_HEADSETS ?> headsets that played well with them. <code>status_by_version</code> has the own status and headset count of each version code that at least <?= STATUS_MIN_HEADSETS ?> headsets played (of a game the team tested, a version with another result than the team's only from <?= TEAM_MIN_HEADSETS ?> headsets with another result on); the newest of them that at least a fifth of the game's headsets played decides <code>status</code> (<code>status_version</code> names it), and FrameLoad shows an installed version's own status as soon as it is named here. FrameLoad applies <code>foveation</code>, <code>gpu_driver</code>, <code>hide_space_warp</code> and <code>stable_local</code> under the player's own, for its installed version first. Each entry also has the number of headsets (<code>reports</code>), their <code>votes</code>, their average <code>fps</code> and the day of the last test or counted report (<code>updated</code>).</p>
  <p>Results of fewer than <?= STATUS_MIN_HEADSETS ?> headsets are not published: until then <code>reports</code> and <code>votes</code> are 0, <code>fps</code> is <code>null</code>, <code>updated</code> is the day of the team's test or <code>null</code>, and <code>status</code> is the team's or <code>untested</code>. <code>title</code> is the package name until <?= LISTING_MIN_HEADSETS ?> headsets have sent the same title or the site's owner approved one.</p>
  <p>The answer has an <code>ETag</code>. Send it back as <code>If-None-Match</code>, and the site answers <code>304</code> as long as nothing has changed. A game's <code>status_by_version</code> and <code>settings_by_version</code> name at most the <?= LIST_MAX_VERSIONS ?> versions most headsets played, and the whole list stays below 4 MB: if it ever grew longer, the games with the fewest headsets would be left out.</p>
  <pre><code>curl <?= h(site_url('/api/v1/compat.php?packages=com.VerticalRobot.RedMatter2')) ?></code></pre>

  <h2>Report: <code>POST /api/v1/report.php</code></h2>
  <p>JSON body with <code>Content-Type: application/json</code>, at most 8 KB plus an optional <code>icon</code>. Reports come from headsets: the site refuses one that a web page sends. <code>install_id</code> is a random id the headset makes once; the site keeps only its HMAC. Required: <code>install_id</code>, <code>package</code>, <code>outcome</code> and <code>session_end</code> (Unix time, within the last 30 days). The same session (install, package, end) counts once. A game that is not on the list yet is shown and served once <?= LISTING_MIN_HEADSETS ?> headsets have reported it (checked once an hour), or once the site's owner approved it.</p>
  <pre><code><?= h($example) ?></code></pre>
  <p><code>outcome</code> is one of FrameLoad's session outcomes: <code><?= h(implode('</code>, <code>', KNOWN_OUTCOMES)) ?></code>.</p>

  <h2>Icons: <code>POST /api/v1/icon.php</code></h2>
  <p><code>{"package": "…", "icon": "&lt;base64&gt;"}</code>: a PNG, WebP or JPEG of at most 256 KB, roughly square, 48 to 1024 pixels. Only a game already on the list gets one, and only its first icon is taken; it is stored as a fresh 128 × 128 PNG and shown once the site's owner approved it. A report may carry the same <code>icon</code> field; FrameLoad sends the game's icon that way while <code>icon</code> is <code>null</code> in <code>compat.php</code>. While an icon waits for approval, and for a game whose icon was removed, <code>icon</code> is the address of a neutral picture: please send no other.</p>

  <h2 id="rated">How a session is rated</h2>
  <ul>
    <li><strong>Working</strong>: it showed its picture, ran at least two minutes and ended normally, without FrameLoad having to change a setting.</li>
    <li><strong>Partial</strong>: it played but crashed, froze or hung later, or FrameLoad had to change a setting for it.</li>
    <li><strong>Not working</strong>: it could not start, ended within five minutes without ever showing a picture, or crashed or hung within its first minute.</li>
    <li><strong>A short look</strong>: it showed its picture and ended normally within two minutes. That says nothing about the game, so it changes no result: the headset's session before it stands. (The answer to such a report still says <code>partial</code>.)</li>
  </ul>
  <p>A game's status counts each headset's latest session of the last 120 days that is no short look: 60 % or more working is Working, 60 % or more not working is Not working, anything else is Partial. It is <code>untested</code> while fewer than <?= STATUS_MIN_HEADSETS ?> headsets have reported. For a game the team tested, the team's result stands until at least <?= TEAM_MIN_HEADSETS ?> headsets have reported another one.</p>

  <h2>Limits</h2>
  <p><?= (int)config()['reports_per_hour_per_install'] ?> reports per hour per headset and <?= (int)config()['reports_per_hour_per_ip'] ?> per address (for IPv6 per /64, and <?= NETWORK_SENDERS ?> times as many per /48); <?= (int)config()['icon_uploads_per_hour_per_ip'] ?> icons per address, refused ones included. Answers: <code>200</code> with the session's <code>rating</code> and the game's <code>status</code> as <code>compat.php</code> has it, which this report changes in 24 hours at the earliest (<code>untested</code> while the game is not on the list); <code>403</code> for a game the list takes no reports for, or for a report from a web page; <code>415</code> without the JSON content type; <code>422</code> for a report that does not validate; <code>429</code> when over the limit; <code>503</code> when the site cannot answer right now.</p>
</section>
<?php page_end();
